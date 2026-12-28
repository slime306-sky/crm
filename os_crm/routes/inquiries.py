from datetime import datetime
from decimal import Decimal
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from os_acm.core.database import get_db as get_acm_db
from os_crm.core.database import get_db
from os_crm.core.errors import CRMError
from os_crm.model import Activity, DocumentType, Inquiry, Origin
from os_crm.normalize import normalize_code, normalize_outcome, normalize_stage
from os_crm.routes.deps import get_org_id, perm, user_id_of
from os_crm.routes.documents import _command_response, _document_response
from os_crm.schema.activities import ActivityCreate, ActivityResponse, ActivityVoid
from os_crm.schema.common import Page
from os_crm.schema.documents import CommandResponse, DocumentOut, QuotationDraftCreate
from os_crm.schema.inquiries import (
    HistoryResponse,
    InquiryCreate,
    InquiryResponse,
    InquiryUpdate,
)
from os_crm.schema.transitions import (
    Reopen,
    TransitionCreate,
    TransitionResponse,
)
from os_crm.schema.workflows import LeadAutoRouteResult
from os_crm.services import (
    access,
    activities,
    customers,
    doc_lifecycle,
    history,
    inquiries,
    lead_routing,
    stage_access,
    transitions,
)
from os_crm.services.inquiries import InquiryFilters

router = APIRouter(prefix="/crm/inquiries", tags=["crm-inquiries"])

_READ = perm(["crm.inquiry.read", "crm.inquiry.list", "crm.inquiry.list.all"], condition="ANY")


async def _readable(db, acm_db, inquiry_id: UUID, user_id: UUID) -> Inquiry:
    inquiry = await inquiries.load_inquiry(db, inquiry_id)
    await access.require_read_inquiry(acm_db, user_id, inquiry)
    return inquiry


async def _actable(db, acm_db, inquiry_id: UUID, user_id: UUID) -> Inquiry:
    inquiry = await inquiries.load_inquiry(db, inquiry_id, for_update=True)
    await access.require_act_on_inquiry(acm_db, user_id, inquiry)
    return inquiry


@router.post("", response_model=InquiryResponse, status_code=status.HTTP_201_CREATED)
async def create_inquiry(
    payload: InquiryCreate,
    user=Depends(perm("crm.inquiry.create")),
    org_id: UUID = Depends(get_org_id),
    db: AsyncSession = Depends(get_db),
    acm_db: AsyncSession = Depends(get_acm_db),
) -> Inquiry:
    actor = user_id_of(user)
    if payload.owner_id is not None and payload.owner_id != actor:
        await access.require(acm_db, actor, "crm.inquiry.manage.all")
    if payload.customer is not None:
        await access.require(acm_db, actor, "crm.customer.create")
        customer = await customers.create_customer(
            db, payload.customer.model_dump(), actor, Origin.CRM, org_id=org_id
        )
    else:
        customer = await customers.get_customer(db, payload.customer_id, org_id=org_id)
        if not customer.is_active:
            raise CRMError(422, "validation", "Customer is inactive.")

    routing_decision = None
    if payload.owner_id is not None:
        owner = payload.owner_id
    else:
        routing_decision = await lead_routing.resolve_owner(
            db,
            site_city=payload.site_city or customer.city,
            site_state=payload.site_state or customer.state,
            source_code=payload.source_code,
            application_type_code=payload.application_type_code,
            product_ids=[line.product_id for line in payload.products],
        )
        owner = routing_decision.owner_id if routing_decision is not None else actor

    inquiry = await inquiries.create_inquiry(
        db,
        customer_id=customer.id,
        owner_id=owner,
        origin=Origin.CRM,
        actor_id=actor,
        data=payload.model_dump(
            exclude={"customer", "customer_id", "owner_id", "products"}, exclude_none=True
        ),
        products=[line.model_dump() for line in payload.products],
    )
    if routing_decision is not None:
        await history.record(
            db,
            inquiry.id,
            "lead_routed",
            actor,
            changes={
                "rule_id": routing_decision.rule_id,
                "rule_name": routing_decision.rule_name,
                "owner_id": {"before": actor, "after": routing_decision.owner_id},
                "candidates": routing_decision.candidates,
            },
            ref_id=routing_decision.rule_id,
        )
    await db.commit()
    return await inquiries.load_inquiry(db, inquiry.id)


