"""Complaint tickets (spec §10)."""

from datetime import datetime
from uuid import UUID

from fastapi import APIRouter, Depends, File, Header, Query, Response, UploadFile, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from os_acm.core.database import get_db as get_acm_db
from os_crm.core.database import get_db
from os_crm.core.errors import CRMError, forbidden
from os_crm.model import ComplaintAssignment, ComplaintAttachment, ComplaintFeedback, TicketStatus
from os_crm.normalize import normalize_code, normalize_phase
from os_crm.routes.deps import perm, user_id_of
from os_crm.schema.common import Page
from os_crm.schema.complaints import (
    AssignmentResponse,
    AssignRequest,
    AttachmentResponse,
    ComplaintCreate,
    ComplaintCreated,
    ComplaintHistoryResponse,
    ComplaintResponse,
    ComplaintUpdate,
    FeedbackCreate,
    FeedbackResponse,
    ReopenRequest,
    TransitionRequest,
)
from os_crm.services import access, complaint_files, complaint_history, complaint_lifecycle
from os_crm.services import complaints as service
from os_crm.services.history import utcnow

router = APIRouter(prefix="/crm/complaints", tags=["crm-complaints"])
reroute_router = APIRouter(prefix="/crm/complaint-settings", tags=["crm-complaints"])

_READ = perm(["crm.complaint.read", "crm.complaint.list.all"], condition="ANY")
_LIST = perm(["crm.complaint.list", "crm.complaint.list.all"], condition="ANY")
_EDIT = perm(
    ["crm.complaint.create", "crm.complaint.handle", "crm.complaint.manage.all"],
    condition="ANY",
)


async def readable(db, acm_db, complaint_id: UUID, user_id: UUID):
    complaint = await service.load_complaint(db, complaint_id)
    await access.require_read_complaint(acm_db, user_id, complaint)
    return complaint


@router.post("", response_model=ComplaintCreated, status_code=status.HTTP_201_CREATED)
async def create_complaint(
    payload: ComplaintCreate,
    response: Response,
    idempotency_key: str | None = Header(default=None, max_length=120),
    user=Depends(perm("crm.complaint.create")),
    db: AsyncSession = Depends(get_db),
    acm_db: AsyncSession = Depends(get_acm_db),
) -> dict:
    created = await service.create_complaint(db, acm_db, payload, user_id_of(user), idempotency_key)
    await db.commit()
    complaint = await service.load_complaint(db, created.complaint.id)
    body = ComplaintResponse.model_validate(complaint).model_dump()
    if created.replayed:
        response.status_code = status.HTTP_200_OK
        routing = {
            "mode": complaint.assignment_mode,
            "assigned_employee_id": complaint.assigned_employee_id,
            "candidates": [],
        }
    else:
        routing = created.routing
    return {**body, "routing": routing}


@router.get("", response_model=Page[ComplaintResponse])
async def list_complaints(
    status_: str | None = Query(default=None, alias="status"),
    phase: str | None = None,
    category_id: UUID | None = None,
    complaint_type: str | None = None,
    customer_id: UUID | None = None,
    sale_id: UUID | None = None,
    product_id: UUID | None = None,
    assigned_employee_id: UUID | None = None,
    unassigned: bool | None = None,
    created_from: datetime | None = None,
    created_to: datetime | None = None,
    search: str | None = Query(default=None, max_length=100),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    user=Depends(_LIST),
    db: AsyncSession = Depends(get_db),
    acm_db: AsyncSession = Depends(get_acm_db),
) -> dict:
    actor = user_id_of(user)
    filters = service.ComplaintFilters(
        status=normalize_code(status_),
        phase=normalize_phase(phase),
        category_id=category_id,
        complaint_type=normalize_code(complaint_type),
        customer_id=customer_id,
        sale_id=sale_id,
        product_id=product_id,
        assigned_employee_id=assigned_employee_id,
        unassigned=unassigned,
        created_from=created_from,
        created_to=created_to,
        search=search,
    )
    see_all = await access.can_see_all_complaints(acm_db, actor)
    rows, total = await service.list_complaints(
        db, filters, scope_user=None if see_all else actor, limit=limit, offset=offset
    )
    return {"items": rows, "total": total, "limit": limit, "offset": offset}


@router.get("/{complaint_id}", response_model=ComplaintResponse)
async def get_complaint(
    complaint_id: UUID,
    user=Depends(_READ),
    db: AsyncSession = Depends(get_db),
    acm_db: AsyncSession = Depends(get_acm_db),
):
    return await readable(db, acm_db, complaint_id, user_id_of(user))


