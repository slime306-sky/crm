from datetime import datetime
from decimal import Decimal
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

from os_crm.policy import STAGES, TERMINAL_OUTCOMES
from os_crm.schema.common import Code


class TransitionCreate(BaseModel):
    target_stage: str | None = None
    target_outcome: str | None = None
    expected_version: int = Field(..., ge=1)
    evidence: dict[str, Any] = Field(default_factory=dict)
    reason: str | None = Field(default=None, max_length=2000)

    @model_validator(mode="after")
    def _one_target(self) -> "TransitionCreate":
        if (self.target_stage is None) == (self.target_outcome is None):
            raise ValueError("Give exactly one of target_stage or target_outcome.")
        if self.target_stage is not None and self.target_stage not in STAGES:
            raise ValueError(f"target_stage must be one of {', '.join(STAGES)}.")
        if self.target_outcome is not None and self.target_outcome not in TERMINAL_OUTCOMES:
            raise ValueError(f"target_outcome must be one of {', '.join(TERMINAL_OUTCOMES)}.")
        if len(str(self.evidence)) > 20_000:
            raise ValueError("evidence is too large.")
        return self


class Decision(BaseModel):
    decision: Literal["approve", "reject"]
    reason: str = Field(..., min_length=1, max_length=2000)


class Reopen(BaseModel):
    target_stage: str
    reason: str = Field(..., min_length=1, max_length=2000)
    expected_version: int = Field(..., ge=1)


class TransitionResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    inquiry_id: UUID
    kind: str
    from_stage: str
    target_stage: str | None
    target_outcome: str | None
    evidence: dict[str, Any]
    reason: str | None
    requested_by: UUID
    requested_at: datetime
    expected_version: int
    policy_version: str
    status: str
    decided_by: UUID | None
    decided_at: datetime | None
    decision_reason: str | None
    missing_tasks: list[str]


class QuotationLineIn(BaseModel):
    product_id: UUID
    quantity: Decimal = Field(..., gt=0, max_digits=14, decimal_places=2)
    unit_code: Code
    unit_price: Decimal = Field(..., ge=0, max_digits=14, decimal_places=2)


class QuotationCreate(BaseModel):
    lines: list[QuotationLineIn] = Field(..., min_length=1, max_length=100)
    currency: str = Field(default="INR", min_length=3, max_length=3)


class QuotationSend(BaseModel):
    sent_evidence: str = Field(..., min_length=1, max_length=2000)


class QuotationLineOut(QuotationLineIn):
    model_config = ConfigDict(from_attributes=True)

    line_total: Decimal


class QuotationResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    inquiry_id: UUID
    version: int
    amount: Decimal
    currency: str
    status: str
    sent_at: datetime | None
    sent_evidence: str | None
    created_by: UUID
    lines: list[QuotationLineOut]
    created_at: datetime
