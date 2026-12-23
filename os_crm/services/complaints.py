"""Complaint tickets: intake validation, creation with routing, edits, assignment, listing."""

from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from os_crm.core.errors import CRMError, not_found
from os_crm.model import (
    AssignmentMode,
    Complaint,
    ComplaintCategory,
    ComplaintCategoryProduct,
    ComplaintType,
    Customer,
    Inquiry,
    InquiryProduct,
    Phase,
    ProductScope,
    TicketStatus,
)
from os_crm.schema.complaints import (
    ANY_PHASE_FIELDS,
    INTAKE_FIELDS,
    PROBLEM_FIELDS,
    SOLUTION_FIELDS,
    AssignRequest,
    ComplaintCreate,
    ComplaintUpdate,
)
from os_crm.services import access, complaint_history
from os_crm.services.complaint_config import is_eligible, lock_routing
from os_crm.services.complaint_routing import assign, auto_route, unassign
from os_crm.services.history import CLOCK_SKEW, as_utc, utcnow
from os_crm.services.masters import validate_codes
from os_crm.services.numbering import next_complaint_no

_LINK_FIELDS = {
    "customer_id",
    "category_id",
    "sale_id",
    "sale_line_id",
    "product_id",
    "missing_sale_reason",
}
# Copied from the sale line at link time; cleared together when the line goes away.
_LINE_SNAPSHOT = ("sale_line_id", "sale_line_product_id", "sale_line_quantity", "sale_line_unit")


def _invalid(field_errors: dict[str, str], message: str = "Invalid complaint.") -> CRMError:
    return CRMError(422, "validation", message, field_errors=field_errors)


def _not_eligible() -> CRMError:
    return CRMError(422, "invalid_assignee", "That employee cannot handle this category.")


def _ensure_open(complaint: Complaint) -> None:
    if complaint.status == TicketStatus.CLOSED:
        raise CRMError(409, "complaint_closed", "The complaint is closed.")


def ensure_version(complaint: Complaint, expected: int) -> None:
    if complaint.version != expected:
        raise CRMError(409, "stale_version", "The complaint changed; reload and retry.")


def _check_reported_at(value: datetime | None) -> None:
    if value is not None and as_utc(value) > utcnow() + CLOCK_SKEW:
        raise _invalid({"reported_at": "Cannot be in the future."})


async def active_category(db: AsyncSession, category_id: UUID) -> ComplaintCategory:
    category = await db.get(ComplaintCategory, category_id)
    if category is None or not category.is_active:
        raise _invalid({"category_id": "Unknown or inactive category."})
    return category


async def validate_links(
    db: AsyncSession,
    *,
    customer_id: UUID,
    category: ComplaintCategory,
    sale_id: UUID | None,
    sale_line_id: UUID | None,
    product_id: UUID | None,
    missing_sale_reason: str | None,
    check_sale_confirmed: bool = True,
) -> dict[str, Any]:
    """Check customer / sale / line / product against each other and the category.

    ``check_sale_confirmed=False`` skips the CFM check for a sale already on the ticket: a
    reopened inquiry must not block unrelated corrections (the PROBLEM gate still checks it).

    Returns the resolved ``product_id`` and the sale snapshot fields to store on the ticket.
    """
    errors: dict[str, str] = {}
    customer = await db.get(Customer, customer_id)
    if customer is None or not customer.is_active:
        errors["customer_id"] = "Unknown or inactive customer."

    sale = await db.get(Inquiry, sale_id) if sale_id else None
    if sale_id and sale is None:
        errors["sale_id"] = "Unknown sale."
    elif sale is not None:
        if check_sale_confirmed and sale.outcome != "CFM":
            errors["sale_id"] = "Not a confirmed sale (the inquiry is not CFM)."
        elif customer is not None and sale.customer_id != customer.id:
            errors["sale_id"] = "The sale belongs to another customer."

    line = await db.get(InquiryProduct, sale_line_id) if sale_line_id else None
    if sale_line_id:
        if line is None:
            errors["sale_line_id"] = "Unknown sale line."
        elif sale is None or line.inquiry_id != sale.id:
            errors["sale_line_id"] = "The line is not part of this sale."

    if line is not None and "sale_line_id" not in errors:
        if product_id is None:
            product_id = line.product_id
        elif product_id != line.product_id:
            errors["product_id"] = "Does not match the product on the sale line."

    if category.complaint_type == ComplaintType.PRODUCT and product_id is None:
        errors.setdefault("product_id", "Required for product complaints.")
    if product_id is not None and category.product_scope == ProductScope.MAPPED:
        mapped = await db.scalar(
            select(func.count(ComplaintCategoryProduct.id)).where(
                ComplaintCategoryProduct.category_id == category.id,
                ComplaintCategoryProduct.product_id == product_id,
            )
        )
        if not mapped:
            errors.setdefault("product_id", "This category does not cover the product.")

    if category.requires_sale and sale_id is None and not (missing_sale_reason or "").strip():
        errors["missing_sale_reason"] = (
            "This category needs a sale: link one, or say why it is missing."
        )
    if errors:
        raise _invalid(errors)

    snapshot: dict[str, Any] = {"product_id": product_id, "sale_inquiry_no": None}
    if sale is not None:
        snapshot["sale_inquiry_no"] = sale.inquiry_no
    if line is not None:
        snapshot.update(
            sale_line_product_id=line.product_id,
            sale_line_quantity=line.quantity,
            sale_line_unit=line.unit_code,
        )
    return snapshot


