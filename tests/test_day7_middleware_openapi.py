import json
import logging
import re
from typing import Any
from uuid import UUID

import pytest
from httpx import AsyncClient
from redis.exceptions import RedisError

from app.core import constants
from app.core.logger import JsonLogFormatter
from app.core.openapi import OPENAPI_TAGS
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
async def test_health_endpoint_returns_503_when_redis_disconnected(
    client: AsyncClient,
    fake_redis: InMemoryAsyncRedis,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def failing_ping() -> Any:
        raise RedisError("redis unreachable")

    monkeypatch.setattr(fake_redis, "ping", failing_ping)

    res = await client.get("/api/v1/health")
    assert res.status_code == 503
    data = res.json()
    assert data["status"] == "degraded"
    assert data["database"] == "connected"
    assert data["redis"].startswith("disconnected:")


@pytest.mark.asyncio
async def test_openapi_schema_metadata_tags_and_error_responses(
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

    # Documented error responses reference ErrorResponse schema
    users_me_401 = schema["paths"]["/api/v1/users/me"]["get"]["responses"]["401"]
    assert (
        users_me_401["content"]["application/json"]["schema"]["$ref"]
        == "#/components/schemas/ErrorResponse"
    )
    task_404 = schema["paths"]["/api/v1/tasks/{task_id}"]["get"]["responses"]["404"]
    assert (
        task_404["content"]["application/json"]["schema"]["$ref"]
        == "#/components/schemas/ErrorResponse"
    )

    # /health 503 uses HealthResponse schema
    health_503 = schema["paths"]["/api/v1/health"]["get"]["responses"]["503"]
    assert (
        health_503["content"]["application/json"]["schema"]["$ref"]
        == "#/components/schemas/HealthResponse"
    )
