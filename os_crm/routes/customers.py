from datetime import datetime
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, File, Form, Query, Response, UploadFile, status
from sqlalchemy.ext.asyncio import AsyncSession

from os_acm.core.database import get_db as get_acm_db
from os_crm.core.config import settings
from os_crm.core.database import get_db
from os_crm.core.errors import forbidden
from os_crm.model import CustomerDocumentCategory, Origin
from os_crm.routes.deps import get_org_id, perm, user_id_of
from os_crm.schema.common import Page
from os_crm.schema.complaints import ComplaintResponse
from os_crm.schema.customers import (
    CustomerCreate,
    CustomerDocumentResponse,
    CustomerHistoryResponse,
    CustomerInteractionResponse,
    CustomerResponse,
    CustomerUpdate,
)
from os_crm.services import access, complaints, customer_analytics, customer_docs
from os_crm.services import customers as service

router = APIRouter(prefix="/crm/customers", tags=["crm-customers"])

_DOC_UPLOAD = perm(
    ["crm.customer.document.manage", "crm.customer.update", "crm.customer.create"],
    condition="ANY",
)
_DOC_DELETE = perm(
    ["crm.customer.document.manage", "crm.customer.update", "crm.customer.create"],
    condition="ANY",
)


async def _should_mask_pii(acm_db: AsyncSession, user_id: UUID) -> bool:
    if not settings.enforce_customer_pii_masking:
        return False
    can_read_pii = await access.has(acm_db, user_id, "crm.customer.pii.read") or await access.has(
        acm_db, user_id, "crm.customer.update"
    )
    return not can_read_pii


@router.get("", response_model=Page[CustomerResponse])
async def list_customers(
    search: str | None = Query(default=None, max_length=100),
    include_inactive: bool = False,
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    user=Depends(perm(["crm.customer.list", "crm.customer.list.all"], condition="ANY")),
    org_id: UUID = Depends(get_org_id),
    db: AsyncSession = Depends(get_db),
    acm_db: AsyncSession = Depends(get_acm_db),
) -> dict:
    rows, total = await service.search_customers(
        db,
        search,
        org_id=org_id,
        limit=limit,
        offset=offset,
        active_only=not include_inactive,
    )
    mask = await _should_mask_pii(acm_db, user_id_of(user))
    return {
        "items": [service.serialize_customer(r, mask_pii=mask) for r in rows],
        "total": total,
        "limit": limit,
        "offset": offset,
    }


@router.post("", response_model=CustomerResponse, status_code=status.HTTP_201_CREATED)
async def create_customer(
    payload: CustomerCreate,
    user=Depends(perm("crm.customer.create")),
    org_id: UUID = Depends(get_org_id),
    db: AsyncSession = Depends(get_db),
) -> dict:
    customer = await service.create_customer(
        db, payload.model_dump(), user_id_of(user), Origin.CRM, org_id=org_id
    )
    await db.commit()
    await db.refresh(customer)
    return service.serialize_customer(customer, mask_pii=False)


@router.get("/{customer_id}", response_model=CustomerResponse)
async def read_customer(
    customer_id: UUID,
    user=Depends(perm("crm.customer.read")),
    org_id: UUID = Depends(get_org_id),
    db: AsyncSession = Depends(get_db),
    acm_db: AsyncSession = Depends(get_acm_db),
) -> dict:
    customer = await service.get_customer(db, customer_id, org_id=org_id)
    mask = await _should_mask_pii(acm_db, user_id_of(user))
    return service.serialize_customer(customer, mask_pii=mask)


@router.patch("/{customer_id}", response_model=CustomerResponse)
async def update_customer(
    customer_id: UUID,
    payload: CustomerUpdate,
    user=Depends(perm("crm.customer.update")),
    org_id: UUID = Depends(get_org_id),
    db: AsyncSession = Depends(get_db),
) -> dict:
    customer = await service.get_customer(db, customer_id, org_id=org_id)
    await service.update_customer(
        db,
        customer,
        payload.model_dump(exclude_unset=True),
        actor_id=user_id_of(user),
    )
    await db.commit()
    await db.refresh(customer)
    return service.serialize_customer(customer, mask_pii=False)


