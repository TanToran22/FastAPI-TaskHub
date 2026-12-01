from typing import Generic, TypeVar

from pydantic import BaseModel, ConfigDict, Field, ValidationInfo

from app.core import messages

T = TypeVar("T")


def reject_null_value(value: T | None, info: ValidationInfo) -> T:
    if value is None:
        raise ValueError(
            messages.MSG_FIELD_CANNOT_BE_NULL.format(field_name=info.field_name)
        )
    return value


class CoreBaseSchema(BaseModel):
    model_config = ConfigDict(
        str_strip_whitespace=True,
        from_attributes=True,
    )


class NoStripBaseSchema(BaseModel):
    model_config = ConfigDict(
        str_strip_whitespace=False,
        from_attributes=True,
    )


class ErrorResponse(CoreBaseSchema):
    detail: str = Field(..., description="Human-readable error description")


class PaginatedResponse(BaseModel, Generic[T]):
    items: list[T]
    total: int
    skip: int
    limit: int

    model_config = ConfigDict(from_attributes=True)
