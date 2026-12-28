"""Customer financial summaries and customer analytics (churn, conversion rate, ratings)."""

from collections import defaultdict
from datetime import datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from os_crm.model import (
    Activity,
    Complaint,
    ComplaintFeedback,
    Customer,
    Document,
    DocumentRevision,
    DocumentType,
    Inquiry,
    RevisionStatus,
    TicketStatus,
)
from os_crm.policy import CFM, CNL, LOS, NA
from os_crm.services import customers as customer_service
from os_crm.services.complaints import scope_filter as complaint_scope_filter
from os_crm.services.history import as_utc, utcnow

_ACTIVE_QUOTE_STATUSES = {
    RevisionStatus.DRAFT,
    RevisionStatus.PENDING_APPROVAL,
    RevisionStatus.APPROVED,
    RevisionStatus.FINALIZED,
    RevisionStatus.SENT,
    RevisionStatus.ACCEPTED,
}
_BILLED_INVOICE_STATUSES = {
    RevisionStatus.FINALIZED,
    RevisionStatus.SENT,
    RevisionStatus.ACCEPTED,
}


def _money(value: Any) -> str:
    return str(Decimal(value or 0).quantize(Decimal("0.01")))


def _current_revision(doc: Document) -> DocumentRevision | None:
    if not doc.revisions:
        return None
    for rev in doc.revisions:
        if rev.id == doc.current_revision_id:
            return rev
    return doc.revisions[-1]


def classify_churn(
    *,
    last_activity_at: datetime | None,
    is_active: bool,
    now: datetime,
    churn_days: int,
) -> tuple[str, int | None]:
    """Classify customer churn status from account activity and inactivity threshold."""
    if not is_active:
        days = (
            max(0, (now - as_utc(last_activity_at)).days) if last_activity_at is not None else None
        )
        return "CHURNED", days
    if last_activity_at is None:
        return "NEW", None
    days = max(0, (now - as_utc(last_activity_at)).days)
    if days >= churn_days:
        return "CHURNED", days
    at_risk_threshold = max(1, int(churn_days * 0.7))
    if days >= at_risk_threshold:
        return "AT_RISK", days
    return "ACTIVE", days


async def _load_customer_documents(
    db: AsyncSession,
    *,
    org_id: UUID,
    customer_id: UUID | None = None,
    can_see_all_docs: bool = True,
    caller_id: UUID | None = None,
) -> list[Document]:
    query = (
        select(Document)
        .options(selectinload(Document.revisions))
        .where(Document.org_id == org_id)
    )
    if customer_id is not None:
        query = query.where(Document.customer_id == customer_id)
    if not can_see_all_docs and caller_id is not None:
        query = query.join(Inquiry, Inquiry.id == Document.inquiry_id).where(
            (Document.created_by == caller_id) | (Inquiry.owner_id == caller_id)
        )
    rows = await db.scalars(query.order_by(Document.created_at.desc()))
    return list(rows.all())


