"""Independent Email & WhatsApp document delivery, retries, webhooks, and outbox (spec §8)."""

import base64
import hashlib
import hmac
import json
import logging
from dataclasses import dataclass
from datetime import timedelta
from typing import Any, Protocol
from uuid import UUID, uuid4

import httpx
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from os_crm.core.config import settings
from os_crm.core.errors import CRMError, not_found
from os_crm.model import (
    ActorType,
    Customer,
    DeliveryChannel,
    DeliveryStatus,
    DeliveryWebhookEvent,
    Document,
    DocumentDelivery,
    DocumentFile,
    DocumentFileKind,
    DocumentRevision,
    DocumentType,
    OutboxJob,
    OutboxStatus,
    RevisionStatus,
)
from os_crm.services import access, doc_lifecycle, doc_storage, history
from os_crm.services.history import jsonable, utcnow

logger = logging.getLogger(__name__)

_WEBHOOK_STATUS_ORDER = {
    DeliveryStatus.QUEUED: 1,
    DeliveryStatus.PROCESSING: 2,
    DeliveryStatus.SENT: 3,
    DeliveryStatus.DELIVERED: 4,
    DeliveryStatus.READ: 5,
    DeliveryStatus.FAILED: 6,
}


class DeliveryProviderError(RuntimeError):
    """Raised when an external delivery provider fails."""


@dataclass(frozen=True)
class DeliveryDispatchResult:
    provider: str
    provider_message_id: str


class ChannelProvider(Protocol):
    name: str

    async def send(
        self,
        *,
        recipient: dict[str, Any],
        document: Document,
        revision: DocumentRevision,
        file_row: DocumentFile,
        pdf_bytes: bytes,
    ) -> DeliveryDispatchResult: ...


class NoopEmailProvider:
    name = "noop_email"

    async def send(
        self,
        *,
        recipient: dict[str, Any],
        document: Document,
        revision: DocumentRevision,
        file_row: DocumentFile,
        pdf_bytes: bytes,
    ) -> DeliveryDispatchResult:
        return DeliveryDispatchResult(
            provider=self.name, provider_message_id=f"email-{uuid4().hex[:16]}"
        )


class ResendEmailProvider:
    name = "resend"

    async def send(
        self,
        *,
        recipient: dict[str, Any],
        document: Document,
        revision: DocumentRevision,
        file_row: DocumentFile,
        pdf_bytes: bytes,
    ) -> DeliveryDispatchResult:
        if not settings.resend_api_key:
            raise DeliveryProviderError("RESEND_API_KEY is not configured.")
        to_email = recipient.get("email")
        if not to_email:
            raise DeliveryProviderError("Recipient email is missing.")
        label = document.user_document_name or document.document_number or document.doc_type
        subject = f"{document.doc_type.title()} {document.document_number} - {label}"
        payload = {
            "from": settings.email_from,
            "to": [to_email],
            "subject": subject,
            "html": (
                f"<p>Please find attached {document.doc_type.lower()} "
                f"<strong>{document.document_number}</strong> "
                f"(Revision {revision.revision_no}).</p>"
            ),
            "attachments": [
                {
                    "filename": file_row.system_file_name,
                    "content": base64.b64encode(pdf_bytes).decode("ascii"),
                }
            ],
        }
        async with httpx.AsyncClient(timeout=20.0) as client:
            resp = await client.post(
                "https://api.resend.com/emails",
                headers={
                    "Authorization": f"Bearer {settings.resend_api_key}",
                    "Content-Type": "application/json",
                },
                json=payload,
            )
        if resp.status_code >= 400:
            raise DeliveryProviderError(f"Resend returned {resp.status_code}: {resp.text[:300]}")
        data = resp.json()
        return DeliveryDispatchResult(
            provider=self.name,
            provider_message_id=str(data.get("id") or f"resend-{uuid4().hex[:12]}"),
        )


