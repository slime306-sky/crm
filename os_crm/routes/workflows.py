"""Workflow management and automation trigger endpoints."""

from uuid import UUID

from fastapi import APIRouter, Depends, Query, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from os_acm.core.database import get_db as get_acm_db
from os_crm.core.database import get_db
from os_crm.routes.deps import get_org_id, perm, user_id_of
from os_crm.schema.common import Page
from os_crm.schema.workflows import (
    DueFollowupItem,
    FollowupReminderResponse,
    FollowupRunRequest,
    FollowupRunResponse,
    LeadRoutingRuleCreate,
    LeadRoutingRuleResponse,
    LeadRoutingRuleUpdate,
    LeadRoutingSettingsResponse,
    LeadRoutingSettingsUpdate,
    StageAccessRuleResponse,
    StageAccessRuleUpsert,
)
from os_crm.services import access, followup_automation, lead_routing, stage_access

router = APIRouter(prefix="/crm/workflows", tags=["crm-workflows"])

_MANAGE = perm(["crm.workflow.manage", "crm.inquiry.manage.all"], condition="ANY")
_FOLLOWUP_READ = perm(
    ["crm.inquiry.list", "crm.inquiry.list.all", "crm.workflow.manage"],
    condition="ANY",
)


@router.get("/lead-routing/settings", response_model=LeadRoutingSettingsResponse)
async def get_lead_routing_settings(
    _user=Depends(_MANAGE),
    db: AsyncSession = Depends(get_db),
):
    row = await lead_routing.read_settings(db)
    await db.commit()
    return row


@router.patch("/lead-routing/settings", response_model=LeadRoutingSettingsResponse)
async def update_lead_routing_settings(
    payload: LeadRoutingSettingsUpdate,
    user=Depends(perm("crm.workflow.manage")),
    db: AsyncSession = Depends(get_db),
):
    row = await lead_routing.update_settings(
        db,
        auto_routing_enabled=payload.auto_routing_enabled,
        expected_version=payload.expected_version,
        actor_id=user_id_of(user),
    )
    await db.commit()
    await db.refresh(row)
    return row


@router.get("/lead-routing/rules", response_model=list[LeadRoutingRuleResponse])
async def list_lead_routing_rules(
    include_inactive: bool = False,
    _user=Depends(_MANAGE),
    db: AsyncSession = Depends(get_db),
):
    return await lead_routing.list_rules(db, include_inactive=include_inactive)


