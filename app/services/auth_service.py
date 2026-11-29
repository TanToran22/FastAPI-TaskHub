import logging

from fastapi.concurrency import run_in_threadpool
from redis.asyncio import Redis
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import constants, messages, security
from app.core.exceptions import (
    ConflictException,
    ForbiddenException,
    UnauthorizedException,
)
from app.core.redis import (
    blacklist_token,
    get_password_changed_at,
    is_token_blacklisted,
)
from app.models.enums import UserRole
from app.models.models import User
from app.repositories.user_repository import UserRepository
from app.schemas.user import (
    LogoutRequest,
    TokenRefreshRequest,
    TokenResponse,
    UserLogin,
    UserRegister,
)

logger = logging.getLogger("taskhub")


class AuthService:
    def __init__(self, user_repository: UserRepository, redis: Redis) -> None:
        self.user_repository = user_repository
        self.redis = redis

    async def register_user(
        self,
        db: AsyncSession,
        payload: UserRegister,
    ) -> User:
        normalized_email = payload.email.lower()
        existing_user = await self.user_repository.get_by_email(
            db, email=normalized_email
        )
        if existing_user:
            raise ConflictException(messages.MSG_EMAIL_ALREADY_EXISTS)

        hashed_password = await run_in_threadpool(
            security.get_password_hash, payload.password
        )
        create_data = {
            "email": normalized_email,
            "full_name": payload.full_name,
            "hashed_password": hashed_password,
            "role": UserRole.MEMBER,
            "is_active": True,
        }
        try:
            return await self.user_repository.create(db, obj_in=create_data)
        except IntegrityError as exc:
            await db.rollback()
            logger.warning(
                "IntegrityError during user registration: %s",
                exc.orig,
            )
            raise ConflictException(messages.MSG_EMAIL_ALREADY_EXISTS) from exc

    async def authenticate_user(
        self,
        db: AsyncSession,
        payload: UserLogin,
    ) -> TokenResponse:
        user = await self.user_repository.get_by_email(db, email=payload.email.lower())
        target_hash = user.hashed_password if user else security.DUMMY_PASSWORD_HASH
        is_password_valid = await run_in_threadpool(
            security.verify_password, payload.password, target_hash
        )

        if not user or not is_password_valid:
            raise UnauthorizedException(messages.MSG_INVALID_CREDENTIALS)

        if not user.is_active:
            raise ForbiddenException(messages.MSG_INACTIVE_USER)

        access_token = security.create_access_token(subject=user.id)
        refresh_token = security.create_refresh_token(subject=user.id)
        return TokenResponse(
            access_token=access_token,
            refresh_token=refresh_token,
        )

    async def refresh_tokens(
        self,
        db: AsyncSession,
        payload: TokenRefreshRequest,
    ) -> TokenResponse:
        token_data = security.decode_token(payload.refresh_token)
        if token_data.get("type") != constants.TOKEN_TYPE_REFRESH:
            raise UnauthorizedException(messages.MSG_INVALID_REFRESH_TOKEN)

        user_id = security.parse_token_subject(
            token_data, messages.MSG_INVALID_REFRESH_TOKEN
        )
        jti, iat = security.extract_jti_and_iat(
            token_data, messages.MSG_INVALID_REFRESH_TOKEN
        )

        if await is_token_blacklisted(self.redis, jti=jti):
            raise UnauthorizedException(messages.MSG_TOKEN_REVOKED)

        password_changed_at = await get_password_changed_at(self.redis, user_id=user_id)
        if password_changed_at is not None and iat < password_changed_at:
            raise UnauthorizedException(messages.MSG_TOKEN_REVOKED)

        user = await self.user_repository.get_by_id(db, id=user_id)
        if not user:
            raise UnauthorizedException(messages.MSG_INVALID_REFRESH_TOKEN)

        if not user.is_active:
            raise ForbiddenException(messages.MSG_INACTIVE_USER)

        ttl_seconds = security.get_remaining_ttl_seconds(token_data)
        await blacklist_token(self.redis, jti=jti, ttl_seconds=ttl_seconds)

        access_token = security.create_access_token(subject=user.id)
        refresh_token = security.create_refresh_token(subject=user.id)
        return TokenResponse(
            access_token=access_token,
            refresh_token=refresh_token,
        )

    async def logout(
        self,
        *,
        access_token: str,
        current_user: User,
        payload: LogoutRequest | None = None,
    ) -> None:
        access_data = security.decode_token(access_token)
        access_jti, _ = security.extract_jti_and_iat(
            access_data, messages.MSG_INVALID_TOKEN
        )
        access_ttl = security.get_remaining_ttl_seconds(access_data)

        refresh_jti: str | None = None
        refresh_ttl = 0
        if payload and payload.refresh_token:
            refresh_data = security.decode_token(payload.refresh_token)
            if refresh_data.get("type") != constants.TOKEN_TYPE_REFRESH:
                raise UnauthorizedException(messages.MSG_INVALID_REFRESH_TOKEN)
            refresh_user_id = security.parse_token_subject(
                refresh_data, messages.MSG_INVALID_REFRESH_TOKEN
            )
            if refresh_user_id != current_user.id:
                raise UnauthorizedException(messages.MSG_INVALID_REFRESH_TOKEN)
            refresh_jti, _ = security.extract_jti_and_iat(
                refresh_data, messages.MSG_INVALID_REFRESH_TOKEN
            )
            refresh_ttl = security.get_remaining_ttl_seconds(refresh_data)

        await blacklist_token(self.redis, jti=access_jti, ttl_seconds=access_ttl)
        if refresh_jti is not None:
            await blacklist_token(self.redis, jti=refresh_jti, ttl_seconds=refresh_ttl)
