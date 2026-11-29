import hashlib
import json
import logging
from collections.abc import Iterable

from redis.asyncio import Redis
from redis.exceptions import RedisError

from app.core import constants
from app.core.config import settings
from app.models.enums import TaskPriority, TaskStatus

logger = logging.getLogger("taskhub")

_redis_client: Redis | None = None


def init_redis() -> Redis:
    global _redis_client
    if _redis_client is None:
        _redis_client = Redis.from_url(
            settings.REDIS_URL,
            encoding="utf-8",
            decode_responses=True,
            socket_connect_timeout=constants.REDIS_SOCKET_TIMEOUT_SECONDS,
            socket_timeout=constants.REDIS_SOCKET_TIMEOUT_SECONDS,
        )
    return _redis_client


async def close_redis() -> None:
    global _redis_client
    if _redis_client is not None:
        await _redis_client.aclose()
        _redis_client = None


def get_redis() -> Redis:
    return init_redis()


def build_task_list_cache_key(
    *,
    project_id: int,
    statuses: list[TaskStatus] | None,
    priorities: list[TaskPriority] | None,
    assignee_id: int | None,
    search: str | None,
    skip: int,
    limit: int,
) -> str:
    normalized_search = search.strip().lower() if search and search.strip() else ""
    key_payload = {
        "statuses": sorted(s.value for s in statuses) if statuses else [],
        "priorities": sorted(p.value for p in priorities) if priorities else [],
        "assignee_id": assignee_id,
        "q": normalized_search,
        "skip": skip,
        "limit": limit,
    }
    digest = hashlib.sha256(
        json.dumps(key_payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    return f"{constants.REDIS_TASK_LIST_CACHE_PREFIX}:{project_id}:{digest}"


async def get_cached_json(redis: Redis, key: str) -> str | None:
    try:
        value = await redis.get(key)
        return str(value) if value is not None else None
    except RedisError as exc:
        logger.warning("Redis cache GET failed for key %s: %s", key, exc)
        return None


async def set_cached_json(
    redis: Redis,
    key: str,
    value: str,
    ttl_seconds: int = constants.TASK_LIST_CACHE_TTL_SECONDS,
) -> None:
    try:
        await redis.set(key, value, ex=ttl_seconds)
    except RedisError as exc:
        logger.warning("Redis cache SET failed for key %s: %s", key, exc)


async def invalidate_project_task_cache(redis: Redis, project_id: int) -> None:
    pattern = f"{constants.REDIS_TASK_LIST_CACHE_PREFIX}:{project_id}:*"
    try:
        keys_to_delete: list[str] = []
        async for key in redis.scan_iter(
            match=pattern, count=constants.REDIS_SCAN_COUNT
        ):
            keys_to_delete.append(str(key))
            if len(keys_to_delete) >= constants.REDIS_SCAN_COUNT:
                await redis.delete(*keys_to_delete)
                keys_to_delete.clear()
        if keys_to_delete:
            await redis.delete(*keys_to_delete)
    except RedisError as exc:
        logger.warning(
            "Redis cache invalidation failed for project %s: %s",
            project_id,
            exc,
        )


async def invalidate_projects_task_cache(
    redis: Redis, project_ids: Iterable[int]
) -> None:
    for project_id in set(project_ids):
        await invalidate_project_task_cache(redis, project_id)


def _blacklist_key(jti: str) -> str:
    return f"{constants.REDIS_TOKEN_BLACKLIST_PREFIX}:{jti}"


def _password_changed_key(user_id: int) -> str:
    return f"{constants.REDIS_PASSWORD_CHANGED_PREFIX}:{user_id}"


async def blacklist_token(redis: Redis, *, jti: str, ttl_seconds: int) -> None:
    if ttl_seconds <= 0:
        return
    await redis.set(_blacklist_key(jti), "1", ex=ttl_seconds)


async def is_token_blacklisted(redis: Redis, *, jti: str) -> bool:
    return bool(await redis.exists(_blacklist_key(jti)))


async def set_password_changed_at(
    redis: Redis,
    *,
    user_id: int,
    timestamp: float,
) -> None:
    ttl_seconds = settings.REFRESH_TOKEN_EXPIRE_DAYS * constants.SECONDS_PER_DAY
    await redis.set(_password_changed_key(user_id), repr(timestamp), ex=ttl_seconds)


async def get_password_changed_at(redis: Redis, *, user_id: int) -> float | None:
    raw = await redis.get(_password_changed_key(user_id))
    if raw is None:
        return None
    try:
        return float(raw)
    except (TypeError, ValueError):
        return None