@router.get("/{customer_id}/history", response_model=Page[CustomerHistoryResponse])
async def customer_history(
    customer_id: UUID,
    event_type: str | None = None,
    date_from: datetime | None = None,
    date_to: datetime | None = None,
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    _user=Depends(perm("crm.customer.read")),
    org_id: UUID = Depends(get_org_id),
    db: AsyncSession = Depends(get_db),
) -> dict:
    rows, total = await service.list_history(
        db,
        customer_id,
        org_id=org_id,
        event_type=event_type,
        date_from=date_from,
        date_to=date_to,
        limit=limit,
        offset=offset,
    )
    return {"items": rows, "total": total, "limit": limit, "offset": offset}


@router.get("/{customer_id}/interactions", response_model=Page[CustomerInteractionResponse])
async def customer_interactions(
    customer_id: UUID,
    kind: Literal["customer", "activity", "inquiry", "complaint", "delivery"] | None = None,
    date_from: datetime | None = None,
    date_to: datetime | None = None,
    order: Literal["desc", "asc"] = "desc",
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    user=Depends(perm("crm.customer.read")),
    org_id: UUID = Depends(get_org_id),
    db: AsyncSession = Depends(get_db),
    acm_db: AsyncSession = Depends(get_acm_db),
) -> dict:
    """Unified chronological timeline of customer activities, inquiries, complaints, deliveries."""
    actor = user_id_of(user)
    see_all_inquiries = await access.has(acm_db, actor, "crm.inquiry.list.all") or await access.has(
        acm_db, actor, "crm.inquiry.manage.all"
    )
    see_all_complaints = await access.can_see_all_complaints(acm_db, actor)
    see_all_docs = await access.can_see_all_documents(acm_db, actor) or see_all_inquiries
    rows, total = await service.list_interactions(
        db,
        customer_id,
        kind=kind,
        date_from=date_from,
        date_to=date_to,
        scope_inquiry_owner=None if see_all_inquiries else actor,
        scope_complaint_user=None if see_all_complaints else actor,
        can_see_all_docs=see_all_docs,
        caller_id=actor,
        org_id=org_id,
        order=order,
        limit=limit,
        offset=offset,
    )
    return {"items": rows, "total": total, "limit": limit, "offset": offset}


@router.post(
    "/{customer_id}/documents",
    response_model=CustomerDocumentResponse,
    status_code=status.HTTP_201_CREATED,
)
async def upload_customer_document(
    customer_id: UUID,
    file: UploadFile = File(...),
    category: str = Form(default=CustomerDocumentCategory.OTHER),
    title: str | None = Form(default=None),
    description: str | None = Form(default=None),
    inquiry_id: UUID | None = Form(default=None),
    order_id: str | None = Form(default=None),
    user=Depends(_DOC_UPLOAD),
    org_id: UUID = Depends(get_org_id),
    db: AsyncSession = Depends(get_db),
):
    await service.get_customer(db, customer_id, org_id=org_id)
    doc = await customer_docs.upload_document(
        db,
        customer_id,
        upload=file,
        category=category,
        title=title,
        description=description,
        inquiry_id=inquiry_id,
        order_id=order_id,
        actor_id=user_id_of(user),
    )
    await db.commit()
    await db.refresh(doc)
    return doc


@router.get("/{customer_id}/documents", response_model=Page[CustomerDocumentResponse])
async def list_customer_documents(
    customer_id: UUID,
    category: str | None = None,
    inquiry_id: UUID | None = None,
    order_id: str | None = None,
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    _user=Depends(perm("crm.customer.read")),
    org_id: UUID = Depends(get_org_id),
    db: AsyncSession = Depends(get_db),
) -> dict:
    await service.get_customer(db, customer_id, org_id=org_id)
    rows, total = await customer_docs.list_documents(
        db,
        customer_id,
        category=category,
        inquiry_id=inquiry_id,
        order_id=order_id,
        limit=limit,
        offset=offset,
    )
    return {"items": rows, "total": total, "limit": limit, "offset": offset}


