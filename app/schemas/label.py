from pydantic import Field, ValidationInfo, field_validator

from app.core import constants
from app.schemas.base import CoreBaseSchema, reject_null_value


class LabelBase(CoreBaseSchema):
    name: str = Field(
        ...,
        min_length=constants.LABEL_NAME_MIN_LENGTH,
        max_length=constants.LABEL_NAME_MAX_LENGTH,
    )
    color: str = Field(
        default=constants.DEFAULT_LABEL_COLOR,
        min_length=constants.LABEL_COLOR_MIN_LENGTH,
        max_length=constants.LABEL_COLOR_MAX_LENGTH,
    )


class LabelCreate(LabelBase):
    pass


class LabelUpdate(CoreBaseSchema):
    name: str | None = Field(
        default=None,
        min_length=constants.LABEL_NAME_MIN_LENGTH,
        max_length=constants.LABEL_NAME_MAX_LENGTH,
    )
    color: str | None = Field(
        default=None,
        min_length=constants.LABEL_COLOR_MIN_LENGTH,
        max_length=constants.LABEL_COLOR_MAX_LENGTH,
    )

    @field_validator("name", "color")
    @classmethod
    def validate_fields_not_null(cls, value: str | None, info: ValidationInfo) -> str:
        return reject_null_value(value, info)


class LabelResponse(LabelBase):
    id: int
    project_id: int
