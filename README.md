# TaskHub API

Production-ready async **Task Management REST API** built with **FastAPI**, **PostgreSQL (SQLAlchemy 2.x Async)**, **Alembic**, **Redis**, and **Docker**.

---

## Architecture & Engineering Highlights

TaskHub follows a strict unidirectional **Layered Architecture**:

```text
HTTP Request
  └── RequestLoggingMiddleware (Pure ASGI: X-Request-ID, X-Process-Time, JSON logs)
        └── Endpoints (app/api/v1/endpoints)        — Routing, OpenAPI contracts, DI
              └── Services (app/services)           — Business logic, RBAC, transactions, caching
                    └── Repositories (app/repositories) — Typed async SQLAlchemy 2.x queries
                          └── Models & Schemas      — ORM entities, constraints, Pydantic v2 validation
```

### Key Features
- **Authentication & Token Security:**
  - JWT Access & Refresh tokens (`HS256`) with `sub`, `type`, `jti`, float `iat`, `exp`.
  - Async `bcrypt` hashing via `run_in_threadpool` + timing-attack mitigation dummy hash + 72-byte UTF-8 validation.
  - `POST /api/v1/auth/logout` blacklisting in Redis (`EX` remaining TTL).
  - **Atomic Refresh Token Rotation** via Redis `SET ... EX ttl NX` (prevents concurrent replay races).
  - Persistent `users.password_changed_at` column (single DB transaction on password change) invalidating all older tokens even across Redis restarts.
  - Fail-closed `503 Service Unavailable` when auth Redis checks fail.
- **Multi-Tenant Workspace RBAC & Anti-Enumeration:**
  - Single-query consolidated JOIN access guards (`app/core/permissions.py`) avoiding N+1 queries.
  - Workspace roles: `OWNER`, `EDITOR`, `VIEWER`; system `ADMIN` bypasses membership checks.
  - Outsiders always receive `404 Not Found` (preventing ID enumeration across workspaces/projects/tasks/labels/comments).
  - Permission checks (`403`) always run before archived-project guards (`409`).
