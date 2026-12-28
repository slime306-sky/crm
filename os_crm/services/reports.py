"""Inquiry reporting (spec §9 and the design's builder calls)."""

from collections import defaultdict
from datetime import datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from os_crm.model import Activity, ExecutionStatus, HistoryEvent, Inquiry, InquiryProduct
from os_crm.policy import CALL_CHANNEL, CFM, CNL, LOS, NA
from os_crm.services.history import as_utc, utcnow
from os_crm.services.inquiries import InquiryFilters, apply_filters

GROUP_COLUMNS = {
    "stage": Inquiry.stage,
    "owner": Inquiry.owner_id,
    "customer": Inquiry.customer_id,
    "source": Inquiry.source_code,
    "city": Inquiry.site_city,
    "state": Inquiry.site_state,
    "application_type": Inquiry.application_type_code,
}
AGING_BUCKETS = ((0, 7, "0-7"), (8, 30, "8-30"), (31, 90, "31-90"), (91, None, "90+"))


def _bucket(days: int) -> str:
    for low, high, label in AGING_BUCKETS:
        if days >= low and (high is None or days <= high):
            return label
    return AGING_BUCKETS[-1][2]


def _money(value: Any) -> str:
    return str(Decimal(value or 0).quantize(Decimal("0.01")))


async def pipeline_groups(
    db: AsyncSession, group_by: str, filters: InquiryFilters, scope: UUID | None
) -> list[dict[str, Any]]:
    open_filters = InquiryFilters(**{**filters.__dict__, "outcome": NA})
    if group_by == "product":
        # One row per (product, inquiry): an inquiry appears once in each product group.
        base = apply_filters(
            select(Inquiry.id, Inquiry.estimated_amount, Inquiry.currency), open_filters, scope
        ).subquery()
        per_product = (
            select(
                InquiryProduct.product_id.label("key"),
                base.c.currency,
                base.c.id,
                base.c.estimated_amount,
            )
            .join(base, base.c.id == InquiryProduct.inquiry_id)
            .distinct()
            .subquery()
        )
        query = select(
            per_product.c.key,
            per_product.c.currency,
            func.count(per_product.c.id),
            func.sum(per_product.c.estimated_amount),
        ).group_by(per_product.c.key, per_product.c.currency)
    else:
        column = GROUP_COLUMNS[group_by]
        base = apply_filters(
            select(column.label("key"), Inquiry.currency, Inquiry.id, Inquiry.estimated_amount),
            open_filters,
            scope,
        ).subquery()
        query = select(
            base.c.key, base.c.currency, func.count(base.c.id), func.sum(base.c.estimated_amount)
        ).group_by(base.c.key, base.c.currency)
    rows = (await db.execute(query)).all()
    return [
        {
            "key": str(key) if key is not None else None,
            "currency": currency,
            "count": int(count),
            "estimated_amount": _money(amount),
        }
        for key, currency, count, amount in rows
    ]


