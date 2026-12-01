import json
import logging
import sys
from contextvars import ContextVar, Token
from datetime import UTC, datetime
from typing import Any

from app.core import constants

_request_id_ctx: ContextVar[str | None] = ContextVar("request_id", default=None)

_STRUCTURED_EXTRA_FIELDS = (
    "method",
    "path",
    "status_code",
    "process_time_ms",
    "client_ip",
)

_MANAGED_LOGGERS = (
    "taskhub",
    "uvicorn",
    "uvicorn.error",
    "sqlalchemy.engine",
)


def get_request_id() -> str | None:
    return _request_id_ctx.get()


def set_request_id(request_id: str) -> Token[str | None]:
    return _request_id_ctx.set(request_id)


def reset_request_id(token: Token[str | None]) -> None:
    _request_id_ctx.reset(token)


class JsonLogFormatter(logging.Formatter):
    """Formats log records as single-line structured JSON objects."""

    def format(self, record: logging.LogRecord) -> str:
        log_payload: dict[str, Any] = {
            "timestamp": datetime.fromtimestamp(record.created, tz=UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
            "request_id": getattr(record, "request_id", None) or get_request_id(),
        }
        for field in _STRUCTURED_EXTRA_FIELDS:
            value = getattr(record, field, None)
            if value is not None:
                log_payload[field] = value

        if record.exc_info:
            log_payload["exception"] = self.formatException(record.exc_info)

        return json.dumps(log_payload, ensure_ascii=False, default=str)


def configure_logging(log_level: str = constants.DEFAULT_LOG_LEVEL) -> logging.Logger:
    level = getattr(logging, log_level.upper(), logging.INFO)
    handler = logging.StreamHandler(sys.stdout)
    handler.setLevel(level)
    handler.setFormatter(JsonLogFormatter())

    for logger_name in _MANAGED_LOGGERS:
        managed = logging.getLogger(logger_name)
        managed.setLevel(level)
        managed.propagate = False
        managed.handlers.clear()
        managed.addHandler(handler)

    return logging.getLogger("taskhub")