@router.post(
    "/lead-routing/rules",
    response_model=LeadRoutingRuleResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_lead_routing_rule(
    payload: LeadRoutingRuleCreate,
    user=Depends(perm("crm.workflow.manage")),
    db: AsyncSession = Depends(get_db),
):
    rule = await lead_routing.create_rule(db, payload.model_dump(), actor_id=user_id_of(user))
    await db.commit()
    await db.refresh(rule)
    return rule


@router.patch("/lead-routing/rules/{rule_id}", response_model=LeadRoutingRuleResponse)
async def update_lead_routing_rule(
    rule_id: UUID,
    payload: LeadRoutingRuleUpdate,
    user=Depends(perm("crm.workflow.manage")),
    db: AsyncSession = Depends(get_db),
):
    rule = await lead_routing.update_rule(
        db,
        rule_id,
        payload.model_dump(exclude_unset=True),
        actor_id=user_id_of(user),
    )
    await db.commit()
    await db.refresh(rule)
    return rule


@router.delete("/lead-routing/rules/{rule_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_lead_routing_rule(
    rule_id: UUID,
    _user=Depends(perm("crm.workflow.manage")),
    db: AsyncSession = Depends(get_db),
) -> Response:
    await lead_routing.delete_rule(db, rule_id)
    await db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# --- Follow-up automation (Workflow #2) --------------------------------------------------


@router.get("/followups/due", response_model=list[DueFollowupItem])
async def list_due_followups(
    due_within_hours: int = Query(default=24, ge=1, le=720),
    escalation_hours: int = Query(default=48, ge=1, le=2160),
    user=Depends(_FOLLOWUP_READ),
    db: AsyncSession = Depends(get_db),
    acm_db: AsyncSession = Depends(get_acm_db),
):
    actor = user_id_of(user)
    see_all = await access.has(acm_db, actor, "crm.inquiry.list.all") or await access.has(
        acm_db, actor, "crm.workflow.manage"
    )
    return await followup_automation.list_due_followups(
        db,
        due_within_hours=due_within_hours,
        escalation_hours=escalation_hours,
        scope_owner_id=None if see_all else actor,
    )


@router.post("/followups/run", response_model=FollowupRunResponse)
async def run_followup_automation(
    payload: FollowupRunRequest | None = None,
    user=Depends(perm("crm.workflow.manage")),
    org_id: UUID = Depends(get_org_id),
    db: AsyncSession = Depends(get_db),
):
    cfg = payload or FollowupRunRequest()
    result = await followup_automation.run_followup_automation(
        db,
        org_id=org_id,
        due_within_hours=cfg.due_within_hours,
        escalation_hours=cfg.escalation_hours,
        actor_id=user_id_of(user),
    )
    await db.commit()
    return result


@router.get("/followups/reminders", response_model=Page[FollowupReminderResponse])
async def list_followup_reminders(
    status_filter: str | None = Query(default=None, alias="status"),
    reminder_type: str | None = None,
    inquiry_id: UUID | None = None,
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    user=Depends(_FOLLOWUP_READ),
    db: AsyncSession = Depends(get_db),
    acm_db: AsyncSession = Depends(get_acm_db),
) -> dict:
    actor = user_id_of(user)
    see_all = await access.has(acm_db, actor, "crm.inquiry.list.all") or await access.has(
        acm_db, actor, "crm.workflow.manage"
    )
    rows, total = await followup_automation.list_reminders(
        db,
        status=status_filter,
        reminder_type=reminder_type,
        inquiry_id=inquiry_id,
        scope_owner_id=None if see_all else actor,
        limit=limit,
        offset=offset,
    )
    return {"items": rows, "total": total, "limit": limit, "offset": offset}


@router.post(
    "/followups/reminders/{reminder_id}/ack",
    response_model=FollowupReminderResponse,
)
async def ack_followup_reminder(
    reminder_id: UUID,
    user=Depends(_FOLLOWUP_READ),
    db: AsyncSession = Depends(get_db),
    acm_db: AsyncSession = Depends(get_acm_db),
):
    actor = user_id_of(user)
    can_manage_all = await access.has(acm_db, actor, "crm.inquiry.manage.all") or await access.has(
        acm_db, actor, "crm.workflow.manage"
    )
    row = await followup_automation.acknowledge_reminder(
        db, reminder_id, actor_id=actor, can_manage_all=can_manage_all
    )
    await db.commit()
    await db.refresh(row)
    return row


# --- Per-stage inquiry access control ----------------------------------------------------


@router.get("/stage-access", response_model=list[StageAccessRuleResponse])
async def list_stage_access_rules(
    _user=Depends(_MANAGE),
    db: AsyncSession = Depends(get_db),
):
    return await stage_access.list_rules(db)


@router.put("/stage-access/{stage}", response_model=StageAccessRuleResponse)
async def upsert_stage_access_rule(
    stage: str,
    payload: StageAccessRuleUpsert,
    user=Depends(perm("crm.workflow.manage")),
    db: AsyncSession = Depends(get_db),
):
    row = await stage_access.upsert_rule(
        db,
        stage,
        required_edit_permission=payload.required_edit_permission,
        required_transition_permission=payload.required_transition_permission,
        min_role_level=payload.min_role_level,
        locked_fields=payload.locked_fields,
        is_active=payload.is_active,
        actor_id=user_id_of(user),
    )
    await db.commit()
    await db.refresh(row)
    return row