class NoopWhatsAppProvider:
    name = "noop_whatsapp"

    async def send(
        self,
        *,
        recipient: dict[str, Any],
        document: Document,
        revision: DocumentRevision,
        file_row: DocumentFile,
        pdf_bytes: bytes,
    ) -> DeliveryDispatchResult:
        return DeliveryDispatchResult(
            provider=self.name, provider_message_id=f"wa-{uuid4().hex[:16]}"
        )


class MetaCloudWhatsAppProvider:
    name = "whatsapp_cloud"

    async def send(
        self,
        *,
        recipient: dict[str, Any],
        document: Document,
        revision: DocumentRevision,
        file_row: DocumentFile,
        pdf_bytes: bytes,
    ) -> DeliveryDispatchResult:
        if not settings.whatsapp_access_token or not settings.whatsapp_phone_number_id:
            raise DeliveryProviderError("WhatsApp Cloud API credentials are not configured.")
        phone = recipient.get("whatsapp_number")
        if not phone:
            raise DeliveryProviderError("Recipient WhatsApp number is missing.")
        base = (settings.whatsapp_api_url or "https://graph.facebook.com/v20.0").rstrip("/")
        url = f"{base}/{settings.whatsapp_phone_number_id}/messages"
        payload = {
            "messaging_product": "whatsapp",
            "to": phone,
            "type": "text",
            "text": {
                "body": (
                    f"{document.doc_type.title()} {document.document_number} "
                    f"(Rev {revision.revision_no}) is ready. Total: "
                    f"{revision.currency} {revision.grand_total}."
                )
            },
        }
        async with httpx.AsyncClient(timeout=20.0) as client:
            resp = await client.post(
                url,
                headers={"Authorization": f"Bearer {settings.whatsapp_access_token}"},
                json=payload,
            )
        if resp.status_code >= 400:
            raise DeliveryProviderError(f"WhatsApp returned {resp.status_code}: {resp.text[:300]}")
        data = resp.json()
        messages = data.get("messages") or [{}]
        return DeliveryDispatchResult(
            provider=self.name,
            provider_message_id=str(messages[0].get("id") or f"wa-{uuid4().hex[:12]}"),
        )


_custom_email_provider: ChannelProvider | None = None
_custom_whatsapp_provider: ChannelProvider | None = None


def set_email_provider(provider: ChannelProvider | None) -> None:
    global _custom_email_provider
    _custom_email_provider = provider


def set_whatsapp_provider(provider: ChannelProvider | None) -> None:
    global _custom_whatsapp_provider
    _custom_whatsapp_provider = provider


def get_channel_provider(channel: str) -> ChannelProvider:
    if channel == DeliveryChannel.EMAIL:
        if _custom_email_provider is not None:
            return _custom_email_provider
        if settings.email_provider.lower() == "resend":
            return ResendEmailProvider()
        return NoopEmailProvider()
    if channel == DeliveryChannel.WHATSAPP:
        if _custom_whatsapp_provider is not None:
            return _custom_whatsapp_provider
        if settings.whatsapp_provider.lower() in ("meta_cloud", "whatsapp_cloud"):
            return MetaCloudWhatsAppProvider()
        return NoopWhatsAppProvider()
    raise CRMError(422, "validation", f"Unsupported delivery channel '{channel}'.")


