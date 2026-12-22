from datetime import datetime
from decimal import Decimal
from typing import Annotated, Any, Literal
from uuid import UUID

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, model_validator

from os_crm.normalize import normalize_code, normalize_decision, normalize_outcome, normalize_stage
from os_crm.policy import STAGES, TERMINAL_OUTCOMES
from os_crm.schema.common import Code, Currency

StageIn = Annotated[str, BeforeValidator(normalize_stage)]
OutcomeIn = Annotated[str, BeforeValidator(normalize_outcome)]


class TransitionCreate(BaseModel):
    target_stage: StageIn | None = None
    target_outcome: OutcomeIn | None = None
    expected_version: int = Field(..., ge=1)
    evidence: dict[str, Any] = Field(default_factory=dict)
    reason: str | None = Field(default=None, max_length=2000)

    @model_validator(mode="after")
    def _one_target(self) -> "TransitionCreate":
        if isinstance(self.evidence.get("reason_code"), str):
            self.evidence["reason_code"] = normalize_code(self.evidence["reason_code"])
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
    decision: Annotated[Literal["approve", "reject"], BeforeValidator(normalize_decision)]
    reason: str = Field(..., min_length=1, max_length=2000)


class Reopen(BaseModel):
    target_stage: StageIn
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
    currency: Currency = "INR"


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
