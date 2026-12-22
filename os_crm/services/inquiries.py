from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

from sqlalchemy import exists, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from os_crm.core.errors import CRMError, not_found
from os_crm.model import Inquiry, InquiryProduct
from os_crm.policy import INITIAL_STAGE, NA, POLICY_VERSION, ensure_open
from os_crm.services import history
from os_crm.services.history import utcnow
from os_crm.services.masters import get_active_product, validate_codes
from os_crm.services.numbering import next_inquiry_no

# Master fields CRM users may edit with PATCH. Stage and outcome are never among them.
EDITABLE_FIELDS = (
    "source_code",
    "application_type_code",
    "site_area",
    "site_city",
    "site_state",
    "site_country",
    "requirement",
    "estimated_amount",
    "currency",
    "owner_id",
)


async def _validate_inquiry_codes(db: AsyncSession, data: dict[str, Any]) -> None:
    await validate_codes(
        db,
        {
            "source_code": ("SOURCE", data.get("source_code")),
            "application_type_code": ("APPLICATION_TYPE", data.get("application_type_code")),
        },
    )


async def _build_products(db: AsyncSession, products: list[dict[str, Any]]) -> list[InquiryProduct]:
    lines: list[InquiryProduct] = []
    for index, line in enumerate(products):
        try:
            await get_active_product(db, line["product_id"], line["unit_code"])
        except CRMError as error:
            if error.field_errors:
                error.field_errors = {
                    f"products.{index}.{key}": value for key, value in error.field_errors.items()
                }
            raise
        lines.append(
            InquiryProduct(
                product_id=line["product_id"],
                quantity=line["quantity"],
                unit_code=line["unit_code"],
            )
        )
    return lines


async def create_inquiry(
    db: AsyncSession,
    *,
    customer_id: UUID,
    owner_id: UUID,
    origin: str,
    actor_id: UUID,
    data: dict[str, Any],
    products: list[dict[str, Any]] | None = None,
    source_dar_entry_id: UUID | None = None,
) -> Inquiry:
    await _validate_inquiry_codes(db, data)
    now = utcnow()
    inquiry = Inquiry(
        inquiry_no=await next_inquiry_no(db, now.year),
        customer_id=customer_id,
        owner_id=owner_id,
        origin=origin,
        stage=INITIAL_STAGE,
        stage_entered_at=now,
        outcome=NA,
        policy_version=POLICY_VERSION,
        source_dar_entry_id=source_dar_entry_id,
        currency=data.get("currency") or "INR",
        **{key: data.get(key) for key in EDITABLE_FIELDS if key not in ("currency", "owner_id")},
    )
    inquiry.products = await _build_products(db, products or [])
    db.add(inquiry)
    await db.flush()
    await history.record(
        db,
        inquiry.id,
        "created",
        actor_id,
        changes={
            "inquiry_no": inquiry.inquiry_no,
            "customer_id": customer_id,
            "owner_id": owner_id,
            "origin": origin,
            "stage": inquiry.stage,
            "outcome": inquiry.outcome,
            "source_dar_entry_id": source_dar_entry_id,
            **{key: data.get(key) for key in EDITABLE_FIELDS if key in data},
        },
    )
    return inquiry


async def load_inquiry(db: AsyncSession, inquiry_id: UUID, *, for_update: bool = False) -> Inquiry:
    query = (
        select(Inquiry)
        .options(selectinload(Inquiry.products), selectinload(Inquiry.customer))
        .where(Inquiry.id == inquiry_id)
        .execution_options(populate_existing=True)
    )
    if for_update:
        query = query.with_for_update()
    inquiry = (await db.execute(query)).scalar_one_or_none()
    if inquiry is None:
        raise not_found("Inquiry")
    return inquiry


def check_version(inquiry: Inquiry, expected_version: int) -> None:
    if inquiry.version != expected_version:
        raise CRMError(
            409,
            "stale_version",
            f"The inquiry changed (version {inquiry.version}); reload and retry.",
        )