def _resolve_recipient(
    customer: Customer | None,
    billing_snapshot: dict[str, Any],
    channel: str,
) -> dict[str, Any]:
    """Resolve registered customer contact & check consent; prevent arbitrary overrides."""
    if channel == DeliveryChannel.EMAIL:
        consent = (
            bool(customer.email_consent)
            if customer is not None
            else bool(billing_snapshot.get("email_consent", True))
        )
        if not consent:
            raise CRMError(
                422,
                "channel_consent_denied",
                "Customer has not granted consent for email delivery.",
            )
        email = customer.email if customer and customer.email else billing_snapshot.get("email")
        if not email or not str(email).strip():
            raise CRMError(
                422,
                "missing_recipient",
                "Customer has no registered email address.",
                field_errors={"channels": "Customer email is not registered."},
            )
        return {
            "customer_id": str(customer.id) if customer else billing_snapshot.get("customer_id"),
            "name": customer.name if customer else billing_snapshot.get("name"),
            "email": str(email).strip(),
        }

    if channel == DeliveryChannel.WHATSAPP:
        consent = (
            bool(customer.whatsapp_consent)
            if customer is not None
            else bool(billing_snapshot.get("whatsapp_consent", True))
        )
        if not consent:
            raise CRMError(
                422,
                "channel_consent_denied",
                "Customer has not granted consent for WhatsApp delivery.",
            )
        wa = (
            (customer.whatsapp_number or customer.phone)
            if customer is not None
            else (billing_snapshot.get("whatsapp_number") or billing_snapshot.get("phone"))
        )
        if not wa or not str(wa).strip():
            raise CRMError(
                422,
                "missing_recipient",
                "Customer has no registered WhatsApp or phone number.",
                field_errors={"channels": "Customer WhatsApp/phone number is not registered."},
            )
        return {
            "customer_id": str(customer.id) if customer else billing_snapshot.get("customer_id"),
            "name": customer.name if customer else billing_snapshot.get("name"),
            "whatsapp_number": str(wa).strip(),
        }

    raise CRMError(422, "validation", f"Unknown delivery channel '{channel}'.")


async def _dispatch_single_delivery(
    db: AsyncSession,
    delivery: DocumentDelivery,
    document: Document,
    revision: DocumentRevision,
    final_file: DocumentFile,
    pdf_bytes: bytes,
) -> DocumentDelivery:
    provider = get_channel_provider(delivery.channel)
    delivery.status = DeliveryStatus.PROCESSING
    delivery.provider = provider.name
    delivery.attempt_count = int(delivery.attempt_count or 0) + 1
    await db.flush()

    try:
        result = await provider.send(
            recipient=delivery.recipient_snapshot or {},
            document=document,
            revision=revision,
            file_row=final_file,
            pdf_bytes=pdf_bytes,
        )
    except Exception as exc:
        now = utcnow()
        backoff_minutes = min(60, 2 ** min(delivery.attempt_count, 6))
        delivery.status = DeliveryStatus.FAILED
        delivery.last_error = str(exc)
        delivery.next_retry_at = now + timedelta(minutes=backoff_minutes)
        doc_lifecycle.record_document_event(
            db,
            org_id=document.org_id,
            document_id=document.id,
            revision_id=revision.id,
            action="delivery_failed",
            actor_id=delivery.requested_by,
            actor_type=ActorType.SERVICE,
            metadata={
                "delivery_id": delivery.id,
                "channel": delivery.channel,
                "provider": provider.name,
                "attempt_count": delivery.attempt_count,
                "error": str(exc),
            },
        )
        await db.flush()
        return delivery

    now = utcnow()
    delivery.status = DeliveryStatus.SENT
    delivery.provider = result.provider
    delivery.provider_message_id = result.provider_message_id
    delivery.sent_at = now
    delivery.last_error = None
    delivery.next_retry_at = None

    doc_lifecycle.record_document_event(
        db,
        org_id=document.org_id,
        document_id=document.id,
        revision_id=revision.id,
        action="delivery_sent",
        actor_id=delivery.requested_by,
        actor_type=ActorType.SERVICE,
        metadata={
            "delivery_id": delivery.id,
            "channel": delivery.channel,
            "provider": result.provider,
            "provider_message_id": result.provider_message_id,
            "recipient": delivery.recipient_snapshot,
        },
    )
    await db.flush()
    return delivery


