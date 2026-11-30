import fnmatch
import os
import time
from collections.abc import AsyncGenerator

os.environ.setdefault(
    "SECRET_KEY",
    "test_secret_key_for_isolated_pytest_suite_32chars_min",
)

import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import event
from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.core.database import Base, get_db
from app.core.redis import get_redis
from app.main import app


class InMemoryAsyncRedis:
    """Lightweight async in-memory Redis mock with TTL support for isolated tests."""

    def __init__(self) -> None:
        self._store: dict[str, tuple[str, float | None]] = {}

    def _purge_if_expired(self, key: str) -> None:
        entry = self._store.get(key)
        if entry is None:
            return
        _, expires_at = entry
        if expires_at is not None and time.monotonic() >= expires_at:
            self._store.pop(key, None)

    async def ping(self) -> bool:
        return True

    async def get(self, key: str) -> str | None:
        self._purge_if_expired(key)
        entry = self._store.get(key)
        return entry[0] if entry is not None else None

    async def set(
        self,
        key: str,
        value: str,
        ex: int | None = None,
        nx: bool = False,
    ) -> bool | None:
        self._purge_if_expired(key)
        if nx and key in self._store:
            return None
        expires_at = time.monotonic() + ex if ex is not None else None
        self._store[key] = (str(value), expires_at)
        return True

    async def incr(self, key: str) -> int:
        self._purge_if_expired(key)
        entry = self._store.get(key)
        current = int(entry[0]) if entry is not None else 0
        expires_at = entry[1] if entry is not None else None
        new_value = current + 1
        self._store[key] = (str(new_value), expires_at)
        return new_value

    async def exists(self, key: str) -> int:
        self._purge_if_expired(key)
        return 1 if key in self._store else 0

    async def delete(self, *keys: str) -> int:
        deleted = 0
        for key in keys:
            if self._store.pop(key, None) is not None:
                deleted += 1
        return deleted

    async def scan_iter(
        self, match: str | None = None, count: int | None = None
    ) -> AsyncGenerator[str, None]:
        _ = count
        for key in list(self._store.keys()):
            self._purge_if_expired(key)
            if key in self._store and (match is None or fnmatch.fnmatch(key, match)):
                yield key

    async def flushdb(self) -> bool:
        self._store.clear()
        return True

    async def aclose(self) -> None:
        self._store.clear()


_fake_redis_instance = InMemoryAsyncRedis()


def override_get_redis() -> InMemoryAsyncRedis:
    return _fake_redis_instance


TEST_DATABASE_URL = "sqlite+aiosqlite:///:memory:"

test_engine = create_async_engine(
    TEST_DATABASE_URL,
    connect_args={"check_same_thread": False},
)


@event.listens_for(test_engine.sync_engine, "connect")
def _set_sqlite_pragma(dbapi_connection, _connection_record) -> None:
    cursor = dbapi_connection.cursor()
    cursor.execute("PRAGMA foreign_keys=ON")
    cursor.close()


TestingSessionLocal = async_sessionmaker(
    bind=test_engine,
    class_=AsyncSession,
    expire_on_commit=False,
)


async def override_get_db() -> AsyncGenerator[AsyncSession, None]:
    async with TestingSessionLocal() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise
        finally:
            await session.close()


app.dependency_overrides[get_db] = override_get_db
app.dependency_overrides[get_redis] = override_get_redis


@pytest_asyncio.fixture(autouse=True)
async def setup_database() -> AsyncGenerator[None, None]:
    await _fake_redis_instance.flushdb()
    async with test_engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    yield
    await _fake_redis_instance.flushdb()
    async with test_engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
    await test_engine.dispose()


@pytest_asyncio.fixture
async def fake_redis() -> InMemoryAsyncRedis:
    return _fake_redis_instance


@pytest_asyncio.fixture
async def client() -> AsyncGenerator[AsyncClient, None]:
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac


@pytest_asyncio.fixture
async def db_session() -> AsyncGenerator[AsyncSession, None]:
    async with TestingSessionLocal() as session:
        yield session
