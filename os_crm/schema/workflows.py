"""Pydantic schemas for CRM workflows (lead routing, follow-ups, accounting handoff, analytics)."""

from datetime import datetime
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

from os_crm.schema.common import Code, ShortText


class LeadRoutingSettingsResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    auto_routing_enabled: bool
    version: int
    updated_by: UUID | None = None
    updated_at: datetime


class LeadRoutingSettingsUpdate(BaseModel):
    auto_routing_enabled: bool
    expected_version: int = Field(..., ge=1)


class LeadRoutingRuleCreate(BaseModel):
    name: ShortText = Field(..., min_length=1, max_length=150)
    priority: int = Field(default=100, ge=1, le=10000)
    site_city: ShortText | None = None
    site_state: ShortText | None = None
    source_code: Code | None = None
    application_type_code: Code | None = None
    product_id: UUID | None = None
    assignee_id: UUID | None = None
    pool_user_ids: list[UUID] = Field(default_factory=list)
    is_active: bool = True

    @model_validator(mode="after")
    def _has_target(self) -> "LeadRoutingRuleCreate":
        if self.assignee_id is None and not self.pool_user_ids:
            raise ValueError("Provide either assignee_id or a non-empty pool_user_ids list.")
        return self


class LeadRoutingRuleUpdate(BaseModel):
    name: ShortText | None = Field(default=None, min_length=1, max_length=150)
    priority: int | None = Field(default=None, ge=1, le=10000)
    site_city: ShortText | None = None
    site_state: ShortText | None = None
    source_code: Code | None = None
    application_type_code: Code | None = None
    product_id: UUID | None = None
    assignee_id: UUID | None = None
    pool_user_ids: list[UUID] | None = None
    is_active: bool | None = None


class LeadRoutingRuleResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    name: str
    priority: int
    site_city: str | None = None
    site_state: str | None = None
    source_code: str | None = None
    application_type_code: str | None = None
    product_id: UUID | None = None
    assignee_id: UUID | None = None
    pool_user_ids: list[str]
    is_active: bool
    created_by: UUID | None = None
    updated_by: UUID | None = None
    created_at: datetime
    updated_at: datetime


class LeadAutoRouteResult(BaseModel):
    inquiry_id: UUID
    routed: bool
    rule_id: UUID | None = None
    rule_name: str | None = None
    previous_owner_id: UUID
    owner_id: UUID
    candidates: list[dict[str, Any]] = Field(default_factory=list)


class DueFollowupItem(BaseModel):
    activity_id: UUID
    inquiry_id: UUID
    inquiry_no: str
    customer_id: UUID
    owner_id: UUID
    stage: str
    followup_action_code: str | None = None
    followup_due_at: datetime
    state: str
    overdue_hours: float
    remark: str | None = None


class FollowupReminderResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    org_id: UUID
    inquiry_id: UUID
    activity_id: UUID
    owner_id: UUID
    reminder_type: str
    status: str
    due_at: datetime
    triggered_at: datetime
    acknowledged_at: datetime | None = None
    acknowledged_by: UUID | None = None


class FollowupRunRequest(BaseModel):
    due_within_hours: int = Field(default=24, ge=1, le=720)
    escalation_hours: int = Field(default=48, ge=1, le=2160)


class FollowupRunResponse(BaseModel):
    scanned: int
    triggered_due_soon: int
    triggered_overdue: int
    triggered_escalated: int
    skipped_existing: int
    reminders: list[FollowupReminderResponse]


class StageAccessRuleUpsert(BaseModel):
    required_edit_permission: str | None = Field(default=None, max_length=120)
    required_transition_permission: str | None = Field(default=None, max_length=120)
    min_role_level: int = Field(default=0, ge=0, le=1000)
    locked_fields: list[str] = Field(default_factory=list)
    is_active: bool = True


class StageAccessRuleResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    stage: str
    required_edit_permission: str | None = None
    required_transition_permission: str | None = None
    min_role_level: int
    locked_fields: list[str]
    is_active: bool
    updated_by: UUID | None = None
    updated_at: datetime
