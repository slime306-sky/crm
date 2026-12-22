from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from os_crm.schema.common import Code, LongText


class ActivityFields(BaseModel):
    channel: Code
    execution_status: Literal["PLANNED", "COMPLETED"]
    type_code: Code | None = None
    location_code: Code | None = None
    category_code: Code | None = None
    activity_code: Code | None = None
    followup_action_code: Code | None = None
    response_code: Code | None = None
    remark: LongText | None = None
    occurred_at: datetime
    followup_due_at: datetime | None = None


class ActivityCreate(ActivityFields):
    pass


class ActivityVoid(BaseModel):
    reason: str = Field(..., min_length=1, max_length=1000)


class ActivityResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    inquiry_id: UUID
    origin: str
    dar_entry_id: UUID | None
    reporter_id: UUID
    channel: str
    execution_status: str
    type_code: str
    location_code: str
    category_code: str
    activity_code: str
    followup_action_code: str
    response_code: str
    remark: str | None
    occurred_at: datetime
    followup_due_at: datetime | None
    is_voided: bool
    voided_reason: str | None
    supersedes_id: UUID | None
    superseded_by_id: UUID | None
    created_at: datetime
