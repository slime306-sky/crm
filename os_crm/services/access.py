"""Permission and ownership checks backed by ACM (in-process, like OMS)."""

from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from os_acm.services.access import check_permission, get_user_role_level
from os_crm.core.errors import forbidden
from os_crm.model import Inquiry


async def has(acm_db: AsyncSession, user_id: UUID, permission: str) -> bool:
    return await check_permission(acm_db, user_id, permission)


async def require(acm_db: AsyncSession, user_id: UUID, permission: str) -> None:
    if not await has(acm_db, user_id, permission):
        raise forbidden()


async def can_read_inquiry(acm_db: AsyncSession, user_id: UUID, inquiry: Inquiry) -> bool:
    if inquiry.owner_id == user_id:
        return True
    return await has(acm_db, user_id, "crm.inquiry.list.all") or await has(
        acm_db, user_id, "crm.inquiry.manage.all"
    )


async def require_read_inquiry(acm_db: AsyncSession, user_id: UUID, inquiry: Inquiry) -> None:
    if not await can_read_inquiry(acm_db, user_id, inquiry):
        raise forbidden()


async def require_act_on_inquiry(acm_db: AsyncSession, user_id: UUID, inquiry: Inquiry) -> None:
    """Owner, or someone allowed to manage other employees' inquiries."""
    if inquiry.owner_id != user_id and not await has(acm_db, user_id, "crm.inquiry.manage.all"):
        raise forbidden()


async def role_level(acm_db: AsyncSession, user_id: UUID) -> int:
    return await get_user_role_level(acm_db, user_id)
