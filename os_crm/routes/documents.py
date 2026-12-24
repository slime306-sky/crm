"""Quotation and Invoice document management REST endpoints (spec §9)."""

from uuid import UUID

from fastapi import APIRouter, Depends, Header, Query, Request, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from os_acm.core.database import get_db as get_acm_db
from os_crm.core.database import get_db
from os_crm.core.errors import CRMError, forbidden
from os_crm.model import (
    Document,
    DocumentFileKind,
    DocumentRevision,
    DocumentType,
    RevisionStatus,
)
from os_crm.routes.deps import get_org_id, perm, user_id_of
from os_crm.schema.common import Page
from os_crm.schema.documents import (
    ApprovalInboxItemOut,
    ApprovalStepDecisionIn,
    ApprovalStepOut,
    AttachOrderIn,
    CommandResponse,
    CustomerAcceptanceOut,
    CustomerDecisionIn,
    DeliveryOut,
    DocumentEventOut,
    DocumentOut,
    DocumentRenamePatch,
    InvoiceCreateFromQuotationIn,
    RevisionCreate,
    RevisionOut,
    RevisionPatch,
    RevisionReasonIn,
    RevisionSubmitIn,
    SendRevisionIn,
    WebhookCallbackIn,
)
from os_crm.services import access, doc_approval, doc_delivery, doc_lifecycle, doc_storage

documents_router = APIRouter(prefix="/crm/documents", tags=["crm-documents"])
quotations_router = APIRouter(prefix="/crm/quotations", tags=["crm-quotations"])
revisions_router = APIRouter(prefix="/crm/revisions", tags=["crm-revisions"])
approval_steps_router = APIRouter(prefix="/crm/approval-steps", tags=["crm-approvals"])
deliveries_router = APIRouter(prefix="/crm/deliveries", tags=["crm-deliveries"])
webhooks_router = APIRouter(prefix="/crm/webhooks", tags=["crm-webhooks"])

_DOC_READ = perm(
    [
        "crm.quotation.read",
        "crm.quotation.manage",
        "crm.quotation.approve",
        "crm.quotation.approve.l1",
        "crm.quotation.approve.l2",
        "crm.quotation.approve.finance",
        "crm.quotation.approve.executive",
        "crm.invoice.read",
        "crm.invoice.create",
        "crm.invoice.approve",
        "crm.invoice.send",
        "crm.document.read.all",
        "crm.document.manage.all",
        "crm.inquiry.read",
        "crm.inquiry.list",
        "crm.inquiry.list.all",
    ],
    condition="ANY",
)

_APPROVE_ANY = perm(
    [
        "crm.quotation.approve",
        "crm.quotation.approve.l1",
        "crm.quotation.approve.l2",
        "crm.quotation.approve.finance",
        "crm.quotation.approve.executive",
        "crm.invoice.approve",
        "crm.document.manage.all",
    ],
    condition="ANY",
)


def _resolve_expected_version(body_version: int | None, if_match: str | None) -> int:
    if body_version is not None:
        return body_version
    if if_match is not None and if_match.strip():
        cleaned = if_match.strip().strip('"').removeprefix("W/").strip('"')
        if cleaned.isdigit() and int(cleaned) >= 1:
            return int(cleaned)
        raise CRMError(
            422,
            "validation",
            "Invalid If-Match header; provide a positive integer revision version.",
            field_errors={"If-Match": "Expected integer version."},
        )
    raise CRMError(
        422,
        "validation",
        "Provide expected_version in body or If-Match header.",
        field_errors={"expected_version": "Required for optimistic concurrency check."},
    )


def _command_response(
    document: Document,
    revision: DocumentRevision,
    *,
    job_status: str | None = None,
) -> dict:
    return {
        "document_id": document.id,
        "revision_id": revision.id,
        "doc_type": document.doc_type,
        "document_number": document.document_number,
        "user_document_name": document.user_document_name,
        "state": revision.status,
        "row_version": revision.row_version,
        "available_actions": doc_lifecycle.available_actions_for(document, revision),
        "job_status": job_status,
        "revision": RevisionOut.model_validate(revision),
    }


