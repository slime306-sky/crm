"""Complaint categories, handler profiles, the auto-assignment switch and handler eligibility."""

from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from os_crm.core.errors import CRMError, not_found
from os_crm.model import (
    Complaint,
    ComplaintCategory,
    ComplaintCategoryHandler,
    ComplaintCategoryProduct,
    ComplaintHandler,
    ComplaintSettings,
    Product,
    TicketStatus,
)
from os_crm.services.access import has

HANDLE_PERMISSION = "crm.complaint.handle"


async def lock_routing(db: AsyncSession) -> ComplaintSettings:
    """Lock the settings row. Every change to routing inputs or workload takes this first."""
    settings = await db.scalar(
        select(ComplaintSettings).where(ComplaintSettings.id == 1).with_for_update()
    )
    if settings is None:  # migration seeds it; recreate defensively
        settings = ComplaintSettings(id=1, auto_assignment_enabled=True)
        db.add(settings)
        await db.flush()
    return settings


async def read_settings(db: AsyncSession) -> ComplaintSettings:
    """The settings row without locking it (falls back to the locking path if it is missing)."""
    settings = await db.get(ComplaintSettings, 1)
    return settings if settings is not None else await lock_routing(db)


# --- categories ------------------------------------------------------------------------


async def category_mappings(db: AsyncSession, category_id: UUID) -> tuple[list[UUID], list[UUID]]:
    products = (
        await db.scalars(
            select(ComplaintCategoryProduct.product_id)
            .where(ComplaintCategoryProduct.category_id == category_id)
            .order_by(ComplaintCategoryProduct.product_id)
        )
    ).all()
    handlers = (
        await db.scalars(
            select(ComplaintCategoryHandler.user_id)
            .where(
                ComplaintCategoryHandler.category_id == category_id,
                ComplaintCategoryHandler.is_active.is_(True),
            )
            .order_by(ComplaintCategoryHandler.user_id)
        )
    ).all()
    return list(products), list(handlers)


async def category_response(db: AsyncSession, category: ComplaintCategory) -> dict:
    products, handlers = await category_mappings(db, category.id)
    return {
        "id": category.id,
        "code": category.code,
        "name": category.name,
        "description": category.description,
        "complaint_type": category.complaint_type,
        "product_scope": category.product_scope,
        "requires_sale": category.requires_sale,
        "is_active": category.is_active,
        "product_ids": products,
        "handler_ids": handlers,
    }


async def set_category_products(db: AsyncSession, category_id: UUID, product_ids: list[UUID]):
    wanted = set(product_ids)
    if wanted:
        found = set((await db.scalars(select(Product.id).where(Product.id.in_(wanted)))).all())
        missing = wanted - found
        if missing:
            raise CRMError(
                422,
                "validation",
                "Unknown product.",
                field_errors={"product_ids": f"Unknown: {', '.join(map(str, missing))}"},
            )
    rows = (
        await db.scalars(
            select(ComplaintCategoryProduct).where(
                ComplaintCategoryProduct.category_id == category_id
            )
        )
    ).all()
    for row in rows:
        if row.product_id not in wanted:
            await db.delete(row)
        else:
            wanted.discard(row.product_id)
    for product_id in wanted:
        db.add(ComplaintCategoryProduct(category_id=category_id, product_id=product_id))
    await db.flush()


async def set_category_handlers(db: AsyncSession, category_id: UUID, user_ids: list[UUID]):
    """Mappings are never deleted: left-out handlers become inactive (history stays readable)."""
    wanted = set(user_ids)
    rows = (
        await db.scalars(
            select(ComplaintCategoryHandler).where(
                ComplaintCategoryHandler.category_id == category_id
            )
        )
    ).all()
    for row in rows:
        row.is_active = row.user_id in wanted
        wanted.discard(row.user_id)
    for user_id in wanted:
        db.add(ComplaintCategoryHandler(category_id=category_id, user_id=user_id, is_active=True))
    await db.flush()


async def get_category(db: AsyncSession, category_id: UUID) -> ComplaintCategory:
    category = await db.get(ComplaintCategory, category_id)
    if category is None:
        raise not_found("Complaint category")
    return category


# --- handler profiles ------------------------------------------------------------------


async def upsert_handler(
    db: AsyncSession, user_id: UUID, *, display_name, is_available, sequence, actor_id
) -> ComplaintHandler:
    await lock_routing(db)
    clash = await db.scalar(
        select(ComplaintHandler).where(
            ComplaintHandler.assignment_sequence == sequence, ComplaintHandler.user_id != user_id
        )
    )
    if clash is not None:
        raise CRMError(
            409, "duplicate_sequence", f"Sequence {sequence} is already used by another handler."
        )
    handler = await db.scalar(select(ComplaintHandler).where(ComplaintHandler.user_id == user_id))
    if handler is None:
        handler = ComplaintHandler(user_id=user_id)
        db.add(handler)
    handler.display_name = display_name
    handler.is_available = is_available
    handler.assignment_sequence = sequence
    handler.updated_by = actor_id
    await db.flush()
    return handler


async def handler_workload(db: AsyncSession, handlers: list[ComplaintHandler]) -> list[dict]:
    ids = [h.user_id for h in handlers]
    open_counts = dict(
        (
            await db.execute(
                select(Complaint.assigned_employee_id, func.count(Complaint.id))
                .where(
                    Complaint.status == TicketStatus.OPEN,
                    Complaint.assigned_employee_id.in_(ids),
                )
                .group_by(Complaint.assigned_employee_id)
            )
        ).all()
    )
    resolved: dict[UUID, dict[str, int]] = {}
    rows = await db.execute(
        select(Complaint.credited_employee_id, Complaint.category_id, func.count(Complaint.id))
        .where(
            Complaint.status == TicketStatus.CLOSED,
            Complaint.credited_employee_id.in_(ids),
        )
        .group_by(Complaint.credited_employee_id, Complaint.category_id)
    )
    for user_id, category_id, count in rows.all():
        resolved.setdefault(user_id, {})[str(category_id)] = count
    return [
        {
            "user_id": h.user_id,
            "display_name": h.display_name,
            "is_available": h.is_available,
            "assignment_sequence": h.assignment_sequence,
            "open_count": open_counts.get(h.user_id, 0),
            "resolved_by_category": resolved.get(h.user_id, {}),
        }
        for h in handlers
    ]


# --- eligibility -----------------------------------------------------------------------


async def eligible_handlers(db: AsyncSession, acm_db: AsyncSession, category_id) -> list[UUID]:
    """Available profile + active category mapping + ACM ``crm.complaint.handle``.

    Ordered by assignment sequence.
    """
    rows = (
        await db.scalars(
            select(ComplaintHandler.user_id)
            .join(
                ComplaintCategoryHandler,
                ComplaintCategoryHandler.user_id == ComplaintHandler.user_id,
            )
            .where(
                ComplaintCategoryHandler.category_id == UUID(str(category_id)),
                ComplaintCategoryHandler.is_active.is_(True),
                ComplaintHandler.is_available.is_(True),
            )
            .order_by(ComplaintHandler.assignment_sequence)
        )
    ).all()
    return [user_id for user_id in rows if await has(acm_db, user_id, HANDLE_PERMISSION)]


async def is_eligible(db: AsyncSession, acm_db: AsyncSession, category_id, user_id: UUID) -> bool:
    return user_id in await eligible_handlers(db, acm_db, category_id)