async def build_customer_financials(
    db: AsyncSession,
    customer_id: UUID,
    *,
    org_id: UUID,
    scope_inquiry_owner: UUID | None = None,
    can_see_all_docs: bool = True,
    caller_id: UUID | None = None,
) -> dict[str, Any]:
    """Per-customer financial view across open deals, confirmed orders, quotations, and invoices."""
    customer = await customer_service.get_customer(db, customer_id, org_id=org_id)

    inq_query = select(Inquiry).where(Inquiry.customer_id == customer_id)
    if scope_inquiry_owner is not None:
        inq_query = inq_query.where(Inquiry.owner_id == scope_inquiry_owner)
    inquiries = list((await db.scalars(inq_query.order_by(Inquiry.created_at.desc()))).all())

    documents = await _load_customer_documents(
        db,
        org_id=org_id,
        customer_id=customer_id,
        can_see_all_docs=can_see_all_docs,
        caller_id=caller_id,
    )

    by_currency: dict[str, dict[str, Decimal]] = defaultdict(
        lambda: {
            "open_pipeline_value": Decimal("0"),
            "confirmed_order_value": Decimal("0"),
            "quoted_value": Decimal("0"),
            "accepted_quotation_value": Decimal("0"),
            "invoiced_value": Decimal("0"),
            "invoiced_tax_total": Decimal("0"),
            "invoiced_discount_total": Decimal("0"),
            "voided_invoice_value": Decimal("0"),
        }
    )

    counts = {
        "total_inquiries": len(inquiries),
        "open_inquiries": 0,
        "confirmed_orders": 0,
        "lost_inquiries": 0,
        "cancelled_inquiries": 0,
        "quotations": 0,
        "invoices": 0,
        "voided_invoices": 0,
    }

    deals: list[dict[str, Any]] = []
    for inq in inquiries:
        cur = inq.currency or "INR"
        if inq.outcome == NA:
            counts["open_inquiries"] += 1
            if inq.estimated_amount is not None:
                by_currency[cur]["open_pipeline_value"] += Decimal(str(inq.estimated_amount))
        elif inq.outcome == CFM:
            counts["confirmed_orders"] += 1
            if inq.confirmed_amount is not None:
                by_currency[cur]["confirmed_order_value"] += Decimal(str(inq.confirmed_amount))
        elif inq.outcome == LOS:
            counts["lost_inquiries"] += 1
        elif inq.outcome == CNL:
            counts["cancelled_inquiries"] += 1

        deals.append(
            {
                "inquiry_id": str(inq.id),
                "inquiry_no": inq.inquiry_no,
                "stage": inq.stage,
                "outcome": inq.outcome,
                "order_reference": inq.order_reference,
                "currency": cur,
                "estimated_amount": (
                    _money(inq.estimated_amount) if inq.estimated_amount is not None else None
                ),
                "confirmed_amount": (
                    _money(inq.confirmed_amount) if inq.confirmed_amount is not None else None
                ),
                "created_at": as_utc(inq.created_at).isoformat(),
                "closed_at": as_utc(inq.closed_at).isoformat() if inq.closed_at else None,
            }
        )

    quotations: list[dict[str, Any]] = []
    invoices: list[dict[str, Any]] = []
    for doc in documents:
        rev = _current_revision(doc)
        if rev is None:
            continue
        cur = rev.currency or "INR"
        grand = Decimal(str(rev.grand_total or 0))
        if doc.doc_type == DocumentType.QUOTATION:
            counts["quotations"] += 1
            if rev.status in _ACTIVE_QUOTE_STATUSES:
                by_currency[cur]["quoted_value"] += grand
            if rev.status == RevisionStatus.ACCEPTED:
                by_currency[cur]["accepted_quotation_value"] += grand
            quotations.append(
                {
                    "document_id": str(doc.id),
                    "document_number": doc.document_number,
                    "user_document_name": doc.user_document_name,
                    "inquiry_id": str(doc.inquiry_id),
                    "order_id": doc.order_id,
                    "revision_no": rev.revision_no,
                    "status": rev.status,
                    "currency": cur,
                    "grand_total": _money(grand),
                    "effective_discount_pct": str(rev.effective_discount_pct),
                    "created_at": as_utc(doc.created_at).isoformat(),
                }
            )
        else:
            counts["invoices"] += 1
            if rev.status in _BILLED_INVOICE_STATUSES:
                by_currency[cur]["invoiced_value"] += grand
                by_currency[cur]["invoiced_tax_total"] += Decimal(str(rev.tax_total or 0))
                by_currency[cur]["invoiced_discount_total"] += Decimal(str(rev.discount_total or 0))
            elif rev.status == RevisionStatus.VOIDED:
                counts["voided_invoices"] += 1
                by_currency[cur]["voided_invoice_value"] += grand
            invoices.append(
                {
                    "document_id": str(doc.id),
                    "document_number": doc.document_number,
                    "user_document_name": doc.user_document_name,
                    "inquiry_id": str(doc.inquiry_id),
                    "order_id": doc.order_id,
                    "revision_no": rev.revision_no,
                    "status": rev.status,
                    "currency": cur,
                    "grand_total": _money(grand),
                    "tax_total": _money(rev.tax_total),
                    "discount_total": _money(rev.discount_total),
                    "invoice_date": rev.invoice_date.isoformat() if rev.invoice_date else None,
                    "due_date": rev.due_date.isoformat() if rev.due_date else None,
                    "created_at": as_utc(doc.created_at).isoformat(),
                }
            )

    totals_by_currency = [
        {"currency": cur, **{k: _money(v) for k, v in vals.items()}}
        for cur, vals in sorted(by_currency.items())
    ]

    return {
        "customer_id": str(customer.id),
        "customer_no": customer.customer_no,
        "customer_name": customer.name,
        "counts": counts,
        "totals_by_currency": totals_by_currency,
        "deals": deals,
        "quotations": quotations,
        "invoices": invoices,
    }