async def update_inquiry(
    db: AsyncSession,
    inquiry: Inquiry,
    changes: dict[str, Any],
    *,
    expected_version: int,
    actor_id: UUID,
    products: list[dict[str, Any]] | None = None,
) -> Inquiry:
    ensure_open(inquiry)
    check_version(inquiry, expected_version)
    await _validate_inquiry_codes(db, changes)
    # Run every query before touching the inquiry, so all changes land in one flush and the
    # version moves exactly once.
    new_lines = await _build_products(db, products) if products is not None else None
    diff: dict[str, Any] = {}
    for field, value in changes.items():
        if field not in EDITABLE_FIELDS:
            continue
        before = getattr(inquiry, field)
        if before != value:
            diff[field] = {"before": before, "after": value}
            setattr(inquiry, field, value)
    if new_lines is not None:
        diff["products"] = {
            "before": [
                {"product_id": p.product_id, "quantity": p.quantity, "unit_code": p.unit_code}
                for p in inquiry.products
            ],
            "after": products,
        }
        inquiry.products = new_lines
        # Product rows live in another table; touch the inquiry so its version still moves.
        inquiry.updated_at = utcnow()
    if diff:
        await db.flush()
        event = "reassigned" if "owner_id" in diff else "updated"
        await history.record(db, inquiry.id, event, actor_id, changes=diff)
    return inquiry


@dataclass
class InquiryFilters:
    stage: str | None = None
    outcome: str | None = None
    owner_id: UUID | None = None
    customer_id: UUID | None = None
    site_city: str | None = None
    site_state: str | None = None
    application_type_code: str | None = None
    source_code: str | None = None
    product_id: UUID | None = None
    amount_min: Decimal | None = None
    amount_max: Decimal | None = None
    created_from: datetime | None = None
    created_to: datetime | None = None
    search: str | None = None


def apply_filters(query, filters: InquiryFilters, scope_owner_id: UUID | None):
    if scope_owner_id is not None:
        query = query.where(Inquiry.owner_id == scope_owner_id)
    simple = {
        "stage": Inquiry.stage,
        "outcome": Inquiry.outcome,
        "owner_id": Inquiry.owner_id,
        "customer_id": Inquiry.customer_id,
        "application_type_code": Inquiry.application_type_code,
        "source_code": Inquiry.source_code,
    }
    for name, column in simple.items():
        value = getattr(filters, name)
        if value is not None:
            query = query.where(column == value)
    if filters.site_city:
        query = query.where(func.lower(Inquiry.site_city) == filters.site_city.lower())
    if filters.site_state:
        query = query.where(func.lower(Inquiry.site_state) == filters.site_state.lower())
    if filters.product_id is not None:
        # EXISTS keeps one row per inquiry, so totals are never double counted.
        query = query.where(
            exists().where(
                InquiryProduct.inquiry_id == Inquiry.id,
                InquiryProduct.product_id == filters.product_id,
            )
        )
    if filters.amount_min is not None:
        query = query.where(Inquiry.estimated_amount >= filters.amount_min)
    if filters.amount_max is not None:
        query = query.where(Inquiry.estimated_amount <= filters.amount_max)
    if filters.created_from is not None:
        query = query.where(Inquiry.created_at >= filters.created_from)
    if filters.created_to is not None:
        query = query.where(Inquiry.created_at <= filters.created_to)
    if filters.search:
        query = query.where(Inquiry.inquiry_no.ilike(f"%{filters.search.strip()}%"))
    return query


async def list_inquiries(
    db: AsyncSession,
    filters: InquiryFilters,
    *,
    scope_owner_id: UUID | None,
    limit: int,
    offset: int,
) -> tuple[list[Inquiry], int]:
    query = apply_filters(select(Inquiry), filters, scope_owner_id)
    total = await db.scalar(select(func.count()).select_from(query.subquery()))
    rows = await db.scalars(
        query.options(selectinload(Inquiry.products), selectinload(Inquiry.customer))
        .order_by(Inquiry.created_at.desc(), Inquiry.inquiry_no.desc())
        .limit(limit)
        .offset(offset)
    )
    return list(rows.all()), int(total or 0)


async def latest_open_inquiry(db: AsyncSession, customer_id: UUID) -> Inquiry | None:
    return await db.scalar(
        select(Inquiry)
        .where(Inquiry.customer_id == customer_id, Inquiry.outcome == NA)
        .order_by(Inquiry.created_at.desc(), Inquiry.inquiry_no.desc())
        .limit(1)
    )
