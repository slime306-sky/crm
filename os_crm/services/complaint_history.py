"""Append-only complaint history."""

from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from os_crm.model import ComplaintHistory
from os_crm.services.history import jsonable, request_id_var, utcnow


async def record(
    db: AsyncSession,
    complaint_id: UUID,
    event_type: str,
    actor_id: UUID | None,
    *,
    changes: dict[str, Any] | None = None,
    reason: str | None = None,
    correlation_id: str | None = None,
) -> ComplaintHistory:
    event = ComplaintHistory(
        complaint_id=complaint_id,
        event_type=event_type,
        actor_id=actor_id,
        occurred_at=utcnow(),
        changes=jsonable(changes) if changes is not None else None,
        reason=reason,
        correlation_id=correlation_id or request_id_var.get(),
    )
    db.add(event)
    await db.flush()
    return event


async def list_history(
    db: AsyncSession,
    complaint_id: UUID,
    *,
    event_type: str | None = None,
    date_from: datetime | None = None,
    date_to: datetime | None = None,
    limit: int = 50,
    offset: int = 0,
) -> tuple[list[ComplaintHistory], int]:
    query = select(ComplaintHistory).where(ComplaintHistory.complaint_id == complaint_id)
    if event_type:
        query = query.where(ComplaintHistory.event_type == event_type)
    if date_from:
        query = query.where(ComplaintHistory.occurred_at >= date_from)
    if date_to:
        query = query.where(ComplaintHistory.occurred_at <= date_to)
    total = await db.scalar(select(func.count()).select_from(query.subquery()))
    rows = await db.scalars(
        query.order_by(ComplaintHistory.occurred_at, ComplaintHistory.id)
        .limit(limit)
        .offset(offset)
    )
    return list(rows.all()), int(total or 0)
