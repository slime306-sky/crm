"""Workflow #2: Follow-up automation — due/overdue scanning, reminders, and escalations."""

from collections import defaultdict
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from os_crm.core.errors import forbidden, not_found
from os_crm.model import (
    DEFAULT_ORG_ID,
    Activity,
    ExecutionStatus,
    FollowupReminder,
    Inquiry,
    OutboxJob,
    OutboxStatus,
    ReminderStatus,
    ReminderType,
)
from os_crm.policy import NA
from os_crm.services import history
from os_crm.services.history import as_utc, jsonable, utcnow


async def _pending_followups(
    db: AsyncSession,
    *,
    due_within_hours: int,
    escalation_hours: int,
    scope_owner_id: UUID | None,
    now: datetime,
) -> list[dict[str, Any]]:
    """Find active follow-up activities on open inquiries due soon, overdue, or escalated."""
    cutoff = now + timedelta(hours=due_within_hours)
    query = (
        select(Activity, Inquiry)
        .join(Inquiry, Inquiry.id == Activity.inquiry_id)
        .where(
            Inquiry.outcome == NA,
            Activity.is_voided.is_(False),
            Activity.superseded_by_id.is_(None),
            Activity.followup_due_at.is_not(None),
            Activity.followup_due_at <= cutoff,
        )
    )
    if scope_owner_id is not None:
        query = query.where(Inquiry.owner_id == scope_owner_id)
    pairs = (await db.execute(query.order_by(Activity.followup_due_at.asc()))).all()
    if not pairs:
        return []

    inquiry_ids = list({inq.id for _act, inq in pairs})
    completed_rows = (
        await db.execute(
            select(Activity.inquiry_id, Activity.occurred_at).where(
                Activity.inquiry_id.in_(inquiry_ids),
                Activity.is_voided.is_(False),
                Activity.superseded_by_id.is_(None),
                Activity.execution_status == ExecutionStatus.COMPLETED,
            )
        )
    ).all()
    completed_by_inq: dict[UUID, list[datetime]] = defaultdict(list)
    for inq_id, occ in completed_rows:
        completed_by_inq[inq_id].append(as_utc(occ))

    escalation_cutoff = now - timedelta(hours=escalation_hours)
    pending: list[dict[str, Any]] = []
    for act, inq in pairs:
        due = as_utc(act.followup_due_at)
        occ = as_utc(act.occurred_at)
        # Follow-up is satisfied once a subsequent completed activity is logged on the inquiry.
        if any(when > occ for when in completed_by_inq[inq.id]):
            continue
        if due <= escalation_cutoff:
            state = ReminderType.ESCALATED
        elif due < now:
            state = ReminderType.OVERDUE
        else:
            state = ReminderType.DUE_SOON
        overdue_hours = round(max(0.0, (now - due).total_seconds() / 3600.0), 2)
        pending.append(
            {
                "activity_id": act.id,
                "inquiry_id": inq.id,
                "inquiry_no": inq.inquiry_no,
                "customer_id": inq.customer_id,
                "owner_id": inq.owner_id,
                "stage": inq.stage,
                "followup_action_code": act.followup_action_code,
                "followup_due_at": due,
                "state": state,
                "overdue_hours": overdue_hours,
                "remark": act.remark,
            }
        )
    return pending


async def list_due_followups(
    db: AsyncSession,
    *,
    due_within_hours: int = 24,
    escalation_hours: int = 48,
    scope_owner_id: UUID | None = None,
    now: datetime | None = None,
) -> list[dict[str, Any]]:
    return await _pending_followups(
        db,
        due_within_hours=due_within_hours,
        escalation_hours=escalation_hours,
        scope_owner_id=scope_owner_id,
        now=as_utc(now) if now is not None else utcnow(),
    )


