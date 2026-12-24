"""Quotation and invoice lifecycle, snapshots, numbering, finalization, acceptance (spec §2–§6)."""

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from os_crm.core.config import settings
from os_crm.core.errors import CRMError, not_found
from os_crm.model import (
    ActorType,
    ApprovalRequest,
    ApprovalStatus,
    Customer,
    CustomerAcceptance,
    CustomerDecision,
    Document,
    DocumentEvent,
    DocumentFile,
    DocumentFileKind,
    DocumentLineItem,
    DocumentRevision,
    DocumentSequence,
    DocumentTemplateVersion,
    DocumentType,
    Inquiry,
    OutboxJob,
    OutboxStatus,
    Product,
    RevisionStatus,
    StepStatus,
)
from os_crm.policy import CFM, ensure_open
from os_crm.services import access, doc_approval, doc_renderer, doc_storage, doc_templates, history
from os_crm.services.doc_calc import LineInput, compute_document_totals
from os_crm.services.history import jsonable, request_id_var, utcnow
from os_crm.services.masters import get_active_product


@dataclass
class DocumentFilters:
    doc_type: str | None = None
    inquiry_id: UUID | None = None
    customer_id: UUID | None = None
    order_id: str | None = None
    status: str | None = None
    search: str | None = None


def _company_snapshot() -> dict[str, Any]:
    return {
        "name": settings.company_name,
        "address": settings.company_address,
        "tax_id": settings.company_tax_id,
        "email": settings.company_email,
        "phone": settings.company_phone,
    }


def _billing_snapshot(
    customer: Customer, overrides: dict[str, Any] | None = None
) -> dict[str, Any]:
    base = {
        "customer_id": str(customer.id),
        "customer_no": customer.customer_no,
        "name": customer.name,
        "contact_person": customer.contact_person,
        "email": customer.email,
        "phone": customer.phone,
        "whatsapp_number": customer.whatsapp_number or customer.phone,
        "billing_address": customer.billing_address
        or customer.site_address
        or ", ".join(
            p for p in [customer.area, customer.city, customer.state, customer.country] if p
        ),
        "site_address": customer.site_address,
        "tax_id": customer.tax_id,
        "email_consent": bool(customer.email_consent),
        "whatsapp_consent": bool(customer.whatsapp_consent),
    }
    if overrides:
        # Allow permitted billing metadata refinements without switching customer identity.
        for key in ("contact_person", "billing_address", "tax_id"):
            if key in overrides and overrides[key] is not None:
                base[key] = overrides[key]
    return base


def record_document_event(
    db: AsyncSession,
    *,
    org_id: UUID,
    document_id: UUID,
    revision_id: UUID | None,
    action: str,
    actor_id: UUID | None,
    actor_type: str = ActorType.USER,
    previous_state: str | None = None,
    new_state: str | None = None,
    metadata: dict[str, Any] | None = None,
) -> DocumentEvent:
    event = DocumentEvent(
        org_id=org_id,
        document_id=document_id,
        revision_id=revision_id,
        action=action,
        actor_id=actor_id,
        actor_type=actor_type,
        occurred_at=utcnow(),
        previous_state=previous_state,
        new_state=new_state,
        event_metadata=jsonable(metadata) if metadata is not None else None,
        correlation_id=request_id_var.get(),
    )
    db.add(event)
    return event


def enqueue_outbox_event(
    db: AsyncSession,
    *,
    org_id: UUID,
    event_type: str,
    aggregate_type: str,
    aggregate_id: UUID,
    payload: dict[str, Any],
    event_id: str | None = None,
) -> OutboxJob:
    job = OutboxJob(
        org_id=org_id,
        event_id=event_id or f"{event_type}:{aggregate_id}:{uuid4().hex}",
        event_type=event_type,
        aggregate_type=aggregate_type,
        aggregate_id=aggregate_id,
        payload=jsonable(payload),
        status=OutboxStatus.PENDING,
        attempts=0,
        next_attempt_at=utcnow(),
    )
    db.add(job)
    return job


async def allocate_document_number(
    db: AsyncSession,
    org_id: UUID,
    doc_type: str,
    *,
    period: str | None = None,
) -> str:
    """Transactionally allocate unique monotonic QT-YYYY-NNNNNN or INV-YYYY-NNNNNN."""
    period_key = period or str(utcnow().year)
    seq = await db.scalar(
        select(DocumentSequence)
        .where(
            DocumentSequence.org_id == org_id,
            DocumentSequence.doc_type == doc_type,
            DocumentSequence.period == period_key,
        )
        .with_for_update()
    )
    if seq is None:
        seq = DocumentSequence(org_id=org_id, doc_type=doc_type, period=period_key, next_number=1)
        db.add(seq)
        await db.flush()
    number = seq.next_number
    seq.next_number = number + 1
    await db.flush()
    prefix = "QT" if doc_type == DocumentType.QUOTATION else "INV"
    return f"{prefix}-{period_key}-{number:06d}"


def _render_context(
    document: Document,
    revision: DocumentRevision,
    template_version: DocumentTemplateVersion,
    *,
    is_draft: bool,
    inquiry_no: str | None = None,
    document_number_override: str | None = None,
) -> dict[str, Any]:
    doc_no = (
        document_number_override
        or document.document_number
        or revision.reserved_document_number
        or f"DRAFT-{str(document.id)[:8].upper()}"
    )
    return {
        "document_title": f"{document.doc_type} {doc_no}",
        "doc_type": document.doc_type,
        "document_id": str(document.id),
        "revision_id": str(revision.id),
        "document_number": doc_no,
        "user_document_name": document.user_document_name or "",
        "revision_no": revision.revision_no,
        "status": revision.status,
        "is_draft": is_draft,
        "inquiry_id": str(document.inquiry_id),
        "inquiry_no": inquiry_no or "",
        "order_id": document.order_id or "",
        "currency": revision.currency,
        "valid_until": revision.valid_until.isoformat() if revision.valid_until else "",
        "invoice_date": revision.invoice_date.isoformat() if revision.invoice_date else "",
        "due_date": revision.due_date.isoformat() if revision.due_date else "",
        "payment_terms": revision.payment_terms or "",
        "notes": revision.notes or "",
        "company": revision.company_snapshot or {},
        "billing": revision.billing_snapshot or {},
        "terms": revision.terms_snapshot or {},
        "subtotal": f"{Decimal(str(revision.subtotal)):.2f}",
        "discount_total": f"{Decimal(str(revision.discount_total)):.2f}",
        "tax_total": f"{Decimal(str(revision.tax_total)):.2f}",
        "grand_total": f"{Decimal(str(revision.grand_total)):.2f}",
        "template_version_no": template_version.version_no,
        "line_items": [
            {
                "product_id": str(li.product_id),
                "description_snapshot": li.description_snapshot,
                "unit_code": li.unit_code,
                "quantity": f"{Decimal(str(li.quantity)):.2f}",
                "base_unit_price": f"{Decimal(str(li.base_unit_price)):.2f}",
                "agreed_unit_price": f"{Decimal(str(li.agreed_unit_price)):.2f}",
                "line_discount_amount": f"{Decimal(str(li.line_discount_amount)):.2f}",
                "allocated_doc_discount": f"{Decimal(str(li.allocated_doc_discount)):.2f}",
                "taxable_amount": f"{Decimal(str(li.taxable_amount)):.2f}",
                "tax_rate_snapshot": f"{Decimal(str(li.tax_rate_snapshot)):.2f}",
                "tax_amount": f"{Decimal(str(li.tax_amount)):.2f}",
                "line_total": f"{Decimal(str(li.line_total)):.2f}",
            }
            for li in revision.line_items
        ],
    }