async def _auto_advance_inquiry_to_ofr(
    db: AsyncSession,
    document: Document,
    revision: DocumentRevision,
    *,
    actor_id: UUID,
    force_if_ffi: bool = False,
) -> None:
    """When a quotation is SENT, complete any pending auto-quotation FFI->OFR transition."""
    if document.doc_type != DocumentType.QUOTATION:
        return
    from os_crm.model import Inquiry, InquiryProduct, RequestStatus, TransitionRequest
    from os_crm.policy import FFI, NA, OFR

    inquiry = await db.scalar(
        select(Inquiry).where(Inquiry.id == document.inquiry_id).with_for_update()
    )
    if inquiry is None or inquiry.outcome != NA or inquiry.stage != FFI:
        return

    pending = await db.scalar(
        select(TransitionRequest)
        .where(
            TransitionRequest.inquiry_id == inquiry.id,
            TransitionRequest.target_stage == OFR,
            TransitionRequest.status == RequestStatus.PENDING,
        )
        .with_for_update()
    )
    if pending is None and not force_if_ffi:
        return

    has_products = await db.scalar(
        select(InquiryProduct.id).where(InquiryProduct.inquiry_id == inquiry.id).limit(1)
    )
    if has_products is None:
        return

    now = utcnow()
    if pending is not None:
        pending.status = RequestStatus.APPROVED
        pending.decided_by = actor_id
        pending.decided_at = now
        pending.decision_reason = "Quotation approved, finalized, and sent"

    before = inquiry.stage
    inquiry.stage = OFR
    inquiry.stage_entered_at = now
    await db.flush()
    await history.record(
        db,
        inquiry.id,
        "stage_changed",
        actor_id,
        changes={
            "stage": {"before": before, "after": OFR},
            "quotation_document_id": document.id,
            "quotation_revision_id": revision.id,
            "request_id": pending.id if pending is not None else None,
        },
        reason="Auto-advanced to OFR on quotation send",
        ref_id=pending.id if pending is not None else revision.id,
    )


