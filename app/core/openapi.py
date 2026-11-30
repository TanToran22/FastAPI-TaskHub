from typing import Any

from fastapi import FastAPI
from fastapi.openapi.utils import get_openapi

from app.schemas.base import ErrorResponse

API_DESCRIPTION = """
**TaskHub API** — Production-ready async Task Management backend built with FastAPI,
PostgreSQL (SQLAlchemy 2.x Async), Alembic, and Redis.

### Authentication
- Obtain JWT Access & Refresh tokens via `POST /api/v1/auth/login`.
- Include the access token in the `Authorization: Bearer <token>` header.
- Revoke active tokens via `POST /api/v1/auth/logout` or rotate refresh tokens via
  `POST /api/v1/auth/refresh`.

### Authorization & RBAC
- **Workspace Roles:** `OWNER`, `EDITOR`, `VIEWER`.
- **System Role:** `ADMIN` bypasses workspace membership checks.
- Outsiders receive `404 Not Found` to prevent resource ID enumeration.

### Observability & Errors
- Every HTTP response includes `X-Request-ID` and `X-Process-Time` headers.
- Application errors follow the unified `ErrorResponse` JSON structure
  (`{"detail": "..."}`).
""".strip()

OPENAPI_TAGS: list[dict[str, str]] = [
    {
        "name": "Health",
        "description": "Liveness & dependency readiness checks (PostgreSQL & Redis).",
    },
    {
        "name": "Authentication",
        "description": "User registration, JWT login, atomic token rotation & logout.",
    },
    {
        "name": "Users",
        "description": "Authenticated user profile management and password updates.",
    },
    {
        "name": "Workspaces",
        "description": "Workspace CRUD and workspace membership / RBAC management.",
    },
    {
        "name": "Projects",
        "description": "Project CRUD and archive / unarchive lifecycle transitions.",
    },
    {
        "name": "Tasks",
        "description": "Task CRUD, multi-filter search (?q=), caching & labels.",
    },
    {
        "name": "Labels",
        "description": "Project-scoped label CRUD and task-label associations.",
    },
    {
        "name": "Comments",
        "description": "Task comments with author / owner / admin write guards.",
    },
]

COMMON_ERROR_RESPONSES: dict[int | str, dict[str, Any]] = {
    400: {"model": ErrorResponse, "description": "Bad Request"},
    401: {"model": ErrorResponse, "description": "Unauthorized"},
    403: {"model": ErrorResponse, "description": "Forbidden"},
    404: {"model": ErrorResponse, "description": "Not Found"},
    409: {"model": ErrorResponse, "description": "Conflict"},
    503: {"model": ErrorResponse, "description": "Service Unavailable"},
}

_ERROR_STATUS_CODES = frozenset({"400", "401", "403", "404", "409", "503"})


def configure_openapi(application: FastAPI) -> None:
    """Ensure all documented business-error responses reference ErrorResponse."""

    def custom_openapi() -> dict[str, Any]:
        if application.openapi_schema is not None:
            return application.openapi_schema

        schema = get_openapi(
            title=application.title,
            version=application.version,
            description=application.description,
            tags=application.openapi_tags,
            routes=application.routes,
        )

        components = schema.setdefault("components", {})
        schemas = components.setdefault("schemas", {})
        schemas.setdefault(
            "ErrorResponse",
            ErrorResponse.model_json_schema(
                ref_template="#/components/schemas/{model}"
            ),
        )

        error_ref = {"$ref": "#/components/schemas/ErrorResponse"}
        for path_item in schema.get("paths", {}).values():
            if not isinstance(path_item, dict):
                continue
            for operation in path_item.values():
                if not isinstance(operation, dict):
                    continue
                responses = operation.get("responses", {})
                for status_code, response_obj in responses.items():
                    if (
                        str(status_code) in _ERROR_STATUS_CODES
                        and isinstance(response_obj, dict)
                        and "content" not in response_obj
                    ):
                        response_obj["content"] = {
                            "application/json": {"schema": error_ref}
                        }

        application.openapi_schema = schema
        return application.openapi_schema

    application.openapi = custom_openapi  # type: ignore[method-assign]
