# TaskHub API (Day 7: Structured Logging, OpenAPI Docs & Dockerization)

Backend FastAPI theo kiến trúc phân tầng Layered Architecture (`endpoints` -> `services` -> `repositories` -> `schemas` / `models`).

## Tiến độ

- [x] **Day 1:** Core Setup & Layered Architecture
- [x] **Day 2:** Database (SQLAlchemy 2.x Async & Alembic Migrations)
- [x] **Day 3:** Authentication (JWT), User Profile & RBAC Core
- [x] **Day 4:** Workspace & Project Management (Workspace RBAC: `OWNER`, `EDITOR`, `VIEWER`)
- [x] **Day 5:** Task Management (Project Tasks, Filtering, Labels, Task-Label Association, Comments & Archive/Unarchive Guard)
- [x] **Day 6:** Advanced Search (`?q=`), Async Redis Caching (Project Versioning `INCR` & Post-Commit Invalidation), Background Email Tasks & Token Revocation (`/auth/logout`, Atomic Refresh Rotation, DB `password_changed_at`)
- [x] **Day 7:** Structured JSON Logging Middleware (`X-Request-ID`, `X-Process-Time`), Per-Route Standardized OpenAPI/Swagger Docs (`ErrorResponse`), Multi-stage `Dockerfile` (non-root, pinned dependencies) & Hardened `docker-compose.yml` (`app` + `db` + `redis`)

## Hướng dẫn khởi chạy & Kiểm thử

### Cách 1: Chạy bằng Docker Compose (Khuyến nghị)

1. Tạo file `.env` từ `.env.example` và **điền đầy đủ 3 secret bắt buộc** (`SECRET_KEY`, `POSTGRES_PASSWORD`, `REDIS_PASSWORD`):
   ```bash
   cp .env.example .env
   openssl rand -hex 32
   ```
   *(Lưu ý: `docker-compose.yml` sẽ fail-fast nếu thiếu `POSTGRES_PASSWORD` hoặc `REDIS_PASSWORD`, và app sẽ fail-fast nếu `SECRET_KEY` để trống hoặc giữ placeholder.)*

2. Build và khởi chạy toàn bộ stack (`app` + PostgreSQL 16 + Redis 7 có mật khẩu, chạy qua mạng nội bộ không mở port DB/Redis ra ngoài):
   ```bash
   docker compose up --build -d
   ```
   - Swagger UI: `http://localhost:8000/docs`
   - ReDoc: `http://localhost:8000/redoc`
   - OpenAPI JSON: `http://localhost:8000/api/v1/openapi.json`
   - Health check: `http://localhost:8000/api/v1/health`

   *(Nếu cần debug DB/Redis từ máy local, có thể dùng `docker-compose.override.yml` bind riêng `127.0.0.1:5432:5432` và `127.0.0.1:6379:6379`.)*

3. Dừng container:
   ```bash
   docker compose down
   ```

### Cách 2: Chạy Local & Kiểm thử tự động

1. Cài đặt thư viện (lockfile `requirements.txt` được biên dịch từ `requirements.in` bằng `uv pip compile --universal --python-version 3.11`):
   ```bash
   pip install -r requirements-dev.txt
   ```

2. Chạy Alembic migration (khi dùng PostgreSQL):
   ```bash
   alembic upgrade head
   ```

3. Chạy Linter, Formatter & Pytest:
   ```bash
   ruff check .
   ruff format --check .
   pytest -v
   ```

4. Khởi động server local:
   ```bash
   uvicorn app.main:app --reload --no-access-log
   ```
