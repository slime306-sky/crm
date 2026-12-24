from decimal import Decimal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from os_crm.schema.common import Code


class LookupResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    group: str
    code: str
    label: str
    sort_order: int
    is_active: bool


class LookupCreate(BaseModel):
    code: Code
    label: str | None = Field(default=None, max_length=120)
    sort_order: int = 0


class LookupUpdate(BaseModel):
    label: str | None = Field(default=None, min_length=1, max_length=120)
    sort_order: int | None = None
    is_active: bool | None = None


class ProductResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    name: str
    duty: str | None
    description: str | None = None
    base_price: Decimal | None = None
    default_tax_rate: Decimal = Decimal("0.00")
    allowed_units: list[str]
    is_active: bool


class ProductCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=120)
    duty: str | None = Field(default=None, max_length=40)
    description: str | None = Field(default=None, max_length=2000)
    base_price: Decimal | None = Field(default=None, ge=0, max_digits=14, decimal_places=2)
    default_tax_rate: Decimal = Field(
        default=Decimal("0.00"), ge=0, le=100, max_digits=5, decimal_places=2
    )
    allowed_units: list[Code] = Field(..., min_length=1)


class ProductUpdate(BaseModel):
    duty: str | None = Field(default=None, max_length=40)
    description: str | None = Field(default=None, max_length=2000)
    base_price: Decimal | None = Field(default=None, ge=0, max_digits=14, decimal_places=2)
    default_tax_rate: Decimal | None = Field(
        default=None, ge=0, le=100, max_digits=5, decimal_places=2
    )
    allowed_units: list[Code] | None = Field(default=None, min_length=1)
    is_active: bool | None = None
