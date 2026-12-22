from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from os_crm.core.errors import CRMError, not_found
from os_crm.model import Activity, ExecutionStatus, Inquiry
from os_crm.policy import CALL_CHANNEL, ensure_open
from os_crm.services import history
from os_crm.services.masters import validate_codes

# Activity fields that are lookup codes: field -> lookup group.
CODE_FIELDS: dict[str, str] = {
    "channel": "CHANNEL",
    "type_code": "TYPE",
    "location_code": "LOCATION",
    "category_code": "CATEGORY",
    "activity_code": "ACTIVITY",
    "followup_action_code": "FOLLOWUP_ACTION",
    "response_code": "RESPONSE",
}
OPTIONAL_CODE_FIELDS = (
    "type_code",
    "location_code",
    "category_code",
    "activity_code",
    "followup_action_code",
    "response_code",
)


def active_filter():
    return (Activity.is_voided.is_(False), Activity.superseded_by_id.is_(None))


async def validate_activity_data(db: AsyncSession, data: dict[str, Any]) -> dict[str, Any]:
    """Validate and normalize activity fields. Missing optional codes become ``NA``."""
    clean = dict(data)
    for field in OPTIONAL_CODE_FIELDS:
        if clean.get(field) is None:
            clean[field] = "NA"
    if clean.get("execution_status") not in ExecutionStatus.ALL:
        raise CRMError(
            422,
            "validation",
            "Invalid activity.",
            field_errors={"execution_status": "Must be PLANNED or COMPLETED."},
        )
    if not isinstance(clean.get("occurred_at"), datetime):
        raise CRMError(
            422, "validation", "Invalid activity.", field_errors={"occurred_at": "Required."}
        )
    await validate_codes(
        db,
        {field: (group, clean.get(field)) for field, group in CODE_FIELDS.items()},
        required=("channel",),
    )
    return clean


_ACTIVITY_COLUMNS = (
    "channel",
    "execution_status",
    *OPTIONAL_CODE_FIELDS,
    "remark",
    "occurred_at",
    "followup_due_at",
)


async def add_activity(
    db: AsyncSession,
    inquiry: Inquiry,
    data: dict[str, Any],
    *,
    reporter_id: UUID,
    origin: str,
    dar_entry_id: UUID | None = None,
    event_id: str | None = None,
    supersedes: Activity | None = None,
) -> Activity:
    ensure_open(inquiry)
    clean = await validate_activity_data(db, data)
    activity = Activity(
        inquiry_id=inquiry.id,
        origin=origin,
        dar_entry_id=dar_entry_id,
        event_id=event_id,
        reporter_id=reporter_id,
        supersedes_id=supersedes.id if supersedes is not None else None,
        **{column: clean.get(column) for column in _ACTIVITY_COLUMNS},
    )
    db.add(activity)
    await db.flush()
    if supersedes is not None:
        supersedes.superseded_by_id = activity.id
        await db.flush()
    await history.record(
        db,
        inquiry.id,
        "activity_corrected" if supersedes is not None else "activity_added",
        reporter_id,
        changes={
            "activity_id": activity.id,
            "supersedes_id": supersedes.id if supersedes is not None else None,
            **{column: clean.get(column) for column in _ACTIVITY_COLUMNS},
        },
        ref_id=activity.id,
    )
    return activity


async def load_activity(db: AsyncSession, inquiry_id: UUID, activity_id: UUID) -> Activity:
    activity = await db.get(Activity, activity_id)
    if activity is None or activity.inquiry_id != inquiry_id:
        raise not_found("Activity")
    return activity


def ensure_active(activity: Activity) -> None:
    if activity.is_voided or activity.superseded_by_id is not None:
        raise CRMError(409, "activity_not_active", "The activity was already voided or corrected.")


async def void_activity(
    db: AsyncSession, inquiry: Inquiry, activity: Activity, *, actor_id: UUID, reason: str
) -> Activity:
    ensure_open(inquiry)
    ensure_active(activity)
    activity.is_voided = True
    activity.voided_reason = reason
    await db.flush()
    await history.record(
        db, inquiry.id, "activity_voided", actor_id, reason=reason, ref_id=activity.id
    )
    return activity


async def list_activities(
    db: AsyncSession, inquiry_id: UUID, *, include_inactive: bool = True
) -> list[Activity]:
    query = select(Activity).where(Activity.inquiry_id == inquiry_id)
    if not include_inactive:
        query = query.where(*active_filter())
    return list((await db.scalars(query.order_by(Activity.occurred_at.asc()))).all())


def eligible_call_conditions():
    return (
        *active_filter(),
        Activity.channel == CALL_CHANNEL,
        Activity.execution_status == ExecutionStatus.COMPLETED,
        Activity.response_code != "NA",
        Activity.remark.is_not(None),
        func.length(func.trim(Activity.remark)) > 0,
    )


async def count_eligible_calls(db: AsyncSession, inquiry_id: UUID) -> int:
    count = await db.scalar(
        select(func.count(func.distinct(Activity.id))).where(
            Activity.inquiry_id == inquiry_id, *eligible_call_conditions()
        )
    )
    return int(count or 0)
