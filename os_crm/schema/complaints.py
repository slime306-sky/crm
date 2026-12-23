"""Request and response shapes for complaint management."""

from datetime import datetime
from decimal import Decimal
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, model_validator

from os_crm.normalize import normalize_code, normalize_phase
from os_crm.schema.common import Code

ComplaintTypeIn = Annotated[Literal["PRODUCT", "SALES"], BeforeValidator(normalize_code)]
ProductScopeIn = Annotated[Literal["ALL", "MAPPED"], BeforeValidator(normalize_code)]


# --- categories ------------------------------------------------------------------------


class CategoryCreate(BaseModel):
    code: Code
    name: str = Field(..., min_length=1, max_length=120)
    description: str | None = Field(default=None, max_length=2000)
    complaint_type: ComplaintTypeIn
    product_scope: ProductScopeIn = "ALL"
    requires_sale: bool = True
    product_ids: list[UUID] = Field(default_factory=list, max_length=500)
    handler_ids: list[UUID] = Field(default_factory=list, max_length=500)


class CategoryUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(default=None, min_length=1, max_length=120)
    description: str | None = Field(default=None, max_length=2000)
    complaint_type: ComplaintTypeIn | None = None
    product_scope: ProductScopeIn | None = None
    requires_sale: bool | None = None
    is_active: bool | None = None
    product_ids: list[UUID] | None = Field(default=None, max_length=500)
    handler_ids: list[UUID] | None = Field(default=None, max_length=500)


class CategoryResponse(BaseModel):
    id: UUID
    code: str
    name: str
    description: str | None
    complaint_type: str
    product_scope: str
    requires_sale: bool
    is_active: bool
    product_ids: list[UUID]
    handler_ids: list[UUID]


# --- settings and handler profiles ---------------------------------------------------


class SettingsUpdate(BaseModel):
    auto_assignment_enabled: bool
    expected_version: int = Field(..., ge=1)


class SettingsResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    auto_assignment_enabled: bool
    version: int
    updated_by: UUID | None
    updated_at: datetime


class HandlerUpsert(BaseModel):
    display_name: str | None = Field(default=None, max_length=120)
    is_available: bool = True
    assignment_sequence: int = Field(..., ge=1)


class HandlerResponse(BaseModel):
    user_id: UUID
    display_name: str | None
    is_available: bool
    assignment_sequence: int
    open_count: int
    resolved_by_category: dict[str, int]


# --- tickets ---------------------------------------------------------------------------

PhaseIn = Annotated[
    Literal["CREATE", "PROBLEM", "SOLUTION", "FEEDBACK"], BeforeValidator(normalize_phase)
]


class IntakeFields(BaseModel):
    sale_id: UUID | None = None
    sale_line_id: UUID | None = None
    product_id: UUID | None = None
    missing_sale_reason: str | None = Field(default=None, max_length=2000)
    serial_no: str | None = Field(default=None, max_length=120)
    batch_no: str | None = Field(default=None, max_length=120)
    reported_at: datetime | None = None
    source_channel: Code | None = None


class ComplaintCreate(IntakeFields):
    customer_id: UUID
    category_id: UUID
    subject: str = Field(..., min_length=1, max_length=255)
    description: str = Field(..., min_length=1, max_length=10000)
    assigned_employee_id: UUID | None = None


INTAKE_FIELDS = frozenset(
    {
        "customer_id",
        "category_id",
        "subject",
        "description",
        "sale_id",
        "sale_line_id",
        "product_id",
        "missing_sale_reason",
        "serial_no",
        "batch_no",
        "reported_at",
        "source_channel",
    }
)
# Corrections allowed in any open phase (category triggers owner revalidation).
ANY_PHASE_FIELDS = frozenset({"category_id", "serial_no", "batch_no", "source_channel"})
PROBLEM_FIELDS = frozenset({"problem_notes", "root_cause", "cause_unknown"})
SOLUTION_FIELDS = frozenset({"solution_details", "resolution_communicated_at"})
# Columns that are NOT NULL: an explicit null in a PATCH is a 422, not a database error.
NOT_NULL_FIELDS = frozenset(
    {"customer_id", "category_id", "subject", "description", "reported_at", "cause_unknown"}
)


