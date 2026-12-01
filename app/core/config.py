from typing import Literal

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.core import constants

_INSECURE_SECRET_PREFIXES = (
    "replace_with_",
    "changeme",
    "your_secret",
    "secret_key_here",
)


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_ignore_empty=True,
        extra="ignore",
    )

    PROJECT_NAME: str = "TaskHub"
    VERSION: str = "1.0.0"
    API_V1_STR: str = "/api/v1"
    ENVIRONMENT: Literal["development", "staging", "production"] = "development"
    DB_ECHO: bool = False

    DATABASE_URL: str = Field(
        default="postgresql+asyncpg://postgres:postgres@localhost:5432/taskhub_db",
        description="Async PostgreSQL Connection URL",
    )
    TEST_DATABASE_URL: str = Field(
        default="postgresql+asyncpg://postgres:postgres@localhost:5432/taskhub_test_db",
        description="Async PostgreSQL Connection URL for testing",
    )

    SECRET_KEY: str = Field(
        ...,
        min_length=32,
        description="Secret key for JWT signing (generate with: openssl rand -hex 32)",
    )
    JWT_ALGORITHM: str = constants.JWT_ALGORITHM
    ACCESS_TOKEN_EXPIRE_MINUTES: int = constants.ACCESS_TOKEN_EXPIRE_MINUTES
    REFRESH_TOKEN_EXPIRE_DAYS: int = constants.REFRESH_TOKEN_EXPIRE_DAYS

    REDIS_URL: str = "redis://localhost:6379/0"
    LOG_LEVEL: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = (
        constants.DEFAULT_LOG_LEVEL
    )

    @field_validator("SECRET_KEY")
    @classmethod
    def reject_placeholder_secret_key(cls, value: str) -> str:
        lowered = value.strip().lower()
        if any(lowered.startswith(prefix) for prefix in _INSECURE_SECRET_PREFIXES):
            raise ValueError(
                "SECRET_KEY must not use a placeholder value; "
                "generate one with: openssl rand -hex 32"
            )
        return value


settings = Settings()
