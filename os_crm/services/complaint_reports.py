"""Complaint analytics (spec §11). Every count is of distinct ticket IDs."""

from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime
from statistics import mean, median
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from os_crm.model import Complaint, ComplaintFeedback, ComplaintHistory, ComplaintType, TicketStatus
from os_crm.services.complaints import scope_filter
from os_crm.services.history import as_utc

GROUPS = ("category", "product", "customer", "channel", "assignee", "month")


@dataclass
class ReportFilters:
    date_from: datetime | None = None
    date_to: datetime | None = None
    category_id: UUID | None = None
    product_id: UUID | None = None
    complaint_type: str | None = None


def _hours(start, end) -> float | None:
    if start is None or end is None:
        return None
    return round((as_utc(end) - as_utc(start)).total_seconds() / 3600, 2)


def _stats(values: list[float]) -> tuple[float | None, float | None]:
    if not values:
        return None, None
    return round(mean(values), 2), round(median(values), 2)


def _key(c: Complaint, group_by: str) -> tuple[str, str]:
    if group_by == "category":
        return str(c.category_id), c.category.code
    if group_by == "product":
        return (str(c.product_id), str(c.product_id)) if c.product_id else ("NONE", "No product")
    if group_by == "customer":
        return str(c.customer_id), c.customer.name
    if group_by == "channel":
        return (c.source_channel or "NA"), (c.source_channel or "NA")
    if group_by == "assignee":
        owner = c.assigned_employee_id
        return (str(owner), str(owner)) if owner else ("UNASSIGNED", "Unassigned")
    month = as_utc(c.created_at).strftime("%Y-%m")
    return month, month


async def build_complaint_report(
    db: AsyncSession, *, group_by: str, filters: ReportFilters, scope_user: UUID | None
) -> dict:
    query = select(Complaint).options(
        selectinload(Complaint.category), selectinload(Complaint.customer)
    )
    if scope_user is not None:
        query = query.where(scope_filter(scope_user))
    if filters.date_from:
        query = query.where(Complaint.created_at >= filters.date_from)
    if filters.date_to:
        query = query.where(Complaint.created_at <= filters.date_to)
    for field in ("category_id", "product_id", "complaint_type"):
        value = getattr(filters, field)
        if value is not None:
            query = query.where(getattr(Complaint, field) == value)
    tickets = list((await db.scalars(query)).all())

    feedback: dict[UUID, list[ComplaintFeedback]] = defaultdict(list)
    if tickets:
        # A subquery, not an id list: asyncpg caps a statement at 32767 bind parameters.
        ids = query.with_only_columns(Complaint.id).options().order_by(None).scalar_subquery()
        rows = await db.scalars(
            select(ComplaintFeedback).where(ComplaintFeedback.complaint_id.in_(ids))
        )
        for row in rows.all():
            feedback[row.complaint_id].append(row)
        reopened_ids = set(
            (
                await db.scalars(
                    select(ComplaintHistory.complaint_id)
                    .where(ComplaintHistory.complaint_id.in_(ids))
                    .where(ComplaintHistory.event_type == "reopened")
                    .distinct()
                )
            ).all()
        )
    else:
        reopened_ids = set()

    buckets: dict[str, list[Complaint]] = defaultdict(list)
    labels: dict[str, str] = {}
    for ticket in tickets:
        key, label = _key(ticket, group_by)
        buckets[key].append(ticket)
        labels[key] = label

    groups = []
    for key, members in sorted(buckets.items(), key=lambda kv: (-len(kv[1]), labels[kv[0]])):
        responses = [f for t in members for f in feedback[t.id]]
        ratings = [f.rating for f in responses if f.rating is not None]
        resolution = [h for t in members if (h := _hours(t.created_at, t.solution_at)) is not None]
        closure = [
            h
            for t in members
            if t.status == TicketStatus.CLOSED
            and (h := _hours(t.created_at, t.closed_at)) is not None
        ]
        avg_res, med_res = _stats(resolution)
        avg_close, med_close = _stats(closure)
        groups.append(
            {
                "key": key,
                "label": labels[key],
                "created": len(members),
                "open": sum(t.status == TicketStatus.OPEN for t in members),
                "closed": sum(t.status == TicketStatus.CLOSED for t in members),
                "avg_resolution_hours": avg_res,
                "median_resolution_hours": med_res,
                "avg_closure_hours": avg_close,
                "median_closure_hours": med_close,
                "reopened": sum(t.id in reopened_ids for t in members),
                "feedback_count": len(responses),
                "avg_rating": round(mean(ratings), 2) if ratings else None,
                "rating_count": len(ratings),
                "acceptance_rate": (
                    round(sum(f.resolution_accepted for f in responses) / len(responses), 4)
                    if responses
                    else None
                ),
            }
        )

    open_tickets = [t for t in tickets if t.status == TicketStatus.OPEN]
    workload = Counter(t.assigned_employee_id for t in open_tickets if t.assigned_employee_id)
    recurring = Counter(
        (t.product_id, t.category_id)
        for t in tickets
        if t.complaint_type == ComplaintType.PRODUCT and t.product_id
    )
    return {
        "group_by": group_by,
        "groups": groups,
        "workload": [
            {"employee_id": str(uid), "open": n}
            for uid, n in sorted(workload.items(), key=lambda kv: (-kv[1], str(kv[0])))
        ],
        "unassigned_open": sum(t.assigned_employee_id is None for t in open_tickets),
        "recurring": [
            {"product_id": str(p), "category_id": str(c), "count": n}
            for (p, c), n in recurring.most_common()
        ],
    }
