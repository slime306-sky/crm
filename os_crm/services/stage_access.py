"""Per-stage inquiry access control enforcement and rule management."""

from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from os_crm.core.errors import CRMError
from os_crm.model import Inquiry, StageAccessRule
from os_crm.normalize import normalize_stage
from os_crm.policy import STAGES
from os_crm.services import access
from os_crm.services.inquiries import EDITABLE_FIELDS

LOCKABLE_FIELDS = frozenset((*EDITABLE_FIELDS, "products"))


def resolve_stage_code(raw_stage: str) -> str:
    stage = normalize_stage(raw_stage)
    if stage not in STAGES:
        raise CRMError(
            422,
            "validation",
            f"Unknown inquiry stage '{raw_stage}'.",
            field_errors={"stage": f"Must be one of {', '.join(STAGES)}."},
        )
    return stage


async def list_rules(db: AsyncSession) -> list[StageAccessRule]:
    rows = list((await db.scalars(select(StageAccessRule))).all())
    order = {stage: idx for idx, stage in enumerate(STAGES)}
    rows.sort(key=lambda r: order.get(r.stage, 99))
    return rows


async def get_active_rule(db: AsyncSession, stage: str) -> StageAccessRule | None:
    row = await db.get(StageAccessRule, stage)
    if row is None or not row.is_active:
        return None
    return row


async def upsert_rule(
    db: AsyncSession,
    raw_stage: str,
    *,
    required_edit_permission: str | None,
    required_transition_permission: str | None,
    min_role_level: int,
    locked_fields: list[str],
    is_active: bool,
    actor_id: UUID,
) -> StageAccessRule:
    stage = resolve_stage_code(raw_stage)
    clean_locked = list(dict.fromkeys(f.strip() for f in locked_fields if f and f.strip()))
    invalid = sorted(set(clean_locked) - LOCKABLE_FIELDS)
    if invalid:
        raise CRMError(
            422,
            "validation",
            f"Unknown lockable inquiry field(s): {', '.join(invalid)}.",
            field_errors={"locked_fields": f"Allowed fields: {', '.join(sorted(LOCKABLE_FIELDS))}"},
        )

    row = await db.get(StageAccessRule, stage)
    if row is None:
        row = StageAccessRule(
            stage=stage,
            required_edit_permission=required_edit_permission,
            required_transition_permission=required_transition_permission,
            min_role_level=min_role_level,
            locked_fields=clean_locked,
            is_active=is_active,
            updated_by=actor_id,
        )
        db.add(row)
    else:
        row.required_edit_permission = required_edit_permission
        row.required_transition_permission = required_transition_permission
        row.min_role_level = min_role_level
        row.locked_fields = clean_locked
        row.is_active = is_active
        row.updated_by = actor_id
    await db.flush()
    return row


async def require_stage_edit(
    db: AsyncSession,
    acm_db: AsyncSession,
    inquiry: Inquiry,
    actor_id: UUID,
    changing_fields: set[str],
) -> None:
    """Enforce active per-stage edit permissions, minimum role level, and field locks."""
    rule = await get_active_rule(db, inquiry.stage)
    if rule is None:
        return

    locked = sorted(changing_fields & set(rule.locked_fields or []))
    if locked:
        raise CRMError(
            422,
            "field_locked_in_stage",
            f"Field(s) {', '.join(locked)} are locked in stage {inquiry.stage}.",
            field_errors={field: f"Locked in stage {inquiry.stage}." for field in locked},
        )

    if rule.min_role_level and await access.role_level(acm_db, actor_id) < int(rule.min_role_level):
        raise CRMError(
            403,
            "stage_access_denied",
            f"Role level {rule.min_role_level}+ is required to edit inquiries in {inquiry.stage}.",
        )

    if rule.required_edit_permission:
        has_stage_perm = await access.has(acm_db, actor_id, rule.required_edit_permission)
        has_override = await access.has(acm_db, actor_id, "crm.inquiry.manage.all")
        if not (has_stage_perm or has_override):
            raise CRMError(
                403,
                "stage_access_denied",
                f"Permission '{rule.required_edit_permission}' is required to edit "
                f"inquiries in stage {inquiry.stage}.",
            )


async def require_stage_transition(
    db: AsyncSession,
    acm_db: AsyncSession,
    inquiry: Inquiry,
    actor_id: UUID,
) -> None:
    """Enforce active per-stage transition permissions and minimum role level."""
    rule = await get_active_rule(db, inquiry.stage)
    if rule is None:
        return

    if rule.min_role_level and await access.role_level(acm_db, actor_id) < int(rule.min_role_level):
        raise CRMError(
            403,
            "stage_access_denied",
            f"Role level {rule.min_role_level}+ is required to transition out of {inquiry.stage}.",
        )

    if rule.required_transition_permission:
        has_stage_perm = await access.has(acm_db, actor_id, rule.required_transition_permission)
        has_override = await access.has(acm_db, actor_id, "crm.inquiry.manage.all")
        if not (has_stage_perm or has_override):
            raise CRMError(
                403,
                "stage_access_denied",
                f"Permission '{rule.required_transition_permission}' is required to "
                f"transition inquiries out of stage {inquiry.stage}.",
            )
