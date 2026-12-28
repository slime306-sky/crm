"""Quotation and Invoice analytics (values, discounts, approval SLA, delivery performance)."""

from collections import Counter, defaultdict
from datetime import datetime
from decimal import Decimal
from statistics import mean, median
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from os_crm.model import (
    ApprovalRequest,
    ApprovalStatus,
    DeliveryStatus,
    Document,
    DocumentRevision,
    DocumentType,
    Inquiry,
    RevisionStatus,
    StepStatus,
)
from os_crm.services.history import as_utc

_SENT_OR_BETTER = {DeliveryStatus.SENT, DeliveryStatus.DELIVERED, DeliveryStatus.READ}


def _money(value: Any) -> str:
    return str(Decimal(value or 0).quantize(Decimal("0.01")))


def _current_revision(doc: Document) -> DocumentRevision | None:
    if not doc.revisions:
        return None
    for rev in doc.revisions:
        if rev.id == doc.current_revision_id:
            return rev
    return doc.revisions[-1]


def _hours(start: datetime | None, end: datetime | None) -> float | None:
    if start is None or end is None:
        return None
    return round(max(0.0, (as_utc(end) - as_utc(start)).total_seconds() / 3600.0), 2)


async def build_document_report(
    db: AsyncSession,
    *,
    org_id: UUID,
    doc_type: str | None = None,
    customer_id: UUID | None = None,
    date_from: datetime | None = None,
    date_to: datetime | None = None,
    can_see_all_docs: bool = True,
    caller_id: UUID | None = None,
) -> dict[str, Any]:
    """Compute comprehensive quotation and invoice analytics for an organization."""
    query = (
        select(Document)
        .options(
            selectinload(Document.revisions)
            .selectinload(DocumentRevision.approval_requests)
            .selectinload(ApprovalRequest.steps),
            selectinload(Document.revisions).selectinload(DocumentRevision.deliveries),
            selectinload(Document.revisions).selectinload(DocumentRevision.acceptances),
        )
        .where(Document.org_id == org_id)
    )
    if doc_type:
        query = query.where(Document.doc_type == doc_type.strip().upper())
    if customer_id is not None:
        query = query.where(Document.customer_id == customer_id)
    if date_from is not None:
        query = query.where(Document.created_at >= date_from)
    if date_to is not None:
        query = query.where(Document.created_at <= date_to)
    if not can_see_all_docs and caller_id is not None:
        query = query.join(Inquiry, Inquiry.id == Document.inquiry_id).where(
            (Document.created_by == caller_id) | (Inquiry.owner_id == caller_id)
        )

    docs = list((await db.scalars(query)).all())

    quotations = [d for d in docs if d.doc_type == DocumentType.QUOTATION]
    invoices = [d for d in docs if d.doc_type == DocumentType.INVOICE]
    invoiced_quote_ids = {
        inv.source_quotation_document_id
        for inv in invoices
        if inv.source_quotation_document_id is not None
    }

    accepted_quotes = 0
    declined_quotes = 0
    sent_or_decided_quotes = 0
    by_type_status_amt: dict[tuple[str, str, str], Decimal] = defaultdict(Decimal)
    by_type_status_cnt: Counter[tuple[str, str, str]] = Counter()

    discount_pcts: list[float] = []
    band_counts: Counter[str] = Counter()
    req_status_counts: Counter[str] = Counter()
    auto_approved_reqs = 0
    escalated_reqs = 0
    role_scope_stats: dict[str, dict[str, Any]] = defaultdict(
        lambda: {"decided": 0, "approved": 0, "rejected": 0, "hours": []}
    )
    delivery_stats: dict[str, dict[str, int]] = defaultdict(
        lambda: {"total": 0, "sent_or_better": 0, "delivered": 0, "read": 0, "failed": 0}
    )

    for doc in docs:
        cur = _current_revision(doc)
        if cur is not None:
            key = (doc.doc_type, cur.status, cur.currency or "INR")
            by_type_status_cnt[key] += 1
            by_type_status_amt[key] += Decimal(str(cur.grand_total or 0))
            if doc.doc_type == DocumentType.QUOTATION:
                discount_pcts.append(float(cur.effective_discount_pct or 0))
                if cur.status == RevisionStatus.ACCEPTED:
                    accepted_quotes += 1
                    sent_or_decided_quotes += 1
                elif cur.status == RevisionStatus.DECLINED:
                    declined_quotes += 1
                    sent_or_decided_quotes += 1
                elif cur.status in (RevisionStatus.SENT, RevisionStatus.EXPIRED):
                    sent_or_decided_quotes += 1

        for rev in doc.revisions:
            for req in rev.approval_requests:
                req_status_counts[req.status] += 1
                band_counts[req.rule_id] += 1
                if req.is_auto_approved:
                    auto_approved_reqs += 1
                else:
                    escalated_reqs += 1
                for step in req.steps:
                    if step.role_scope == "POLICY_AUTO":
                        continue
                    if step.status in (StepStatus.APPROVED, StepStatus.REJECTED):
                        entry = role_scope_stats[step.role_scope]
                        entry["decided"] += 1
                        if step.status == StepStatus.APPROVED:
                            entry["approved"] += 1
                        else:
                            entry["rejected"] += 1
                        hrs = _hours(req.created_at, step.decided_at)
                        if hrs is not None:
                            entry["hours"].append(hrs)

            for delivery in rev.deliveries:
                ch = delivery_stats[delivery.channel]
                ch["total"] += 1
                if delivery.status in _SENT_OR_BETTER:
                    ch["sent_or_better"] += 1
                if delivery.status in (DeliveryStatus.DELIVERED, DeliveryStatus.READ):
                    ch["delivered"] += 1
                if delivery.status == DeliveryStatus.READ:
                    ch["read"] += 1
                if delivery.status == DeliveryStatus.FAILED:
                    ch["failed"] += 1

    total_reqs = sum(req_status_counts.values())
    quote_ids = {q.id for q in quotations}
    invoiced_from_set = len(quote_ids & invoiced_quote_ids)

    return {
        "summary": {
            "total_documents": len(docs),
            "quotations_count": len(quotations),
            "invoices_count": len(invoices),
            "accepted_quotations": accepted_quotes,
            "declined_quotations": declined_quotes,
            "invoiced_quotations": invoiced_from_set,
            "quote_acceptance_rate": (
                round(accepted_quotes / sent_or_decided_quotes, 4)
                if sent_or_decided_quotes
                else None
            ),
            "quote_to_invoice_rate": (
                round(invoiced_from_set / accepted_quotes, 4) if accepted_quotes else None
            ),
        },
        "by_type_and_status": [
            {
                "doc_type": dt,
                "status": st,
                "currency": cur,
                "count": by_type_status_cnt[(dt, st, cur)],
                "total_amount": _money(by_type_status_amt[(dt, st, cur)]),
            }
            for (dt, st, cur) in sorted(by_type_status_cnt)
        ],
        "discounts": {
            "evaluated_quotations": len(discount_pcts),
            "avg_effective_discount_pct": (
                round(mean(discount_pcts), 2) if discount_pcts else None
            ),
            "max_effective_discount_pct": (round(max(discount_pcts), 2) if discount_pcts else None),
            "auto_approved_count": auto_approved_reqs,
            "escalated_count": escalated_reqs,
            "auto_approval_rate": (
                round(auto_approved_reqs / total_reqs, 4) if total_reqs else None
            ),
            "by_rule": [
                {"rule_id": rule_id, "count": cnt} for rule_id, cnt in band_counts.most_common()
            ],
        },
        "approvals": {
            "total_requests": total_reqs,
            "pending": req_status_counts.get(ApprovalStatus.PENDING, 0),
            "approved": req_status_counts.get(ApprovalStatus.APPROVED, 0),
            "auto_approved": req_status_counts.get(ApprovalStatus.AUTO_APPROVED, 0),
            "rejected": req_status_counts.get(ApprovalStatus.REJECTED, 0),
            "cancelled": req_status_counts.get(ApprovalStatus.CANCELLED, 0),
            "by_role_scope": [
                {
                    "role_scope": scope,
                    "decided_count": data["decided"],
                    "approved_count": data["approved"],
                    "rejected_count": data["rejected"],
                    "avg_turnaround_hours": (
                        round(mean(data["hours"]), 2) if data["hours"] else None
                    ),
                    "median_turnaround_hours": (
                        round(median(data["hours"]), 2) if data["hours"] else None
                    ),
                }
                for scope, data in sorted(role_scope_stats.items())
            ],
        },
        "deliveries": {
            "total": sum(v["total"] for v in delivery_stats.values()),
            "by_channel": [
                {
                    "channel": ch,
                    **vals,
                    "success_rate": (
                        round(vals["sent_or_better"] / vals["total"], 4) if vals["total"] else None
                    ),
                }
                for ch, vals in sorted(delivery_stats.items())
            ],
        },
    }
