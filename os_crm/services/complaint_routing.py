"""Complaint routing (spec §8).

Callers hold the routing lock (``complaint_config.lock_routing``) for the whole transaction, so
the counts read here cannot change underneath a decision.
"""

from dataclasses import asdict, dataclass
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from os_crm.model import (
    AssignmentMode,
    Complaint,
    ComplaintAssignment,
    ComplaintHandler,
    TicketStatus,
)
from os_crm.services import complaint_history
from os_crm.services.complaint_config import eligible_handlers
from os_crm.services.history import utcnow


@dataclass
class Candidate:
    user_id: UUID
    open_count: int
    resolved_count: int
    sequence: int

    def snapshot(self) -> dict:
        data = asdict(self)
        data["user_id"] = str(self.user_id)
        return data


async def rank(db: AsyncSession, acm_db: AsyncSession, category_id) -> list[Candidate]:
    """Eligible handlers ordered by open ASC, resolved-in-category DESC, sequence ASC."""
    eligible = await eligible_handlers(db, acm_db, category_id)
    if not eligible:
        return []
    open_counts = dict(
        (
            await db.execute(
                select(Complaint.assigned_employee_id, func.count(Complaint.id))
                .where(
                    Complaint.status == TicketStatus.OPEN,
                    Complaint.assigned_employee_id.in_(eligible),
                )
                .group_by(Complaint.assigned_employee_id)
            )
        ).all()
    )
    # Credit = currently closed tickets of this category whose accepted solution was theirs.
    # A reopened ticket has no credit until it closes again; each ticket counts once.
    resolved = dict(
        (
            await db.execute(
                select(Complaint.credited_employee_id, func.count(func.distinct(Complaint.id)))
                .where(
                    Complaint.status == TicketStatus.CLOSED,
                    Complaint.category_id == category_id,
                    Complaint.credited_employee_id.in_(eligible),
                )
                .group_by(Complaint.credited_employee_id)
            )
        ).all()
    )
    sequences = dict(
        (
            await db.execute(
                select(ComplaintHandler.user_id, ComplaintHandler.assignment_sequence).where(
                    ComplaintHandler.user_id.in_(eligible)
                )
            )
        ).all()
    )
    candidates = [
        Candidate(uid, open_counts.get(uid, 0), resolved.get(uid, 0), sequences[uid])
        for uid in eligible
    ]
    candidates.sort(key=lambda c: (c.open_count, -c.resolved_count, c.sequence))
    return candidates


async def _end_active(db: AsyncSession, complaint_id: UUID) -> ComplaintAssignment | None:
    active = await db.scalar(
        select(ComplaintAssignment).where(
            ComplaintAssignment.complaint_id == complaint_id,
            ComplaintAssignment.ended_at.is_(None),
        )
    )
    if active is not None:
        active.ended_at = utcnow()
        await db.flush()
    return active


async def assign(
    db: AsyncSession,
    complaint: Complaint,
    *,
    employee_id: UUID,
    mode: str,
    actor_id: UUID | None,
    reason: str | None,
    ranking: list[Candidate] | None = None,
) -> ComplaintAssignment:
    previous = complaint.assigned_employee_id
    await _end_active(db, complaint.id)
    now = utcnow()
    row = ComplaintAssignment(
        complaint_id=complaint.id,
        employee_id=employee_id,
        mode=mode,
        assigned_by=actor_id,
        assigned_at=now,
        reason=reason,
        ranking=[c.snapshot() for c in ranking] if ranking is not None else None,
    )
    db.add(row)
    complaint.assigned_employee_id = employee_id
    complaint.assignment_mode = mode
    complaint.assigned_at = now
    await db.flush()
    await complaint_history.record(
        db,
        complaint.id,
        "reassigned" if previous is not None else "assigned",
        actor_id,
        changes={"from": previous, "to": employee_id, "mode": mode},
        reason=reason,
    )
    return row


async def unassign(
    db: AsyncSession, complaint: Complaint, actor_id: UUID | None, reason: str | None
) -> None:
    previous = complaint.assigned_employee_id
    await _end_active(db, complaint.id)
    complaint.assigned_employee_id = None
    complaint.assignment_mode = AssignmentMode.UNASSIGNED
    complaint.assigned_at = None
    await db.flush()
    if previous is not None:
        await complaint_history.record(
            db, complaint.id, "unassigned", actor_id, changes={"from": previous}, reason=reason
        )


async def auto_route(
    db: AsyncSession, acm_db: AsyncSession, complaint: Complaint, actor_id: UUID | None
) -> list[Candidate]:
    """Assign the top candidate, or leave the ticket unassigned. Returns the ranking."""
    ranking = await rank(db, acm_db, complaint.category_id)
    if ranking:
        await assign(
            db,
            complaint,
            employee_id=ranking[0].user_id,
            mode=AssignmentMode.AUTO,
            actor_id=actor_id,
            reason=None,
            ranking=ranking,
        )
    else:
        await unassign(db, complaint, actor_id, "no eligible handler")
    return ranking