async def run_followup_automation(
    db: AsyncSession,
    *,
    org_id: UUID = DEFAULT_ORG_ID,
    due_within_hours: int = 24,
    escalation_hours: int = 48,
    actor_id: UUID | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Scan open inquiries and emit idempotent reminders/escalations + outbox events."""
    ts_now = as_utc(now) if now is not None else utcnow()
    items = await _pending_followups(
        db,
        due_within_hours=due_within_hours,
        escalation_hours=escalation_hours,
        scope_owner_id=None,
        now=ts_now,
    )

    counts = {
        ReminderType.DUE_SOON: 0,
        ReminderType.OVERDUE: 0,
        ReminderType.ESCALATED: 0,
    }
    skipped = 0
    created_reminders: list[FollowupReminder] = []

    for item in items:
        act_id: UUID = item["activity_id"]
        inq_id: UUID = item["inquiry_id"]
        rtype: str = item["state"]

        existing = await db.scalar(
            select(FollowupReminder).where(
                FollowupReminder.activity_id == act_id,
                FollowupReminder.reminder_type == rtype,
            )
        )
        if existing is not None:
            skipped += 1
            continue

        reminder = FollowupReminder(
            org_id=org_id,
            inquiry_id=inq_id,
            activity_id=act_id,
            owner_id=item["owner_id"],
            reminder_type=rtype,
            status=ReminderStatus.TRIGGERED,
            due_at=item["followup_due_at"],
            triggered_at=ts_now,
        )
        db.add(reminder)
        await db.flush()

        ev_type = {
            ReminderType.DUE_SOON: "followup.due",
            ReminderType.OVERDUE: "followup.overdue",
            ReminderType.ESCALATED: "followup.escalated",
        }[rtype]
        event_id = f"{ev_type}:{act_id}"
        if await db.scalar(select(OutboxJob.id).where(OutboxJob.event_id == event_id)) is None:
            db.add(
                OutboxJob(
                    org_id=org_id,
                    event_id=event_id,
                    event_type=ev_type,
                    aggregate_type="inquiry",
                    aggregate_id=inq_id,
                    payload=jsonable(
                        {
                            "reminder_id": reminder.id,
                            "reminder_type": rtype,
                            "inquiry_id": inq_id,
                            "inquiry_no": item["inquiry_no"],
                            "customer_id": item["customer_id"],
                            "activity_id": act_id,
                            "owner_id": item["owner_id"],
                            "stage": item["stage"],
                            "followup_action_code": item["followup_action_code"],
                            "due_at": item["followup_due_at"],
                            "overdue_hours": item["overdue_hours"],
                        }
                    ),
                    status=OutboxStatus.PENDING,
                    attempts=0,
                    next_attempt_at=ts_now,
                )
            )

        hist_type = (
            "followup_escalated"
            if rtype == ReminderType.ESCALATED
            else "followup_reminder_triggered"
        )
        await history.record(
            db,
            inq_id,
            hist_type,
            actor_id,
            changes={
                "reminder_id": reminder.id,
                "activity_id": act_id,
                "reminder_type": rtype,
                "due_at": item["followup_due_at"],
                "overdue_hours": item["overdue_hours"],
            },
            ref_id=reminder.id,
            occurred_at=ts_now,
        )
        counts[rtype] += 1
        created_reminders.append(reminder)

    await db.flush()
    return {
        "scanned": len(items),
        "triggered_due_soon": counts[ReminderType.DUE_SOON],
        "triggered_overdue": counts[ReminderType.OVERDUE],
        "triggered_escalated": counts[ReminderType.ESCALATED],
        "skipped_existing": skipped,
        "reminders": created_reminders,
    }


async def list_reminders(
    db: AsyncSession,
    *,
    status: str | None = None,
    reminder_type: str | None = None,
    inquiry_id: UUID | None = None,
    scope_owner_id: UUID | None = None,
    limit: int = 50,
    offset: int = 0,
) -> tuple[list[FollowupReminder], int]:
    query = select(FollowupReminder)
    if scope_owner_id is not None:
        query = query.where(FollowupReminder.owner_id == scope_owner_id)
    if status:
        query = query.where(FollowupReminder.status == status.strip().upper())
    if reminder_type:
        query = query.where(FollowupReminder.reminder_type == reminder_type.strip().upper())
    if inquiry_id is not None:
        query = query.where(FollowupReminder.inquiry_id == inquiry_id)
    total = await db.scalar(select(func.count()).select_from(query.subquery()))
    rows = await db.scalars(
        query.order_by(FollowupReminder.triggered_at.desc(), FollowupReminder.id.desc())
        .limit(limit)
        .offset(offset)
    )
    return list(rows.all()), int(total or 0)


async def acknowledge_reminder(
    db: AsyncSession,
    reminder_id: UUID,
    *,
    actor_id: UUID,
    can_manage_all: bool = False,
) -> FollowupReminder:
    reminder = await db.get(FollowupReminder, reminder_id)
    if reminder is None:
        raise not_found("Follow-up reminder")
    if not can_manage_all and reminder.owner_id != actor_id:
        raise forbidden()
    if reminder.status != ReminderStatus.ACKNOWLEDGED:
        reminder.status = ReminderStatus.ACKNOWLEDGED
        reminder.acknowledged_at = utcnow()
        reminder.acknowledged_by = actor_id
        await db.flush()
    return reminder
