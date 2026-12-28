from datetime import datetime
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, EmailStr, Field

from os_crm.schema.common import LongText, ShortText


class CustomerFields(BaseModel):
    contact_person: ShortText | None = None
    phone: str | None = Field(default=None, max_length=50)
    whatsapp_number: str | None = Field(default=None, max_length=50)
    email: EmailStr | None = None
    area: ShortText | None = None
    city: ShortText | None = None
    state: ShortText | None = None
    country: ShortText | None = None
    site_address: LongText | None = None
    billing_address: LongText | None = None
    tax_id: str | None = Field(default=None, max_length=80)
    email_consent: bool = True
    whatsapp_consent: bool = True
    customer_type: str | None = Field(default=None, max_length=100)
    remark: LongText | None = None


class CustomerCreate(CustomerFields):
    name: str = Field(..., min_length=1, max_length=255)


class CustomerUpdate(CustomerFields):
    name: str | None = Field(default=None, min_length=1, max_length=255)
    is_active: bool | None = None


class CustomerResponse(CustomerCreate):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    customer_no: str
    email: str | None = None
    is_active: bool
    origin: str
    created_by: UUID | None
    created_at: datetime
    updated_at: datetime


class CustomerHistoryResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    customer_id: UUID
    event_type: str
    actor_id: UUID | None = None
    occurred_at: datetime
    reason: str | None = None
    changes: dict[str, Any] | None = None
    ref_id: UUID | None = None
    correlation_id: str | None = None


class CustomerInteractionResponse(BaseModel):
    kind: str
    entity_type: str
    entity_id: UUID
    event_type: str
    occurred_at: datetime
    actor_id: UUID | None = None
    summary: str
    metadata: dict[str, Any] = Field(default_factory=dict)


class CustomerDocumentResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    customer_id: UUID
    inquiry_id: UUID | None = None
    order_id: str | None = None
    category: str
    title: str | None = None
    description: str | None = None
    filename: str
    content_type: str
    size_bytes: int
    sha256: str
    uploaded_by: UUID
    uploaded_at: datetime