@router.patch("/{complaint_id}", response_model=ComplaintResponse)
async def update_complaint(
    complaint_id: UUID,
    payload: ComplaintUpdate,
    user=Depends(_EDIT),
    db: AsyncSession = Depends(get_db),
    acm_db: AsyncSession = Depends(get_acm_db),
):
    actor = user_id_of(user)
    complaint = await readable(db, acm_db, complaint_id, actor)
    await service.update_complaint(db, acm_db, complaint, payload, actor)
    await db.commit()
    return await service.load_complaint(db, complaint_id)


@router.post("/{complaint_id}/assign")
async def assign_complaint(
    complaint_id: UUID,
    payload: AssignRequest,
    user=Depends(perm("crm.complaint.assign")),
    db: AsyncSession = Depends(get_db),
    acm_db: AsyncSession = Depends(get_acm_db),
) -> dict:
    complaint = await service.load_complaint(db, complaint_id)
    routing = await service.assign_complaint(db, acm_db, complaint, payload, user_id_of(user))
    await db.commit()
    complaint = await service.load_complaint(db, complaint_id)
    return {**ComplaintResponse.model_validate(complaint).model_dump(), "routing": routing}


@router.get("/{complaint_id}/assignments", response_model=list[AssignmentResponse])
async def list_assignments(
    complaint_id: UUID,
    user=Depends(_READ),
    db: AsyncSession = Depends(get_db),
    acm_db: AsyncSession = Depends(get_acm_db),
):
    await readable(db, acm_db, complaint_id, user_id_of(user))
    rows = await db.scalars(
        select(ComplaintAssignment)
        .where(ComplaintAssignment.complaint_id == complaint_id)
        .order_by(ComplaintAssignment.assigned_at, ComplaintAssignment.id)
    )
    return list(rows.all())


@router.get("/{complaint_id}/history", response_model=Page[ComplaintHistoryResponse])
async def complaint_history_route(
    complaint_id: UUID,
    event_type: str | None = None,
    date_from: datetime | None = None,
    date_to: datetime | None = None,
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    user=Depends(_READ),
    db: AsyncSession = Depends(get_db),
    acm_db: AsyncSession = Depends(get_acm_db),
) -> dict:
    await readable(db, acm_db, complaint_id, user_id_of(user))
    rows, total = await complaint_history.list_history(
        db,
        complaint_id,
        event_type=event_type,
        date_from=date_from,
        date_to=date_to,
        limit=limit,
        offset=offset,
    )
    return {"items": rows, "total": total, "limit": limit, "offset": offset}


@router.post("/{complaint_id}/transitions", response_model=ComplaintResponse)
async def transition_complaint(
    complaint_id: UUID,
    payload: TransitionRequest,
    user=Depends(_EDIT),
    db: AsyncSession = Depends(get_db),
    acm_db: AsyncSession = Depends(get_acm_db),
):
    actor = user_id_of(user)
    complaint = await readable(db, acm_db, complaint_id, actor)
    await complaint_lifecycle.transition(
        db,
        acm_db,
        complaint,
        target_phase=payload.target_phase,
        actor_id=actor,
        reason=payload.reason,
        expected_version=payload.expected_version,
        solution_by=payload.solution_by,
    )
    await db.commit()
    return await service.load_complaint(db, complaint_id)


@router.post("/{complaint_id}/feedback", response_model=ComplaintResponse)
async def record_feedback(
    complaint_id: UUID,
    payload: FeedbackCreate,
    user=Depends(_EDIT),
    db: AsyncSession = Depends(get_db),
    acm_db: AsyncSession = Depends(get_acm_db),
):
    """Accepted → the ticket closes; not accepted → back to PROBLEM in a new cycle."""
    actor = user_id_of(user)
    complaint = await readable(db, acm_db, complaint_id, actor)
    await complaint_lifecycle.record_feedback(
        db,
        acm_db,
        complaint,
        response=payload.response,
        rating=payload.rating,
        accepted=payload.resolution_accepted,
        received_at=payload.received_at,
        actor_id=actor,
        expected_version=payload.expected_version,
    )
    await db.commit()
    return await service.load_complaint(db, complaint_id)


@router.get("/{complaint_id}/feedback", response_model=list[FeedbackResponse])
async def list_feedback(
    complaint_id: UUID,
    user=Depends(_READ),
    db: AsyncSession = Depends(get_db),
    acm_db: AsyncSession = Depends(get_acm_db),
):
    await readable(db, acm_db, complaint_id, user_id_of(user))
    rows = await db.scalars(
        select(ComplaintFeedback)
        .where(ComplaintFeedback.complaint_id == complaint_id)
        .order_by(ComplaintFeedback.cycle_no, ComplaintFeedback.created_at)
    )
    return list(rows.all())


@router.post("/{complaint_id}/reopen", response_model=ComplaintResponse)
async def reopen_complaint(
    complaint_id: UUID,
    payload: ReopenRequest,
    user=Depends(perm("crm.complaint.reopen")),
    db: AsyncSession = Depends(get_db),
    acm_db: AsyncSession = Depends(get_acm_db),
):
    actor = user_id_of(user)
    complaint = await readable(db, acm_db, complaint_id, actor)
    await complaint_lifecycle.reopen(
        db,
        complaint,
        actor_id=actor,
        reason=payload.reason,
        expected_version=payload.expected_version,
    )
    await db.commit()
    return await service.load_complaint(db, complaint_id)


