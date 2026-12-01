import asyncio
import json
import logging
import re
from typing import Any
from uuid import UUID

import pytest
from fastapi import BackgroundTasks
from httpx import ASGITransport, AsyncClient
from pydantic import ValidationError
from redis.exceptions import RedisError

from app.core import constants
from app.core.config import Settings
from app.core.logger import JsonLogFormatter
from app.core.openapi import OPENAPI_TAGS
from app.main import create_application
from tests.conftest import InMemoryAsyncRedis

_PROCESS_TIME_RE = re.compile(r"^\d+\.\d{2}ms$")


@pytest.mark.asyncio
async def test_middleware_generates_request_id_and_process_time_headers(
    client: AsyncClient,
) -> None:
    res_ok = await client.get("/api/v1/health")
    assert res_ok.status_code == 200
    request_id = res_ok.headers.get(constants.REQUEST_ID_HEADER)
    process_time = res_ok.headers.get(constants.PROCESS_TIME_HEADER)
    assert request_id is not None
    UUID(request_id)
    assert process_time is not None
    assert _PROCESS_TIME_RE.match(process_time)

    # Headers must also be present on 4xx error responses
    res_err = await client.get("/api/v1/users/me")
    assert res_err.status_code == 401
    err_req_id = res_err.headers.get(constants.REQUEST_ID_HEADER)
    assert err_req_id is not None
    UUID(err_req_id)
    assert _PROCESS_TIME_RE.match(
        res_err.headers.get(constants.PROCESS_TIME_HEADER, "")
    )


@pytest.mark.asyncio
async def test_middleware_echoes_valid_request_id_and_sanitizes_invalid(
    client: AsyncClient,
) -> None:
    custom_id = "req-client_123.abc"
    res_valid = await client.get(
        "/api/v1/health",
        headers={constants.REQUEST_ID_HEADER: custom_id},
    )
    assert res_valid.status_code == 200
    assert res_valid.headers.get(constants.REQUEST_ID_HEADER) == custom_id

    # Oversized or unsafe request IDs are replaced with a freshly generated UUID
    for unsafe_id in [
        "bad id with spaces",
        "a" * (constants.REQUEST_ID_MAX_LENGTH + 1),
    ]:
        res_unsafe = await client.get(
            "/api/v1/health",
            headers={constants.REQUEST_ID_HEADER: unsafe_id},
        )
        assert res_unsafe.status_code == 200
        returned_id = res_unsafe.headers.get(constants.REQUEST_ID_HEADER)
        assert returned_id is not None
        assert returned_id != unsafe_id
        UUID(returned_id)


