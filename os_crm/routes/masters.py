from uuid import UUID

from fastapi import APIRouter, Depends, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from os_acm.services.access import get_current_user
from os_crm.core.database import get_db
from os_crm.core.errors import CRMError, not_found
from os_crm.model import LookupGroup, LookupValue, Product
from os_crm.routes.deps import perm
from os_crm.schema.masters import (
    LookupCreate,
    LookupResponse,
    LookupUpdate,
    ProductCreate,
    ProductResponse,
    ProductUpdate,
)
from os_crm.services import masters as service
from os_crm.services.masters import validate_codes

router = APIRouter(prefix="/crm/masters", tags=["crm-masters"])


def _check_group(group: str) -> str:
    if group not in LookupGroup.ALL:
        raise not_found("Lookup group")
    return group


@router.get("/products", response_model=list[ProductResponse])
async def list_products(
    include_inactive: bool = False,
    _user=Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> list[Product]:
    query = select(Product).order_by(Product.name)
    if not include_inactive:
        query = query.where(Product.is_active.is_(True))
    return list((await db.scalars(query)).all())


@router.post("/products", response_model=ProductResponse, status_code=status.HTTP_201_CREATED)
async def create_product(
    payload: ProductCreate,
    _user=Depends(perm("crm.master.manage")),
    db: AsyncSession = Depends(get_db),
) -> Product:
    await validate_codes(
        db, {f"allowed_units.{i}": ("UNIT", u) for i, u in enumerate(payload.allowed_units)}
    )
    product = Product(**payload.model_dump(), is_active=True)
    db.add(product)
    try:
        await db.commit()
    except IntegrityError as error:
        raise CRMError(409, "duplicate", "A product with this name exists.") from error
    return product


@router.patch("/products/{product_id}", response_model=ProductResponse)
async def update_product(
    product_id: UUID,
    payload: ProductUpdate,
    _user=Depends(perm("crm.master.manage")),
    db: AsyncSession = Depends(get_db),
) -> Product:
    product = await db.get(Product, product_id)
    if product is None:
        raise not_found("Product")
    changes = payload.model_dump(exclude_unset=True)
    if changes.get("allowed_units"):
        await validate_codes(
            db,
            {f"allowed_units.{i}": ("UNIT", u) for i, u in enumerate(changes["allowed_units"])},
        )
    for field, value in changes.items():
        setattr(product, field, value)
    await db.commit()
    return product


@router.get("/{group}", response_model=list[LookupResponse])
async def list_lookup(
    group: str,
    include_inactive: bool = False,
    _user=Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> list[LookupValue]:
    return await service.list_values(db, _check_group(group), include_inactive=include_inactive)


@router.post("/{group}", response_model=LookupResponse, status_code=status.HTTP_201_CREATED)
async def create_lookup(
    group: str,
    payload: LookupCreate,
    _user=Depends(perm("crm.master.manage")),
    db: AsyncSession = Depends(get_db),
) -> LookupValue:
    value = LookupValue(
        group=_check_group(group),
        code=payload.code,
        label=payload.label or payload.code,
        sort_order=payload.sort_order,
        is_active=True,
    )
    db.add(value)
    try:
        await db.commit()
    except IntegrityError as error:
        raise CRMError(409, "duplicate", "This code already exists in the group.") from error
    return value


@router.patch("/{group}/{code}", response_model=LookupResponse)
async def update_lookup(
    group: str,
    code: str,
    payload: LookupUpdate,
    _user=Depends(perm("crm.master.manage")),
    db: AsyncSession = Depends(get_db),
) -> LookupValue:
    """Edit or deactivate a value. Values are never deleted: records may reference them."""
    value = await db.scalar(
        select(LookupValue).where(
            LookupValue.group == _check_group(group), LookupValue.code == code
        )
    )
    if value is None:
        raise not_found("Lookup value")
    for field, new in payload.model_dump(exclude_unset=True).items():
        setattr(value, field, new)
    await db.commit()
    return value
