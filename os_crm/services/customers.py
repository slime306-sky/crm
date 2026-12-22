from typing import Any
from uuid import UUID

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from os_crm.core.errors import not_found
from os_crm.model import Customer
from os_crm.services.numbering import next_customer_no


async def create_customer(
    db: AsyncSession, data: dict[str, Any], actor_id: UUID | None, origin: str
) -> Customer:
    customer = Customer(
        **data,
        customer_no=await next_customer_no(db),
        created_by=actor_id,
        origin=origin,
        is_active=True,
    )
    db.add(customer)
    await db.flush()
    return customer


async def get_customer(db: AsyncSession, customer_id: UUID) -> Customer:
    customer = await db.get(Customer, customer_id)
    if customer is None:
        raise not_found("Customer")
    return customer


async def search_customers(
    db: AsyncSession,
    search: str | None,
    *,
    limit: int = 50,
    offset: int = 0,
    active_only: bool = True,
) -> tuple[list[Customer], int]:
    query = select(Customer)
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