@router.get("", response_model=Page[InquiryResponse])
async def list_inquiries(
    stage: str | None = None,
    outcome: str | None = None,
    owner_id: UUID | None = None,
    customer_id: UUID | None = None,
    site_city: str | None = None,
    site_state: str | None = None,
    application_type_code: str | None = None,
    source_code: str | None = None,
    product_id: UUID | None = None,
    amount_min: Decimal | None = None,
    amount_max: Decimal | None = None,
    created_from: datetime | None = None,
    created_to: datetime | None = None,
    search: str | None = Query(default=None, max_length=100),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    user=Depends(perm(["crm.inquiry.list", "crm.inquiry.list.all"], condition="ANY")),
    db: AsyncSession = Depends(get_db),
    acm_db: AsyncSession = Depends(get_acm_db),
) -> dict:
    actor = user_id_of(user)
    see_all = await access.has(acm_db, actor, "crm.inquiry.list.all")
    filters = InquiryFilters(
        stage=normalize_stage(stage),
        outcome=normalize_outcome(outcome),
        owner_id=owner_id,
        customer_id=customer_id,
        site_city=site_city,
        site_state=site_state,
        application_type_code=normalize_code(application_type_code),
        source_code=normalize_code(source_code),
        product_id=product_id,
        amount_min=amount_min,
        amount_max=amount_max,
        created_from=created_from,
        created_to=created_to,
        search=search,
    )
    rows, total = await inquiries.list_inquiries(
        db, filters, scope_owner_id=None if see_all else actor, limit=limit, offset=offset
    )
    return {"items": rows, "total": total, "limit": limit, "offset": offset}


@router.get("/{inquiry_id}", response_model=InquiryResponse)
async def read_inquiry(
    inquiry_id: UUID,
    user=Depends(_READ),
    db: AsyncSession = Depends(get_db),
    acm_db: AsyncSession = Depends(get_acm_db),
) -> Inquiry:
    return await _readable(db, acm_db, inquiry_id, user_id_of(user))


@router.patch("/{inquiry_id}", response_model=InquiryResponse)
async def update_inquiry(
    inquiry_id: UUID,
    payload: InquiryUpdate,
    user=Depends(perm("crm.inquiry.update")),
    db: AsyncSession = Depends(get_db),
    acm_db: AsyncSession = Depends(get_acm_db),
) -> Inquiry:
    actor = user_id_of(user)
    inquiry = await _actable(db, acm_db, inquiry_id, actor)
    changes = payload.model_dump(exclude_unset=True, exclude={"expected_version", "products"})
    if "owner_id" in changes:
        if changes["owner_id"] is None:
            raise CRMError(422, "validation", "owner_id cannot be empty.")
        await access.require(acm_db, actor, "crm.inquiry.manage.all")
    products = (
        [line.model_dump() for line in payload.products] if payload.products is not None else None
    )
    changing_fields = set(changes.keys()) | ({"products"} if products is not None else set())
    await stage_access.require_stage_edit(db, acm_db, inquiry, actor, changing_fields)
    await inquiries.update_inquiry(
        db,
        inquiry,
        changes,
        expected_version=payload.expected_version,
        actor_id=actor,
        products=products,
    )
    await db.commit()
    return await inquiries.load_inquiry(db, inquiry_id)


# --- activities ---------------------------------------------------------------------------