def _document_response(document: Document) -> dict:
    current = next(
        (r for r in document.revisions if r.id == document.current_revision_id),
        document.revisions[-1] if document.revisions else None,
    )
    actions = doc_lifecycle.available_actions_for(document, current) if current is not None else []
    data = DocumentOut.model_validate(document).model_dump()
    data["available_actions"] = actions
    return data


# --- /crm/documents ----------------------------------------------------------------------


@documents_router.get("", response_model=Page[DocumentOut])
async def list_documents(
    doc_type: str | None = Query(default=None, alias="type"),
    inquiry_id: UUID | None = None,
    customer_id: UUID | None = None,
    order_id: str | None = None,
    status_filter: str | None = Query(default=None, alias="status"),
    search: str | None = Query(default=None, max_length=100),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    user=Depends(_DOC_READ),
    org_id: UUID = Depends(get_org_id),
    db: AsyncSession = Depends(get_db),
    acm_db: AsyncSession = Depends(get_acm_db),
) -> dict:
    actor = user_id_of(user)
    see_all = await access.can_see_all_documents(acm_db, actor) or await access.has(
        acm_db, actor, "crm.inquiry.list.all"
    )
    allowed_unscoped: set[str] = set()
    if not see_all:
        if (
            await access.has(acm_db, actor, "crm.invoice.read")
            or await access.has(acm_db, actor, "crm.invoice.approve")
            or await access.has(acm_db, actor, "crm.invoice.send")
        ):
            allowed_unscoped.add(DocumentType.INVOICE)
        if (
            await access.has(acm_db, actor, "crm.quotation.approve")
            or await access.has(acm_db, actor, "crm.quotation.approve.l1")
            or await access.has(acm_db, actor, "crm.quotation.approve.l2")
            or await access.has(acm_db, actor, "crm.quotation.approve.finance")
            or await access.has(acm_db, actor, "crm.quotation.approve.executive")
        ):
            allowed_unscoped.add(DocumentType.QUOTATION)
    rows, total = await doc_lifecycle.list_documents(
        db,
        org_id,
        doc_lifecycle.DocumentFilters(
            doc_type=doc_type,
            inquiry_id=inquiry_id,
            customer_id=customer_id,
            order_id=order_id,
            status=status_filter,
            search=search,
        ),
        scope_owner_id=None if see_all else actor,
        allowed_unscoped_types=allowed_unscoped or None,
        limit=limit,
        offset=offset,
    )
    return {
        "items": [_document_response(doc) for doc in rows],
        "total": total,
        "limit": limit,
        "offset": offset,
    }


@documents_router.get("/{document_id}", response_model=DocumentOut)
async def get_document(
    document_id: UUID,
    user=Depends(_DOC_READ),
    org_id: UUID = Depends(get_org_id),
    db: AsyncSession = Depends(get_db),
    acm_db: AsyncSession = Depends(get_acm_db),
) -> dict:
    doc = await doc_lifecycle.load_document(db, document_id, org_id)
    await access.require_read_document(acm_db, user_id_of(user), doc, org_id, doc.inquiry)
    return _document_response(doc)


@documents_router.patch("/{document_id}", response_model=DocumentOut)
async def rename_document(
    document_id: UUID,
    payload: DocumentRenamePatch,
    user=Depends(
        perm(
            [
                "crm.quotation.manage",
                "crm.invoice.create",
                "crm.invoice.approve",
                "crm.document.manage.all",
            ],
            condition="ANY",
        )
    ),
    org_id: UUID = Depends(get_org_id),
    db: AsyncSession = Depends(get_db),
    acm_db: AsyncSession = Depends(get_acm_db),
) -> dict:
    actor = user_id_of(user)
    doc = await doc_lifecycle.load_document(db, document_id, org_id)
    await access.require_manage_document(acm_db, actor, doc, org_id, doc.inquiry)
    await doc_lifecycle.rename_document(
        db,
        document_id,
        user_document_name=payload.user_document_name,
        actor_id=actor,
        org_id=org_id,
    )
    await db.commit()
    doc = await doc_lifecycle.load_document(db, document_id, org_id)
    return _document_response(doc)


