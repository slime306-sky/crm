from collections.abc import Mapping, Sequence
from uuid import UUID

from sqlalchemy import select, tuple_
from sqlalchemy.ext.asyncio import AsyncSession

from os_crm.core.errors import CRMError
from os_crm.model import LookupValue, Product


async def list_values(
    db: AsyncSession, group: str, *, include_inactive: bool = False
) -> list[LookupValue]:
    query = select(LookupValue).where(LookupValue.group == group)
    if not include_inactive:
        query = query.where(LookupValue.is_active.is_(True))
    return list((await db.scalars(query.order_by(LookupValue.sort_order))).all())


async def all_active(db: AsyncSession) -> dict[str, list[LookupValue]]:
    rows = await db.scalars(
        select(LookupValue)
        .where(LookupValue.is_active.is_(True))
        .order_by(LookupValue.group, LookupValue.sort_order)
    )
    grouped: dict[str, list[LookupValue]] = {}
    for row in rows:
        grouped.setdefault(row.group, []).append(row)
    return grouped


async def validate_codes(
    db: AsyncSession,
    codes: Mapping[str, tuple[str, str | None]],
    *,
    required: Sequence[str] = (),
) -> None:
    """Check ``{field: (group, code)}`` against active lookup values.

    ``None`` is allowed unless the field is in ``required``. ``NA`` never satisfies a
    required field.
    """
    errors: dict[str, str] = {}
    wanted = {(group, code) for group, code in codes.values() if code is not None}
    active: set[tuple[str, str]] = set()
    if wanted:
        rows = await db.execute(
            select(LookupValue.group, LookupValue.code).where(
                tuple_(LookupValue.group, LookupValue.code).in_(list(wanted)),
                LookupValue.is_active.is_(True),
            )
        )
        active = {(group, code) for group, code in rows.all()}
    for field, (group, code) in codes.items():
        if code is None:
            if field in required:
                errors[field] = "This field is required."
            continue
        if (group, code) not in active:
            errors[field] = f"'{code}' is not an active {group} value."
        elif field in required and code == "NA":
            errors[field] = "A value other than NA is required."
    if errors:
        raise CRMError(422, "validation", "Invalid reference values.", field_errors=errors)


async def get_active_product(db: AsyncSession, product_id: UUID, unit_code: str) -> Product:
    product = await db.get(Product, product_id)
    if product is None or not product.is_active:
        raise CRMError(
            422, "validation", "Invalid product.", field_errors={"product_id": "Unknown product."}
        )
    await validate_codes(db, {"unit_code": ("UNIT", unit_code)})
    if unit_code not in (product.allowed_units or []):
        raise CRMError(
            422,
            "validation",
            "Invalid unit.",
            field_errors={"unit_code": f"{product.name} does not allow unit {unit_code}."},
        )
    return product
