"""Unified parameterized history search across customers, inquiries, complaints, and documents."""

from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from os_crm.model import (
    Complaint,
    ComplaintHistory,
    Customer,
    CustomerHistory,
    Document,
    DocumentEvent,
    HistoryEvent,
    Inquiry,
)
from os_crm.services.complaints import scope_filter as complaint_scope_filter
from os_crm.services.history import as_utc


async def search_history(
    db: AsyncSession,
    *,
    org_id: UUID,
    entity_type: str | None = None,
    customer_id: UUID | None = None,
    inquiry_id: UUID | None = None,
    complaint_id: UUID | None = None,
    document_id: UUID | None = None,
    actor_id: UUID | None = None,
    event_type: str | None = None,
    date_from: datetime | None = None,
    date_to: datetime | None = None,
    scope_inquiry_owner: UUID | None = None,
    scope_complaint_user: UUID | None = None,
    can_see_all_docs: bool = False,
    caller_id: UUID | None = None,
    order: str = "desc",
    limit: int = 50,
    offset: int = 0,
) -> tuple[list[dict[str, Any]], int]:
    """Query unified audit history across CRM entities according to parameters."""
    wanted = entity_type.strip().lower() if entity_type else None
    ev_filter = event_type.strip() if event_type and event_type.strip() else None

    include_customer = (
        wanted in (None, "customer")
        and inquiry_id is None
        and complaint_id is None
        and document_id is None
    )
    include_inquiry = (
        wanted in (None, "inquiry") and complaint_id is None and document_id is None
    )
    include_complaint = wanted in (None, "complaint") and document_id is None
    include_document = wanted in (None, "document") and complaint_id is None

    items: list[dict[str, Any]] = []

    if include_customer:
        q = (
            select(CustomerHistory, Customer.org_id)
            .join(Customer, Customer.id == CustomerHistory.customer_id)
            .where(Customer.org_id == org_id)
        )
        if customer_id is not None:
            q = q.where(CustomerHistory.customer_id == customer_id)
        if actor_id is not None:
            q = q.where(CustomerHistory.actor_id == actor_id)
        if ev_filter:
            q = q.where(CustomerHistory.event_type == ev_filter)
        if date_from is not None:
            q = q.where(CustomerHistory.occurred_at >= date_from)
        if date_to is not None:
            q = q.where(CustomerHistory.occurred_at <= date_to)
        for ev, _org in (await db.execute(q)).all():
            items.append(
                {
                    "id": ev.id,
                    "entity_type": "customer",
                    "entity_id": ev.customer_id,
                    "customer_id": ev.customer_id,
                    "event_type": ev.event_type,
                    "actor_id": ev.actor_id,
                    "occurred_at": as_utc(ev.occurred_at),
                    "reason": ev.reason,
                    "changes": ev.changes,
                    "ref_id": ev.ref_id,
                }
            )

    if include_inquiry:
        q = (
            select(HistoryEvent, Inquiry.customer_id)
            .join(Inquiry, Inquiry.id == HistoryEvent.inquiry_id)
            .join(Customer, Customer.id == Inquiry.customer_id)
            .where(Customer.org_id == org_id)
        )
        if scope_inquiry_owner is not None:
            q = q.where(Inquiry.owner_id == scope_inquiry_owner)
        if customer_id is not None:
            q = q.where(Inquiry.customer_id == customer_id)
        if inquiry_id is not None:
            q = q.where(HistoryEvent.inquiry_id == inquiry_id)
        if actor_id is not None:
            q = q.where(HistoryEvent.actor_id == actor_id)
        if ev_filter:
            q = q.where(HistoryEvent.event_type == ev_filter)
        if date_from is not None:
            q = q.where(HistoryEvent.occurred_at >= date_from)
        if date_to is not None:
            q = q.where(HistoryEvent.occurred_at <= date_to)
        for ev, cid in (await db.execute(q)).all():
            items.append(
                {
                    "id": ev.id,
                    "entity_type": "inquiry",
                    "entity_id": ev.inquiry_id,
                    "customer_id": cid,
                    "event_type": ev.event_type,
                    "actor_id": ev.actor_id,
                    "occurred_at": as_utc(ev.occurred_at),
                    "reason": ev.reason,
                    "changes": ev.changes,
                    "ref_id": ev.ref_id,
                }
            )

    if include_complaint:
        q = (
            select(ComplaintHistory, Complaint.customer_id)
            .join(Complaint, Complaint.id == ComplaintHistory.complaint_id)
            .join(Customer, Customer.id == Complaint.customer_id)
            .where(Customer.org_id == org_id)
        )
        if scope_complaint_user is not None:
            q = q.where(complaint_scope_filter(scope_complaint_user))
        if customer_id is not None:
            q = q.where(Complaint.customer_id == customer_id)
        if inquiry_id is not None:
            q = q.where(Complaint.sale_id == inquiry_id)
        if complaint_id is not None:
            q = q.where(ComplaintHistory.complaint_id == complaint_id)
        if actor_id is not None:
            q = q.where(ComplaintHistory.actor_id == actor_id)
        if ev_filter:
            q = q.where(ComplaintHistory.event_type == ev_filter)
        if date_from is not None:
            q = q.where(ComplaintHistory.occurred_at >= date_from)
        if date_to is not None:
            q = q.where(ComplaintHistory.occurred_at <= date_to)
        for ev, cid in (await db.execute(q)).all():
            items.append(
                {
                    "id": ev.id,
                    "entity_type": "complaint",
                    "entity_id": ev.complaint_id,
                    "customer_id": cid,
                    "event_type": ev.event_type,
                    "actor_id": ev.actor_id,
                    "occurred_at": as_utc(ev.occurred_at),
                    "reason": ev.reason,
                    "changes": ev.changes,
                    "ref_id": None,
                }
            )

    if include_document:
        q = (
            select(DocumentEvent, Document.customer_id)
            .join(Document, Document.id == DocumentEvent.document_id)
            .join(Inquiry, Inquiry.id == Document.inquiry_id)
            .where(Document.org_id == org_id)
        )
        if not can_see_all_docs and caller_id is not None:
            q = q.where((Document.created_by == caller_id) | (Inquiry.owner_id == caller_id))
        if customer_id is not None:
            q = q.where(Document.customer_id == customer_id)
        if inquiry_id is not None:
            q = q.where(Document.inquiry_id == inquiry_id)
        if document_id is not None:
            q = q.where(DocumentEvent.document_id == document_id)
        if actor_id is not None:
            q = q.where(DocumentEvent.actor_id == actor_id)
        if ev_filter:
            q = q.where(DocumentEvent.action == ev_filter)
        if date_from is not None:
            q = q.where(DocumentEvent.occurred_at >= date_from)
        if date_to is not None:
            q = q.where(DocumentEvent.occurred_at <= date_to)
        for ev, cid in (await db.execute(q)).all():
            items.append(
                {
                    "id": ev.id,
                    "entity_type": "document",
                    "entity_id": ev.document_id,
                    "customer_id": cid,
                    "event_type": ev.action,
                    "actor_id": ev.actor_id,
                    "occurred_at": as_utc(ev.occurred_at),
                    "reason": None,
                    "changes": {
                        "previous_state": ev.previous_state,
                        "new_state": ev.new_state,
                        "metadata": ev.event_metadata,
                    },
                    "ref_id": ev.revision_id,
                }
            )

    reverse = order != "asc"
    items.sort(key=lambda row: (row["occurred_at"], str(row["id"])), reverse=reverse)
    total = len(items)
    return items[offset : offset + limit], total
