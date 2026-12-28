"""Unified parameterized CRM history endpoint."""

from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from os_acm.core.database import get_db as get_acm_db
from os_crm.core.database import get_db
from os_crm.routes.deps import get_org_id, perm, user_id_of
from os_crm.schema.common import Page
from os_crm.services import access, unified_history

router = APIRouter(prefix="/crm/history", tags=["crm-history"])

_HISTORY_READ = perm(
    [
        "crm.history.read",
        "crm.report.read",
        "crm.report.read.all",
        "crm.inquiry.list.all",
    ],
    condition="ANY",
)


class UnifiedHistoryItem(BaseModel):
    id: UUID
    entity_type: str
    entity_id: UUID
    customer_id: UUID
    event_type: str
    actor_id: UUID | None = None
    occurred_at: datetime
    reason: str | None = None
    changes: dict[str, Any] | None = None
    ref_id: UUID | None = None


@router.get("", response_model=Page[UnifiedHistoryItem])
async def search_unified_history(
    entity_type: Literal["customer", "inquiry", "complaint", "document"] | None = None,
    customer_id: UUID | None = None,
    inquiry_id: UUID | None = None,
    complaint_id: UUID | None = None,
    document_id: UUID | None = None,
    actor_id: UUID | None = None,
    event_type: str | None = None,
    date_from: datetime | None = None,
    date_to: datetime | None = None,
    order: Literal["desc", "asc"] = "desc",
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    user=Depends(_HISTORY_READ),
    org_id: UUID = Depends(get_org_id),
    db: AsyncSession = Depends(get_db),
    acm_db: AsyncSession = Depends(get_acm_db),
) -> dict:
    actor = user_id_of(user)
    see_all_inq = await access.has(acm_db, actor, "crm.inquiry.list.all") or await access.has(
        acm_db, actor, "crm.report.read.all"
    )
    see_all_comp = await access.can_see_all_complaints(acm_db, actor) or await access.has(
        acm_db, actor, "crm.complaint.report.all"
    )
    see_all_docs = await access.can_see_all_documents(acm_db, actor) or see_all_inq
    rows, total = await unified_history.search_history(
        db,
        org_id=org_id,
        entity_type=entity_type,
        customer_id=customer_id,
        inquiry_id=inquiry_id,
        complaint_id=complaint_id,
        document_id=document_id,
        actor_id=actor_id,
        event_type=event_type,
        date_from=date_from,
        date_to=date_to,
        scope_inquiry_owner=None if see_all_inq else actor,
        scope_complaint_user=None if see_all_comp else actor,
        can_see_all_docs=see_all_docs,
        caller_id=actor,
        order=order,
        limit=limit,
        offset=offset,
    )
    return {"items": rows, "total": total, "limit": limit, "offset": offset}
