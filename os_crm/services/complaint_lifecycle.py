"""Complaint phases, the feedback closure gate, loops back to Problem and reopen (spec §7)."""

from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from os_crm.core.errors import CRMError
from os_crm.model import (
    Complaint,
    ComplaintCategory,
    ComplaintFeedback,
    ComplaintType,
    FeedbackStatus,
    Inquiry,
    Phase,
    TicketStatus,
)
from os_crm.services import access, complaint_history
from os_crm.services.complaint_config import is_eligible, lock_routing
from os_crm.services.complaints import ensure_version
from os_crm.services.history import CLOCK_SKEW, as_utc, utcnow

_FORWARD = {
    Phase.CREATE: Phase.PROBLEM,
    Phase.PROBLEM: Phase.SOLUTION,
    Phase.SOLUTION: Phase.FEEDBACK,
}
_BACK = {(Phase.SOLUTION, Phase.PROBLEM), (Phase.FEEDBACK, Phase.PROBLEM)}
_SOLUTION_FIELDS = (
    "solution_details",
    "solution_by",
    "solution_at",
    "resolution_communicated_at",
    "feedback_status",
)


def _filled(value) -> bool:
    return value is not None and (not isinstance(value, str) or bool(value.strip()))


def _closed_error() -> CRMError:
    return CRMError(409, "complaint_closed", "The complaint is closed.")


async def _missing(db: AsyncSession, c: Complaint, target: str) -> list[str]:
    # An unassigned ticket cannot move forward in any phase (spec §8).
    missing: list[str] = ["owner"] if c.assigned_employee_id is None else []
    if target == Phase.PROBLEM and c.phase == Phase.CREATE:
        category = await db.get(ComplaintCategory, c.category_id)
        if c.sale_id is None:
            if category.requires_sale:
                missing.append("sale")
        else:
            sale = await db.get(Inquiry, c.sale_id)
            if sale is None or sale.outcome != "CFM":
                missing.append("sale_confirmed")
        if category.complaint_type == ComplaintType.PRODUCT:
            if c.product_id is None:
                missing.append("product")
            if c.sale_id is not None and c.sale_line_id is None:
                missing.append("sale_line")
    elif target == Phase.SOLUTION:
        for field in ("problem_notes", "root_cause"):
            if not _filled(getattr(c, field)):
                missing.append(field)
    elif target == Phase.FEEDBACK:
        for field in ("solution_details", "resolution_communicated_at"):
            if not _filled(getattr(c, field)):
                missing.append(field)
    return missing


def _previous_solution(c: Complaint) -> dict:
    return {field: getattr(c, field) for field in _SOLUTION_FIELDS}


def _start_new_cycle(c: Complaint) -> None:
    c.cycle_no += 1
    for field in _SOLUTION_FIELDS:
        setattr(c, field, None)


async def transition(
    db: AsyncSession,
    acm_db: AsyncSession,
    c: Complaint,
    *,
    target_phase: str,
    actor_id: UUID,
    reason: str | None,
    expected_version: int,
    solution_by: UUID | None = None,
) -> None:
    if c.status == TicketStatus.CLOSED:
        raise _closed_error()
    await access.require_work_complaint(acm_db, actor_id, c)
    ensure_version(c, expected_version)
    forward = _FORWARD.get(c.phase) == target_phase
    back = (c.phase, target_phase) in _BACK
    if not (forward or back):
        raise CRMError(422, "edge_not_allowed", f"{c.phase} → {target_phase} is not allowed.")

    missing = (
        (await _missing(db, c, target_phase))
        if forward
        else ([] if _filled(reason) else ["reason"])
    )
    if missing:
        raise CRMError(
            422,
            "transition_incomplete",
            "Required tasks or evidence are missing.",
            missing_tasks=missing,
        )

    changes: dict = {"from": c.phase, "to": target_phase}
    if forward and target_phase == Phase.FEEDBACK:
        by = solution_by or actor_id
        if (
            solution_by is not None
            and solution_by != c.assigned_employee_id
            and not (await is_eligible(db, acm_db, c.category_id, solution_by))
        ):
            raise CRMError(422, "invalid_assignee", "solution_by cannot handle this category.")
        c.solution_by = by
        c.solution_at = utcnow()
        c.feedback_status = FeedbackStatus.PENDING
        changes["solution_by"] = by
    if back and c.phase == Phase.FEEDBACK:
        changes["previous_solution"] = _previous_solution(c)
        _start_new_cycle(c)
        changes["cycle_no"] = c.cycle_no
    c.phase = target_phase
    await db.flush()
    await complaint_history.record(
        db, c.id, "phase_changed", actor_id, changes=changes, reason=reason
    )