async def render_and_store_draft_preview(
    db: AsyncSession,
    document: Document,
    revision: DocumentRevision,
    template_version: DocumentTemplateVersion,
    *,
    inquiry_no: str | None = None,
) -> DocumentFile:
    """Render a DRAFT-watermarked PDF preview into private draft storage and activate it."""
    render_id = uuid4()
    ctx = _render_context(
        document, revision, template_version, is_draft=True, inquiry_no=inquiry_no
    )
    rendered = doc_renderer.render_document(ctx, template_version.html_body)
    key = doc_storage.draft_storage_key(
        document.org_id, document.doc_type, document.id, revision.id, render_id
    )
    stored = doc_storage.get_storage().put_draft(key, rendered.pdf_bytes)

    prev_render_no = 0
    existing_drafts = list(
        (
            await db.scalars(
                select(DocumentFile).where(
                    DocumentFile.revision_id == revision.id,
                    DocumentFile.kind == DocumentFileKind.DRAFT,
                )
            )
        ).all()
    )
    for old in existing_drafts:
        prev_render_no = max(prev_render_no, int(old.render_version or 0))
        old.is_active = False

    file_row = DocumentFile(
        org_id=document.org_id,
        revision_id=revision.id,
        kind=DocumentFileKind.DRAFT,
        system_file_name=doc_storage.draft_system_filename(revision.id, render_id),
        storage_key=stored.storage_key,
        sha256=stored.sha256,
        mime_type=rendered.mime_type,
        size_bytes=stored.size_bytes,
        renderer_version=rendered.renderer_version,
        render_version=prev_render_no + 1,
        is_active=True,
    )
    db.add(file_row)
    await db.flush()
    return file_row


async def _resolve_line_inputs(
    db: AsyncSession,
    raw_lines: list[dict[str, Any]],
) -> list[LineInput]:
    from os_crm.normalize import normalize_code

    resolved: list[LineInput] = []
    for item in raw_lines:
        raw_pid = item.get("product_id")
        try:
            pid = raw_pid if isinstance(raw_pid, UUID) else UUID(str(raw_pid))
        except (ValueError, TypeError) as exc:
            raise CRMError(
                422,
                "validation",
                "Invalid product_id.",
                field_errors={"product_id": "Must be a valid UUID."},
            ) from exc
        unit_code = normalize_code(item.get("unit_code")) or ""
        product: Product = await get_active_product(db, pid, unit_code)
        # Authoritative price-list baseline: product.base_price wins when configured (> 0).
        master_base = (
            Decimal(str(product.base_price))
            if product.base_price is not None and Decimal(str(product.base_price)) > 0
            else None
        )
        req_base = (
            Decimal(str(item["base_unit_price"]))
            if item.get("base_unit_price") is not None
            else None
        )
        req_agreed = (
            Decimal(str(item["agreed_unit_price"]))
            if item.get("agreed_unit_price") is not None
            else (Decimal(str(item["unit_price"])) if item.get("unit_price") is not None else None)
        )

        if master_base is not None:
            base_price = master_base
            agreed_price = req_agreed if req_agreed is not None else master_base
        else:
            if req_base is not None:
                base_price = req_base
            elif req_agreed is not None:
                base_price = req_agreed
            else:
                base_price = Decimal("0.00")
            agreed_price = req_agreed if req_agreed is not None else base_price

        tax_rate = (
            Decimal(str(item["tax_rate_snapshot"]))
            if item.get("tax_rate_snapshot") is not None
            else Decimal(str(product.default_tax_rate or 0))
        )
        desc = (
            str(item["description_snapshot"]).strip()
            if item.get("description_snapshot")
            else (product.description or product.name)
        )
        resolved.append(
            LineInput(
                product_id=product.id,
                description_snapshot=desc,
                unit_code=unit_code,
                quantity=Decimal(str(item["quantity"])),
                base_unit_price=base_price,
                agreed_unit_price=agreed_price,
                tax_rate_snapshot=tax_rate,
            )
        )
    return resolved


def _apply_computed_totals(revision: DocumentRevision, computed) -> None:
    revision.baseline_subtotal = computed.baseline_subtotal
    revision.subtotal = computed.subtotal
    revision.line_discount_total = computed.line_discount_total
    revision.document_discount_amount = computed.document_discount_amount
    revision.discount_total = computed.discount_total
    revision.effective_discount_pct = computed.effective_discount_pct
    revision.max_line_discount_pct = computed.max_line_discount_pct
    revision.tax_total = computed.tax_total
    revision.grand_total = computed.grand_total
    revision.line_items = [
        DocumentLineItem(
            product_id=c.product_id,
            sort_order=c.sort_order,
            description_snapshot=c.description_snapshot,
            unit_code=c.unit_code,
            quantity=c.quantity,
            base_unit_price=c.base_unit_price,
            agreed_unit_price=c.agreed_unit_price,
            line_discount_amount=c.line_discount_amount,
            line_discount_pct=c.line_discount_pct,
            allocated_doc_discount=c.allocated_doc_discount,
            taxable_amount=c.taxable_amount,
            tax_rate_snapshot=c.tax_rate_snapshot,
            tax_amount=c.tax_amount,
            line_total=c.line_total,
        )
        for c in computed.lines
    ]


def available_actions_for(document: Document, revision: DocumentRevision) -> list[str]:
    actions: list[str] = ["rename", "view_history"]
    status = revision.status
    if status == RevisionStatus.DRAFT:
        actions.extend(["edit", "preview", "submit", "cancel"])
    elif status == RevisionStatus.PENDING_APPROVAL:
        actions.extend(["preview", "approve_step", "reject_step", "withdraw"])
    elif status == RevisionStatus.APPROVED:
        actions.extend(["preview", "finalize_retry"])
    elif status == RevisionStatus.FINALIZED:
        actions.extend(
            [
                "download",
                "send",
                "cancel" if document.doc_type == DocumentType.QUOTATION else "void",
            ]
        )
        if document.doc_type == DocumentType.QUOTATION:
            actions.append("new_revision")
    elif status == RevisionStatus.SENT:
        actions.extend(["download", "send"])
        if document.doc_type == DocumentType.QUOTATION:
            actions.extend(["customer_decision", "new_revision", "cancel"])
        else:
            actions.append("void")
    elif status == RevisionStatus.ACCEPTED:
        actions.extend(["download", "send"])
        if document.doc_type == DocumentType.QUOTATION:
            actions.append("create_invoice")
    elif status in (
        RevisionStatus.REJECTED,
        RevisionStatus.DECLINED,
        RevisionStatus.EXPIRED,
        RevisionStatus.CANCELLED,
    ):
        actions.append("preview")
        if document.doc_type == DocumentType.QUOTATION:
            actions.append("new_revision")
    elif status in (RevisionStatus.SUPERSEDED, RevisionStatus.VOIDED):
        actions.append("download")
    return actions