async def load_complaint(db: AsyncSession, complaint_id: UUID) -> Complaint:
    complaint = (
        await db.execute(
            select(Complaint)
            .options(selectinload(Complaint.customer), selectinload(Complaint.category))
            .where(Complaint.id == complaint_id)
            .execution_options(populate_existing=True)
        )
    ).scalar_one_or_none()
    if complaint is None:
        raise not_found("Complaint")
    return complaint


def _routing(mode: str, owner: UUID | None, ranking) -> dict:
    return {
        "mode": mode,
        "assigned_employee_id": owner,
        "candidates": [c.snapshot() for c in ranking or []],
    }


@dataclass
class Created:
    complaint: Complaint
    routing: dict | None
    replayed: bool = False


async def find_replay(
    db: AsyncSession, actor_id: UUID, idempotency_key: str, payload: ComplaintCreate
) -> Complaint | None:
    """The ticket this caller already created with this key, or None. 409 if it differs."""
    existing = await db.scalar(
        select(Complaint)
        .where(Complaint.created_by == actor_id, Complaint.idempotency_key == idempotency_key)
        .execution_options(populate_existing=True)
    )
    if existing is None:
        return None
    same = (existing.customer_id, existing.category_id, existing.subject, existing.description) == (
        payload.customer_id,
        payload.category_id,
        payload.subject,
        payload.description,
    )
    if not same:
        raise CRMError(
            409, "idempotency_conflict", "This Idempotency-Key was used for a different complaint."
        )
    return existing


async def create_complaint(
    db: AsyncSession,
    acm_db: AsyncSession,
    payload: ComplaintCreate,
    actor_id: UUID,
    idempotency_key: str | None,
) -> Created:
    if idempotency_key and (existing := await find_replay(db, actor_id, idempotency_key, payload)):
        return Created(existing, None, replayed=True)

    category = await active_category(db, payload.category_id)
    _check_reported_at(payload.reported_at)
    if payload.source_channel:
        await validate_codes(db, {"source_channel": ("COMPLAINT_CHANNEL", payload.source_channel)})
    snapshot = await validate_links(
        db,
        customer_id=payload.customer_id,
        category=category,
        sale_id=payload.sale_id,
        sale_line_id=payload.sale_line_id,
        product_id=payload.product_id,
        missing_sale_reason=payload.missing_sale_reason,
    )
    manual_owner = payload.assigned_employee_id
    if manual_owner is not None and not await access.has(acm_db, actor_id, "crm.complaint.assign"):
        manual_owner = None  # only assigners choose owners; everyone else is routed

    settings = await lock_routing(db)
    # Re-check under the lock: a twin request may have committed while this one waited.
    if idempotency_key and (existing := await find_replay(db, actor_id, idempotency_key, payload)):
        return Created(existing, None, replayed=True)
    if manual_owner is not None and not await is_eligible(db, acm_db, category.id, manual_owner):
        raise CRMError(422, "invalid_assignee", "That employee cannot handle this category.")

    complaint = Complaint(
        complaint_no=await next_complaint_no(db),
        customer_id=payload.customer_id,
        category_id=category.id,
        complaint_type=category.complaint_type,
        subject=payload.subject.strip(),
        description=payload.description.strip(),
        sale_id=payload.sale_id,
        sale_line_id=payload.sale_line_id,
        missing_sale_reason=payload.missing_sale_reason,
        serial_no=payload.serial_no,
        batch_no=payload.batch_no,
        reported_at=payload.reported_at or utcnow(),
        source_channel=payload.source_channel,
        created_by=actor_id,
        assignment_mode=AssignmentMode.UNASSIGNED,
        phase=Phase.CREATE,
        status=TicketStatus.OPEN,
        cycle_no=1,
        idempotency_key=idempotency_key,
        **snapshot,
    )
    db.add(complaint)
    try:
        await db.flush()
    except IntegrityError as error:
        raise CRMError(409, "idempotency_conflict", "Duplicate Idempotency-Key.") from error
    await complaint_history.record(
        db,
        complaint.id,
        "created",
        actor_id,
        changes={
            "category": category.code,
            "customer_id": complaint.customer_id,
            "sale_id": complaint.sale_id,
        },
    )

    if manual_owner is not None:
        await assign(
            db,
            complaint,
            employee_id=manual_owner,
            mode=AssignmentMode.MANUAL,
            actor_id=actor_id,
            reason="chosen at creation",
        )
        routing = _routing(AssignmentMode.MANUAL, manual_owner, None)
    elif settings.auto_assignment_enabled:
        ranking = await auto_route(db, acm_db, complaint, actor_id)
        routing = _routing(complaint.assignment_mode, complaint.assigned_employee_id, ranking)
    else:
        routing = _routing(AssignmentMode.UNASSIGNED, None, None)
    return Created(complaint, routing)


