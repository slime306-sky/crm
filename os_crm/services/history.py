from contextvars import ContextVar
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from os_crm.model import HistoryEvent

# Client clocks may run a little ahead; times up to this far in the future count as "now".
CLOCK_SKEW = timedelta(minutes=5)

# The current request's X-Request-ID, set by the app middleware; history rows carry it.
request_id_var: ContextVar[str | None] = ContextVar("crm_request_id", default=None)


def utcnow() -> datetime:
    return datetime.now(UTC)


def as_utc(value: datetime) -> datetime:
    """SQLite returns naive datetimes; treat them as UTC."""
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def jsonable(value: Any) -> Any:
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, (UUID, Decimal)):
        return str(value)
    if isinstance(value, dict):
        return {str(key): jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [jsonable(item) for item in value]
    return value


async def record(
    db: AsyncSession,
    inquiry_id: UUID,
    event_type: str,
    actor_id: UUID | None,
    *,
    changes: dict[str, Any] | None = None,
    reason: str | None = None,
    ref_id: UUID | None = None,
    occurred_at: datetime | None = None,
) -> HistoryEvent:
    event = HistoryEvent(
        inquiry_id=inquiry_id,
        event_type=event_type,
        actor_id=actor_id,
        occurred_at=occurred_at or utcnow(),
        reason=reason,
        changes=jsonable(changes) if changes is not None else None,
        ref_id=ref_id,
    )
    db.add(event)
    await db.flush()
    return event


async def list_history(
    db: AsyncSession,
    inquiry_id: UUID,
    *,
    event_type: str | None = None,
    date_from: datetime | None = None,
    date_to: datetime | None = None,
    limit: int = 50,
    offset: int = 0,
) -> tuple[list[HistoryEvent], int]:
    query = select(HistoryEvent).where(HistoryEvent.inquiry_id == inquiry_id)
    if event_type:
        query = query.where(HistoryEvent.event_type == event_type)
    if date_from:
        query = query.where(HistoryEvent.occurred_at >= date_from)
    if date_to:
        query = query.where(HistoryEvent.occurred_at <= date_to)
    total = await db.scalar(select(func.count()).select_from(query.subquery()))
    rows = await db.scalars(
        query.order_by(HistoryEvent.occurred_at.asc(), HistoryEvent.ingested_at.asc())
        .limit(limit)
        .offset(offset)
    )
    return list(rows.all()), int(total or 0)
