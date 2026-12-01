import logging

from fastapi import APIRouter, Response, status
from pydantic import BaseModel
from sqlalchemy import text

from app.core.config import settings
from app.core.dependencies import DbSession, RedisDep

router = APIRouter()
logger = logging.getLogger("taskhub.health")


class HealthResponse(BaseModel):
    status: str
    app_name: str
    environment: str
    database: str
    redis: str


@router.get(
    "/health",
    response_model=HealthResponse,
    summary="Health check endpoint",
    responses={
        503: {
            "model": HealthResponse,
            "description": "One or more backing services are unavailable",
        },
    },
)
async def health_check(
    response: Response,
    db: DbSession,
    redis: RedisDep,
) -> HealthResponse:
    db_status = "connected"
    try:
        await db.execute(text("SELECT 1"))
    except Exception:
        logger.exception("Database health check failed")
        db_status = "disconnected"

    redis_status = "connected"
    try:
        await redis.ping()
    except Exception:
        logger.exception("Redis health check failed")
        redis_status = "disconnected"

    is_healthy = db_status == "connected" and redis_status == "connected"
    if not is_healthy:
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE

    return HealthResponse(
        status="ok" if is_healthy else "degraded",
        app_name=settings.PROJECT_NAME,
        environment=settings.ENVIRONMENT,
        database=db_status,
        redis=redis_status,
    )
