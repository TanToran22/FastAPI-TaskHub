import logging
import re
import time
from uuid import uuid4

from fastapi import status
from fastapi.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.core import constants, messages
from app.core.logger import reset_request_id, set_request_id

logger = logging.getLogger("taskhub.request")

_VALID_REQUEST_ID_RE = re.compile(
    rf"^[A-Za-z0-9._-]{{1,{constants.REQUEST_ID_MAX_LENGTH}}}$"
)
_REQUEST_ID_HEADER_BYTES = constants.REQUEST_ID_HEADER.lower().encode("latin-1")
_PROCESS_TIME_HEADER_BYTES = constants.PROCESS_TIME_HEADER.lower().encode("latin-1")


def _extract_or_generate_request_id(scope: Scope) -> str:
    raw_headers: list[tuple[bytes, bytes]] = list(scope.get("headers", []))
    for header_name, header_value in raw_headers:
        if header_name.lower() == _REQUEST_ID_HEADER_BYTES:
            try:
                candidate = header_value.decode("latin-1").strip()
            except UnicodeDecodeError:
                break
            if _VALID_REQUEST_ID_RE.match(candidate):
                return candidate
            break
    return str(uuid4())


def _upsert_header(
    headers: list[tuple[bytes, bytes]],
    name: bytes,
    value: bytes,
) -> list[tuple[bytes, bytes]]:
    filtered = [(k, v) for k, v in headers if k.lower() != name]
    filtered.append((name, value))
    return filtered


class RequestLoggingMiddleware:
    """Pure ASGI middleware for X-Request-ID propagation and structured request logs."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        request_id = _extract_or_generate_request_id(scope)
        token = set_request_id(request_id)
        start_time = time.perf_counter()
        status_code = status.HTTP_500_INTERNAL_SERVER_ERROR
        response_started = False
        response_elapsed_ms: float | None = None
        method = str(scope.get("method", ""))
        path = str(scope.get("path", ""))
        client = scope.get("client")
        client_ip = str(client[0]) if client else "unknown"

        async def send_wrapper(message: Message) -> None:
            nonlocal status_code, response_started, response_elapsed_ms
            if message["type"] == "http.response.start":
                response_started = True
                status_code = int(message["status"])
                elapsed_ms = (time.perf_counter() - start_time) * 1000
                headers = list(message.get("headers", []))
                headers = _upsert_header(
                    headers,
                    _REQUEST_ID_HEADER_BYTES,
                    request_id.encode("latin-1"),
                )
                headers = _upsert_header(
                    headers,
                    _PROCESS_TIME_HEADER_BYTES,
                    f"{elapsed_ms:.2f}ms".encode("latin-1"),
                )
                message = {**message, "headers": headers}
            elif message["type"] == "http.response.body" and not message.get(
                "more_body", False
            ):
                response_elapsed_ms = round(
                    (time.perf_counter() - start_time) * 1000, 2
                )
            await send(message)

        try:
            await self.app(scope, receive, send_wrapper)
        except Exception:
            elapsed_ms = round((time.perf_counter() - start_time) * 1000, 2)
            logger.error(
                "Unhandled exception during HTTP request",
                exc_info=True,
                extra={
                    "request_id": request_id,
                    "method": method,
                    "path": path,
                    "status_code": status.HTTP_500_INTERNAL_SERVER_ERROR,
                    "process_time_ms": elapsed_ms,
                    "client_ip": client_ip,
                },
            )
            if not response_started:
                error_response = JSONResponse(
                    status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                    content={"detail": messages.MSG_INTERNAL_SERVER_ERROR},
                )
                await error_response(scope, receive, send_wrapper)
                return
            raise
        else:
            elapsed_ms = (
                response_elapsed_ms
                if response_elapsed_ms is not None
                else round((time.perf_counter() - start_time) * 1000, 2)
            )
            log_level = logging.WARNING if status_code >= 400 else logging.INFO
            logger.log(
                log_level,
                "%s %s -> %s (%.2fms)",
                method,
                path,
                status_code,
                elapsed_ms,
                extra={
                    "request_id": request_id,
                    "method": method,
                    "path": path,
                    "status_code": status_code,
                    "process_time_ms": elapsed_ms,
                    "client_ip": client_ip,
                },
            )
        finally:
            reset_request_id(token)