async def load_document(
    db: AsyncSession, document_id: UUID, org_id: UUID, *, for_update: bool = False
) -> Document:
    query = (
        select(Document)
        .options(
            selectinload(Document.revisions).selectinload(DocumentRevision.line_items),
            selectinload(Document.revisions).selectinload(DocumentRevision.files),
            selectinload(Document.revisions).selectinload(DocumentRevision.template_version),
            selectinload(Document.revisions)
            .selectinload(DocumentRevision.approval_requests)
            .selectinload(ApprovalRequest.steps),
            selectinload(Document.revisions).selectinload(DocumentRevision.deliveries),
            selectinload(Document.revisions).selectinload(DocumentRevision.acceptances),
            selectinload(Document.customer),
            selectinload(Document.inquiry),
        )
        .where(Document.id == document_id)
    )
    if for_update:
        query = query.with_for_update()
    document = await db.scalar(query.execution_options(populate_existing=True))
    if document is None:
        raise not_found("Document")
    access.require_org_access(document.org_id, org_id)
    return document


async def load_revision(
    db: AsyncSession, revision_id: UUID, org_id: UUID, *, for_update: bool = False
) -> DocumentRevision:
    query = (
        select(DocumentRevision)
        .options(
            selectinload(DocumentRevision.document).selectinload(Document.customer),
            selectinload(DocumentRevision.document).selectinload(Document.inquiry),
            selectinload(DocumentRevision.line_items),
            selectinload(DocumentRevision.files),
            selectinload(DocumentRevision.template_version),
            selectinload(DocumentRevision.approval_requests).selectinload(ApprovalRequest.steps),
            selectinload(DocumentRevision.deliveries),
            selectinload(DocumentRevision.acceptances),
        )
        .where(DocumentRevision.id == revision_id)
    )
    if for_update:
        query = query.with_for_update()
    revision = await db.scalar(query.execution_options(populate_existing=True))
    if revision is None:
        raise not_found("Document revision")
    access.require_org_access(revision.org_id, org_id)
    return revision


async def create_quotation(
    db: AsyncSession,
    inquiry: Inquiry,
    *,
    lines: list[dict[str, Any]] | None,
    currency: str | None,
    document_discount_amount: Decimal,
    valid_until: date | None,
    payment_terms: str | None,
    notes: str | None,
    user_document_name: str | None,
    template_version_id: UUID | None,
    billing_overrides: dict[str, Any] | None,
    terms_snapshot: dict[str, Any] | None,
    actor_id: UUID,
    org_id: UUID,
) -> tuple[Document, DocumentRevision]:
    """Create a quotation master and Revision 1 in DRAFT with immediate draft preview."""
    ensure_open(inquiry)
    customer = await db.get(Customer, inquiry.customer_id)
    if customer is None or not customer.is_active:
        raise CRMError(422, "validation", "Customer is missing or inactive.")

    raw_lines = lines
    if not raw_lines:
        # Prefill from inquiry products when caller omits explicit lines (spec §3).
        if not inquiry.products:
            raise CRMError(
                422,
                "validation",
                "Provide line items or add products to the inquiry first.",
                field_errors={"lines": "At least one line item is required."},
            )
        raw_lines = [
            {
                "product_id": p.product_id,
                "quantity": p.quantity,
                "unit_code": p.unit_code,
            }
            for p in inquiry.products
        ]

    resolved_lines = await _resolve_line_inputs(db, raw_lines)
    doc_currency = (currency or inquiry.currency or "INR").upper()
    computed = compute_document_totals(
        resolved_lines,
        currency=doc_currency,
        document_discount_amount=document_discount_amount,
    )
    tpl_ver = await doc_templates.resolve_template_version(
        db, org_id, DocumentType.QUOTATION, template_version_id
    )

    document = Document(
        org_id=org_id,
        doc_type=DocumentType.QUOTATION,
        inquiry_id=inquiry.id,
        customer_id=customer.id,
        order_id=inquiry.order_reference,
        user_document_name=user_document_name.strip() if user_document_name else None,
        created_by=actor_id,
    )
    db.add(document)
    await db.flush()

    revision = DocumentRevision(
        org_id=org_id,
        document_id=document.id,
        revision_no=1,
        status=RevisionStatus.DRAFT,
        template_version_id=tpl_ver.id,
        currency=doc_currency,
        valid_until=valid_until or (date.today() + timedelta(days=30)),
        payment_terms=payment_terms,
        notes=notes,
        billing_snapshot=_billing_snapshot(customer, billing_overrides),
        company_snapshot=_company_snapshot(),
        terms_snapshot=terms_snapshot or {},
        created_by=actor_id,
    )
    _apply_computed_totals(revision, computed)
    db.add(revision)
    await db.flush()

    document.current_revision_id = revision.id
    await db.flush()

    draft_file = await render_and_store_draft_preview(
        db, document, revision, tpl_ver, inquiry_no=inquiry.inquiry_no
    )
    record_document_event(
        db,
        org_id=org_id,
        document_id=document.id,
        revision_id=revision.id,
        action="quotation_draft_created",
        actor_id=actor_id,
        new_state=RevisionStatus.DRAFT,
        metadata={
            "revision_no": 1,
            "grand_total": revision.grand_total,
            "draft_file_id": draft_file.id,
            "draft_sha256": draft_file.sha256,
        },
    )
    await history.record(
        db,
        inquiry.id,
        "quotation_created",
        actor_id,
        changes={
            "document_id": document.id,
            "revision_id": revision.id,
            "revision_no": 1,
            "grand_total": revision.grand_total,
        },
        ref_id=document.id,
    )
    await db.flush()
    return document, revision


async def create_next_revision(
    db: AsyncSession,
    document_id: UUID,
    *,
    source_revision_id: UUID | None,
    lines: list[dict[str, Any]] | None,
    document_discount_amount: Decimal | None,
    valid_until: date | None,
    payment_terms: str | None,
    notes: str | None,
    template_version_id: UUID | None,
    billing_overrides: dict[str, Any] | None,
    terms_snapshot: dict[str, Any] | None,
    actor_id: UUID,
    org_id: UUID,
) -> tuple[Document, DocumentRevision]:
    """Create a new DRAFT revision on an existing quotation, preserving history immutably."""
    document = await load_document(db, document_id, org_id, for_update=True)
    if document.doc_type != DocumentType.QUOTATION:
        raise CRMError(
            409,
            "invoice_revision_disallowed",
            "Issued invoices are immutable; use finance void/credit workflow.",
        )

    source_id = source_revision_id or document.current_revision_id
    source = next((r for r in document.revisions if r.id == source_id), None)
    if source is None:
        raise not_found("Source revision")

    # Block creating a new revision once an offer is accepted.
    if any(r.status == RevisionStatus.ACCEPTED for r in document.revisions):
        raise CRMError(
            409,
            "quotation_already_accepted",
            "Cannot create a new revision after a quotation revision has been accepted.",
        )

    latest_no = max((int(r.revision_no) for r in document.revisions), default=0)
    next_no = latest_no + 1

    if lines is not None:
        resolved_lines = await _resolve_line_inputs(db, lines)
    else:
        resolved_lines = [
            LineInput(
                product_id=li.product_id,
                description_snapshot=li.description_snapshot,
                unit_code=li.unit_code,
                quantity=Decimal(str(li.quantity)),
                base_unit_price=Decimal(str(li.base_unit_price)),
                agreed_unit_price=Decimal(str(li.agreed_unit_price)),
                tax_rate_snapshot=Decimal(str(li.tax_rate_snapshot)),
            )
            for li in source.line_items
        ]

    doc_disc = (
        document_discount_amount
        if document_discount_amount is not None
        else Decimal(str(source.document_discount_amount or 0))
    )
    computed = compute_document_totals(
        resolved_lines,
        currency=source.currency,
        document_discount_amount=doc_disc,
    )
    tpl_ver = await doc_templates.resolve_template_version(
        db, org_id, document.doc_type, template_version_id or source.template_version_id
    )

    billing = dict(source.billing_snapshot or {})
    if billing_overrides:
        for key in ("contact_person", "billing_address", "tax_id"):
            if key in billing_overrides and billing_overrides[key] is not None:
                billing[key] = billing_overrides[key]

    new_rev = DocumentRevision(
        org_id=org_id,
        document_id=document.id,
        revision_no=next_no,
        status=RevisionStatus.DRAFT,
        template_version_id=tpl_ver.id,
        currency=source.currency,
        valid_until=valid_until if valid_until is not None else source.valid_until,
        payment_terms=payment_terms if payment_terms is not None else source.payment_terms,
        notes=notes if notes is not None else source.notes,
        billing_snapshot=billing,
        company_snapshot=_company_snapshot(),
        terms_snapshot=terms_snapshot
        if terms_snapshot is not None
        else dict(source.terms_snapshot or {}),
        created_by=actor_id,
    )
    _apply_computed_totals(new_rev, computed)
    db.add(new_rev)
    await db.flush()

    document.current_revision_id = new_rev.id
    await db.flush()

    inquiry_no = document.inquiry.inquiry_no if document.inquiry else None
    draft_file = await render_and_store_draft_preview(
        db, document, new_rev, tpl_ver, inquiry_no=inquiry_no
    )
    record_document_event(
        db,
        org_id=org_id,
        document_id=document.id,
        revision_id=new_rev.id,
        action="revision_created",
        actor_id=actor_id,
        new_state=RevisionStatus.DRAFT,
        metadata={
            "revision_no": next_no,
            "source_revision_id": source.id,
            "grand_total": new_rev.grand_total,
            "draft_file_id": draft_file.id,
        },
    )
    await db.flush()
    return document, new_rev