@router.get("/{inquiry_id}/activities", response_model=list[ActivityResponse])
async def list_activities(
    inquiry_id: UUID,
    include_inactive: bool = True,
    user=Depends(_READ),
    db: AsyncSession = Depends(get_db),
    acm_db: AsyncSession = Depends(get_acm_db),
) -> list[Activity]:
    await _readable(db, acm_db, inquiry_id, user_id_of(user))
    return await activities.list_activities(db, inquiry_id, include_inactive=include_inactive)


@router.post(
    "/{inquiry_id}/activities",
    response_model=ActivityResponse,
    status_code=status.HTTP_201_CREATED,
)
async def add_activity(
    inquiry_id: UUID,
    payload: ActivityCreate,
    user=Depends(perm("crm.activity.create")),
    db: AsyncSession = Depends(get_db),
    acm_db: AsyncSession = Depends(get_acm_db),
) -> Activity:
    actor = user_id_of(user)
    inquiry = await _actable(db, acm_db, inquiry_id, actor)
    activity = await activities.add_activity(
        db, inquiry, payload.model_dump(), reporter_id=actor, origin=Origin.CRM
    )
    await db.commit()
    await db.refresh(activity)
    return activity


@router.post("/{inquiry_id}/activities/{activity_id}/void", response_model=ActivityResponse)
async def void_activity(
    inquiry_id: UUID,
    activity_id: UUID,
    payload: ActivityVoid,
    user=Depends(perm("crm.activity.void")),
    db: AsyncSession = Depends(get_db),
    acm_db: AsyncSession = Depends(get_acm_db),
) -> Activity:
    actor = user_id_of(user)
    inquiry = await _actable(db, acm_db, inquiry_id, actor)
    activity = await activities.load_activity(db, inquiry_id, activity_id)
    await activities.void_activity(db, inquiry, activity, actor_id=actor, reason=payload.reason)
    await db.commit()
    await db.refresh(activity)
    return activity


# --- quotations ---------------------------------------------------------------------------


@router.get("/{inquiry_id}/quotations", response_model=list[DocumentOut])
async def list_quotations(
    inquiry_id: UUID,
    user=Depends(_READ),
    org_id: UUID = Depends(get_org_id),
    db: AsyncSession = Depends(get_db),
    acm_db: AsyncSession = Depends(get_acm_db),
) -> list[dict]:
    await _readable(db, acm_db, inquiry_id, user_id_of(user))
    docs, _total = await doc_lifecycle.list_documents(
        db,
        org_id,
        doc_lifecycle.DocumentFilters(doc_type=DocumentType.QUOTATION, inquiry_id=inquiry_id),
        limit=200,
        offset=0,
    )
    return [_document_response(doc) for doc in docs]