- **Task Search, Versioned Caching & Background Notifications:**
  - Multi-filter & case-insensitive title search (`?status=&priority=&assignee_id=&q=&skip=&limit=`) with SQL `LIKE` wildcard escaping (`\`, `%`, `_`).
  - $O(1)$ **Project-Versioned Redis Caching** (`INCR` version key on writes; old keys expire by TTL, no `SCAN`/`KEYS *`), with **post-commit invalidation** and graceful DB fallback on `RedisError`.
  - Non-blocking `BackgroundTasks` assignment email notifications on create/reassignment.
- **Observability, OpenAPI & Hardened Dockerization:**
  - Unified single-line **Structured JSON Logging** (`taskhub`, `uvicorn`, `uvicorn.error`, `sqlalchemy.engine`) with async `ContextVar` `request_id` propagation and `DB_ECHO=false` default.
  - Pure ASGI `RequestLoggingMiddleware` handling unhandled `500` responses with headers and excluding `BackgroundTasks` time from request latency.
  - Per-route standardized OpenAPI/Swagger documentation (`ErrorResponse`, `OPENAPI_TAGS`, disabled automatically in `production`).
  - Multi-stage non-root `Dockerfile` with pinned universal `requirements.txt` lockfile and hardened `docker-compose.yml` (`db` + `redis` with required passwords, private network, `service_healthy` dependencies).

---

## Tech Stack

| Layer | Technology |
| :--- | :--- |
| Framework | FastAPI `0.111.0` (Python `3.11+`), Uvicorn |
| Validation & Config | Pydantic v2, `pydantic-settings` (fail-fast env loading) |
| Database & Migrations | PostgreSQL 16, SQLAlchemy `2.0.30` Async (`asyncpg`), Alembic |
| Caching & Revocation | Redis 7 (`redis.asyncio`) |
| Security | `python-jose[cryptography]`, `passlib[bcrypt]` (`bcrypt==4.0.1`), `HTTPBearer` |
| DevOps | Multi-stage Docker (non-root), Docker Compose |
| Quality & Testing | `ruff` (lint + format), `mypy --strict`, `pytest`, `pytest-asyncio`, `httpx` |

---

## API Overview

Base prefix: `/api/v1`

| Group | Endpoints |
| :--- | :--- |
| **Health** | `GET /health` (DB & Redis readiness; returns `503` when degraded) |
| **Authentication** | `POST /auth/register`, `POST /auth/login`, `POST /auth/refresh`, `POST /auth/logout` |
| **Users** | `GET /users/me`, `PATCH /users/me`, `POST /users/me/change-password` |
| **Workspaces** | `POST /workspaces`, `GET /workspaces`, `GET/PATCH/DELETE /workspaces/{workspace_id}`, `GET/POST /workspaces/{workspace_id}/members`, `PATCH/DELETE /workspaces/{workspace_id}/members/{user_id}` |
| **Projects** | `POST/GET /workspaces/{workspace_id}/projects` (`?status=`), `GET/PATCH/DELETE /projects/{project_id}`, `POST /projects/{project_id}/archive`, `POST /projects/{project_id}/unarchive` |
| **Tasks** | `POST/GET /projects/{project_id}/tasks` (`?status=&priority=&assignee_id=&q=&skip=&limit=`), `GET/PATCH/DELETE /tasks/{task_id}`, `POST/DELETE /tasks/{task_id}/labels/{label_id}` |
| **Labels** | `POST/GET /projects/{project_id}/labels`, `PATCH/DELETE /labels/{label_id}` |
| **Comments** | `POST/GET /tasks/{task_id}/comments`, `PATCH/DELETE /comments/{comment_id}` |

---

## Environment Variables

Copy `.env.example` to `.env` and fill in the required secrets before starting:

| Variable | Required | Default | Description |
| :--- | :---: | :--- | :--- |
| `SECRET_KEY` | Yes | — | JWT signing secret (`>= 32` chars; placeholders rejected). Generate with `openssl rand -hex 32`. |
| `POSTGRES_PASSWORD` | Yes (Compose) | — | PostgreSQL password (Compose fails fast if unset). |
| `REDIS_PASSWORD` | Yes (Compose) | — | Redis `requirepass` secret (Compose fails fast if unset). |
| `POSTGRES_USER` | No | `postgres` | PostgreSQL username. |
| `POSTGRES_DB` | No | `taskhub_db` | PostgreSQL database name. |
| `DATABASE_URL` | No | `postgresql+asyncpg://...` | Async PostgreSQL connection URL (overridden to `@db:5432` inside Compose). |
| `TEST_DATABASE_URL` | No | `postgresql+asyncpg://...` | Optional isolated PostgreSQL test database URL. |
| `REDIS_URL` | No | `redis://localhost:6379/0` | Async Redis connection URL (overridden to `@redis:6379` inside Compose). |
| `ENVIRONMENT` | No | `development` | `development`, `staging`, or `production` (disables `/docs`, `/redoc`, `openapi.json` in `production`). |
| `LOG_LEVEL` | No | `INFO` | `DEBUG`, `INFO`, `WARNING`, `ERROR`, or `CRITICAL`. |
| `DB_ECHO` | No | `false` | Enable SQLAlchemy SQL logging (keep `false` outside local debugging). |

---

## Quick Start

### Option 1: Docker Compose (Recommended)

1. Create `.env` and set `SECRET_KEY`, `POSTGRES_PASSWORD`, and `REDIS_PASSWORD`:
   ```bash
   cp .env.example .env
   openssl rand -hex 32
   ```

2. Build and start the full stack (`app` + PostgreSQL 16 + Redis 7):
   ```bash
   docker compose up --build -d
   ```
   The app container waits for `db` and `redis` healthchecks, runs `alembic upgrade head`, and starts Uvicorn with `--no-access-log`.
   - Swagger UI: `http://localhost:8000/docs`
   - ReDoc: `http://localhost:8000/redoc`
   - OpenAPI JSON: `http://localhost:8000/api/v1/openapi.json`
   - Health check: `http://localhost:8000/api/v1/health`

   > **Security note:** `db` and `redis` are intentionally not published on `0.0.0.0`. For local debugging, use a `docker-compose.override.yml` binding `127.0.0.1:5432:5432` and `127.0.0.1:6379:6379`.

3. Stop and clean up:
   ```bash
   docker compose down
   ```

### Option 2: Local Development

1. Install pinned runtime + dev dependencies (`requirements.txt` is compiled from `requirements.in` via `uv pip compile --universal --python-version 3.11`):
   ```bash
   pip install -r requirements-dev.txt
   ```

2. Run database migrations (PostgreSQL):
   ```bash
   alembic upgrade head
   ```

3. Start the development server:
   ```bash
   uvicorn app.main:app --reload --no-access-log
   ```

---

## Quality Checks & Testing

Run all quality gates before pushing:

```bash
# Lint & format checks
ruff check .
ruff format --check .

# Strict static type checking
mypy --strict app

# Verify single Alembic migration head
alembic heads

# Full async test suite (isolated in-memory SQLite + async Redis mock)
pytest -v
```

---

## Project Structure

```text
FastAPI-TaskHub/
├── alembic/
│   ├── env.py                                      # Async Alembic environment
│   └── versions/
│       ├── 0001_create_initial_taskhub_tables.py   # 8 tables + 5 PostgreSQL enums
│       ├── 0002_add_task_comment_indexes.py        # Task.project_id NOT NULL + composite indexes
│       └── 0003_add_user_password_changed_at.py    # users.password_changed_at column
├── app/
│   ├── main.py                                     # FastAPI factory, lifespan, middleware, exception handler
│   ├── api/v1/
│   │   ├── api_router.py                           # Versioned router & per-router auth error contracts
│   │   ├── params.py                               # Shared Annotated path & query parameters
│   │   └── endpoints/                              # health, auth, users, workspaces, projects, tasks, labels, comments
│   ├── core/                                       # config, constants, database, dependencies, exceptions, logger, messages, middleware, openapi, pagination, permissions, redis, security
│   ├── models/                                     # enums.py (StrEnum) & models.py (SQLAlchemy 2.x)
│   ├── repositories/                               # Generic BaseRepository[T] + domain repositories
│   ├── schemas/                                    # Pydantic v2 schemas + shared null-rejection validator
│   └── services/                                   # Business logic & background email sender
├── tests/                                          # Isolated async test suite (41 tests)
├── Dockerfile                                      # Multi-stage non-root image
├── docker-compose.yml                              # Hardened app + postgres + redis stack
├── pyproject.toml                                  # Ruff, Pytest, and strict Mypy configuration
├── requirements.in                                 # Direct runtime dependencies
├── requirements.txt                                # Universal pinned lockfile (56 packages)
└── requirements-dev.txt                            # Dev & test tooling
```

---

## 8-Day Implementation Progress

- [x] **Day 1:** Core Setup, Layered Architecture, Pydantic v2 & Exception Handling
- [x] **Day 2:** Async SQLAlchemy 2.x, 8 Models / 5 Enums, Alembic Migrations & Generic Repository
- [x] **Day 3:** JWT Auth (`HTTPBearer`, async bcrypt, timing-attack mitigation), User Profile & Admin RBAC
- [x] **Day 4:** Workspace CRUD, Member Roles (`OWNER`/`EDITOR`/`VIEWER`), Project CRUD & Archive
- [x] **Day 5:** Task Lifecycle, Multi-Filtering, Labels, Comments, Unarchive, Consolidated JOIN Permissions & Indexes
- [x] **Day 6:** Search (`?q=`), Project-Versioned Redis Cache & Post-Commit Invalidation, Background Emails, Atomic Refresh Rotation & DB `password_changed_at`
- [x] **Day 7:** Structured JSON Logging Middleware, Per-Route OpenAPI Docs, Hardened Multi-Stage Docker & Compose, Pinned Lockfile
- [x] **Day 8:** Full Code Review, DRY Refactoring (`PrimaryKeyBase`, shared PATCH validator, token builder), `mypy --strict` 100%, `ruff` 100% & Production `README.md`
