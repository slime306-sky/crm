from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from os_crm.core.errors import not_found
from os_crm.model import (
    DEFAULT_ORG_ID,
    Activity,
    Complaint,
    ComplaintHistory,
    Customer,
    CustomerHistory,
    Document,
    DocumentDelivery,
    DocumentRevision,
    HistoryEvent,
    Inquiry,
)
from os_crm.services import access
from os_crm.services.complaints import scope_filter as complaint_scope_filter
from os_crm.services.history import as_utc, jsonable, request_id_var, utcnow
from os_crm.services.numbering import next_customer_no


async def record_history(
    db: AsyncSession,
    customer_id: UUID,
    event_type: str,
    actor_id: UUID | None,
    *,
    changes: dict[str, Any] | None = None,
    reason: str | None = None,
    ref_id: UUID | None = None,
    occurred_at: datetime | None = None,
) -> CustomerHistory:
    event = CustomerHistory(
        customer_id=customer_id,
        event_type=event_type,
        actor_id=actor_id,
        occurred_at=occurred_at or utcnow(),
        reason=reason,
        changes=jsonable(changes) if changes is not None else None,
        ref_id=ref_id,
        correlation_id=request_id_var.get(),
    )
    db.add(event)
    await db.flush()
    return event


async def create_customer(
    db: AsyncSession,
    data: dict[str, Any],
    actor_id: UUID | None,
    origin: str,
    *,
    org_id: UUID = DEFAULT_ORG_ID,
) -> Customer:
    customer = Customer(
        **data,
        org_id=org_id,
        customer_no=await next_customer_no(db),
        created_by=actor_id,
        origin=origin,
        is_active=True,
    )
    db.add(customer)
    await db.flush()
    await record_history(
        db,
        customer.id,
        "created",
        actor_id,
        changes={"customer_no": customer.customer_no, "origin": origin, **data},
    )
    return customer


async def get_customer(
    db: AsyncSession, customer_id: UUID, *, org_id: UUID | None = None
) -> Customer:
    customer = await db.get(Customer, customer_id)
    if customer is None:
        raise not_found("Customer")
    if org_id is not None:
        access.require_org_access(customer.org_id, org_id)
    return customer


def _mask_secret(value: str | None, *, keep_last: int = 4) -> str | None:
    if not value:
        return value
    cleaned = value.strip()
    if len(cleaned) <= keep_last:
        return "*" * len(cleaned)
    return ("*" * max(4, len(cleaned) - keep_last)) + cleaned[-keep_last:]


def _mask_email(value: str | None) -> str | None:
    if not value or "@" not in value:
        return _mask_secret(value, keep_last=2)
    local, domain = value.split("@", 1)
    prefix = local[:1] if local else ""
    return f"{prefix}***@{domain}"


def serialize_customer(customer: Customer, *, mask_pii: bool = False) -> dict[str, Any]:
    """Serialize a Customer ORM row, optionally masking sensitive PII fields."""
    from os_crm.schema.customers import CustomerResponse

    data = CustomerResponse.model_validate(customer).model_dump()
    if mask_pii:
        data["phone"] = _mask_secret(data.get("phone"))
        data["whatsapp_number"] = _mask_secret(data.get("whatsapp_number"))
        data["email"] = _mask_email(data.get("email"))
        data["tax_id"] = _mask_secret(data.get("tax_id"))
        if data.get("site_address"):
            data["site_address"] = "***"
        if data.get("billing_address"):
            data["billing_address"] = "***"
    return data


async def search_customers(
    db: AsyncSession,
    search: str | None,
    *,
    org_id: UUID | None = None,
    limit: int = 50,
    offset: int = 0,
    active_only: bool = True,
) -> tuple[list[Customer], int]:
    query = select(Customer)
    if org_id is not None:
        query = query.where(Customer.org_id == org_id)
    if active_only:
        query = query.where(Customer.is_active.is_(True))
    if search:
        pattern = f"%{search.strip()}%"
        query = query.where(
            or_(
                Customer.name.ilike(pattern),
                Customer.customer_no.ilike(pattern),
                Customer.contact_person.ilike(pattern),
                Customer.phone.ilike(pattern),
                Customer.city.ilike(pattern),
            )
        )
    total = await db.scalar(select(func.count()).select_from(query.subquery()))
    rows = await db.scalars(query.order_by(Customer.name.asc()).limit(limit).offset(offset))
    return list(rows.all()), int(total or 0)


