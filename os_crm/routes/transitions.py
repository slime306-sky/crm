from uuid import UUID

from fastapi import APIRouter, Depends, Query
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from os_acm.core.database import get_db as get_acm_db
from os_crm.core.database import get_db
from os_crm.model import TransitionRequest
from os_crm.normalize import normalize_code
from os_crm.routes.deps import perm, user_id_of
from os_crm.schema.transitions import Decision, TransitionResponse
from os_crm.services import transitions

router = APIRouter(prefix="/crm/transitions", tags=["crm-transitions"])


@router.get("", response_model=list[TransitionResponse])
async def review_queue(
    status: str = Query(default="PENDING"),
    inquiry_id: UUID | None = None,
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    _user=Depends(perm("crm.inquiry.review")),
    db: AsyncSession = Depends(get_db),
) -> list[TransitionRequest]:
    query = select(TransitionRequest).where(TransitionRequest.status == normalize_code(status))
    if inquiry_id is not None:
        query = query.where(TransitionRequest.inquiry_id == inquiry_id)
    rows = await db.scalars(
        query.order_by(TransitionRequest.requested_at.asc()).limit(limit).offset(offset)
    )
    return list(rows.all())


@router.post("/{request_id}/decision", response_model=TransitionResponse)
async def decide(
    request_id: UUID,
    payload: Decision,
    user=Depends(perm("crm.inquiry.review")),
    db: AsyncSession = Depends(get_db),
    acm_db: AsyncSession = Depends(get_acm_db),
) -> TransitionRequest:
    result = await transitions.decide(
        db,
        acm_db,
        request_id,
        approve=payload.decision == "approve",
        reason=payload.reason,
        actor_id=user_id_of(user),
    )
    await db.commit()  # stale/rejected outcomes are recorded too
    if result.error is not None:
        raise result.error
    return result.request