async def send_revision(
    db: AsyncSession,
    revision_id: UUID,
    *,
    channels: list[str],
    idempotency_key: str | None,
    actor_id: UUID,
    org_id: UUID,
    auto_advance_inquiry: bool = False,
) -> tuple[DocumentRevision, list[DocumentDelivery]]:
    """Send a FINALIZED/SENT/ACCEPTED revision across selected channels independently."""
    revision = await doc_lifecycle.load_revision(db, revision_id, org_id, for_update=True)
    document = revision.document

    if revision.status not in RevisionStatus.DELIVERABLE:
        raise CRMError(
            409,
            "revision_not_finalized",
            "Document cannot be sent until approved and finalized "
            f"(current state: {revision.status}).",
        )

    final_file = next(
        (f for f in revision.files if f.kind == DocumentFileKind.FINAL and f.is_active), None
    )
    if final_file is None:
        raise CRMError(
            409,
            "final_file_missing",
            "Permanent finalized PDF artifact is missing; run finalize-retry first.",
        )

    # Verify stored artifact integrity before delivery!
    pdf_bytes = doc_storage.verify_stored_file(
        final_file.storage_key, final_file.sha256, final_file.size_bytes
    )

    norm_channels = list(dict.fromkeys(ch.strip().upper() for ch in channels if ch.strip()))
    if not norm_channels:
        raise CRMError(
            422,
            "validation",
            "Select at least one delivery channel (EMAIL or WHATSAPP).",
            field_errors={"channels": "At least one channel is required."},
        )
    for ch in norm_channels:
        if ch not in DeliveryChannel.ALL:
            raise CRMError(
                422,
                "validation",
                f"Invalid delivery channel '{ch}'.",
                field_errors={"channels": "Allowed values: EMAIL, WHATSAPP."},
            )

    customer = await db.get(Customer, document.customer_id)
    # Pre-validate recipients & consent for every requested channel before queueing.
    recipients = {
        ch: _resolve_recipient(customer, revision.billing_snapshot or {}, ch)
        for ch in norm_channels
    }

    base_key = (idempotency_key or "").strip() or f"send-{revision.id}-{uuid4().hex}"
    deliveries: list[DocumentDelivery] = []
    any_sent = False

    for ch in norm_channels:
        ch_key = f"{base_key}:{ch}"
        existing = await db.scalar(
            select(DocumentDelivery).where(DocumentDelivery.idempotency_key == ch_key)
        )
        if existing is not None:
            if existing.revision_id != revision.id:
                raise CRMError(
                    409, "idempotency_conflict", "Idempotency key used for a different revision."
                )
            deliveries.append(existing)
            if existing.status in (
                DeliveryStatus.SENT,
                DeliveryStatus.DELIVERED,
                DeliveryStatus.READ,
            ):
                any_sent = True
            continue

        delivery = DocumentDelivery(
            org_id=org_id,
            revision_id=revision.id,
            channel=ch,
            recipient_snapshot=recipients[ch],
            status=DeliveryStatus.QUEUED,
            provider=get_channel_provider(ch).name,
            idempotency_key=ch_key,
            requested_by=actor_id,
        )
        db.add(delivery)
        await db.flush()

        await _dispatch_single_delivery(db, delivery, document, revision, final_file, pdf_bytes)
        deliveries.append(delivery)
        if delivery.status == DeliveryStatus.SENT:
            any_sent = True

    if any_sent and revision.status == RevisionStatus.FINALIZED:
        revision.status = RevisionStatus.SENT
        revision.sent_at = utcnow()
        doc_lifecycle.record_document_event(
            db,
            org_id=org_id,
            document_id=document.id,
            revision_id=revision.id,
            action="revision_sent",
            actor_id=actor_id,
            previous_state=RevisionStatus.FINALIZED,
            new_state=RevisionStatus.SENT,
            metadata={
                "channels": norm_channels,
                "delivery_ids": [d.id for d in deliveries],
            },
        )
        await history.record(
            db,
            document.inquiry_id,
            "quotation_sent" if document.doc_type == DocumentType.QUOTATION else "invoice_sent",
            actor_id,
            changes={
                "document_id": document.id,
                "revision_id": revision.id,
                "document_number": document.document_number,
                "channels": norm_channels,
            },
            ref_id=revision.id,
        )
        ev_type = "quote.sent" if document.doc_type == DocumentType.QUOTATION else "invoice.sent"
        doc_lifecycle.enqueue_outbox_event(
            db,
            org_id=org_id,
            event_type=ev_type,
            aggregate_type="document_revision",
            aggregate_id=revision.id,
            payload={
                "document_id": document.id,
                "revision_id": revision.id,
                "document_number": document.document_number,
                "inquiry_id": document.inquiry_id,
                "customer_id": document.customer_id,
                "order_id": document.order_id,
                "channels": norm_channels,
                "grand_total": revision.grand_total,
            },
            event_id=f"{ev_type}:{revision.id}",
        )
        await _auto_advance_inquiry_to_ofr(
            db, document, revision, actor_id=actor_id, force_if_ffi=auto_advance_inquiry
        )
        await db.flush()

    return revision, deliveries