def apply_update(customer: Customer, changes: dict[str, Any]) -> dict[str, Any]:
    diff: dict[str, Any] = {}
    for field, value in changes.items():
        before = getattr(customer, field)
        if before != value:
            diff[field] = {"before": before, "after": value}
            setattr(customer, field, value)
    return diff


async def update_customer(
    db: AsyncSession,
    customer: Customer,
    changes: dict[str, Any],
    *,
    actor_id: UUID | None,
    reason: str | None = None,
) -> dict[str, Any]:
    diff = apply_update(customer, changes)
    if diff:
        await db.flush()
        await record_history(
            db,
            customer.id,
            "updated",
            actor_id,
            changes=diff,
            reason=reason,
        )
    return diff


async def list_history(
    db: AsyncSession,
    customer_id: UUID,
    *,
    org_id: UUID | None = None,
    event_type: str | None = None,
    date_from: datetime | None = None,
    date_to: datetime | None = None,
    limit: int = 50,
    offset: int = 0,
) -> tuple[list[CustomerHistory], int]:
    await get_customer(db, customer_id, org_id=org_id)
    query = select(CustomerHistory).where(CustomerHistory.customer_id == customer_id)
    if event_type:
        query = query.where(CustomerHistory.event_type == event_type)
    if date_from is not None:
        query = query.where(CustomerHistory.occurred_at >= date_from)
    if date_to is not None:
        query = query.where(CustomerHistory.occurred_at <= date_to)
    total = await db.scalar(select(func.count()).select_from(query.subquery()))
    rows = await db.scalars(
        query.order_by(CustomerHistory.occurred_at.desc(), CustomerHistory.id.desc())
        .limit(limit)
        .offset(offset)
    )
    return list(rows.all()), int(total or 0)