async def build_customer_analytics(
    db: AsyncSession,
    customer_id: UUID,
    *,
    org_id: UUID,
    churn_days: int = 90,
    scope_inquiry_owner: UUID | None = None,
    scope_complaint_user: UUID | None = None,
    can_see_all_docs: bool = True,
    caller_id: UUID | None = None,
) -> dict[str, Any]:
    """Per-customer analytics: conversion rate, churn status, complaint ratings, lifetime value."""
    customer = await customer_service.get_customer(db, customer_id, org_id=org_id)
    now = utcnow()

    inq_query = select(Inquiry).where(Inquiry.customer_id == customer_id)
    if scope_inquiry_owner is not None:
        inq_query = inq_query.where(Inquiry.owner_id == scope_inquiry_owner)
    inquiries = list((await db.scalars(inq_query)).all())
    inquiry_ids = [i.id for i in inquiries]

    activities: list[Activity] = []
    if inquiry_ids:
        activities = list(
            (
                await db.scalars(
                    select(Activity).where(
                        Activity.inquiry_id.in_(inquiry_ids),
                        Activity.is_voided.is_(False),
                        Activity.superseded_by_id.is_(None),
                    )
                )
            ).all()
        )

    comp_query = select(Complaint).where(Complaint.customer_id == customer_id)
    if scope_complaint_user is not None:
        comp_query = comp_query.where(complaint_scope_filter(scope_complaint_user))
    complaints = list((await db.scalars(comp_query)).all())
    complaint_ids = [c.id for c in complaints]

    feedbacks: list[ComplaintFeedback] = []
    if complaint_ids:
        feedbacks = list(
            (
                await db.scalars(
                    select(ComplaintFeedback).where(
                        ComplaintFeedback.complaint_id.in_(complaint_ids)
                    )
                )
            ).all()
        )

    documents = await _load_customer_documents(
        db,
        org_id=org_id,
        customer_id=customer_id,
        can_see_all_docs=can_see_all_docs,
        caller_id=caller_id,
    )

    cfm = sum(1 for i in inquiries if i.outcome == CFM)
    los = sum(1 for i in inquiries if i.outcome == LOS)
    cnl = sum(1 for i in inquiries if i.outcome == CNL)
    open_inq = sum(1 for i in inquiries if i.outcome == NA)
    closed_den = cfm + los + cnl
    conversion_rate = round(cfm / closed_den, 4) if closed_den else None

    confirmed_totals: dict[str, Decimal] = defaultdict(Decimal)
    invoiced_totals: dict[str, Decimal] = defaultdict(Decimal)
    last_order_at: datetime | None = None
    timestamps: list[datetime] = []

    for i in inquiries:
        timestamps.append(as_utc(i.created_at))
        if i.closed_at:
            timestamps.append(as_utc(i.closed_at))
        if i.outcome == CFM:
            confirmed_totals[i.currency or "INR"] += Decimal(str(i.confirmed_amount or 0))
            order_ts = as_utc(i.closed_at or i.updated_at or i.created_at)
            if last_order_at is None or order_ts > last_order_at:
                last_order_at = order_ts

    for a in activities:
        timestamps.append(as_utc(a.occurred_at))
    for c in complaints:
        timestamps.append(as_utc(c.created_at))
    for d in documents:
        timestamps.append(as_utc(d.created_at))
        if d.doc_type == DocumentType.INVOICE:
            rev = _current_revision(d)
            if rev is not None and rev.status in _BILLED_INVOICE_STATUSES:
                invoiced_totals[rev.currency or "INR"] += Decimal(str(rev.grand_total or 0))

    last_interaction_at = max(timestamps) if timestamps else None
    churn_status, inactivity_days = classify_churn(
        last_activity_at=last_interaction_at,
        is_active=customer.is_active,
        now=now,
        churn_days=churn_days,
    )

    ratings = [f.rating for f in feedbacks if f.rating is not None]
    avg_rating = round(sum(ratings) / len(ratings), 2) if ratings else None
    acceptance_rate = (
        round(sum(1 for f in feedbacks if f.resolution_accepted) / len(feedbacks), 4)
        if feedbacks
        else None
    )

    currencies = sorted(set(confirmed_totals) | set(invoiced_totals))
    return {
        "customer_id": str(customer.id),
        "customer_no": customer.customer_no,
        "customer_name": customer.name,
        "is_active": customer.is_active,
        "conversion": {
            "total_inquiries": len(inquiries),
            "open": open_inq,
            "cfm": cfm,
            "los": los,
            "cnl": cnl,
            "denominator": closed_den,
            "rate": conversion_rate,
            "repeat_order_customer": cfm >= 2,
        },
        "churn": {
            "status": churn_status,
            "churn_days_threshold": churn_days,
            "inactivity_days": inactivity_days,
            "last_interaction_at": (
                last_interaction_at.isoformat() if last_interaction_at else None
            ),
            "last_order_at": last_order_at.isoformat() if last_order_at else None,
        },
        "service_ratings": {
            "total_complaints": len(complaints),
            "open_complaints": sum(1 for c in complaints if c.status == TicketStatus.OPEN),
            "closed_complaints": sum(1 for c in complaints if c.status == TicketStatus.CLOSED),
            "feedback_count": len(feedbacks),
            "rating_count": len(ratings),
            "avg_rating": avg_rating,
            "resolution_acceptance_rate": acceptance_rate,
        },
        "lifetime_value": [
            {
                "currency": cur,
                "confirmed_order_value": _money(confirmed_totals[cur]),
                "invoiced_value": _money(invoiced_totals[cur]),
            }
            for cur in currencies
        ],
    }


