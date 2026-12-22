from typing import Annotated, Generic, TypeVar

from pydantic import BaseModel, Field

LongText = Annotated[str, Field(max_length=5000)]
ShortText = Annotated[str, Field(max_length=255)]
Code = Annotated[str, Field(min_length=1, max_length=80)]

T = TypeVar("T")


class Page(BaseModel, Generic[T]):
    items: list[T]
    total: int
    limit: int
    offset: int
