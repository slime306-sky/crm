"""Data shapes other modules exchange with CRM through ``os_crm.integration``."""

from datetime import datetime
from decimal import Decimal
from typing import Annotated, Any, Literal
from uuid import UUID

from pydantic import BaseModel, BeforeValidator, ConfigDict, EmailStr, Field, model_validator

from os_crm.schema.common import Code, ExecutionStatus


class DarActivity(BaseModel):
    channel: Code
    execution_status: ExecutionStatus
    type_code: Code | None = None
    location_code: Code | None = None
    category_code: Code | None = None
    activity_code: Code | None = None
    followup_action_code: Code | None = None
    response_code: Code | None = None
    remark: str | None = Field(default=None, max_length=5000)
    occurred_at: datetime
    followup_due_at: datetime | None = None


class DarCustomer(BaseModel):
    name: str = Field(..., min_length=1, max_length=255)
    contact_person: str | None = Field(default=None, max_length=255)
    phone: str | None = Field(default=None, max_length=50)
    email: EmailStr | None = None
    area: str | None = Field(default=None, max_length=255)
    city: str | None = Field(default=None, max_length=255)
    state: str | None = Field(default=None, max_length=255)
    country: str | None = Field(default=None, max_length=255)
    site_address: str | None = Field(default=None, max_length=5000)
    customer_type: str | None = Field(default=None, max_length=100)
    remark: str | None = Field(default=None, max_length=5000)


class DarSalesEvent(BaseModel):
    """A Sales DAR. ``new`` creates customer + inquiry; ``old`` logs on the open inquiry."""

    event_id: str = Field(..., min_length=1, max_length=120)
    dar_entry_id: UUID
    reporter_id: UUID
    lead_type: Annotated[
        Literal["new", "old"],
        BeforeValidator(lambda v: v.strip().lower() if isinstance(v, str) else v),
    ]
    customer: DarCustomer | None = None
    customer_id: UUID | None = None
    source_code: Code | None = None
    application_type_code: Code | None = None
    requirement: str | None = Field(default=None, max_length=5000)
    activity: DarActivity

    @model_validator(mode="after")
    def _lead_shape(self) -> "DarSalesEvent":
        if self.lead_type == "new":
            if self.customer is None or self.customer_id is not None:
                raise ValueError("A new lead needs customer details and no customer_id.")
        elif self.customer_id is None or self.customer is not None:
            raise ValueError("An old lead needs customer_id and no customer details.")
        return self


class DarCorrectionEvent(BaseModel):
    """Correct the activity a DAR recorded. The original is kept and marked superseded."""

    event_id: str = Field(..., min_length=1, max_length=120)
    dar_entry_id: UUID
    reporter_id: UUID
    activity: DarActivity


class DarVoidEvent(BaseModel):
    event_id: str = Field(..., min_length=1, max_length=120)
    dar_entry_id: UUID
    reporter_id: UUID
    reason: str = Field(..., min_length=1, max_length=1000)


class IngestResult(BaseModel):
    inquiry_id: UUID
    inquiry_no: str
    customer_id: UUID
    activity_id: UUID | None
    stage: str
    outcome: str
    replayed: bool = False


class CustomerRef(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    customer_no: str
    name: str
    contact_person: str | None = None
    phone: str | None = None
    area: str | None = None
    city: str | None = None
    state: str | None = None
    is_active: bool


class LookupRef(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    code: str
    label: str


class InquiryRef(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    inquiry_no: str
    customer_id: UUID
    owner_id: UUID
    stage: str
    outcome: str


class DocumentRevisionRef(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    document_id: UUID
    revision_no: int
    status: str
    currency: str
    grand_total: Decimal
    finalized_at: datetime | None = None
    sent_at: datetime | None = None


class DocumentRef(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    org_id: UUID
    doc_type: str
    inquiry_id: UUID
    customer_id: UUID
    order_id: str | None = None
    document_number: str | None = None
    user_document_name: str | None = None
    current_revision_id: UUID | None = None
    current_status: str | None = None
    grand_total: Decimal | None = None
    currency: str | None = None


class OutboxEventRef(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    org_id: UUID
    event_id: str
    event_type: str
    aggregate_type: str
    aggregate_id: UUID
    payload: dict[str, Any]
    status: str
    attempts: int
    created_at: datetime


class CRMIngestRejected(Exception):
    """CRM refused an event. Nothing was written for it."""

    def __init__(
        self,
        code: str,
        message: str,
        field_errors: dict[str, str] | None = None,
        status_code: int = 422,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.field_errors = field_errors
        self.status_code = status_code