async def update_draft_revision(
    db: AsyncSession,
    revision_id: UUID,
    *,
    expected_version: int,
    changes: dict[str, Any],
    actor_id: UUID,
    org_id: UUID,
) -> DocumentRevision:
    """Update permitted fields of a DRAFT revision with optimistic locking & preview re-render."""
    revision = await load_revision(db, revision_id, org_id, for_update=True)
    document = revision.document
    if revision.status != RevisionStatus.DRAFT:
        raise CRMError(
            409,
            "revision_not_draft",
            f"Only DRAFT revisions can be edited (current state: {revision.status}).",
        )
    if revision.row_version != expected_version:
        raise CRMError(
            409,
            "stale_version",
            f"Revision version mismatch: expected {expected_version}, "
            f"current is {revision.row_version}.",
        )

    is_invoice = document.doc_type == DocumentType.INVOICE
    # Invoices never recalculate accepted quotation prices; only permitted billing metadata edits.
    if is_invoice and ("lines" in changes or "document_discount_amount" in changes):
        raise CRMError(
            422,
            "field_not_editable",
            "Invoice line prices are locked to the accepted quotation snapshot.",
        )

    if "valid_until" in changes:
        revision.valid_until = changes["valid_until"]
    if "invoice_date" in changes:
        revision.invoice_date = changes["invoice_date"]
    if "due_date" in changes:
        revision.due_date = changes["due_date"]
    if "payment_terms" in changes:
        revision.payment_terms = changes["payment_terms"]
    if "notes" in changes:
        revision.notes = changes["notes"]
    if "terms_snapshot" in changes and changes["terms_snapshot"] is not None:
        revision.terms_snapshot = changes["terms_snapshot"]
    if "billing_overrides" in changes and changes["billing_overrides"] is not None:
        billing = dict(revision.billing_snapshot or {})
        for key in ("contact_person", "billing_address", "tax_id"):
            if (
                key in changes["billing_overrides"]
                and changes["billing_overrides"][key] is not None
            ):
                billing[key] = changes["billing_overrides"][key]
        revision.billing_snapshot = billing

    if "template_version_id" in changes and changes["template_version_id"] is not None:
        tpl_ver = await doc_templates.resolve_template_version(
            db, org_id, document.doc_type, changes["template_version_id"]
        )
        revision.template_version_id = tpl_ver.id
    else:
        tpl_ver = await db.get(DocumentTemplateVersion, revision.template_version_id)
    if tpl_ver is None:
        raise not_found("Template version")

    if not is_invoice and ("lines" in changes or "document_discount_amount" in changes):
        if "lines" in changes and changes["lines"] is not None:
            resolved_lines = await _resolve_line_inputs(db, changes["lines"])
        else:
            resolved_lines = [
                LineInput(
                    product_id=li.product_id,
                    description_snapshot=li.description_snapshot,
                    unit_code=li.unit_code,
                    quantity=Decimal(str(li.quantity)),
                    base_unit_price=Decimal(str(li.base_unit_price)),
                    agreed_unit_price=Decimal(str(li.agreed_unit_price)),
                    tax_rate_snapshot=Decimal(str(li.tax_rate_snapshot)),
                )
                for li in revision.line_items
            ]
        doc_disc = (
            changes["document_discount_amount"]
            if "document_discount_amount" in changes
            and changes["document_discount_amount"] is not None
            else Decimal(str(revision.document_discount_amount or 0))
        )
        computed = compute_document_totals(
            resolved_lines,
            currency=revision.currency,
            document_discount_amount=doc_disc,
        )
        _apply_computed_totals(revision, computed)

    revision.updated_at = utcnow()
    await db.flush()
    inquiry_no = document.inquiry.inquiry_no if document.inquiry else None
    draft_file = await render_and_store_draft_preview(
        db, document, revision, tpl_ver, inquiry_no=inquiry_no
    )
    record_document_event(
        db,
        org_id=org_id,
        document_id=document.id,
        revision_id=revision.id,
        action="draft_updated",
        actor_id=actor_id,
        previous_state=RevisionStatus.DRAFT,
        new_state=RevisionStatus.DRAFT,
        metadata={
            "fields": sorted(changes.keys()),
            "grand_total": revision.grand_total,
            "draft_file_id": draft_file.id,
            "render_version": draft_file.render_version,
        },
    )
    await db.flush()
    return revision


async def rename_document(
    db: AsyncSession,
    document_id: UUID,
    *,
    user_document_name: str | None,
    actor_id: UUID,
    org_id: UUID,
) -> Document:
    """Update user_document_name metadata only; never alters number, system filename, or PDF."""
    document = await load_document(db, document_id, org_id, for_update=True)
    cleaned = user_document_name.strip() if user_document_name is not None else None
    if cleaned == "":
        cleaned = None
    before = document.user_document_name
    document.user_document_name = cleaned
    record_document_event(
        db,
        org_id=org_id,
        document_id=document.id,
        revision_id=document.current_revision_id,
        action="document_renamed",
        actor_id=actor_id,
        metadata={"before": before, "after": cleaned},
    )
    await db.flush()
    return document


