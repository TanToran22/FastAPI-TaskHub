from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request, status
from fastapi.responses import JSONResponse

from app.api.v1.api_router import api_router
from app.core.config import settings
from app.core.database import engine
from app.core.exceptions import AppException
from app.core.logger import configure_logging
from app.core.middleware import RequestLoggingMiddleware
from app.core.openapi import (
    API_DESCRIPTION,
    COMMON_ERROR_RESPONSES,
    OPENAPI_TAGS,
    configure_openapi,
)
from app.core.redis import close_redis, init_redis

logger = configure_logging(settings.LOG_LEVEL)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None, None]:
    logger.info("Starting up TaskHub Application...")
    init_redis()
    yield
    logger.info("Shutting down TaskHub Application...")
    await close_redis()
    await engine.dispose()


def create_application() -> FastAPI:
    docs_enabled = settings.ENVIRONMENT != "production"
    application = FastAPI(
        title=settings.PROJECT_NAME,
        version=settings.VERSION,
        description=API_DESCRIPTION,
        openapi_tags=OPENAPI_TAGS,
        openapi_url=f"{settings.API_V1_STR}/openapi.json" if docs_enabled else None,
        docs_url="/docs" if docs_enabled else None,
        redoc_url="/redoc" if docs_enabled else None,
        lifespan=lifespan,
    )

    application.add_middleware(RequestLoggingMiddleware)

    @application.exception_handler(AppException)
    async def app_exception_handler(
        request: Request, exc: AppException
    ) -> JSONResponse:
        if exc.status_code >= 500:
            logger.error("AppException %s: %s", exc.status_code, exc.message)
        else:
            logger.warning("AppException %s: %s", exc.status_code, exc.message)

        headers: dict[str, str] | None = None
        if exc.status_code == status.HTTP_401_UNAUTHORIZED:
            headers = {"WWW-Authenticate": "Bearer"}

        return JSONResponse(
            status_code=exc.status_code,
            content={"detail": exc.message},
            headers=headers,
        )

    application.include_router(
        api_router,
        prefix=settings.API_V1_STR,
        responses=COMMON_ERROR_RESPONSES,
    )
    configure_openapi(application)
    return application


app = create_application()