async def record_feedback(
    db: AsyncSession,
    acm_db: AsyncSession,
    c: Complaint,
    *,
    response: str,
    rating: int | None,
    accepted: bool,
    received_at,
    actor_id: UUID,
    expected_version: int,
) -> ComplaintFeedback:
    if c.status == TicketStatus.CLOSED:
        raise _closed_error()
    await access.require_work_complaint(acm_db, actor_id, c)
    ensure_version(c, expected_version)
    if c.phase != Phase.FEEDBACK:
        raise CRMError(422, "not_in_feedback", "Feedback can be recorded only in FEEDBACK.")
    if c.assigned_employee_id is None:
        raise CRMError(
            422,
            "transition_incomplete",
            "Assign the complaint before recording feedback.",
            missing_tasks=["owner"],
        )
    if as_utc(received_at) > utcnow() + CLOCK_SKEW:
        raise CRMError(
            422,
            "validation",
            "Invalid feedback.",
            field_errors={"received_at": "Cannot be in the future."},
        )

    feedback = ComplaintFeedback(
        complaint_id=c.id,
        cycle_no=c.cycle_no,
        response=response.strip(),
        rating=rating,
        resolution_accepted=accepted,
        received_at=received_at,
        recorded_by=actor_id,
    )
    db.add(feedback)
    await db.flush()
    await complaint_history.record(
        db,
        c.id,
        "feedback_recorded",
        actor_id,
        changes={"cycle_no": c.cycle_no, "accepted": accepted, "rating": rating},
    )
    if accepted:
        await lock_routing(db)  # closure changes workload and experience credit
        c.feedback_status = FeedbackStatus.RECEIVED
        c.status = TicketStatus.CLOSED
        c.closed_at = utcnow()
        c.closed_by = actor_id
        c.credited_employee_id = c.solution_by
        await db.flush()
        await complaint_history.record(
            db,
            c.id,
            "closed",
            actor_id,
            changes={"cycle_no": c.cycle_no, "credited_employee_id": c.credited_employee_id},
        )
    else:
        previous = _previous_solution(c)
        previous["feedback_status"] = FeedbackStatus.RECEIVED
        _start_new_cycle(c)
        c.phase = Phase.PROBLEM
        await db.flush()
        await complaint_history.record(
            db,
            c.id,
            "phase_changed",
            actor_id,
            changes={
                "from": Phase.FEEDBACK,
                "to": Phase.PROBLEM,
                "cycle_no": c.cycle_no,
                "previous_solution": previous,
            },
            reason="customer did not accept the resolution",
        )
    return feedback


async def reopen(
    db: AsyncSession, c: Complaint, *, actor_id: UUID, reason: str, expected_version: int
) -> None:
    if c.status != TicketStatus.CLOSED:
        raise CRMError(409, "not_closed", "Only closed complaints can be reopened.")
    ensure_version(c, expected_version)
    await lock_routing(db)
    prior = {
        "closed_at": c.closed_at,
        "closed_by": c.closed_by,
        "credited_employee_id": c.credited_employee_id,
        "cycle_no": c.cycle_no,
        "previous_solution": _previous_solution(c),
    }
    c.status = TicketStatus.OPEN
    c.phase = Phase.PROBLEM
    c.closed_at = None
    c.closed_by = None
    c.credited_employee_id = None
    _start_new_cycle(c)
    await db.flush()
    await complaint_history.record(
        db,
        c.id,
        "reopened",
        actor_id,
        changes={**prior, "new_cycle_no": c.cycle_no},
        reason=reason,
    )