async def build_report(
    db: AsyncSession,
    *,
    group_by: str,
    filters: InquiryFilters,
    scope: UUID | None,
    date_from: datetime | None,
    date_to: datetime | None,
) -> dict[str, Any]:
    now = utcnow()
    groups = await pipeline_groups(db, group_by, filters, scope)

    # Closed in period: confirmed value and conversion.
    closed_filters = InquiryFilters(**{**filters.__dict__, "outcome": None})
    closed_query = apply_filters(
        select(Inquiry.outcome, Inquiry.currency, Inquiry.confirmed_amount), closed_filters, scope
    ).where(Inquiry.outcome != NA)
    if date_from is not None:
        closed_query = closed_query.where(Inquiry.closed_at >= date_from)
    if date_to is not None:
        closed_query = closed_query.where(Inquiry.closed_at <= date_to)
    counts = {CFM: 0, LOS: 0, CNL: 0}
    confirmed: dict[str, Decimal] = defaultdict(Decimal)
    for outcome, currency, amount in (await db.execute(closed_query)).all():
        counts[outcome] = counts.get(outcome, 0) + 1
        if outcome == CFM:
            confirmed[currency] += Decimal(amount or 0)
    denominator = counts[CFM] + counts[LOS] + counts[CNL]

    # Aging of open inquiries in their current stage.
    aging_query = apply_filters(
        select(Inquiry.stage, Inquiry.stage_entered_at),
        InquiryFilters(**{**filters.__dict__, "outcome": NA}),
        scope,
    )
    aging: dict[tuple[str, str], int] = defaultdict(int)
    for stage, entered in (await db.execute(aging_query)).all():
        days = (now - as_utc(entered)).days
        aging[(stage, _bucket(days))] += 1

    activity = await activity_performance(db, scope, date_from, date_to, now)

    return {
        "group_by": group_by,
        "groups": groups,
        "confirmed_value": [
            {"currency": currency, "amount": _money(total)} for currency, total in confirmed.items()
        ],
        "conversion": {
            "cfm": counts[CFM],
            "los": counts[LOS],
            "cnl": counts[CNL],
            "denominator": denominator,
            "rate": round(counts[CFM] / denominator, 4) if denominator else None,
        },
        "aging": [
            {"stage": stage, "bucket": bucket, "count": count}
            for (stage, bucket), count in sorted(aging.items())
        ],
        "activity": activity,
    }


async def activity_performance(
    db: AsyncSession,
    scope: UUID | None,
    date_from: datetime | None,
    date_to: datetime | None,
    now: datetime,
) -> list[dict[str, Any]]:
    query = select(Activity).where(
        Activity.is_voided.is_(False), Activity.superseded_by_id.is_(None)
    )
    if scope is not None:
        query = query.where(Activity.reporter_id == scope)
    if date_from is not None:
        query = query.where(Activity.occurred_at >= date_from)
    if date_to is not None:
        query = query.where(Activity.occurred_at <= date_to)
    rows = list((await db.scalars(query)).all())

    completed_by_inquiry: dict[UUID, list[datetime]] = defaultdict(list)
    for row in rows:
        if row.execution_status == ExecutionStatus.COMPLETED:
            completed_by_inquiry[row.inquiry_id].append(as_utc(row.occurred_at))

    stats: dict[UUID, dict[str, Any]] = {}

    def entry(reporter: UUID) -> dict[str, Any]:
        return stats.setdefault(
            reporter,
            {
                "reporter_id": str(reporter),
                "completed_calls": 0,
                "eligible_calls": 0,
                "followups_due": 0,
                "followups_overdue": 0,
                "responses": defaultdict(int),
                "stage_changes": 0,
            },
        )

    for row in rows:
        item = entry(row.reporter_id)
        is_completed_call = (
            row.channel == CALL_CHANNEL and row.execution_status == ExecutionStatus.COMPLETED
        )
        if is_completed_call:
            item["completed_calls"] += 1
            if row.response_code != NA and (row.remark or "").strip():
                item["eligible_calls"] += 1
        if row.response_code != NA:
            item["responses"][row.response_code] += 1
        if row.followup_due_at is not None:
            due = as_utc(row.followup_due_at)
            item["followups_due"] += 1
            done_after = any(
                when >= due and when > as_utc(row.occurred_at)
                for when in completed_by_inquiry[row.inquiry_id]
            )
            if due < now and not done_after:
                item["followups_overdue"] += 1

    changes = select(HistoryEvent.actor_id, func.count(HistoryEvent.id)).where(
        HistoryEvent.event_type == "stage_changed", HistoryEvent.actor_id.is_not(None)
    )
    if scope is not None:
        changes = changes.where(HistoryEvent.actor_id == scope)
    if date_from is not None:
        changes = changes.where(HistoryEvent.occurred_at >= date_from)
    if date_to is not None:
        changes = changes.where(HistoryEvent.occurred_at <= date_to)
    for actor, count in (await db.execute(changes.group_by(HistoryEvent.actor_id))).all():
        entry(actor)["stage_changes"] = int(count)

    result = []
    for item in stats.values():
        item["responses"] = dict(item["responses"])
        result.append(item)
    return sorted(result, key=lambda item: item["reporter_id"])