async def build_customers_report(
    db: AsyncSession,
    *,
    org_id: UUID,
    churn_days: int = 90,
    date_from: datetime | None = None,
    date_to: datetime | None = None,
    is_active: bool | None = None,
    scope_inquiry_owner: UUID | None = None,
    scope_complaint_user: UUID | None = None,
    can_see_all_docs: bool = True,
    caller_id: UUID | None = None,
) -> dict[str, Any]:
    """Organization-wide customer analytics report (churn, conversion rate, ratings, financials)."""
    now = utcnow()
    cust_q = select(Customer).where(Customer.org_id == org_id)
    if is_active is not None:
        cust_q = cust_q.where(Customer.is_active.is_(is_active))
    if date_from is not None:
        cust_q = cust_q.where(Customer.created_at >= date_from)
    if date_to is not None:
        cust_q = cust_q.where(Customer.created_at <= date_to)
    customers = list((await db.scalars(cust_q.order_by(Customer.name.asc()))).all())

    if not customers:
        return {
            "churn_days_threshold": churn_days,
            "summary": {
                "total_customers": 0,
                "active_customers": 0,
                "at_risk_customers": 0,
                "churned_customers": 0,
                "new_customers": 0,
                "churn_rate": None,
                "repeat_customers": 0,
                "overall_conversion_rate": None,
                "overall_avg_rating": None,
            },
            "totals_by_currency": [],
            "customers": [],
        }

    cust_ids = [c.id for c in customers]

    inq_q = select(Inquiry).where(Inquiry.customer_id.in_(cust_ids))
    if scope_inquiry_owner is not None:
        inq_q = inq_q.where(Inquiry.owner_id == scope_inquiry_owner)
    inquiries = list((await db.scalars(inq_q)).all())
    inquiries_by_cust: dict[UUID, list[Inquiry]] = defaultdict(list)
    inq_to_cust: dict[UUID, UUID] = {}
    for i in inquiries:
        inquiries_by_cust[i.customer_id].append(i)
        inq_to_cust[i.id] = i.customer_id

    act_times_by_cust: dict[UUID, list[datetime]] = defaultdict(list)
    if inq_to_cust:
        acts = await db.execute(
            select(Activity.inquiry_id, Activity.occurred_at).where(
                Activity.inquiry_id.in_(list(inq_to_cust)),
                Activity.is_voided.is_(False),
                Activity.superseded_by_id.is_(None),
            )
        )
        for inq_id, occ in acts.all():
            act_times_by_cust[inq_to_cust[inq_id]].append(as_utc(occ))

    comp_q = select(Complaint).where(Complaint.customer_id.in_(cust_ids))
    if scope_complaint_user is not None:
        comp_q = comp_q.where(complaint_scope_filter(scope_complaint_user))
    complaints = list((await db.scalars(comp_q)).all())
    comps_by_cust: dict[UUID, list[Complaint]] = defaultdict(list)
    comp_to_cust: dict[UUID, UUID] = {}
    for c in complaints:
        comps_by_cust[c.customer_id].append(c)
        comp_to_cust[c.id] = c.customer_id

    ratings_by_cust: dict[UUID, list[int]] = defaultdict(list)
    if comp_to_cust:
        fb_rows = await db.execute(
            select(ComplaintFeedback.complaint_id, ComplaintFeedback.rating).where(
                ComplaintFeedback.complaint_id.in_(list(comp_to_cust)),
                ComplaintFeedback.rating.is_not(None),
            )
        )
        for comp_id, rating in fb_rows.all():
            ratings_by_cust[comp_to_cust[comp_id]].append(int(rating))

    docs = await _load_customer_documents(
        db,
        org_id=org_id,
        can_see_all_docs=can_see_all_docs,
        caller_id=caller_id,
    )
    docs_by_cust: dict[UUID, list[Document]] = defaultdict(list)
    for d in docs:
        if d.customer_id in set(cust_ids):
            docs_by_cust[d.customer_id].append(d)

    status_counts = {"ACTIVE": 0, "AT_RISK": 0, "CHURNED": 0, "NEW": 0}
    total_cfm = total_closed = repeat_customers = 0
    all_ratings: list[int] = []
    agg_confirmed: dict[str, Decimal] = defaultdict(Decimal)
    agg_invoiced: dict[str, Decimal] = defaultdict(Decimal)
    rows_out: list[dict[str, Any]] = []

    for c in customers:
        c_inqs = inquiries_by_cust[c.id]
        c_comps = comps_by_cust[c.id]
        c_docs = docs_by_cust[c.id]
        c_ratings = ratings_by_cust[c.id]
        all_ratings.extend(c_ratings)

        cfm = sum(1 for i in c_inqs if i.outcome == CFM)
        los = sum(1 for i in c_inqs if i.outcome == LOS)
        cnl = sum(1 for i in c_inqs if i.outcome == CNL)
        closed = cfm + los + cnl
        total_cfm += cfm
        total_closed += closed
        if cfm >= 2:
            repeat_customers += 1

        confirmed_cur: dict[str, Decimal] = defaultdict(Decimal)
        invoiced_cur: dict[str, Decimal] = defaultdict(Decimal)
        times = list(act_times_by_cust[c.id])
        for i in c_inqs:
            times.append(as_utc(i.created_at))
            if i.closed_at:
                times.append(as_utc(i.closed_at))
            if i.outcome == CFM:
                cur = i.currency or "INR"
                amt = Decimal(str(i.confirmed_amount or 0))
                confirmed_cur[cur] += amt
                agg_confirmed[cur] += amt
        for comp in c_comps:
            times.append(as_utc(comp.created_at))
        for doc in c_docs:
            times.append(as_utc(doc.created_at))
            if doc.doc_type == DocumentType.INVOICE:
                rev = _current_revision(doc)
                if rev is not None and rev.status in _BILLED_INVOICE_STATUSES:
                    cur = rev.currency or "INR"
                    amt = Decimal(str(rev.grand_total or 0))
                    invoiced_cur[cur] += amt
                    agg_invoiced[cur] += amt

        last_at = max(times) if times else None
        churn_status, inactivity_days = classify_churn(
            last_activity_at=last_at, is_active=c.is_active, now=now, churn_days=churn_days
        )
        status_counts[churn_status] += 1

        sort_val = sum(confirmed_cur.values(), Decimal("0"))
        rows_out.append(
            {
                "customer_id": str(c.id),
                "customer_no": c.customer_no,
                "name": c.name,
                "is_active": c.is_active,
                "churn_status": churn_status,
                "inactivity_days": inactivity_days,
                "inquiries_total": len(c_inqs),
                "cfm": cfm,
                "los": los,
                "cnl": cnl,
                "conversion_rate": round(cfm / closed, 4) if closed else None,
                "complaints_total": len(c_comps),
                "avg_rating": round(sum(c_ratings) / len(c_ratings), 2) if c_ratings else None,
                "confirmed_by_currency": {
                    cur: _money(v) for cur, v in sorted(confirmed_cur.items())
                },
                "invoiced_by_currency": {
                    cur: _money(v) for cur, v in sorted(invoiced_cur.items())
                },
                "_sort": sort_val,
            }
        )

    rows_out.sort(key=lambda r: (-r["_sort"], r["name"].lower()))
    for r in rows_out:
        r.pop("_sort", None)

    total_n = len(customers)
    all_currencies = sorted(set(agg_confirmed) | set(agg_invoiced))
    return {
        "churn_days_threshold": churn_days,
        "summary": {
            "total_customers": total_n,
            "active_customers": status_counts["ACTIVE"],
            "at_risk_customers": status_counts["AT_RISK"],
            "churned_customers": status_counts["CHURNED"],
            "new_customers": status_counts["NEW"],
            "churn_rate": round(status_counts["CHURNED"] / total_n, 4) if total_n else None,
            "repeat_customers": repeat_customers,
            "overall_conversion_rate": (
                round(total_cfm / total_closed, 4) if total_closed else None
            ),
            "overall_avg_rating": (
                round(sum(all_ratings) / len(all_ratings), 2) if all_ratings else None
            ),
        },
        "totals_by_currency": [
            {
                "currency": cur,
                "confirmed_order_value": _money(agg_confirmed[cur]),
                "invoiced_value": _money(agg_invoiced[cur]),
            }
            for cur in all_currencies
        ],
        "customers": rows_out,
    }