async def update_complaint(
    db: AsyncSession,
    acm_db: AsyncSession,
    complaint: Complaint,
    payload: ComplaintUpdate,
    actor_id: UUID,
) -> None:
    _ensure_open(complaint)
    ensure_version(complaint, payload.expected_version)
    changes = payload.model_dump(
        exclude_unset=True, exclude={"expected_version", "assigned_employee_id"}
    )
    new_owner = payload.assigned_employee_id
    if new_owner is not None and changes.get("category_id") in (None, complaint.category_id):
        raise _invalid({"assigned_employee_id": "Use the assign endpoint to change the owner."})
    if new_owner is not None and not await access.has(acm_db, actor_id, "crm.complaint.assign"):
        raise access.forbidden()

    allowed = set(INTAKE_FIELDS) if complaint.phase == Phase.CREATE else set(ANY_PHASE_FIELDS)
    if complaint.phase == Phase.PROBLEM:
        allowed |= PROBLEM_FIELDS
    if complaint.phase == Phase.SOLUTION:
        allowed |= SOLUTION_FIELDS
    blocked = sorted(set(changes) - allowed)
    if blocked:
        raise CRMError(
            422,
            "field_not_editable",
            f"Not editable in phase {complaint.phase}.",
            field_errors={field: f"Not editable in {complaint.phase}." for field in blocked},
        )
    if set(changes) <= INTAKE_FIELDS and complaint.phase == Phase.CREATE:
        if not await access.can_edit_intake(acm_db, actor_id, complaint):
            raise access.forbidden()
    else:
        await access.require_work_complaint(acm_db, actor_id, complaint)

    _check_reported_at(changes.get("reported_at"))
    if changes.get("source_channel"):
        await validate_codes(
            db, {"source_channel": ("COMPLAINT_CHANNEL", changes["source_channel"])}
        )

    category_changed = "category_id" in changes and changes["category_id"] != complaint.category_id
    category = (
        await active_category(db, changes["category_id"])
        if category_changed
        else await db.get(ComplaintCategory, complaint.category_id)
    )
    if set(changes) & _LINK_FIELDS:
        merged = {f: changes.get(f, getattr(complaint, f)) for f in _LINK_FIELDS}
        if "sale_id" in changes and "sale_line_id" not in changes and changes["sale_id"] is None:
            merged["sale_line_id"] = None
        snapshot = await validate_links(
            db,
            customer_id=merged["customer_id"],
            category=category,
            sale_id=merged["sale_id"],
            sale_line_id=merged["sale_line_id"],
            product_id=merged["product_id"],
            missing_sale_reason=merged["missing_sale_reason"],
            check_sale_confirmed=merged["sale_id"] != complaint.sale_id,
        )
        changes["product_id"] = snapshot.pop("product_id")
        if merged["sale_line_id"] != complaint.sale_line_id or "sale_id" in changes:
            changes.update(snapshot)
        if merged["sale_line_id"] is None:
            for field in _LINE_SNAPSHOT:
                changes[field] = None

    if category_changed:
        # Settings lock before the ticket row, the same order as assign and reroute (no deadlock).
        await lock_routing(db)
    before = {field: getattr(complaint, field) for field in changes}
    for field, value in changes.items():
        setattr(complaint, field, value)
    if category_changed:
        complaint.complaint_type = category.complaint_type
    await db.flush()

    if category_changed:
        await complaint_history.record(
            db,
            complaint.id,
            "category_changed",
            actor_id,
            changes={"from": before["category_id"], "to": category.id},
        )
        owner = complaint.assigned_employee_id
        if new_owner is not None:
            if not await is_eligible(db, acm_db, category.id, new_owner):
                raise CRMError(
                    422, "invalid_assignee", "That employee cannot handle this category."
                )
            if new_owner != owner:
                await assign(
                    db,
                    complaint,
                    employee_id=new_owner,
                    mode=AssignmentMode.MANUAL,
                    actor_id=actor_id,
                    reason="category changed",
                )
        elif owner is not None and not await is_eligible(db, acm_db, category.id, owner):
            await unassign(db, complaint, actor_id, "owner not eligible for the new category")

    diff = {
        f: [before[f], getattr(complaint, f)]
        for f in changes
        if f != "category_id" and before[f] != getattr(complaint, f)
    }
    if diff:
        await complaint_history.record(db, complaint.id, "updated", actor_id, changes=diff)


