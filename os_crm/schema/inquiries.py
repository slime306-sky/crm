from datetime import datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

from os_crm.schema.common import Code, Currency, LongText, ShortText
from os_crm.schema.customers import CustomerCreate


class ProductLineIn(BaseModel):
    product_id: UUID
    quantity: Decimal = Field(..., gt=0, max_digits=14, decimal_places=2)
    unit_code: Code


class ProductLineOut(ProductLineIn):
    model_config = ConfigDict(from_attributes=True)

    id: UUID | None = None  # the sale line a complaint points at (sale_line_id)


class InquiryFieldsIn(BaseModel):
    source_code: Code | None = None
    application_type_code: Code | None = None
    site_area: ShortText | None = None
    site_city: ShortText | None = None
    site_state: ShortText | None = None
    site_country: ShortText | None = None
    requirement: LongText | None = None
    estimated_amount: Decimal | None = Field(default=None, ge=0, max_digits=14, decimal_places=2)
    currency: Currency | None = None


class InquiryCreate(InquiryFieldsIn):
    customer_id: UUID | None = None
    customer: CustomerCreate | None = None
    owner_id: UUID | None = None
    products: list[ProductLineIn] = Field(default_factory=list, max_length=100)

    @model_validator(mode="after")
    def _one_customer(self) -> "InquiryCreate":
        if (self.customer_id is None) == (self.customer is None):
            raise ValueError("Give exactly one of customer_id or customer.")
        return self


class InquiryUpdate(InquiryFieldsIn):
    model_config = ConfigDict(extra="forbid")

    expected_version: int = Field(..., ge=1)
    owner_id: UUID | None = None
    products: list[ProductLineIn] | None = Field(default=None, max_length=100)


class CustomerBrief(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    customer_no: str
    name: str
    city: str | None = None


class InquiryResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    inquiry_no: str
    customer: CustomerBrief
    owner_id: UUID
    origin: str
    source_code: str | None
    application_type_code: str | None
    site_area: str | None
    site_city: str | None
    site_state: str | None
    site_country: str | None
    requirement: str | None
    estimated_amount: Decimal | None
    currency: str
    stage: str
    stage_entered_at: datetime
    outcome: str
    closed_at: datetime | None
    closed_by: UUID | None
    close_reason_code: str | None
    closure_remark: str | None
    order_reference: str | None
    confirmed_amount: Decimal | None
    policy_version: str
    version: int
    source_dar_entry_id: UUID | None
    products: list[ProductLineOut]
    created_at: datetime
    updated_at: datetime


class HistoryResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    event_type: str
    actor_id: UUID | None
    occurred_at: datetime
    ingested_at: datetime
    reason: str | None
    changes: dict[str, Any] | None
    ref_id: UUID | None
