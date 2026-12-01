from datetime import datetime

from pydantic import Field, ValidationInfo, field_validator

from app.core import constants
from app.schemas.base import CoreBaseSchema, reject_null_value


class CommentBase(CoreBaseSchema):
    content: str = Field(
        ...,
        min_length=constants.COMMENT_CONTENT_MIN_LENGTH,
        max_length=constants.COMMENT_CONTENT_MAX_LENGTH,
    )


class CommentCreate(CommentBase):
    pass


class CommentUpdate(CoreBaseSchema):
    content: str | None = Field(
        default=None,
        min_length=constants.COMMENT_CONTENT_MIN_LENGTH,
        max_length=constants.COMMENT_CONTENT_MAX_LENGTH,
    )

    @field_validator("content")
    @classmethod
    def validate_content_not_null(cls, value: str | None, info: ValidationInfo) -> str:
        return reject_null_value(value, info)


class CommentResponse(CommentBase):
    id: int
    task_id: int
    author_id: int
    created_at: datetime