async def assign_complaint(
    db: AsyncSession,
    acm_db: AsyncSession,
    complaint: Complaint,
    request: AssignRequest,
    actor_id: UUID,
) -> dict:
    _ensure_open(complaint)
    ensure_version(complaint, request.expected_version)
    settings = await lock_routing(db)
    if request.assigned_employee_id is not None:
        owner = request.assigned_employee_id
        if not await is_eligible(db, acm_db, complaint.category_id, owner):
            raise CRMError(422, "invalid_assignee", "That employee cannot handle this category.")
        if complaint.assigned_employee_id is not None and not (request.reason or "").strip():
            raise _invalid({"reason": "A reason is required to reassign."})
        if owner != complaint.assigned_employee_id:
            await assign(
                db,
                complaint,
                employee_id=owner,
                mode=AssignmentMode.MANUAL,
                actor_id=actor_id,
                reason=request.reason,
            )
        return _routing(AssignmentMode.MANUAL, owner, None)
    if request.mode == AssignmentMode.AUTO:
        if not settings.auto_assignment_enabled:
            raise CRMError(409, "auto_assignment_off", "Auto-assignment is switched off.")
        ranking = await auto_route(db, acm_db, complaint, actor_id)
        return _routing(complaint.assignment_mode, complaint.assigned_employee_id, ranking)
    raise _invalid({"assigned_employee_id": "Give an employee, or mode AUTO."})


async def reroute_unassigned(db: AsyncSession, acm_db: AsyncSession, actor_id: UUID) -> dict:
    settings = await lock_routing(db)
    if not settings.auto_assignment_enabled:
        raise CRMError(409, "auto_assignment_off", "Auto-assignment is switched off.")
    backlog = (
        await db.scalars(
            select(Complaint)
            .where(Complaint.status == TicketStatus.OPEN, Complaint.assigned_employee_id.is_(None))
            .order_by(Complaint.created_at, Complaint.complaint_no)
        )
    ).all()
    routed = 0
    for complaint in backlog:
        await auto_route(db, acm_db, complaint, actor_id)
        routed += complaint.assigned_employee_id is not None
    return {"routed": routed, "still_unassigned": len(backlog) - routed}


@dataclass
class ComplaintFilters:
    status: str | None = None
    phase: str | None = None
    category_id: UUID | None = None
    complaint_type: str | None = None
    customer_id: UUID | None = None
    sale_id: UUID | None = None
    product_id: UUID | None = None
    assigned_employee_id: UUID | None = None
    unassigned: bool | None = None
    created_from: datetime | None = None
    created_to: datetime | None = None
    search: str | None = None


def scope_filter(user_id: UUID):
    return or_(Complaint.created_by == user_id, Complaint.assigned_employee_id == user_id)


async def list_complaints(
    db: AsyncSession, filters: ComplaintFilters, *, scope_user: UUID | None, limit: int, offset: int
) -> tuple[list[Complaint], int]:
    query = select(Complaint)
    if scope_user is not None:
        query = query.where(scope_filter(scope_user))
    for field in (
        "status",
        "phase",
        "category_id",
        "complaint_type",
        "customer_id",
        "sale_id",
        "product_id",
        "assigned_employee_id",
    ):
        value = getattr(filters, field)
        if value is not None:
            query = query.where(getattr(Complaint, field) == value)
    if filters.unassigned:
        query = query.where(Complaint.assigned_employee_id.is_(None))
    if filters.created_from:
        query = query.where(Complaint.created_at >= filters.created_from)
    if filters.created_to:
        query = query.where(Complaint.created_at <= filters.created_to)
    if filters.search:
        term = f"%{filters.search.strip().lower()}%"
        query = query.where(
            or_(
                func.lower(Complaint.subject).like(term),
                func.lower(Complaint.complaint_no).like(term),
            )
        )
    total = await db.scalar(select(func.count()).select_from(query.subquery()))
    rows = await db.scalars(
        query.options(selectinload(Complaint.customer), selectinload(Complaint.category))
        .order_by(Complaint.created_at.desc(), Complaint.complaint_no.desc())
        .limit(limit)
        .offset(offset)
    )
    return list(rows.all()), int(total or 0)
