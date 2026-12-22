from typing import Annotated, Generic, Literal, TypeVar

from pydantic import BaseModel, BeforeValidator, Field

from os_crm.normalize import normalize_code

LongText = Annotated[str, Field(max_length=5000)]
ShortText = Annotated[str, Field(max_length=255)]
# Codes are stored upper case; " source  code " and "Source Code" both become "SOURCE CODE".
Code = Annotated[str, BeforeValidator(normalize_code), Field(min_length=1, max_length=80)]
Currency = Annotated[str, BeforeValidator(normalize_code), Field(min_length=3, max_length=3)]
ExecutionStatus = Annotated[Literal["PLANNED", "COMPLETED"], BeforeValidator(normalize_code)]

T = TypeVar("T")


class Page(BaseModel, Generic[T]):
    items: list[T]
    total: int
    limit: int
    offset: int