@router.get("/{customer_id}/documents/{document_id}/download")
async def download_customer_document(
    customer_id: UUID,
    document_id: UUID,
    _user=Depends(perm("crm.customer.read")),
    org_id: UUID = Depends(get_org_id),
    db: AsyncSession = Depends(get_db),
) -> Response:
    await service.get_customer(db, customer_id, org_id=org_id)
    row = await customer_docs.load_document(db, customer_id, document_id)
    return customer_docs.build_download_response(row)


@router.delete("/{customer_id}/documents/{document_id}", status_code=status.HTTP_204_NO_CONTENT)
async def remove_customer_document(
    customer_id: UUID,
    document_id: UUID,
    user=Depends(_DOC_DELETE),
    org_id: UUID = Depends(get_org_id),
    db: AsyncSession = Depends(get_db),
    acm_db: AsyncSession = Depends(get_acm_db),
) -> Response:
    actor = user_id_of(user)
    await service.get_customer(db, customer_id, org_id=org_id)
    row = await customer_docs.load_document(db, customer_id, document_id)
    can_manage = await access.has(
        acm_db, actor, "crm.customer.document.manage"
    ) or await access.has(acm_db, actor, "crm.customer.update")
    if not can_manage and row.uploaded_by != actor:
        raise forbidden()
    await customer_docs.remove_document(db, row, actor_id=actor)
    await db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/{customer_id}/financials")
async def customer_financials(
    customer_id: UUID,
    user=Depends(perm("crm.customer.read")),
    org_id: UUID = Depends(get_org_id),
    db: AsyncSession = Depends(get_db),
    acm_db: AsyncSession = Depends(get_acm_db),
) -> dict:
    """Financial summary and deal/order/quotation/invoice ledger for one customer."""
    actor = user_id_of(user)
    see_all_inquiries = await access.has(acm_db, actor, "crm.inquiry.list.all") or await access.has(
        acm_db, actor, "crm.inquiry.manage.all"
    )
    see_all_docs = await access.can_see_all_documents(acm_db, actor) or see_all_inquiries
    return await customer_analytics.build_customer_financials(
        db,
        customer_id,
        org_id=org_id,
        scope_inquiry_owner=None if see_all_inquiries else actor,
        can_see_all_docs=see_all_docs,
        caller_id=actor,
    )


@router.get("/{customer_id}/analytics")
async def customer_analytics_route(
    customer_id: UUID,
    churn_days: int = Query(default=90, ge=1, le=3650),
    user=Depends(perm("crm.customer.read")),
    org_id: UUID = Depends(get_org_id),
    db: AsyncSession = Depends(get_db),
    acm_db: AsyncSession = Depends(get_acm_db),
) -> dict:
    """Per-customer conversion rate, churn status, complaint ratings, and lifetime value."""
    actor = user_id_of(user)
    see_all_inquiries = await access.has(acm_db, actor, "crm.inquiry.list.all") or await access.has(
        acm_db, actor, "crm.inquiry.manage.all"
    )
    see_all_complaints = await access.can_see_all_complaints(acm_db, actor)
    see_all_docs = await access.can_see_all_documents(acm_db, actor) or see_all_inquiries
    return await customer_analytics.build_customer_analytics(
        db,
        customer_id,
        org_id=org_id,
        churn_days=churn_days,
        scope_inquiry_owner=None if see_all_inquiries else actor,
        scope_complaint_user=None if see_all_complaints else actor,
        can_see_all_docs=see_all_docs,
        caller_id=actor,
    )


@router.get("/{customer_id}/complaints", response_model=Page[ComplaintResponse])
async def customer_complaints(
    customer_id: UUID,
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    user=Depends(perm("crm.complaint.read")),
    org_id: UUID = Depends(get_org_id),
    db: AsyncSession = Depends(get_db),
    acm_db: AsyncSession = Depends(get_acm_db),
) -> dict:
    """Every complaint of the customer the caller may see, closed ones included."""
    await service.get_customer(db, customer_id, org_id=org_id)
    actor = user_id_of(user)
    see_all = await access.can_see_all_complaints(acm_db, actor)
    rows, total = await complaints.list_complaints(
        db,
        complaints.ComplaintFilters(customer_id=customer_id),
        scope_user=None if see_all else actor,
        limit=limit,
        offset=offset,
    )
    return {"items": rows, "total": total, "limit": limit, "offset": offset}