async def _attachment(db, complaint_id: UUID, attachment_id: UUID) -> ComplaintAttachment:
    row = await db.get(ComplaintAttachment, attachment_id)
    if row is None or row.complaint_id != complaint_id or row.removed_at is not None:
        raise CRMError(404, "not_found", "Attachment not found.")
    return row


@router.post(
    "/{complaint_id}/attachments",
    response_model=AttachmentResponse,
    status_code=status.HTTP_201_CREATED,
)
async def upload_attachment(
    complaint_id: UUID,
    file: UploadFile = File(...),
    user=Depends(_EDIT),
    db: AsyncSession = Depends(get_db),
    acm_db: AsyncSession = Depends(get_acm_db),
):
    actor = user_id_of(user)
    complaint = await readable(db, acm_db, complaint_id, actor)
    if not await access.can_edit_intake(acm_db, actor, complaint):
        raise forbidden()
    if complaint.status == TicketStatus.CLOSED:
        raise CRMError(409, "complaint_closed", "The complaint is closed.")
    stored = await complaint_files.store(file, complaint_id)
    row = ComplaintAttachment(
        complaint_id=complaint_id,
        stored_name=stored.stored_name,
        filename=stored.filename,
        content_type=stored.content_type,
        size_bytes=stored.size_bytes,
        sha256=stored.sha256,
        uploaded_by=actor,
        uploaded_at=utcnow(),
    )
    db.add(row)
    try:
        await db.flush()
        await complaint_history.record(
            db,
            complaint_id,
            "attachment_added",
            actor,
            changes={"attachment_id": row.id, "filename": row.filename},
        )
        await db.commit()
    except BaseException:
        complaint_files.discard(complaint_id, stored.stored_name)
        raise
    return row


@router.get("/{complaint_id}/attachments", response_model=list[AttachmentResponse])
async def list_attachments(
    complaint_id: UUID,
    user=Depends(_READ),
    db: AsyncSession = Depends(get_db),
    acm_db: AsyncSession = Depends(get_acm_db),
):
    await readable(db, acm_db, complaint_id, user_id_of(user))
    rows = await db.scalars(
        select(ComplaintAttachment)
        .where(
            ComplaintAttachment.complaint_id == complaint_id,
            ComplaintAttachment.removed_at.is_(None),
        )
        .order_by(ComplaintAttachment.uploaded_at, ComplaintAttachment.id)
    )
    return list(rows.all())


@router.get("/{complaint_id}/attachments/{attachment_id}")
async def download_attachment(
    complaint_id: UUID,
    attachment_id: UUID,
    user=Depends(_READ),
    db: AsyncSession = Depends(get_db),
    acm_db: AsyncSession = Depends(get_acm_db),
):
    await readable(db, acm_db, complaint_id, user_id_of(user))
    row = await _attachment(db, complaint_id, attachment_id)
    return complaint_files.download(complaint_id, row.stored_name, row.content_type, row.filename)


@router.delete("/{complaint_id}/attachments/{attachment_id}", status_code=204)
async def remove_attachment(
    complaint_id: UUID,
    attachment_id: UUID,
    user=Depends(_EDIT),
    db: AsyncSession = Depends(get_db),
    acm_db: AsyncSession = Depends(get_acm_db),
) -> Response:
    """Hide the file. The record and the stored file are kept for the audit trail."""
    actor = user_id_of(user)
    complaint = await readable(db, acm_db, complaint_id, actor)
    row = await _attachment(db, complaint_id, attachment_id)
    if complaint.status == TicketStatus.CLOSED:
        raise CRMError(409, "complaint_closed", "The complaint is closed.")
    if not await access.has(acm_db, actor, "crm.complaint.manage.all"):
        # The uploader, and only while they may still edit the ticket.
        if row.uploaded_by != actor or not await access.can_edit_intake(acm_db, actor, complaint):
            raise forbidden()
    row.removed_at = utcnow()
    row.removed_by = actor
    await complaint_history.record(
        db,
        complaint_id,
        "attachment_removed",
        actor,
        changes={"attachment_id": row.id, "filename": row.filename},
    )
    await db.commit()
    return Response(status_code=204)


@reroute_router.post("/reroute-unassigned")
async def reroute_unassigned(
    user=Depends(perm("crm.complaint.assign")),
    db: AsyncSession = Depends(get_db),
    acm_db: AsyncSession = Depends(get_acm_db),
) -> dict:
    result = await service.reroute_unassigned(db, acm_db, user_id_of(user))
    await db.commit()
    return result