class ComplaintUpdate(IntakeFields):
    model_config = ConfigDict(extra="forbid")

    expected_version: int = Field(..., ge=1)
    customer_id: UUID | None = None
    category_id: UUID | None = None
    subject: str | None = Field(default=None, min_length=1, max_length=255)
    description: str | None = Field(default=None, min_length=1, max_length=10000)
    assigned_employee_id: UUID | None = None  # only with a category change
    problem_notes: str | None = Field(default=None, max_length=10000)
    root_cause: str | None = Field(default=None, max_length=10000)
    cause_unknown: bool | None = None
    solution_details: str | None = Field(default=None, max_length=10000)
    resolution_communicated_at: datetime | None = None

    @model_validator(mode="after")
    def _required_fields_not_null(self) -> "ComplaintUpdate":
        nulled = sorted(
            f for f in NOT_NULL_FIELDS & self.model_fields_set if getattr(self, f) is None
        )
        if nulled:
            raise ValueError(f"Cannot be cleared: {', '.join(nulled)}.")
        return self


class AssignRequest(BaseModel):
    assigned_employee_id: UUID | None = None
    mode: Annotated[Literal["AUTO", "MANUAL"], BeforeValidator(normalize_code)] | None = None
    reason: str | None = Field(default=None, max_length=2000)
    expected_version: int = Field(..., ge=1)


class CustomerRef(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    customer_no: str
    name: str


class CategoryRef(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    code: str
    name: str


class ComplaintResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    complaint_no: str
    customer: CustomerRef
    category: CategoryRef
    customer_id: UUID
    category_id: UUID
    complaint_type: str
    sale_id: UUID | None
    sale_line_id: UUID | None
    sale_inquiry_no: str | None
    sale_line_product_id: UUID | None
    sale_line_quantity: Decimal | None
    sale_line_unit: str | None
    missing_sale_reason: str | None
    product_id: UUID | None
    serial_no: str | None
    batch_no: str | None
    subject: str
    description: str
    reported_at: datetime
    source_channel: str | None
    created_by: UUID
    assigned_employee_id: UUID | None
    assignment_mode: str
    assigned_at: datetime | None
    phase: str
    status: str
    cycle_no: int
    problem_notes: str | None
    root_cause: str | None
    cause_unknown: bool
    solution_details: str | None
    solution_by: UUID | None
    solution_at: datetime | None
    resolution_communicated_at: datetime | None
    feedback_status: str | None
    closed_at: datetime | None
    closed_by: UUID | None
    credited_employee_id: UUID | None
    version: int
    created_at: datetime
    updated_at: datetime


class RoutingResult(BaseModel):
    mode: str
    assigned_employee_id: UUID | None
    candidates: list[dict]


class ComplaintCreated(ComplaintResponse):
    routing: RoutingResult


class AssignmentResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    employee_id: UUID
    mode: str
    assigned_by: UUID | None
    assigned_at: datetime
    ended_at: datetime | None
    reason: str | None
    ranking: list[dict] | None


class ComplaintHistoryResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    event_type: str
    actor_id: UUID | None
    occurred_at: datetime
    changes: dict | None
    reason: str | None
    correlation_id: str | None = None


class TransitionRequest(BaseModel):
    target_phase: PhaseIn
    reason: str | None = Field(default=None, max_length=2000)
    solution_by: UUID | None = None
    expected_version: int = Field(..., ge=1)


class FeedbackCreate(BaseModel):
    response: str = Field(..., min_length=1, max_length=5000)
    rating: int | None = Field(default=None, ge=1, le=5)
    resolution_accepted: bool
    received_at: datetime
    expected_version: int = Field(..., ge=1)


class FeedbackResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    cycle_no: int
    response: str
    rating: int | None
    resolution_accepted: bool
    received_at: datetime
    recorded_by: UUID
    created_at: datetime


class ReopenRequest(BaseModel):
    reason: str = Field(..., min_length=1, max_length=2000)
    expected_version: int = Field(..., ge=1)


class AttachmentResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    filename: str
    content_type: str
    size_bytes: int
    sha256: str
    uploaded_by: UUID
    uploaded_at: datetime
