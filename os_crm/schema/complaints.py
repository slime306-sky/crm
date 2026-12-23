"""Request and response shapes for complaint management."""

from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field

from os_crm.normalize import normalize_code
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