async def submit_revision(
    db: AsyncSession,
    revision_id: UUID,
    *,
    expected_version: int,
    actor_id: UUID,
    org_id: UUID,
) -> tuple[DocumentRevision, bool]:
    """Freeze DRAFT revision, validate saved preview & totals, evaluate approval route.

    Returns ``(revision, ready_to_finalize)``.
    """
    revision = await load_revision(db, revision_id, org_id, for_update=True)
    document = revision.document
    if revision.status != RevisionStatus.DRAFT:
        raise CRMError(
            409,
            "revision_not_draft",
            f"Only DRAFT revisions can be submitted (current state: {revision.status}).",
        )
    if revision.row_version != expected_version:
        raise CRMError(
            409,
            "stale_version",
            f"Revision version mismatch: expected {expected_version}, "
            f"current is {revision.row_version}.",
        )

    # Require a saved active draft preview file matching the current revision (spec §2).
    active_draft = next(
        (f for f in revision.files if f.kind == DocumentFileKind.DRAFT and f.is_active), None
    )
    if active_draft is None or not doc_storage.get_storage().exists(active_draft.storage_key):
        raise CRMError(
            409,
            "draft_preview_missing",
            "A saved draft preview is required before submission.",
        )

    if not revision.line_items or Decimal(str(revision.grand_total)) <= 0:
        raise CRMError(
            422,
            "invalid_totals",
            "Document must have line items and a positive grand total before submission.",
        )

    revision.submitted_by = actor_id
    revision.submitted_at = utcnow()
    requires_manual_baseline = (
        document.doc_type == DocumentType.QUOTATION
        and Decimal(str(revision.baseline_subtotal or 0)) <= 0
    )

    outcome = await doc_approval.evaluate_and_create_approval(
        db,
        document,
        revision,
        actor_id=actor_id,
        requires_manual_baseline_review=requires_manual_baseline,
    )
    await db.flush()
    return revision, outcome.auto_approved


async def finalize_revision(
    db: AsyncSession,
    revision_id: UUID,
    *,
    org_id: UUID,
    actor_id: UUID | None = None,
) -> tuple[DocumentRevision, bool]:
    """Deterministically promote an APPROVED revision into immutable FINALIZED storage.

    If rendering or storage fails, keeps revision ``APPROVED``, records ``finalization_error``,
    preserves any reserved document number, and returns ``(revision, False)`` so callers can
    safely retry via ``POST /revisions/{id}/finalize-retry`` without duplicating final objects.
    """
    revision = await load_revision(db, revision_id, org_id, for_update=True)
    document = await load_document(db, revision.document_id, org_id, for_update=True)

    # Idempotent short-circuit if already finalized with an active final file.
    existing_final = next(
        (f for f in revision.files if f.kind == DocumentFileKind.FINAL and f.is_active), None
    )
    if revision.status in RevisionStatus.DELIVERABLE and existing_final is not None:
        return revision, True

    if revision.status != RevisionStatus.APPROVED:
        raise CRMError(
            409,
            "revision_not_approved",
            f"Only APPROVED revisions can be finalized (current state: {revision.status}).",
        )

    # Reserve official document number once; bind document.document_number only upon FINALIZED.
    doc_number = document.document_number or revision.reserved_document_number
    if not doc_number:
        doc_number = await allocate_document_number(db, document.org_id, document.doc_type)
        revision.reserved_document_number = doc_number
        await db.flush()

    tpl_ver = await db.get(DocumentTemplateVersion, revision.template_version_id)
    if tpl_ver is None:
        raise not_found("Template version")
    inquiry_no = document.inquiry.inquiry_no if document.inquiry else None
    ctx = _render_context(
        document,
        revision,
        tpl_ver,
        is_draft=False,
        inquiry_no=inquiry_no,
        document_number_override=doc_number,
    )

    try:
        rendered = doc_renderer.render_document(ctx, tpl_ver.html_body)
        key = doc_storage.final_storage_key(
            document.org_id, document.doc_type, document.id, revision.id
        )
        stored = doc_storage.get_storage().put_final_immutable(key, rendered.pdf_bytes)
        # Verify persisted bytes & checksum before committing FINALIZED.
        doc_storage.verify_stored_file(stored.storage_key, stored.sha256, stored.size_bytes)
    except Exception as exc:
        revision.finalization_error = str(exc)
        record_document_event(
            db,
            org_id=document.org_id,
            document_id=document.id,
            revision_id=revision.id,
            action="finalization_failed",
            actor_id=actor_id,
            actor_type=ActorType.USER if actor_id else ActorType.SERVICE,
            previous_state=RevisionStatus.APPROVED,
            new_state=RevisionStatus.APPROVED,
            metadata={"error": str(exc), "reserved_document_number": doc_number},
        )
        await db.flush()
        return revision, False

    final_file = DocumentFile(
        org_id=document.org_id,
        revision_id=revision.id,
        kind=DocumentFileKind.FINAL,
        system_file_name=doc_storage.final_system_filename(
            doc_number, revision.revision_no, revision.id
        ),
        storage_key=stored.storage_key,
        sha256=stored.sha256,
        mime_type=rendered.mime_type,
        size_bytes=stored.size_bytes,
        renderer_version=rendered.renderer_version,
        render_version=1,
        is_active=True,
    )
    db.add(final_file)

    now = utcnow()
    document.document_number = doc_number
    revision.status = RevisionStatus.FINALIZED
    revision.finalized_at = now
    revision.finalization_error = None

    # Supersede earlier finalized/sent revisions on the same quotation document (spec §3).
    if document.doc_type == DocumentType.QUOTATION:
        for other in document.revisions:
            if other.id != revision.id and other.status in (
                RevisionStatus.FINALIZED,
                RevisionStatus.SENT,
            ):
                prev_other = other.status
                other.status = RevisionStatus.SUPERSEDED
                record_document_event(
                    db,
                    org_id=document.org_id,
                    document_id=document.id,
                    revision_id=other.id,
                    action="revision_superseded",
                    actor_id=actor_id,
                    actor_type=ActorType.SERVICE,
                    previous_state=prev_other,
                    new_state=RevisionStatus.SUPERSEDED,
                    metadata={"superseded_by_revision_id": revision.id},
                )

    record_document_event(
        db,
        org_id=document.org_id,
        document_id=document.id,
        revision_id=revision.id,
        action="revision_finalized",
        actor_id=actor_id,
        actor_type=ActorType.USER if actor_id else ActorType.SERVICE,
        previous_state=RevisionStatus.APPROVED,
        new_state=RevisionStatus.FINALIZED,
        metadata={
            "document_number": doc_number,
            "file_id": final_file.id,
            "system_file_name": final_file.system_file_name,
            "sha256": final_file.sha256,
            "size_bytes": final_file.size_bytes,
        },
    )

    # Mark finalize outbox job DONE if present, and emit domain outbox event.
    fin_job = await db.scalar(
        select(OutboxJob).where(OutboxJob.event_id == f"document.finalize:{revision.id}")
    )
    if fin_job is not None:
        fin_job.status = OutboxStatus.DONE
        fin_job.processed_at = now
        fin_job.last_error = None

    domain_event = (
        "quote.finalized" if document.doc_type == DocumentType.QUOTATION else "invoice.finalized"
    )
    enqueue_outbox_event(
        db,
        org_id=document.org_id,
        event_type=domain_event,
        aggregate_type="document_revision",
        aggregate_id=revision.id,
        payload={
            "document_id": document.id,
            "revision_id": revision.id,
            "doc_type": document.doc_type,
            "document_number": doc_number,
            "revision_no": revision.revision_no,
            "inquiry_id": document.inquiry_id,
            "customer_id": document.customer_id,
            "order_id": document.order_id,
            "currency": revision.currency,
            "grand_total": revision.grand_total,
            "sha256": final_file.sha256,
        },
        event_id=f"{domain_event}:{revision.id}",
    )
    await db.flush()
    return revision, True