async def retry_delivery(
    db: AsyncSession,
    delivery_id: UUID,
    *,
    actor_id: UUID,
    org_id: UUID,
) -> DocumentDelivery:
    delivery = await db.scalar(
        select(DocumentDelivery).where(DocumentDelivery.id == delivery_id).with_for_update()
    )
    if delivery is None:
        raise not_found("Document delivery")
    access.require_org_access(delivery.org_id, org_id)
    if delivery.status in (DeliveryStatus.SENT, DeliveryStatus.DELIVERED, DeliveryStatus.READ):
        return delivery

    revision = await doc_lifecycle.load_revision(db, delivery.revision_id, org_id, for_update=True)
    document = revision.document
    if revision.status not in RevisionStatus.DELIVERABLE:
        raise CRMError(
            409, "revision_not_deliverable", "Revision is no longer eligible for delivery."
        )
    final_file = next(
        (f for f in revision.files if f.kind == DocumentFileKind.FINAL and f.is_active), None
    )
    if final_file is None:
        raise CRMError(409, "final_file_missing", "Permanent finalized PDF is missing.")
    pdf_bytes = doc_storage.verify_stored_file(
        final_file.storage_key, final_file.sha256, final_file.size_bytes
    )

    await _dispatch_single_delivery(db, delivery, document, revision, final_file, pdf_bytes)
    if delivery.status == DeliveryStatus.SENT and revision.status == RevisionStatus.FINALIZED:
        revision.status = RevisionStatus.SENT
        revision.sent_at = utcnow()
        ev_type = "quote.sent" if document.doc_type == DocumentType.QUOTATION else "invoice.sent"
        doc_lifecycle.enqueue_outbox_event(
            db,
            org_id=org_id,
            event_type=ev_type,
            aggregate_type="document_revision",
            aggregate_id=revision.id,
            payload={
                "document_id": document.id,
                "revision_id": revision.id,
                "document_number": document.document_number,
                "inquiry_id": document.inquiry_id,
                "customer_id": document.customer_id,
                "channels": [delivery.channel],
            },
            event_id=f"{ev_type}:{revision.id}:{delivery.id}",
        )
        await _auto_advance_inquiry_to_ofr(
            db, document, revision, actor_id=actor_id, force_if_ffi=False
        )
    await db.flush()
    return delivery


