"""Permission and ownership checks backed by ACM (in-process, like OMS)."""

from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from os_acm.services.access import check_permission, get_my_role_summary, get_user_role_level
from os_crm.core.errors import CRMError, forbidden
from os_crm.model import Document, DocumentType, Inquiry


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


# --- complaints --------------------------------------------------------------------------


async def can_see_all_complaints(acm_db: AsyncSession, user_id: UUID) -> bool:
    return await has(acm_db, user_id, "crm.complaint.list.all") or await has(
        acm_db, user_id, "crm.complaint.manage.all"
    )


async def can_read_complaint(acm_db: AsyncSession, user_id: UUID, complaint) -> bool:
    if user_id in (complaint.created_by, complaint.assigned_employee_id):
        return True
    return await can_see_all_complaints(acm_db, user_id)


async def require_read_complaint(acm_db: AsyncSession, user_id: UUID, complaint) -> None:
    if not await can_read_complaint(acm_db, user_id, complaint):
        raise forbidden()


async def can_work_complaint(acm_db: AsyncSession, user_id: UUID, complaint) -> bool:
    """The assigned handler (holding ``crm.complaint.handle``), or ``manage.all``."""
    if complaint.assigned_employee_id == user_id and await has(
        acm_db, user_id, "crm.complaint.handle"
    ):
        return True
    return await has(acm_db, user_id, "crm.complaint.manage.all")


async def require_work_complaint(acm_db: AsyncSession, user_id: UUID, complaint) -> None:
    if not await can_work_complaint(acm_db, user_id, complaint):
        raise forbidden()


async def can_edit_intake(acm_db: AsyncSession, user_id: UUID, complaint) -> bool:
    """Creator while the ticket is in CREATE, or anyone who may work it."""
    if complaint.phase == "CREATE" and complaint.created_by == user_id:
        return True
    return await can_work_complaint(acm_db, user_id, complaint)


# --- documents (quotations & invoices) ---------------------------------------------------


def require_org_access(record_org_id: UUID, caller_org_id: UUID) -> None:
    """Block cross-organization access with 403."""
    if record_org_id != caller_org_id:
        raise CRMError(403, "cross_org_denied", "Access across organizations is denied.")


async def role_summary(acm_db: AsyncSession, user_id: UUID) -> dict[str, object]:
    return await get_my_role_summary(acm_db, user_id)


async def can_see_all_documents(acm_db: AsyncSession, user_id: UUID) -> bool:
    return await has(acm_db, user_id, "crm.document.read.all") or await has(
        acm_db, user_id, "crm.document.manage.all"
    )


async def can_read_document(
    acm_db: AsyncSession,
    user_id: UUID,
    document: Document,
    caller_org_id: UUID,
    inquiry: Inquiry | None = None,
) -> bool:
    if document.org_id != caller_org_id:
        return False
    if await can_see_all_documents(acm_db, user_id):
        return True
    if document.created_by == user_id:
        return True
    if document.doc_type == DocumentType.INVOICE and (
        await has(acm_db, user_id, "crm.invoice.approve")
        or await has(acm_db, user_id, "crm.invoice.read")
        or await has(acm_db, user_id, "crm.invoice.send")
    ):
        return True
    if document.doc_type == DocumentType.QUOTATION and (
        await has(acm_db, user_id, "crm.quotation.approve")
        or await has(acm_db, user_id, "crm.quotation.approve.l1")
        or await has(acm_db, user_id, "crm.quotation.approve.l2")
        or await has(acm_db, user_id, "crm.quotation.approve.finance")
        or await has(acm_db, user_id, "crm.quotation.approve.executive")
    ):
        return True
    if inquiry is not None and await can_read_inquiry(acm_db, user_id, inquiry):
        return True
    return False


async def require_read_document(
    acm_db: AsyncSession,
    user_id: UUID,
    document: Document,
    caller_org_id: UUID,
    inquiry: Inquiry | None = None,
) -> None:
    require_org_access(document.org_id, caller_org_id)
    if not await can_read_document(acm_db, user_id, document, caller_org_id, inquiry):
        raise forbidden()


async def require_manage_document(
    acm_db: AsyncSession,
    user_id: UUID,
    document: Document,
    caller_org_id: UUID,
    inquiry: Inquiry | None = None,
) -> None:
    require_org_access(document.org_id, caller_org_id)
    if await has(acm_db, user_id, "crm.document.manage.all"):
        return
    if document.doc_type == DocumentType.INVOICE:
        if await has(acm_db, user_id, "crm.invoice.create") or await has(
            acm_db, user_id, "crm.invoice.approve"
        ):
            return
        raise forbidden()
    if document.created_by == user_id and await has(acm_db, user_id, "crm.quotation.manage"):
        return
    if inquiry is not None:
        await require_act_on_inquiry(acm_db, user_id, inquiry)
        return
    raise forbidden()


async def can_decide_step(acm_db: AsyncSession, user_id: UUID, step) -> bool:
    """Check whether ``user_id`` is eligible to decide an approval step via ACM."""
    if step.assigned_approver is not None:
        return step.assigned_approver == user_id
    summary = await role_summary(acm_db, user_id)
    granted: set[str] = set(summary.get("permissions") or [])
    level = int(summary.get("level") or 0)
    role_name = str(summary.get("role_name") or "").strip().upper().replace(" ", "_")

    if step.min_role_level and level < int(step.min_role_level):
        return False
    if step.required_permission and step.required_permission in granted:
        return True
    scope = (step.role_scope or "").strip().upper().replace(" ", "_")
    if (
        scope
        and role_name == scope
        and ("crm.quotation.approve" in granted or "crm.invoice.approve" in granted)
    ):
        return True
    return False