async def withdraw_revision(
    db: AsyncSession,
    revision_id: UUID,
    *,
    expected_version: int,
    reason: str,
    actor_id: UUID,
    org_id: UUID,
) -> DocumentRevision:
    """Withdraw a PENDING_APPROVAL revision, cancelling its approval request."""
    revision = await load_revision(db, revision_id, org_id, for_update=True)
    if revision.status != RevisionStatus.PENDING_APPROVAL:
        raise CRMError(
            409, "not_pending_approval", "Only a PENDING_APPROVAL revision can be withdrawn."
        )
    if revision.row_version != expected_version:
        raise CRMError(409, "stale_version", "Revision version mismatch.")

    for req in revision.approval_requests:
        if req.status == ApprovalStatus.PENDING:
            req.status = ApprovalStatus.CANCELLED
            req.decided_at = utcnow()
            for step in req.steps:
                if step.status == StepStatus.PENDING:
                    step.status = StepStatus.CANCELLED

    revision.status = RevisionStatus.CANCELLED
    revision.cancelled_reason = reason.strip()
    record_document_event(
        db,
        org_id=org_id,
        document_id=revision.document_id,
        revision_id=revision.id,
        action="revision_withdrawn",
        actor_id=actor_id,
        previous_state=RevisionStatus.PENDING_APPROVAL,
        new_state=RevisionStatus.CANCELLED,
        metadata={"reason": revision.cancelled_reason},
    )
    await cancel_pending_ofr_transition(
        db,
        revision.document.inquiry_id,
        revision.id,
        f"Quotation withdrawn: {revision.cancelled_reason}",
    )
    await db.flush()
    return revision


async def cancel_pending_ofr_transition(
    db: AsyncSession, inquiry_id: UUID, revision_id: UUID, reason: str
) -> None:
    """Release any pending auto-quotation FFI->OFR transition waiting on this revision."""
    from os_crm.model import RequestStatus, TransitionRequest

    pending = list(
        (
            await db.scalars(
                select(TransitionRequest).where(
                    TransitionRequest.inquiry_id == inquiry_id,
                    TransitionRequest.target_stage == "OFR",
                    TransitionRequest.status == RequestStatus.PENDING,
                )
            )
        ).all()
    )
    for req in pending:
        ev = req.evidence or {}
        if ev.get("auto_quotation") or str(ev.get("quotation_revision_id", "")) == str(revision_id):
            req.status = RequestStatus.REJECTED
            req.decision_reason = reason
            req.decided_at = utcnow()


async def cancel_or_void_revision(
    db: AsyncSession,
    revision_id: UUID,
    *,
    expected_version: int,
    reason: str,
    actor_id: UUID,
    org_id: UUID,
) -> DocumentRevision:
    """Cancel a quotation revision or void an invoice revision (reason mandatory)."""
    revision = await load_revision(db, revision_id, org_id, for_update=True)
    document = revision.document
    if revision.row_version != expected_version:
        raise CRMError(409, "stale_version", "Revision version mismatch.")

    prev = revision.status
    if document.doc_type == DocumentType.INVOICE:
        if prev in (RevisionStatus.VOIDED, RevisionStatus.REJECTED):
            raise CRMError(409, "already_closed", f"Invoice revision is already {prev}.")
        target = RevisionStatus.VOIDED
    else:
        if prev in (RevisionStatus.ACCEPTED, RevisionStatus.CANCELLED, RevisionStatus.SUPERSEDED):
            raise CRMError(409, "invalid_transition", f"Cannot cancel quotation in state {prev}.")
        target = RevisionStatus.CANCELLED

    for req in revision.approval_requests:
        if req.status == ApprovalStatus.PENDING:
            req.status = ApprovalStatus.CANCELLED
            req.decided_at = utcnow()
            for step in req.steps:
                if step.status == StepStatus.PENDING:
                    step.status = StepStatus.CANCELLED

    revision.status = target
    revision.cancelled_reason = reason.strip()
    record_document_event(
        db,
        org_id=org_id,
        document_id=document.id,
        revision_id=revision.id,
        action="invoice_voided" if target == RevisionStatus.VOIDED else "quotation_cancelled",
        actor_id=actor_id,
        previous_state=prev,
        new_state=target,
        metadata={"reason": revision.cancelled_reason},
    )
    if target == RevisionStatus.CANCELLED:
        await cancel_pending_ofr_transition(
            db,
            document.inquiry_id,
            revision.id,
            f"Quotation cancelled: {revision.cancelled_reason}",
        )
    await db.flush()
    return revision


async def record_customer_decision(
    db: AsyncSession,
    revision_id: UUID,
    *,
    decision: str,
    evidence_ref: str,
    channel: str,
    customer_id: UUID | None,
    notes: str | None,
    accepted_at: datetime | None,
    actor_id: UUID,
    org_id: UUID,
) -> tuple[DocumentRevision, CustomerAcceptance]:
    """Capture verified customer acceptance or decline on an active, unexpired SENT quotation."""
    revision = await load_revision(db, revision_id, org_id, for_update=True)
    document = await load_document(db, revision.document_id, org_id, for_update=True)

    if document.doc_type != DocumentType.QUOTATION:
        raise CRMError(409, "not_a_quotation", "Customer acceptance applies only to quotations.")

    if customer_id is not None and customer_id != document.customer_id:
        raise CRMError(
            422,
            "customer_mismatch",
            "Customer identity does not match the quotation's customer.",
            field_errors={"customer_id": "Does not match quotation customer."},
        )

    norm_decision = decision.strip().upper()
    if norm_decision not in CustomerDecision.ALL:
        raise CRMError(
            422,
            "validation",
            "Decision must be ACCEPTED or DECLINED.",
            field_errors={"decision": "Must be ACCEPTED or DECLINED."},
        )

    if revision.status != RevisionStatus.SENT:
        raise CRMError(
            409,
            "quotation_not_sent",
            "Only an active SENT quotation revision can record a customer decision "
            f"(current: {revision.status}).",
        )

    decision_ts = accepted_at or utcnow()
    if revision.valid_until is not None and decision_ts.date() > revision.valid_until:
        revision.status = RevisionStatus.EXPIRED
        record_document_event(
            db,
            org_id=org_id,
            document_id=document.id,
            revision_id=revision.id,
            action="quotation_expired",
            actor_id=actor_id,
            actor_type=ActorType.SERVICE,
            previous_state=RevisionStatus.SENT,
            new_state=RevisionStatus.EXPIRED,
            metadata={"valid_until": revision.valid_until.isoformat()},
        )
        await db.flush()
        raise CRMError(
            409,
            "quotation_expired",
            f"Quotation expired on {revision.valid_until.isoformat()} and cannot be accepted.",
        )

    # Block concurrent acceptance of inconsistent offers on the same quotation master.
    existing_acceptance = await db.scalar(
        select(CustomerAcceptance).where(
            CustomerAcceptance.document_id == document.id,
            CustomerAcceptance.decision == CustomerDecision.ACCEPTED,
            CustomerAcceptance.is_effective.is_(True),
        )
    )
    if existing_acceptance is not None:
        raise CRMError(
            409,
            "already_accepted",
            "An offer for this quotation has already been accepted.",
        )

    acceptance = CustomerAcceptance(
        org_id=org_id,
        document_id=document.id,
        quote_revision_id=revision.id,
        customer_id=document.customer_id,
        decision=norm_decision,
        evidence_ref=evidence_ref.strip(),
        channel=channel.strip().upper(),
        notes=notes.strip() if notes else None,
        recorded_by=actor_id,
        accepted_at=decision_ts,
        is_effective=True,
    )
    db.add(acceptance)

    prev = revision.status
    revision.status = (
        RevisionStatus.ACCEPTED
        if norm_decision == CustomerDecision.ACCEPTED
        else RevisionStatus.DECLINED
    )
    record_document_event(
        db,
        org_id=org_id,
        document_id=document.id,
        revision_id=revision.id,
        action="customer_accepted"
        if norm_decision == CustomerDecision.ACCEPTED
        else "customer_declined",
        actor_id=actor_id,
        actor_type=ActorType.USER,
        previous_state=prev,
        new_state=revision.status,
        metadata={
            "acceptance_id": acceptance.id,
            "customer_id": document.customer_id,
            "evidence_ref": acceptance.evidence_ref,
            "channel": acceptance.channel,
        },
    )
    await history.record(
        db,
        document.inquiry_id,
        "quotation_accepted"
        if norm_decision == CustomerDecision.ACCEPTED
        else "quotation_declined",
        actor_id,
        changes={
            "document_id": document.id,
            "revision_id": revision.id,
            "document_number": document.document_number,
            "evidence_ref": acceptance.evidence_ref,
        },
        ref_id=revision.id,
    )
    ev_type = "quote.accepted" if norm_decision == CustomerDecision.ACCEPTED else "quote.declined"
    enqueue_outbox_event(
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
            "grand_total": revision.grand_total,
            "currency": revision.currency,
            "evidence_ref": acceptance.evidence_ref,
            "channel": acceptance.channel,
            "accepted_at": decision_ts,
        },
        event_id=f"{ev_type}:{revision.id}",
    )
    await db.flush()
    return revision, acceptance