@documents_router.post("/{document_id}/order", response_model=DocumentOut)
async def attach_order(
    document_id: UUID,
    payload: AttachOrderIn,
    user=Depends(
        perm(
            ["crm.quotation.manage", "crm.invoice.create", "crm.document.manage.all"],
            condition="ANY",
        )
    ),
    org_id: UUID = Depends(get_org_id),
    db: AsyncSession = Depends(get_db),
    acm_db: AsyncSession = Depends(get_acm_db),
) -> dict:
    actor = user_id_of(user)
    doc = await doc_lifecycle.load_document(db, document_id, org_id)
    await access.require_manage_document(acm_db, actor, doc, org_id, doc.inquiry)
    await doc_lifecycle.attach_order_reference(
        db, document_id, order_id=payload.order_id, actor_id=actor, org_id=org_id
    )
    await db.commit()
    doc = await doc_lifecycle.load_document(db, document_id, org_id)
    return _document_response(doc)


# --- /crm/quotations ---------------------------------------------------------------------


@quotations_router.post(
    "/{document_id}/revisions",
    response_model=CommandResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_quotation_revision(
    document_id: UUID,
    payload: RevisionCreate,
    user=Depends(perm(["crm.quotation.manage", "crm.document.manage.all"], condition="ANY")),
    org_id: UUID = Depends(get_org_id),
    db: AsyncSession = Depends(get_db),
    acm_db: AsyncSession = Depends(get_acm_db),
) -> dict:
    actor = user_id_of(user)
    doc = await doc_lifecycle.load_document(db, document_id, org_id)
    await access.require_manage_document(acm_db, actor, doc, org_id, doc.inquiry)
    doc, rev = await doc_lifecycle.create_next_revision(
        db,
        document_id,
        source_revision_id=payload.source_revision_id,
        lines=[line.model_dump() for line in payload.lines] if payload.lines is not None else None,
        document_discount_amount=payload.document_discount_amount,
        valid_until=payload.valid_until,
        payment_terms=payload.payment_terms,
        notes=payload.notes,
        template_version_id=payload.template_version_id,
        billing_overrides=(
            payload.billing_overrides.model_dump(exclude_none=True)
            if payload.billing_overrides is not None
            else None
        ),
        terms_snapshot=payload.terms_snapshot,
        actor_id=actor,
        org_id=org_id,
    )
    await db.commit()
    rev = await doc_lifecycle.load_revision(db, rev.id, org_id)
    return _command_response(rev.document, rev, job_status="PREVIEW_READY")


@quotations_router.post(
    "/{document_id}/invoices",
    response_model=CommandResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_invoice_from_quotation(
    document_id: UUID,
    payload: InvoiceCreateFromQuotationIn,
    user=Depends(
        perm(
            ["crm.invoice.create", "crm.invoice.approve", "crm.document.manage.all"],
            condition="ANY",
        )
    ),
    org_id: UUID = Depends(get_org_id),
    db: AsyncSession = Depends(get_db),
    acm_db: AsyncSession = Depends(get_acm_db),
) -> dict:
    actor = user_id_of(user)
    quote_doc = await doc_lifecycle.load_document(db, document_id, org_id)
    await access.require_read_document(acm_db, actor, quote_doc, org_id, quote_doc.inquiry)
    line_qtys = (
        {item.product_id: item.quantity for item in payload.lines}
        if payload.lines is not None
        else None
    )
    inv_doc, inv_rev = await doc_lifecycle.create_invoice_from_quotation(
        db,
        document_id,
        source_revision_id=payload.source_revision_id,
        customer_id=payload.customer_id,
        order_id=payload.order_id,
        invoice_date=payload.invoice_date,
        due_date=payload.due_date,
        payment_terms=payload.payment_terms,
        notes=payload.notes,
        user_document_name=payload.user_document_name,
        template_version_id=payload.template_version_id,
        line_quantities=line_qtys,
        actor_id=actor,
        org_id=org_id,
    )
    await db.commit()
    inv_rev = await doc_lifecycle.load_revision(db, inv_rev.id, org_id)
    return _command_response(inv_rev.document, inv_rev, job_status="PREVIEW_READY")


# --- /crm/revisions ----------------------------------------------------------------------


@revisions_router.get("/{revision_id}", response_model=CommandResponse)
async def get_revision(
    revision_id: UUID,
    user=Depends(_DOC_READ),
    org_id: UUID = Depends(get_org_id),
    db: AsyncSession = Depends(get_db),
    acm_db: AsyncSession = Depends(get_acm_db),
) -> dict:
    rev = await doc_lifecycle.load_revision(db, revision_id, org_id)
    await access.require_read_document(
        acm_db, user_id_of(user), rev.document, org_id, rev.document.inquiry
    )
    return _command_response(rev.document, rev)


@revisions_router.patch("/{revision_id}", response_model=CommandResponse)
async def patch_revision(
    revision_id: UUID,
    payload: RevisionPatch,
    if_match: str | None = Header(default=None, alias="If-Match"),
    user=Depends(
        perm(
            [
                "crm.quotation.manage",
                "crm.invoice.create",
                "crm.invoice.approve",
                "crm.document.manage.all",
            ],
            condition="ANY",
        )
    ),
    org_id: UUID = Depends(get_org_id),
    db: AsyncSession = Depends(get_db),
    acm_db: AsyncSession = Depends(get_acm_db),
) -> dict:
    actor = user_id_of(user)
    expected = _resolve_expected_version(payload.expected_version, if_match)
    rev = await doc_lifecycle.load_revision(db, revision_id, org_id)
    await access.require_manage_document(acm_db, actor, rev.document, org_id, rev.document.inquiry)

    changes = payload.model_dump(exclude_unset=True, exclude={"expected_version"})
    if "lines" in changes and payload.lines is not None:
        changes["lines"] = [line.model_dump() for line in payload.lines]
    if "billing_overrides" in changes and payload.billing_overrides is not None:
        changes["billing_overrides"] = payload.billing_overrides.model_dump(exclude_none=True)

    await doc_lifecycle.update_draft_revision(
        db,
        revision_id,
        expected_version=expected,
        changes=changes,
        actor_id=actor,
        org_id=org_id,
    )
    await db.commit()
    rev = await doc_lifecycle.load_revision(db, revision_id, org_id)
    return _command_response(rev.document, rev, job_status="PREVIEW_UPDATED")


@revisions_router.post("/{revision_id}/submit", response_model=CommandResponse)
async def submit_revision(
    revision_id: UUID,
    response: Response,
    payload: RevisionSubmitIn | None = None,
    if_match: str | None = Header(default=None, alias="If-Match"),
    user=Depends(
        perm(
            [
                "crm.quotation.manage",
                "crm.invoice.create",
                "crm.invoice.approve",
                "crm.document.manage.all",
            ],
            condition="ANY",
        )
    ),
    org_id: UUID = Depends(get_org_id),
    db: AsyncSession = Depends(get_db),
    acm_db: AsyncSession = Depends(get_acm_db),
) -> dict:
    actor = user_id_of(user)
    expected = _resolve_expected_version(payload.expected_version if payload else None, if_match)
    rev = await doc_lifecycle.load_revision(db, revision_id, org_id)
    await access.require_manage_document(acm_db, actor, rev.document, org_id, rev.document.inquiry)

    rev, ready_to_finalize = await doc_lifecycle.submit_revision(
        db, revision_id, expected_version=expected, actor_id=actor, org_id=org_id
    )
    await db.commit()  # Commit approval decision atomically before attempting finalization.

    job_status = "PENDING_APPROVAL"
    if ready_to_finalize:
        rev, finalized = await doc_lifecycle.finalize_revision(
            db, revision_id, org_id=org_id, actor_id=actor
        )
        await db.commit()
        job_status = "FINALIZED" if finalized else "FINALIZATION_FAILED"
        response.status_code = status.HTTP_200_OK if finalized else status.HTTP_202_ACCEPTED
    else:
        response.status_code = status.HTTP_202_ACCEPTED

    rev = await doc_lifecycle.load_revision(db, revision_id, org_id)
    return _command_response(rev.document, rev, job_status=job_status)


@revisions_router.post("/{revision_id}/withdraw", response_model=CommandResponse)
async def withdraw_revision(
    revision_id: UUID,
    payload: RevisionReasonIn,
    if_match: str | None = Header(default=None, alias="If-Match"),
    user=Depends(
        perm(
            ["crm.quotation.manage", "crm.invoice.create", "crm.document.manage.all"],
            condition="ANY",
        )
    ),
    org_id: UUID = Depends(get_org_id),
    db: AsyncSession = Depends(get_db),
    acm_db: AsyncSession = Depends(get_acm_db),
) -> dict:
    actor = user_id_of(user)
    expected = _resolve_expected_version(payload.expected_version, if_match)
    rev = await doc_lifecycle.load_revision(db, revision_id, org_id)
    await access.require_manage_document(acm_db, actor, rev.document, org_id, rev.document.inquiry)
    await doc_lifecycle.withdraw_revision(
        db,
        revision_id,
        expected_version=expected,
        reason=payload.reason,
        actor_id=actor,
        org_id=org_id,
    )
    await db.commit()
    rev = await doc_lifecycle.load_revision(db, revision_id, org_id)
    return _command_response(rev.document, rev)


@revisions_router.post("/{revision_id}/cancel", response_model=CommandResponse)
async def cancel_or_void_revision(
    revision_id: UUID,
    payload: RevisionReasonIn,
    if_match: str | None = Header(default=None, alias="If-Match"),
    user=Depends(
        perm(
            ["crm.quotation.manage", "crm.invoice.approve", "crm.document.manage.all"],
            condition="ANY",
        )
    ),
    org_id: UUID = Depends(get_org_id),
    db: AsyncSession = Depends(get_db),
    acm_db: AsyncSession = Depends(get_acm_db),
) -> dict:
    actor = user_id_of(user)
    expected = _resolve_expected_version(payload.expected_version, if_match)
    rev = await doc_lifecycle.load_revision(db, revision_id, org_id)
    if rev.document.doc_type == DocumentType.INVOICE and not (
        await access.has(acm_db, actor, "crm.invoice.approve")
        or await access.has(acm_db, actor, "crm.document.manage.all")
    ):
        raise forbidden()
    await access.require_manage_document(acm_db, actor, rev.document, org_id, rev.document.inquiry)
    await doc_lifecycle.cancel_or_void_revision(
        db,
        revision_id,
        expected_version=expected,
        reason=payload.reason,
        actor_id=actor,
        org_id=org_id,
    )
    await db.commit()
    rev = await doc_lifecycle.load_revision(db, revision_id, org_id)
    return _command_response(rev.document, rev)


@revisions_router.post("/{revision_id}/finalize-retry", response_model=CommandResponse)
async def finalize_retry(
    revision_id: UUID,
    response: Response,
    user=Depends(
        perm(
            [
                "crm.quotation.manage",
                "crm.quotation.approve",
                "crm.invoice.approve",
                "crm.document.manage.all",
            ],
            condition="ANY",
        )
    ),
    org_id: UUID = Depends(get_org_id),
    db: AsyncSession = Depends(get_db),
    acm_db: AsyncSession = Depends(get_acm_db),
) -> dict:
    actor = user_id_of(user)
    rev = await doc_lifecycle.load_revision(db, revision_id, org_id)
    await access.require_manage_document(acm_db, actor, rev.document, org_id, rev.document.inquiry)
    rev, finalized = await doc_lifecycle.finalize_revision(
        db, revision_id, org_id=org_id, actor_id=actor
    )
    await db.commit()
    rev = await doc_lifecycle.load_revision(db, revision_id, org_id)
    response.status_code = status.HTTP_200_OK if finalized else status.HTTP_202_ACCEPTED
    return _command_response(
        rev.document, rev, job_status="FINALIZED" if finalized else "FINALIZATION_FAILED"
    )


@revisions_router.post(
    "/{revision_id}/send",
    status_code=status.HTTP_202_ACCEPTED,
)
async def send_revision(
    revision_id: UUID,
    payload: SendRevisionIn,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key", max_length=120),
    user=Depends(
        perm(
            [
                "crm.quotation.manage",
                "crm.invoice.send",
                "crm.invoice.approve",
                "crm.document.manage.all",
            ],
            condition="ANY",
        )
    ),
    org_id: UUID = Depends(get_org_id),
    db: AsyncSession = Depends(get_db),
    acm_db: AsyncSession = Depends(get_acm_db),
) -> dict:
    actor = user_id_of(user)
    rev = await doc_lifecycle.load_revision(db, revision_id, org_id)
    if rev.document.doc_type == DocumentType.INVOICE:
        if not (
            await access.has(acm_db, actor, "crm.invoice.send")
            or await access.has(acm_db, actor, "crm.invoice.approve")
            or await access.has(acm_db, actor, "crm.document.manage.all")
        ):
            raise forbidden()
    else:
        await access.require_manage_document(
            acm_db, actor, rev.document, org_id, rev.document.inquiry
        )

    rev, deliveries = await doc_delivery.send_revision(
        db,
        revision_id,
        channels=list(payload.channels),
        idempotency_key=idempotency_key,
        actor_id=actor,
        org_id=org_id,
        auto_advance_inquiry=payload.auto_advance_inquiry,
    )
    await db.commit()
    rev = await doc_lifecycle.load_revision(db, revision_id, org_id)
    return {
        "document_id": rev.document.id,
        "revision_id": rev.id,
        "state": rev.status,
        "available_actions": doc_lifecycle.available_actions_for(rev.document, rev),
        "delivery_ids": [d.id for d in deliveries],
        "deliveries": [DeliveryOut.model_validate(d).model_dump(mode="json") for d in deliveries],
    }


@revisions_router.post("/{revision_id}/customer-decision")
async def customer_decision(
    revision_id: UUID,
    payload: CustomerDecisionIn,
    user=Depends(
        perm(
            ["crm.quotation.customer_decision", "crm.quotation.manage", "crm.document.manage.all"],
            condition="ANY",
        )
    ),
    org_id: UUID = Depends(get_org_id),
    db: AsyncSession = Depends(get_db),
    acm_db: AsyncSession = Depends(get_acm_db),
) -> dict:
    actor = user_id_of(user)
    rev = await doc_lifecycle.load_revision(db, revision_id, org_id)
    await access.require_manage_document(acm_db, actor, rev.document, org_id, rev.document.inquiry)
    rev, acceptance = await doc_lifecycle.record_customer_decision(
        db,
        revision_id,
        decision=payload.decision,
        evidence_ref=payload.evidence_ref,
        channel=payload.channel,
        customer_id=payload.customer_id,
        notes=payload.notes,
        accepted_at=payload.accepted_at,
        actor_id=actor,
        org_id=org_id,
    )
    await db.commit()
    rev = await doc_lifecycle.load_revision(db, revision_id, org_id)
    return {
        **_command_response(rev.document, rev),
        "acceptance": CustomerAcceptanceOut.model_validate(acceptance).model_dump(mode="json"),
    }


@revisions_router.get("/{revision_id}/preview")
async def preview_revision(
    revision_id: UUID,
    user=Depends(_DOC_READ),
    org_id: UUID = Depends(get_org_id),
    db: AsyncSession = Depends(get_db),
    acm_db: AsyncSession = Depends(get_acm_db),
):
    actor = user_id_of(user)
    rev = await doc_lifecycle.load_revision(db, revision_id, org_id)
    await access.require_read_document(acm_db, actor, rev.document, org_id, rev.document.inquiry)

    draft_file = next(
        (f for f in rev.files if f.kind == DocumentFileKind.DRAFT and f.is_active), None
    )
    if draft_file is None:
        raise CRMError(404, "preview_not_found", "Draft preview file not found.")
    raw = doc_storage.verify_stored_file(
        draft_file.storage_key, draft_file.sha256, draft_file.size_bytes
    )
    doc_lifecycle.record_document_event(
        db,
        org_id=org_id,
        document_id=rev.document_id,
        revision_id=rev.id,
        action="preview_accessed",
        actor_id=actor,
        metadata={"file_id": draft_file.id},
    )
    await db.commit()
    return doc_storage.build_pdf_response(raw, filename=draft_file.system_file_name, inline=True)


@revisions_router.get("/{revision_id}/download")
async def download_revision(
    revision_id: UUID,
    user=Depends(_DOC_READ),
    org_id: UUID = Depends(get_org_id),
    db: AsyncSession = Depends(get_db),
    acm_db: AsyncSession = Depends(get_acm_db),
):
    actor = user_id_of(user)
    rev = await doc_lifecycle.load_revision(db, revision_id, org_id)
    await access.require_read_document(acm_db, actor, rev.document, org_id, rev.document.inquiry)

    # Final download strictly blocked until approved and permanently stored (spec §1, §10).
    if rev.status not in (
        *RevisionStatus.DELIVERABLE,
        RevisionStatus.SUPERSEDED,
        RevisionStatus.VOIDED,
    ):
        raise CRMError(
            409,
            "not_finalized",
            f"Final download is unavailable until approved and finalized (current: {rev.status}).",
        )
    final_file = next(
        (f for f in rev.files if f.kind == DocumentFileKind.FINAL and f.is_active), None
    )
    if final_file is None:
        raise CRMError(409, "final_file_missing", "Permanent finalized PDF is not available.")

    raw = doc_storage.verify_stored_file(
        final_file.storage_key, final_file.sha256, final_file.size_bytes
    )
    doc_lifecycle.record_document_event(
        db,
        org_id=org_id,
        document_id=rev.document_id,
        revision_id=rev.id,
        action="final_downloaded",
        actor_id=actor,
        metadata={"file_id": final_file.id, "sha256": final_file.sha256},
    )
    await db.commit()
    return doc_storage.build_pdf_response(raw, filename=final_file.system_file_name, inline=False)


@revisions_router.get("/{revision_id}/history")
async def revision_history(
    revision_id: UUID,
    user=Depends(_DOC_READ),
    org_id: UUID = Depends(get_org_id),
    db: AsyncSession = Depends(get_db),
    acm_db: AsyncSession = Depends(get_acm_db),
) -> dict:
    rev = await doc_lifecycle.load_revision(db, revision_id, org_id)
    await access.require_read_document(
        acm_db, user_id_of(user), rev.document, org_id, rev.document.inquiry
    )
    events = await doc_lifecycle.list_revision_events(db, revision_id, org_id)
    return {
        "document_id": rev.document_id,
        "revision_id": rev.id,
        "state": rev.status,
        "events": [DocumentEventOut.model_validate(e).model_dump(mode="json") for e in events],
        "approvals": [
            {
                "id": str(req.id),
                "status": req.status,
                "rule_id": req.rule_id,
                "policy_version": req.policy_version,
                "is_auto_approved": req.is_auto_approved,
                "steps": [
                    ApprovalStepOut.model_validate(s).model_dump(mode="json") for s in req.steps
                ],
            }
            for req in rev.approval_requests
        ],
        "deliveries": [
            DeliveryOut.model_validate(d).model_dump(mode="json") for d in rev.deliveries
        ],
        "acceptances": [
            CustomerAcceptanceOut.model_validate(a).model_dump(mode="json") for a in rev.acceptances
        ],
    }


# --- /crm/approval-steps -----------------------------------------------------------------


@approval_steps_router.get("", response_model=Page[ApprovalInboxItemOut])
async def approval_inbox(
    status_filter: str = Query(default="PENDING", alias="status"),
    only_actionable: bool = True,
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    user=Depends(_APPROVE_ANY),
    org_id: UUID = Depends(get_org_id),
    db: AsyncSession = Depends(get_db),
    acm_db: AsyncSession = Depends(get_acm_db),
) -> dict:
    steps, total = await doc_approval.list_approval_inbox(
        db,
        acm_db,
        actor_id=user_id_of(user),
        org_id=org_id,
        status_filter=status_filter.strip().upper(),
        only_actionable=only_actionable,
        limit=limit,
        offset=offset,
    )
    items = []
    for s in steps:
        req = s.request
        rev = req.revision
        doc = rev.document
        items.append(
            ApprovalInboxItemOut(
                step=ApprovalStepOut.model_validate(s),
                document_id=doc.id,
                revision_id=rev.id,
                doc_type=doc.doc_type,
                document_number=doc.document_number,
                user_document_name=doc.user_document_name,
                revision_no=rev.revision_no,
                row_version=rev.row_version,
                evaluated_discount_pct=req.evaluated_discount_pct,
                rule_id=req.rule_id,
                grand_total=rev.grand_total,
                currency=rev.currency,
            )
        )
    return {"items": items, "total": total, "limit": limit, "offset": offset}


@approval_steps_router.post("/{step_id}/decision", response_model=CommandResponse)
async def decide_approval_step(
    step_id: UUID,
    payload: ApprovalStepDecisionIn,
    response: Response,
    if_match: str | None = Header(default=None, alias="If-Match"),
    user=Depends(_APPROVE_ANY),
    org_id: UUID = Depends(get_org_id),
    db: AsyncSession = Depends(get_db),
    acm_db: AsyncSession = Depends(get_acm_db),
) -> dict:
    actor = user_id_of(user)
    expected = _resolve_expected_version(payload.expected_version, if_match)
    outcome = await doc_approval.decide_approval_step(
        db,
        acm_db,
        step_id,
        decision=payload.decision,
        expected_version=expected,
        reason=payload.reason,
        actor_id=actor,
        org_id=org_id,
    )
    await db.commit()

    job_status: str | None = "REPLAYED" if outcome.replayed else None
    if outcome.ready_to_finalize:
        rev, finalized = await doc_lifecycle.finalize_revision(
            db, outcome.revision.id, org_id=org_id, actor_id=actor
        )
        await db.commit()
        job_status = "FINALIZED" if finalized else "FINALIZATION_FAILED"
        response.status_code = status.HTTP_200_OK if finalized else status.HTTP_202_ACCEPTED

    rev = await doc_lifecycle.load_revision(db, outcome.revision.id, org_id)
    return _command_response(rev.document, rev, job_status=job_status)


# --- /crm/deliveries & /crm/webhooks -----------------------------------------------------


@deliveries_router.post("/{delivery_id}/retry", response_model=DeliveryOut)
async def retry_delivery(
    delivery_id: UUID,
    user=Depends(
        perm(
            [
                "crm.quotation.manage",
                "crm.invoice.send",
                "crm.invoice.approve",
                "crm.document.manage.all",
            ],
            condition="ANY",
        )
    ),
    org_id: UUID = Depends(get_org_id),
    db: AsyncSession = Depends(get_db),
) -> dict:
    delivery = await doc_delivery.retry_delivery(
        db, delivery_id, actor_id=user_id_of(user), org_id=org_id
    )
    await db.commit()
    return DeliveryOut.model_validate(delivery).model_dump()


@webhooks_router.post("/{provider}")
async def receive_webhook(
    provider: str,
    payload: WebhookCallbackIn,
    request: Request,
    x_webhook_signature: str | None = Header(default=None, alias="X-Webhook-Signature"),
    db: AsyncSession = Depends(get_db),
) -> dict:
    raw_body = await request.body()
    doc_delivery.verify_webhook_signature(raw_body, x_webhook_signature)
    result = await doc_delivery.process_delivery_webhook(
        db,
        provider,
        provider_event_id=payload.provider_event_id,
        provider_message_id=payload.provider_message_id,
        event_status=payload.status,
        error_message=payload.error_message,
        raw_payload=payload.model_dump(),
    )
    await db.commit()
    return result
