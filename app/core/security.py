import math
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

from jose import JWTError, jwt
from passlib.context import CryptContext

from app.core import constants, messages
from app.core.config import settings
from app.core.exceptions import UnauthorizedException

pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")

# Pre-computed dummy hash for constant-time verification when user is not found
DUMMY_PASSWORD_HASH: str = pwd_context.hash("dummy_password_for_timing_mitigation")


def verify_password(plain_password: str, hashed_password: str) -> bool:
    return pwd_context.verify(plain_password, hashed_password)


def get_password_hash(password: str) -> str:
    return pwd_context.hash(password)


def create_access_token(
    subject: str | int,
    expires_delta: timedelta | None = None,
) -> str:
    now = datetime.now(UTC)
    if expires_delta:
        expire = now + expires_delta
    else:
        expire = now + timedelta(minutes=settings.ACCESS_TOKEN_EXPIRE_MINUTES)
    to_encode: dict[str, Any] = {
        "exp": expire,
        "iat": now.timestamp(),
        "jti": str(uuid4()),
        "sub": str(subject),
        "type": constants.TOKEN_TYPE_ACCESS,
    }
    return jwt.encode(
        to_encode,
        settings.SECRET_KEY,
        algorithm=settings.JWT_ALGORITHM,
    )


def create_refresh_token(
    subject: str | int,
    expires_delta: timedelta | None = None,
) -> str:
    now = datetime.now(UTC)
    if expires_delta:
        expire = now + expires_delta
    else:
        expire = now + timedelta(days=settings.REFRESH_TOKEN_EXPIRE_DAYS)
    to_encode: dict[str, Any] = {
        "exp": expire,
        "iat": now.timestamp(),
        "jti": str(uuid4()),
        "sub": str(subject),
        "type": constants.TOKEN_TYPE_REFRESH,
    }
    return jwt.encode(
        to_encode,
        settings.SECRET_KEY,
        algorithm=settings.JWT_ALGORITHM,
    )


def decode_token(token: str) -> dict[str, Any]:
    try:
        payload = jwt.decode(
            token,
            settings.SECRET_KEY,
            algorithms=[settings.JWT_ALGORITHM],
        )
        return dict(payload)
    except JWTError as exc:
        raise UnauthorizedException(messages.MSG_INVALID_TOKEN) from exc


def parse_token_subject(payload: dict[str, Any], error_message: str) -> int:
    sub = payload.get("sub")
    try:
        user_id = int(str(sub))
    except (TypeError, ValueError) as exc:
        raise UnauthorizedException(error_message) from exc
    if user_id <= 0:
        raise UnauthorizedException(error_message)
    return user_id


def extract_jti_and_iat(
    payload: dict[str, Any], error_message: str
) -> tuple[str, float]:
    jti = payload.get("jti")
    iat = payload.get("iat")
    if not isinstance(jti, str) or not jti.strip():
        raise UnauthorizedException(error_message)
    if not isinstance(iat, int | float):
        raise UnauthorizedException(error_message)
    return jti, float(iat)


def get_remaining_ttl_seconds(payload: dict[str, Any]) -> int:
    exp = payload.get("exp")
    if not isinstance(exp, int | float):
        return 0
    remaining = float(exp) - datetime.now(UTC).timestamp()
    return max(0, math.ceil(remaining))


def is_token_issued_before(iat: float, changed_at: datetime | None) -> bool:
    if changed_at is None:
        return False
    aware = (
        changed_at.replace(tzinfo=UTC)
        if changed_at.tzinfo is None
        else changed_at.astimezone(UTC)
    )
    return iat < aware.timestamp()