@pytest.mark.asyncio
async def test_structured_json_request_logging_and_no_secret_leak(
    client: AsyncClient,
) -> None:
    captured_lines: list[str] = []

    class _ListHandler(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            captured_lines.append(self.format(record))

    handler = _ListHandler()
    handler.setFormatter(JsonLogFormatter())
    request_logger = logging.getLogger("taskhub.request")
    request_logger.addHandler(handler)
    try:
        secret_token = "super_secret_bearer_token_should_never_be_logged"
        custom_id = "trace-json-log-001"
        res = await client.get(
            "/api/v1/users/me",
            headers={
                constants.REQUEST_ID_HEADER: custom_id,
                "Authorization": f"Bearer {secret_token}",
            },
        )
        assert res.status_code == 401
    finally:
        request_logger.removeHandler(handler)

    assert len(captured_lines) == 1
    payload = json.loads(captured_lines[0])
    assert payload["level"] == "WARNING"
    assert payload["logger"] == "taskhub.request"
    assert payload["request_id"] == custom_id
    assert payload["method"] == "GET"
    assert payload["path"] == "/api/v1/users/me"
    assert payload["status_code"] == 401
    assert isinstance(payload["process_time_ms"], int | float)
    assert "timestamp" in payload
    assert secret_token not in captured_lines[0]


@pytest.mark.asyncio
async def test_middleware_handles_unhandled_500_with_headers_and_single_error_log() -> (
    None
):
    isolated_app = create_application()

    @isolated_app.get("/_test/boom")
    async def boom() -> None:
        raise RuntimeError("sensitive internal crash details")

    captured_lines: list[str] = []

    class _ListHandler(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            captured_lines.append(self.format(record))

    handler = _ListHandler()
    handler.setFormatter(JsonLogFormatter())
    request_logger = logging.getLogger("taskhub.request")
    request_logger.addHandler(handler)
    try:
        transport = ASGITransport(app=isolated_app, raise_app_exceptions=True)
        async with AsyncClient(transport=transport, base_url="http://test") as ac:
            custom_id = "trace-500-crash"
            res = await ac.get(
                "/_test/boom",
                headers={constants.REQUEST_ID_HEADER: custom_id},
            )
    finally:
        request_logger.removeHandler(handler)

    assert res.status_code == 500
    assert res.json() == {"detail": "Internal server error."}
    assert "sensitive internal crash details" not in res.text
    assert res.headers.get(constants.REQUEST_ID_HEADER) == custom_id
    assert _PROCESS_TIME_RE.match(res.headers.get(constants.PROCESS_TIME_HEADER, ""))

    assert len(captured_lines) == 1
    payload = json.loads(captured_lines[0])
    assert payload["level"] == "ERROR"
    assert payload["request_id"] == custom_id
    assert payload["status_code"] == 500
    assert payload["path"] == "/_test/boom"
    assert "RuntimeError: sensitive internal crash details" in payload["exception"]


@pytest.mark.asyncio
async def test_middleware_process_time_excludes_background_task_duration() -> None:
    isolated_app = create_application()

    async def slow_background_job() -> None:
        await asyncio.sleep(0.15)

    @isolated_app.get("/_test/bg")
    async def trigger_bg(background_tasks: BackgroundTasks) -> dict[str, str]:
        background_tasks.add_task(slow_background_job)
        return {"status": "queued"}

    captured_lines: list[str] = []

    class _ListHandler(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            captured_lines.append(self.format(record))

    handler = _ListHandler()
    handler.setFormatter(JsonLogFormatter())
    request_logger = logging.getLogger("taskhub.request")
    request_logger.addHandler(handler)
    try:
        transport = ASGITransport(app=isolated_app)
        async with AsyncClient(transport=transport, base_url="http://test") as ac:
            res = await ac.get("/_test/bg")
    finally:
        request_logger.removeHandler(handler)

    assert res.status_code == 200
    assert len(captured_lines) == 1
    payload = json.loads(captured_lines[0])
    assert payload["process_time_ms"] < 100


@pytest.mark.asyncio
async def test_health_endpoint_returns_503_without_leaking_exception_details(
    client: AsyncClient,
    fake_redis: InMemoryAsyncRedis,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def failing_ping() -> Any:
        raise RedisError("redis://secret:pass@internal-host:6379 refused")

    monkeypatch.setattr(fake_redis, "ping", failing_ping)

    res = await client.get("/api/v1/health")
    assert res.status_code == 503
    data = res.json()
    assert data["status"] == "degraded"
    assert data["database"] == "connected"
    assert data["redis"] == "disconnected"
    assert "internal-host" not in res.text
    assert "secret:pass" not in res.text


@pytest.mark.asyncio
async def test_openapi_schema_metadata_tags_and_per_route_error_responses(
    client: AsyncClient,
) -> None:
    res = await client.get("/api/v1/openapi.json")
    assert res.status_code == 200
    schema = res.json()

    # Metadata & tags
    assert schema["info"]["title"] == "TaskHub"
    assert schema["info"]["version"] == "1.0.0"
    assert "TaskHub API" in schema["info"]["description"]

    tag_names = {tag["name"] for tag in schema.get("tags", [])}
    expected_tag_names = {tag["name"] for tag in OPENAPI_TAGS}
    assert expected_tag_names.issubset(tag_names)

    # ErrorResponse and HTTPBearer security scheme registered
    components = schema["components"]
    assert "ErrorResponse" in components["schemas"]
    assert "HTTPBearer" in components["securitySchemes"]

    # Public routes must NOT advertise bogus 401/403/404/409 responses
    health_responses = schema["paths"]["/api/v1/health"]["get"]["responses"]
    assert set(health_responses.keys()) == {"200", "503"}
    assert (
        health_responses["503"]["content"]["application/json"]["schema"]["$ref"]
        == "#/components/schemas/HealthResponse"
    )

    register_responses = schema["paths"]["/api/v1/auth/register"]["post"]["responses"]
    assert "409" in register_responses
    assert not ({"401", "403", "404"} & set(register_responses.keys()))

    # Protected routes advertise real auth + domain errors using ErrorResponse
    users_me_responses = schema["paths"]["/api/v1/users/me"]["get"]["responses"]
    for code in ("401", "403", "503"):
        assert (
            users_me_responses[code]["content"]["application/json"]["schema"]["$ref"]
            == "#/components/schemas/ErrorResponse"
        )
    assert "404" not in users_me_responses

    task_404 = schema["paths"]["/api/v1/tasks/{task_id}"]["get"]["responses"]["404"]
    assert (
        task_404["content"]["application/json"]["schema"]["$ref"]
        == "#/components/schemas/ErrorResponse"
    )


def test_settings_rejects_placeholder_secret_key_and_defaults_db_echo_false() -> None:
    with pytest.raises(ValidationError):
        Settings(
            _env_file=None,
            SECRET_KEY="replace_with_a_strong_random_key_at_least_32_characters_long",
        )

    valid_settings = Settings(
        _env_file=None,
        ENVIRONMENT="development",
        SECRET_KEY="a1b2c3d4e5f6a1b2c3d4e5f6a1b2c3d4",
    )
    assert valid_settings.DB_ECHO is False