async def attach_order_reference(
    db: AsyncSession,
    document_id: UUID,
    *,
    order_id: str,
    actor_id: UUID | None,
    org_id: UUID,
) -> Document:
    """Attach a confirmed order ID/reference (from CRM or OMS) to a quotation/invoice document."""
    document = await load_document(db, document_id, org_id, for_update=True)
    cleaned = order_id.strip()
    if not cleaned:
        raise CRMError(422, "validation", "order_id cannot be blank.")
    before = document.order_id
    document.order_id = cleaned
    record_document_event(
        db,
        org_id=org_id,
        document_id=document.id,
        revision_id=document.current_revision_id,
        action="order_attached",
        actor_id=actor_id,
        actor_type=ActorType.USER if actor_id else ActorType.SERVICE,
        metadata={"before": before, "after": cleaned},
    )
    await db.flush()
    return document


async def create_invoice_from_quotation(
    db: AsyncSession,
    quotation_doc_id: UUID,
    *,
    source_revision_id: UUID | None,
    customer_id: UUID | None,
    order_id: str | None,
    invoice_date: date | None,
    due_date: date | None,
    payment_terms: str | None,
    notes: str | None,
    user_document_name: str | None,
    template_version_id: UUID | None,
    line_quantities: dict[UUID, Decimal] | None,
    actor_id: UUID,
    org_id: UUID,
) -> tuple[Document, DocumentRevision]:
    """Create a DRAFT invoice from an accepted, finalized quotation revision & confirmed order."""
    quote_doc = await load_document(db, quotation_doc_id, org_id, for_update=True)
    if quote_doc.doc_type != DocumentType.QUOTATION:
        raise CRMError(
            409, "not_a_quotation", "Invoices must be created from a quotation document."
        )

    if customer_id is not None and customer_id != quote_doc.customer_id:
        raise CRMError(
            422,
            "customer_mismatch",
            "Requested customer does not match the accepted quotation's customer.",
            field_errors={"customer_id": "Customer mismatch."},
        )

    if source_revision_id is not None:
        quote_rev = next((r for r in quote_doc.revisions if r.id == source_revision_id), None)
        if quote_rev is None:
            raise not_found("Source quotation revision")
    else:
        quote_rev = next(
            (r for r in quote_doc.revisions if r.status == RevisionStatus.ACCEPTED), None
        )
        if quote_rev is None:
            raise CRMError(
                409,
                "quotation_not_accepted",
                "Only an accepted, finalized quotation revision can be converted to an invoice.",
            )

    if quote_rev.status != RevisionStatus.ACCEPTED:
        raise CRMError(
            409,
            "quotation_not_accepted",
            "Quotation revision must be ACCEPTED to create an invoice "
            f"(current: {quote_rev.status}).",
        )

    has_final_file = any(f.kind == DocumentFileKind.FINAL and f.is_active for f in quote_rev.files)
    if not has_final_file:
        raise CRMError(
            409,
            "quotation_not_finalized",
            "Source quotation revision is missing its finalized permanent artifact.",
        )

    acceptance = await db.scalar(
        select(CustomerAcceptance).where(
            CustomerAcceptance.quote_revision_id == quote_rev.id,
            CustomerAcceptance.customer_id == quote_doc.customer_id,
            CustomerAcceptance.decision == CustomerDecision.ACCEPTED,
            CustomerAcceptance.is_effective.is_(True),
        )
    )
    if acceptance is None:
        raise CRMError(
            409,
            "acceptance_missing",
            "No effective customer acceptance record exists for this quotation revision.",
        )

    # Verify confirmed order linkage (attached order_id or CFM inquiry order_reference).
    inquiry = quote_doc.inquiry
    resolved_order_id = (
        (order_id.strip() if order_id and order_id.strip() else None)
        or quote_doc.order_id
        or (inquiry.order_reference if inquiry and inquiry.outcome == CFM else None)
    )
    if not resolved_order_id:
        raise CRMError(
            409,
            "order_not_confirmed",
            "A confirmed order reference (or CFM inquiry order) is required before invoicing.",
        )
    if not quote_doc.order_id:
        quote_doc.order_id = resolved_order_id

    # Check existing non-cancelled/non-voided/non-rejected invoices for duplicate/excess billing.
    existing_invoice_revs = list(
        (
            await db.scalars(
                select(DocumentRevision)
                .options(selectinload(DocumentRevision.line_items))
                .where(
                    DocumentRevision.source_quote_revision_id == quote_rev.id,
                    DocumentRevision.status.notin_(
                        (RevisionStatus.VOIDED, RevisionStatus.REJECTED, RevisionStatus.CANCELLED)
                    ),
                )
            )
        ).all()
    )

    if not settings.allow_partial_invoicing:
        if existing_invoice_revs:
            raise CRMError(
                409,
                "duplicate_invoice",
                "An active invoice already exists for this accepted quotation revision.",
            )
        if line_quantities:
            raise CRMError(
                422,
                "partial_invoicing_disabled",
                "Partial invoicing is disabled by configuration.",
            )

    # Compute remaining billable quantities per (product_id, unit_code) preserving accepted prices!
    billed_by_key: dict[tuple[UUID, str], Decimal] = {}
    for inv_rev in existing_invoice_revs:
        for li in inv_rev.line_items:
            key = (li.product_id, li.unit_code)
            billed_by_key[key] = billed_by_key.get(key, Decimal("0")) + Decimal(str(li.quantity))

    # Build invoice line items strictly from accepted quotation snapshot prices.
    invoice_inputs: list[LineInput] = []
    source_subtotal = Decimal(str(quote_rev.subtotal or 0))
    billed_ratio_num = Decimal("0")

    for qli in quote_rev.line_items:
        quoted_qty = Decimal(str(qli.quantity))
        line_key = (qli.product_id, qli.unit_code)
        already_billed = billed_by_key.get(line_key, Decimal("0"))
        remaining_qty = max(Decimal("0"), quoted_qty - already_billed)
        # Consume from already_billed if multiple lines share the same (product_id, unit_code).
        if already_billed > 0:
            billed_by_key[line_key] = max(Decimal("0"), already_billed - quoted_qty)
        if line_quantities is not None:
            requested = line_quantities.get(qli.product_id, Decimal("0"))
            if requested == 0:
                continue
            if requested < 0 or requested > remaining_qty:
                raise CRMError(
                    422,
                    "excess_invoice_quantity",
                    f"Requested quantity {requested} exceeds remaining billable "
                    f"quantity {remaining_qty}.",
                )
            bill_qty = requested
        else:
            if remaining_qty <= 0:
                continue
            bill_qty = remaining_qty

        billed_ratio_num += bill_qty * Decimal(str(qli.agreed_unit_price))
        invoice_inputs.append(
            LineInput(
                product_id=qli.product_id,
                description_snapshot=qli.description_snapshot,
                unit_code=qli.unit_code,
                quantity=bill_qty,
                base_unit_price=Decimal(str(qli.base_unit_price)),
                agreed_unit_price=Decimal(str(qli.agreed_unit_price)),
                tax_rate_snapshot=Decimal(str(qli.tax_rate_snapshot)),
            )
        )

    if not invoice_inputs:
        raise CRMError(
            409,
            "nothing_billable",
            "All quantities from this accepted quotation have already been invoiced.",
        )

    # Scale document-level discount proportionally for partial invoices (exact for full invoices).
    source_doc_disc = Decimal(str(quote_rev.document_discount_amount or 0))
    if line_quantities is None or source_subtotal == 0:
        inv_doc_disc = source_doc_disc
    else:
        inv_doc_disc = (source_doc_disc * billed_ratio_num) / source_subtotal

    computed = compute_document_totals(
        invoice_inputs,
        currency=quote_rev.currency,
        document_discount_amount=inv_doc_disc,
        enforce_baseline_cap=False,  # Accepted prices are authoritative
    )

    tpl_ver = await doc_templates.resolve_template_version(
        db, org_id, DocumentType.INVOICE, template_version_id
    )

    inv_doc = Document(
        org_id=org_id,
        doc_type=DocumentType.INVOICE,
        inquiry_id=quote_doc.inquiry_id,
        customer_id=quote_doc.customer_id,
        order_id=resolved_order_id,
        source_quotation_document_id=quote_doc.id,
        user_document_name=user_document_name.strip() if user_document_name else None,
        created_by=actor_id,
    )
    db.add(inv_doc)
    await db.flush()

    inv_date = invoice_date or date.today()
    inv_rev = DocumentRevision(
        org_id=org_id,
        document_id=inv_doc.id,
        revision_no=1,
        status=RevisionStatus.DRAFT,
        template_version_id=tpl_ver.id,
        source_quote_revision_id=quote_rev.id,
        currency=quote_rev.currency,
        invoice_date=inv_date,
        due_date=due_date or (inv_date + timedelta(days=30)),
        payment_terms=payment_terms if payment_terms is not None else quote_rev.payment_terms,
        notes=notes if notes is not None else quote_rev.notes,
        billing_snapshot=dict(quote_rev.billing_snapshot or {}),
        company_snapshot=dict(quote_rev.company_snapshot or _company_snapshot()),
        terms_snapshot=dict(quote_rev.terms_snapshot or {}),
        created_by=actor_id,
    )
    _apply_computed_totals(inv_rev, computed)
    db.add(inv_rev)
    await db.flush()

    inv_doc.current_revision_id = inv_rev.id
    await db.flush()

    inquiry_no = inquiry.inquiry_no if inquiry else None
    draft_file = await render_and_store_draft_preview(
        db, inv_doc, inv_rev, tpl_ver, inquiry_no=inquiry_no
    )
    record_document_event(
        db,
        org_id=org_id,
        document_id=inv_doc.id,
        revision_id=inv_rev.id,
        action="invoice_draft_created",
        actor_id=actor_id,
        new_state=RevisionStatus.DRAFT,
        metadata={
            "source_quotation_document_id": quote_doc.id,
            "source_quote_revision_id": quote_rev.id,
            "order_id": resolved_order_id,
            "grand_total": inv_rev.grand_total,
            "draft_file_id": draft_file.id,
        },
    )
    await history.record(
        db,
        quote_doc.inquiry_id,
        "invoice_created",
        actor_id,
        changes={
            "document_id": inv_doc.id,
            "revision_id": inv_rev.id,
            "source_quote_revision_id": quote_rev.id,
            "order_id": resolved_order_id,
            "grand_total": inv_rev.grand_total,
        },
        ref_id=inv_doc.id,
    )
    await db.flush()
    return inv_doc, inv_rev