async def list_interactions(
    db: AsyncSession,
    customer_id: UUID,
    *,
    kind: str | None = None,
    date_from: datetime | None = None,
    date_to: datetime | None = None,
    scope_inquiry_owner: UUID | None = None,
    scope_complaint_user: UUID | None = None,
    can_see_all_docs: bool = False,
    caller_id: UUID | None = None,
    org_id: UUID | None = None,
    order: str = "desc",
    limit: int = 50,
    offset: int = 0,
) -> tuple[list[dict[str, Any]], int]:
    """Build a unified chronological interaction timeline for one customer."""
    await get_customer(db, customer_id, org_id=org_id)
    wanted = kind.strip().lower() if kind else None
    items: list[dict[str, Any]] = []

    if wanted in (None, "customer"):
        q = select(CustomerHistory).where(CustomerHistory.customer_id == customer_id)
        if date_from is not None:
            q = q.where(CustomerHistory.occurred_at >= date_from)
        if date_to is not None:
            q = q.where(CustomerHistory.occurred_at <= date_to)
        for ev in (await db.scalars(q)).all():
            items.append(
                {
                    "kind": "customer",
                    "entity_type": "customer",
                    "entity_id": ev.customer_id,
                    "event_type": ev.event_type,
                    "occurred_at": as_utc(ev.occurred_at),
                    "actor_id": ev.actor_id,
                    "summary": f"Customer {ev.event_type.replace('_', ' ')}",
                    "metadata": {"changes": ev.changes, "reason": ev.reason, "ref_id": ev.ref_id},
                }
            )

    if wanted in (None, "activity"):
        q = (
            select(Activity, Inquiry.inquiry_no)
            .join(Inquiry, Inquiry.id == Activity.inquiry_id)
            .where(Inquiry.customer_id == customer_id)
        )
        if scope_inquiry_owner is not None:
            q = q.where(Inquiry.owner_id == scope_inquiry_owner)
        if date_from is not None:
            q = q.where(Activity.occurred_at >= date_from)
        if date_to is not None:
            q = q.where(Activity.occurred_at <= date_to)
        for act, inq_no in (await db.execute(q)).all():
            remark_snippet = (act.remark or "").strip()[:120]
            summary = f"{act.channel} ({act.execution_status}) on {inq_no}"
            if remark_snippet:
                summary = f"{summary}: {remark_snippet}"
            items.append(
                {
                    "kind": "activity",
                    "entity_type": "inquiry",
                    "entity_id": act.inquiry_id,
                    "event_type": f"activity_{act.channel.lower()}",
                    "occurred_at": as_utc(act.occurred_at),
                    "actor_id": act.reporter_id,
                    "summary": summary,
                    "metadata": {
                        "activity_id": str(act.id),
                        "inquiry_no": inq_no,
                        "channel": act.channel,
                        "execution_status": act.execution_status,
                        "response_code": act.response_code,
                        "is_voided": act.is_voided,
                        "origin": act.origin,
                    },
                }
            )

    if wanted in (None, "inquiry"):
        q = (
            select(HistoryEvent, Inquiry.inquiry_no)
            .join(Inquiry, Inquiry.id == HistoryEvent.inquiry_id)
            .where(
                Inquiry.customer_id == customer_id,
                HistoryEvent.event_type.notin_(("activity_added", "activity_corrected")),
            )
        )
        if scope_inquiry_owner is not None:
            q = q.where(Inquiry.owner_id == scope_inquiry_owner)
        if date_from is not None:
            q = q.where(HistoryEvent.occurred_at >= date_from)
        if date_to is not None:
            q = q.where(HistoryEvent.occurred_at <= date_to)
        for ev, inq_no in (await db.execute(q)).all():
            items.append(
                {
                    "kind": "inquiry",
                    "entity_type": "inquiry",
                    "entity_id": ev.inquiry_id,
                    "event_type": ev.event_type,
                    "occurred_at": as_utc(ev.occurred_at),
                    "actor_id": ev.actor_id,
                    "summary": f"Inquiry {inq_no}: {ev.event_type.replace('_', ' ')}",
                    "metadata": {
                        "inquiry_no": inq_no,
                        "changes": ev.changes,
                        "reason": ev.reason,
                        "ref_id": str(ev.ref_id) if ev.ref_id else None,
                    },
                }
            )

    if wanted in (None, "complaint"):
        q = (
            select(ComplaintHistory, Complaint.complaint_no)
            .join(Complaint, Complaint.id == ComplaintHistory.complaint_id)
            .where(Complaint.customer_id == customer_id)
        )
        if scope_complaint_user is not None:
            q = q.where(complaint_scope_filter(scope_complaint_user))
        if date_from is not None:
            q = q.where(ComplaintHistory.occurred_at >= date_from)
        if date_to is not None:
            q = q.where(ComplaintHistory.occurred_at <= date_to)
        for ev, comp_no in (await db.execute(q)).all():
            items.append(
                {
                    "kind": "complaint",
                    "entity_type": "complaint",
                    "entity_id": ev.complaint_id,
                    "event_type": ev.event_type,
                    "occurred_at": as_utc(ev.occurred_at),
                    "actor_id": ev.actor_id,
                    "summary": f"Complaint {comp_no}: {ev.event_type.replace('_', ' ')}",
                    "metadata": {
                        "complaint_no": comp_no,
                        "changes": ev.changes,
                        "reason": ev.reason,
                    },
                }
            )

    if wanted in (None, "delivery"):
        q = (
            select(
                DocumentDelivery,
                Document.id,
                Document.doc_type,
                Document.document_number,
                DocumentRevision.revision_no,
            )
            .join(DocumentRevision, DocumentRevision.id == DocumentDelivery.revision_id)
            .join(Document, Document.id == DocumentRevision.document_id)
            .join(Inquiry, Inquiry.id == Document.inquiry_id)
            .where(Document.customer_id == customer_id)
        )
        if org_id is not None:
            q = q.where(Document.org_id == org_id)
        if not can_see_all_docs and caller_id is not None:
            q = q.where((Document.created_by == caller_id) | (Inquiry.owner_id == caller_id))
        if date_from is not None:
            q = q.where(DocumentDelivery.created_at >= date_from)
        if date_to is not None:
            q = q.where(DocumentDelivery.created_at <= date_to)
        for delivery, doc_id, doc_type, doc_no, rev_no in (await db.execute(q)).all():
            when = as_utc(delivery.sent_at or delivery.created_at)
            items.append(
                {
                    "kind": "delivery",
                    "entity_type": "document",
                    "entity_id": doc_id,
                    "event_type": f"delivery_{delivery.status.lower()}",
                    "occurred_at": when,
                    "actor_id": delivery.requested_by,
                    "summary": (
                        f"{doc_type} {doc_no or doc_id} (rev {rev_no}) "
                        f"{delivery.status} via {delivery.channel}"
                    ),
                    "metadata": {
                        "delivery_id": str(delivery.id),
                        "revision_id": str(delivery.revision_id),
                        "channel": delivery.channel,
                        "status": delivery.status,
                        "recipient": delivery.recipient_snapshot,
                    },
                }
            )

    reverse = order != "asc"
    items.sort(key=lambda row: row["occurred_at"], reverse=reverse)
    total = len(items)
    return items[offset : offset + limit], total
