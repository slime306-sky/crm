"""Complaint categories, handler profiles and the auto-assignment switch."""

from uuid import UUID

from fastapi import APIRouter, Depends, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from os_acm.services.access import get_current_user
from os_crm.core.database import get_db
from os_crm.core.errors import CRMError
from os_crm.model import ComplaintCategory, ComplaintHandler
from os_crm.routes.deps import perm, user_id_of
from os_crm.schema.complaints import (
    CategoryCreate,
    CategoryResponse,
    CategoryUpdate,
    HandlerResponse,
    HandlerUpsert,
    SettingsResponse,
    SettingsUpdate,
)
from os_crm.services import complaint_config as config

categories_router = APIRouter(prefix="/crm/complaint-categories", tags=["crm-complaints"])
settings_router = APIRouter(prefix="/crm/complaint-settings", tags=["crm-complaints"])

_SETTINGS_READ = perm(["crm.complaint.assign", "crm.complaint.settings.manage"], condition="ANY")


@categories_router.get("", response_model=list[CategoryResponse])
async def list_categories(
    include_inactive: bool = False,
    _user=Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> list[dict]:
    query = select(ComplaintCategory).order_by(ComplaintCategory.name)
    if not include_inactive:
        query = query.where(ComplaintCategory.is_active.is_(True))
    return [await config.category_response(db, c) for c in (await db.scalars(query)).all()]


@categories_router.get("/{category_id}", response_model=CategoryResponse)
async def get_category(
    category_id: UUID,
    _user=Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict:
    return await config.category_response(db, await config.get_category(db, category_id))


@categories_router.post("", response_model=CategoryResponse, status_code=status.HTTP_201_CREATED)
async def create_category(
    payload: CategoryCreate,
    user=Depends(perm("crm.complaint.category.manage")),
    db: AsyncSession = Depends(get_db),
) -> dict:
    data = payload.model_dump(exclude={"product_ids", "handler_ids"})
    category = ComplaintCategory(**data, is_active=True, updated_by=user_id_of(user))
    db.add(category)
    try:
        await db.flush()
    except IntegrityError as error:
        raise CRMError(409, "duplicate", "A category with this code exists.") from error
    await config.set_category_products(db, category.id, payload.product_ids)
    await config.set_category_handlers(db, category.id, payload.handler_ids)
    response = await config.category_response(db, category)
    await db.commit()
    return response


@categories_router.patch("/{category_id}", response_model=CategoryResponse)
async def update_category(
    category_id: UUID,
    payload: CategoryUpdate,
    user=Depends(perm("crm.complaint.category.manage")),
    db: AsyncSession = Depends(get_db),
) -> dict:
    await config.lock_routing(db)  # handler mappings are a routing input
    category = await config.get_category(db, category_id)
    changes = payload.model_dump(exclude_unset=True, exclude={"product_ids", "handler_ids"})
    for field, value in changes.items():
        setattr(category, field, value)
    category.updated_by = user_id_of(user)
    if payload.product_ids is not None:
        await config.set_category_products(db, category.id, payload.product_ids)
    if payload.handler_ids is not None:
        await config.set_category_handlers(db, category.id, payload.handler_ids)
    await db.flush()
    response = await config.category_response(db, category)
    await db.commit()
    return response


@settings_router.get("", response_model=SettingsResponse)
async def get_settings(_user=Depends(_SETTINGS_READ), db: AsyncSession = Depends(get_db)):
    """A plain read: it must not queue behind routing (the lock is for writers)."""
    return await config.read_settings(db)


@settings_router.patch("", response_model=SettingsResponse)
async def update_settings(
    payload: SettingsUpdate,
    user=Depends(perm("crm.complaint.settings.manage")),
    db: AsyncSession = Depends(get_db),
):
    settings = await config.lock_routing(db)
    if settings.version != payload.expected_version:
        raise CRMError(409, "stale_version", "Settings changed; reload and retry.")
    settings.auto_assignment_enabled = payload.auto_assignment_enabled
    settings.updated_by = user_id_of(user)
    await db.commit()
    await db.refresh(settings)
    return settings


@settings_router.get("/handlers", response_model=list[HandlerResponse])
async def list_handlers(_user=Depends(_SETTINGS_READ), db: AsyncSession = Depends(get_db)):
    handlers = (
        await db.scalars(select(ComplaintHandler).order_by(ComplaintHandler.assignment_sequence))
    ).all()
    return await config.handler_workload(db, list(handlers))


@settings_router.put("/handlers/{user_id}", response_model=HandlerResponse)
async def upsert_handler(
    user_id: UUID,
    payload: HandlerUpsert,
    user=Depends(perm("crm.complaint.settings.manage")),
    db: AsyncSession = Depends(get_db),
):
    handler = await config.upsert_handler(
        db,
        user_id,
        display_name=payload.display_name,
        is_available=payload.is_available,
        sequence=payload.assignment_sequence,
        actor_id=user_id_of(user),
    )
    response = (await config.handler_workload(db, [handler]))[0]
    await db.commit()
    return response