async def list_documents(
    db: AsyncSession,
    org_id: UUID,
    filters: DocumentFilters,
    *,
    scope_owner_id: UUID | None = None,
    allowed_unscoped_types: set[str] | None = None,
    limit: int = 50,
    offset: int = 0,
) -> tuple[list[Document], int]:
    query = (
        select(Document)
        .options(
            selectinload(Document.revisions).selectinload(DocumentRevision.line_items),
            selectinload(Document.revisions).selectinload(DocumentRevision.files),
            selectinload(Document.revisions)
            .selectinload(DocumentRevision.approval_requests)
            .selectinload(ApprovalRequest.steps),
            selectinload(Document.revisions).selectinload(DocumentRevision.deliveries),
            selectinload(Document.revisions).selectinload(DocumentRevision.acceptances),
        )
        .where(Document.org_id == org_id)
    )
    if filters.doc_type:
        query = query.where(Document.doc_type == filters.doc_type.upper())
    if filters.inquiry_id:
        query = query.where(Document.inquiry_id == filters.inquiry_id)
    if filters.customer_id:
        query = query.where(Document.customer_id == filters.customer_id)
    if filters.order_id:
        query = query.where(Document.order_id == filters.order_id)
    if filters.search:
        like = f"%{filters.search.strip()}%"
        query = query.where(
            Document.document_number.ilike(like) | Document.user_document_name.ilike(like)
        )
    if scope_owner_id is not None:
        query = query.join(Inquiry, Inquiry.id == Document.inquiry_id)
        owner_cond = (Document.created_by == scope_owner_id) | (Inquiry.owner_id == scope_owner_id)
        if allowed_unscoped_types:
            query = query.where(owner_cond | Document.doc_type.in_(sorted(allowed_unscoped_types)))
        else:
            query = query.where(owner_cond)
    if filters.status:
        query = query.join(
            DocumentRevision, DocumentRevision.id == Document.current_revision_id
        ).where(DocumentRevision.status == filters.status.upper())

    total = await db.scalar(select(func.count()).select_from(query.subquery()))
    rows = await db.scalars(query.order_by(Document.created_at.desc()).limit(limit).offset(offset))
    return list(rows.all()), int(total or 0)


async def list_revision_events(
    db: AsyncSession,
    revision_id: UUID,
    org_id: UUID,
) -> list[DocumentEvent]:
    revision = await load_revision(db, revision_id, org_id)
    rows = await db.scalars(
        select(DocumentEvent)
        .where(
            DocumentEvent.org_id == org_id,
            DocumentEvent.document_id == revision.document_id,
            (DocumentEvent.revision_id == revision.id) | (DocumentEvent.revision_id.is_(None)),
        )
        .order_by(DocumentEvent.occurred_at.asc())
    )
    return list(rows.all())