@router.post(
    "/{inquiry_id}/quotations",
    response_model=CommandResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_quotation(
    inquiry_id: UUID,
    payload: QuotationDraftCreate,
    response: Response,
    user=Depends(perm("crm.quotation.manage")),
    org_id: UUID = Depends(get_org_id),
    db: AsyncSession = Depends(get_db),
    acm_db: AsyncSession = Depends(get_acm_db),
) -> dict:
    actor = user_id_of(user)
    inquiry = await _actable(db, acm_db, inquiry_id, actor)
    doc, rev = await doc_lifecycle.create_quotation(
        db,
        inquiry,
        lines=[line.model_dump() for line in payload.lines] if payload.lines is not None else None,
        currency=payload.currency,
        document_discount_amount=payload.document_discount_amount,
        valid_until=payload.valid_until,
        payment_terms=payload.payment_terms,
        notes=payload.notes,
        user_document_name=payload.user_document_name,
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

    job_status = "PREVIEW_READY"
    if payload.auto_submit:
        rev, ready = await doc_lifecycle.submit_revision(
            db, rev.id, expected_version=rev.row_version, actor_id=actor, org_id=org_id
        )
        await db.commit()
        if ready:
            rev, finalized = await doc_lifecycle.finalize_revision(
                db, rev.id, org_id=org_id, actor_id=actor
            )
            await db.commit()
            job_status = "FINALIZED" if finalized else "FINALIZATION_FAILED"
            if not finalized:
                response.status_code = status.HTTP_202_ACCEPTED
        else:
            job_status = "PENDING_APPROVAL"
            response.status_code = status.HTTP_202_ACCEPTED

    rev = await doc_lifecycle.load_revision(db, rev.id, org_id)
    return _command_response(rev.document, rev, job_status=job_status)


# --- lifecycle ----------------------------------------------------------------------------


@router.get("/{inquiry_id}/requirements")
async def transition_requirements(
    inquiry_id: UUID,
    user=Depends(_READ),
    db: AsyncSession = Depends(get_db),
    acm_db: AsyncSession = Depends(get_acm_db),
) -> dict:
    inquiry = await _readable(db, acm_db, inquiry_id, user_id_of(user))
    return await transitions.requirements(db, inquiry)


@router.post("/{inquiry_id}/transitions", response_model=TransitionResponse)
async def request_transition(
    inquiry_id: UUID,
    payload: TransitionCreate,
    response: Response,
    user=Depends(perm("crm.inquiry.transition")),
    org_id: UUID = Depends(get_org_id),
    db: AsyncSession = Depends(get_db),
    acm_db: AsyncSession = Depends(get_acm_db),
):
    """200 = applied, 202 = waiting for reviewer approval or quotation approval/send."""
    result = await transitions.request_transition(
        db,
        acm_db,
        inquiry_id,
        actor_id=user_id_of(user),
        target_stage=payload.target_stage,
        target_outcome=payload.target_outcome,
        evidence=payload.evidence,
        reason=payload.reason,
        expected_version=payload.expected_version,
        org_id=org_id,
    )
    await db.commit()  # rejected requests are recorded too
    if result.error is not None:
        raise result.error
    response.status_code = status.HTTP_200_OK if result.applied else status.HTTP_202_ACCEPTED
    return result.request


@router.post("/{inquiry_id}/reopen", response_model=InquiryResponse)
async def reopen_inquiry(
    inquiry_id: UUID,
    payload: Reopen,
    user=Depends(perm("crm.inquiry.reopen")),
    db: AsyncSession = Depends(get_db),
) -> Inquiry:
    await transitions.reopen(
        db,
        inquiry_id,
        actor_id=user_id_of(user),
        target_stage=payload.target_stage,
        reason=payload.reason,
        expected_version=payload.expected_version,
    )
    await db.commit()
    return await inquiries.load_inquiry(db, inquiry_id)


@router.post("/{inquiry_id}/auto-route", response_model=LeadAutoRouteResult)
async def auto_route_inquiry(
    inquiry_id: UUID,
    user=Depends(perm(["crm.workflow.manage", "crm.inquiry.manage.all"], condition="ANY")),
    db: AsyncSession = Depends(get_db),
) -> dict:
    inquiry = await inquiries.load_inquiry(db, inquiry_id, for_update=True)
    result = await lead_routing.auto_route_inquiry(db, inquiry, actor_id=user_id_of(user))
    await db.commit()
    return result


@router.get("/{inquiry_id}/history", response_model=Page[HistoryResponse])
async def inquiry_history(
    inquiry_id: UUID,
    event_type: str | None = None,
    date_from: datetime | None = None,
    date_to: datetime | None = None,
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    user=Depends(_READ),
    db: AsyncSession = Depends(get_db),
    acm_db: AsyncSession = Depends(get_acm_db),
) -> dict:
    await _readable(db, acm_db, inquiry_id, user_id_of(user))
    rows, total = await history.list_history(
        db,
        inquiry_id,
        event_type=event_type,
        date_from=date_from,
        date_to=date_to,
        limit=limit,
        offset=offset,
    )
    return {"items": rows, "total": total, "limit": limit, "offset": offset}