def verify_webhook_signature(raw_body: bytes, signature_header: str | None) -> None:
    """Verify HMAC-SHA256 webhook signature when CRM_WEBHOOK_SECRET is configured."""
    secret = settings.webhook_secret
    if not secret:
        return
    if not signature_header:
        raise CRMError(401, "missing_signature", "Missing webhook signature header.")
    expected = hmac.new(secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()
    provided = signature_header.strip()
    if provided.startswith("sha256="):
        provided = provided[len("sha256=") :]
    if not hmac.compare_digest(expected, provided):
        raise CRMError(401, "invalid_signature", "Webhook signature verification failed.")


async def process_delivery_webhook(
    db: AsyncSession,
    provider: str,
    *,
    provider_event_id: str,
    provider_message_id: str,
    event_status: str,
    error_message: str | None,
    raw_payload: dict[str, Any],
) -> dict[str, Any]:
    """Persist deduplicated delivery status callbacks. Never infers customer acceptance."""
    norm_provider = provider.strip().lower()
    norm_status = event_status.strip().upper()
    if norm_status not in DeliveryStatus.ALL:
        raise CRMError(
            422,
            "validation",
            f"Unsupported webhook delivery status '{event_status}'.",
            field_errors={"status": f"Must be one of {', '.join(DeliveryStatus.ALL)}."},
        )

    existing_ev = await db.scalar(
        select(DeliveryWebhookEvent).where(
            DeliveryWebhookEvent.provider == norm_provider,
            DeliveryWebhookEvent.provider_event_id == provider_event_id,
        )
    )
    if existing_ev is not None:
        return {
            "provider": norm_provider,
            "provider_event_id": provider_event_id,
            "deduplicated": True,
            "delivery_id": str(existing_ev.delivery_id) if existing_ev.delivery_id else None,
        }

    delivery = await db.scalar(
        select(DocumentDelivery)
        .where(DocumentDelivery.provider_message_id == provider_message_id)
        .with_for_update()
    )
    webhook_ev = DeliveryWebhookEvent(
        provider=norm_provider,
        provider_event_id=provider_event_id,
        delivery_id=delivery.id if delivery is not None else None,
        event_type=norm_status,
        payload=jsonable(raw_payload),
    )
    db.add(webhook_ev)
    try:
        await db.flush()
    except IntegrityError:
        await db.rollback()
        return {
            "provider": norm_provider,
            "provider_event_id": provider_event_id,
            "deduplicated": True,
            "delivery_id": str(delivery.id) if delivery is not None else None,
        }

    if delivery is not None:
        now = utcnow()
        prev_status = delivery.status
        # Progress forward monotonically (or record FAILED).
        if norm_status == DeliveryStatus.FAILED or _WEBHOOK_STATUS_ORDER.get(
            norm_status, 0
        ) >= _WEBHOOK_STATUS_ORDER.get(delivery.status, 0):
            delivery.status = norm_status
        if norm_status == DeliveryStatus.SENT and delivery.sent_at is None:
            delivery.sent_at = now
        elif norm_status == DeliveryStatus.DELIVERED:
            delivery.delivered_at = now
        elif norm_status == DeliveryStatus.READ:
            if delivery.delivered_at is None:
                delivery.delivered_at = now
            delivery.read_at = now
        elif norm_status == DeliveryStatus.FAILED:
            delivery.last_error = error_message or "Delivery failed (provider callback)."

        revision = await db.get(DocumentRevision, delivery.revision_id)
        if revision is not None:
            doc_lifecycle.record_document_event(
                db,
                org_id=delivery.org_id,
                document_id=revision.document_id,
                revision_id=revision.id,
                action="delivery_webhook_received",
                actor_id=None,
                actor_type=ActorType.WEBHOOK,
                previous_state=prev_status,
                new_state=delivery.status,
                metadata={
                    "provider": norm_provider,
                    "provider_event_id": provider_event_id,
                    "delivery_id": delivery.id,
                    "channel": delivery.channel,
                },
            )
        await db.flush()

    return {
        "provider": norm_provider,
        "provider_event_id": provider_event_id,
        "deduplicated": False,
        "delivery_id": str(delivery.id) if delivery is not None else None,
        "status": delivery.status if delivery is not None else None,
    }


async def dispatch_pending_outbox_webhooks(
    db: AsyncSession,
    *,
    org_id: UUID | None = None,
    limit: int = 50,
) -> dict[str, int]:
    """Optional HTTP dispatcher for separate-container deployments (e.g., forwarding to OMS/TMS)."""
    raw_urls = settings.outbox_webhook_urls.strip()
    targets: list[str] = []
    if raw_urls:
        try:
            parsed = json.loads(raw_urls)
            if isinstance(parsed, list):
                targets = [str(u).strip() for u in parsed if str(u).strip()]
            elif isinstance(parsed, dict):
                targets = [str(u).strip() for u in parsed.values() if str(u).strip()]
        except json.JSONDecodeError:
            targets = [u.strip() for u in raw_urls.split(",") if u.strip()]

    now = utcnow()
    query = select(OutboxJob).where(
        OutboxJob.status == OutboxStatus.PENDING,
        OutboxJob.next_attempt_at <= now,
    )
    if org_id is not None:
        query = query.where(OutboxJob.org_id == org_id)
    jobs = list((await db.scalars(query.order_by(OutboxJob.created_at.asc()).limit(limit))).all())

    processed = 0
    failed = 0
    for job in jobs:
        if not targets:
            continue
        job.attempts = int(job.attempts or 0) + 1
        try:
            async with httpx.AsyncClient(timeout=10.0) as client:
                for url in targets:
                    resp = await client.post(
                        url,
                        json={
                            "event_id": job.event_id,
                            "event_type": job.event_type,
                            "org_id": str(job.org_id),
                            "aggregate_type": job.aggregate_type,
                            "aggregate_id": str(job.aggregate_id),
                            "payload": job.payload,
                        },
                    )
                    if resp.status_code >= 400:
                        raise RuntimeError(f"{url} returned {resp.status_code}")
            job.status = OutboxStatus.DONE
            job.processed_at = utcnow()
            job.last_error = None
            processed += 1
        except Exception as exc:
            logger.warning("Outbox webhook dispatch failed for %s: %s", job.event_id, exc)
            job.last_error = str(exc)
            job.next_attempt_at = utcnow() + timedelta(minutes=min(60, 2 ** min(job.attempts, 6)))
            if job.attempts >= 5:
                job.status = OutboxStatus.FAILED
            failed += 1
    await db.flush()
    return {"checked": len(jobs), "processed": processed, "failed": failed}
