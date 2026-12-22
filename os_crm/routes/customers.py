from uuid import UUID

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from os_crm.core.database import get_db
from os_crm.model import Customer, Origin
from os_crm.routes.deps import perm, user_id_of
from os_crm.schema.common import Page
from os_crm.schema.customers import CustomerCreate, CustomerResponse, CustomerUpdate
from os_crm.services import customers as service

router = APIRouter(prefix="/crm/customers", tags=["crm-customers"])


@router.get("", response_model=Page[CustomerResponse])
async def list_customers(
    search: str | None = Query(default=None, max_length=100),
    include_inactive: bool = False,
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    _user=Depends(perm("crm.customer.list")),
    db: AsyncSession = Depends(get_db),
) -> dict:
    rows, total = await service.search_customers(
        db, search, limit=limit, offset=offset, active_only=not include_inactive
    )
    return {"items": rows, "total": total, "limit": limit, "offset": offset}


@router.post("", response_model=CustomerResponse, status_code=status.HTTP_201_CREATED)
async def create_customer(
    payload: CustomerCreate,
    user=Depends(perm("crm.customer.create")),
    db: AsyncSession = Depends(get_db),
) -> Customer:
    customer = await service.create_customer(db, payload.model_dump(), user_id_of(user), Origin.CRM)
    await db.commit()
    await db.refresh(customer)
    return customer


@router.get("/{customer_id}", response_model=CustomerResponse)
async def read_customer(
    customer_id: UUID,
    _user=Depends(perm("crm.customer.read")),
    db: AsyncSession = Depends(get_db),
) -> Customer:
    return await service.get_customer(db, customer_id)


@router.patch("/{customer_id}", response_model=CustomerResponse)
async def update_customer(
    customer_id: UUID,
    payload: CustomerUpdate,
    _user=Depends(perm("crm.customer.update")),
    db: AsyncSession = Depends(get_db),
) -> Customer:
    customer = await service.get_customer(db, customer_id)
    service.apply_update(customer, payload.model_dump(exclude_unset=True))
    await db.commit()
    await db.refresh(customer)
    return customer
