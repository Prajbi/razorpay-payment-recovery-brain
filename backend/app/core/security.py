
import logging
from datetime import datetime, timedelta, timezone
from typing import Any

import bcrypt
import jwt

from app.core.config import get_settings

logger = logging.getLogger("recovery_brain.security")

BCRYPT_ROUNDS = 12
MAX_PASSWORD_BYTES = 72
TOKEN_TYPE_ACCESS = "access"

_DUMMY_HASH = bcrypt.hashpw(
    b"dummy-password-for-timing-only",
    bcrypt.gensalt(rounds=BCRYPT_ROUNDS),
).decode("utf-8")

_warned_insecure_secret = False


class TokenError(Exception):
    """Raised when a token is missing required claims, expired, or invalid."""


def hash_password(password: str) -> str:
    raw = password.encode("utf-8")

    if len(raw) > MAX_PASSWORD_BYTES:
        raise ValueError(
            f"Password must be at most {MAX_PASSWORD_BYTES} bytes."
        )

    return bcrypt.hashpw(
        raw,
        bcrypt.gensalt(rounds=BCRYPT_ROUNDS),
    ).decode("utf-8")


def verify_password(plain: str, hashed: str | None) -> bool:
    """Verify a password, using a dummy hash for unknown users."""
    raw = plain.encode("utf-8")

    if hashed is None:
        bcrypt.checkpw(
            raw[:MAX_PASSWORD_BYTES],
            _DUMMY_HASH.encode("utf-8"),
        )
        return False

    if len(raw) > MAX_PASSWORD_BYTES:
        return False

    try:
        return bcrypt.checkpw(raw, hashed.encode("utf-8"))
    except (ValueError, TypeError):
        logger.error("malformed password hash encountered")
        return False


def _signing_secret() -> str:
    global _warned_insecure_secret

    settings = get_settings()

    if settings.jwt_secret_is_insecure:
        if settings.APP_ENV != "development":
            raise RuntimeError(
                "JWT_SECRET is a placeholder or shorter than 32 characters. "
                "Set a strong secret before running outside development."
            )

        if not _warned_insecure_secret:
            logger.warning(
                "JWT_SECRET is weak or a placeholder (development only)"
            )
            _warned_insecure_secret = True

    return settings.JWT_SECRET


def create_access_token(
    subject: str,
    expires_minutes: int | None = None,
    extra_claims: dict[str, Any] | None = None,
) -> str:
    settings = get_settings()
    now = datetime.now(timezone.utc)

    minutes = (
        settings.ACCESS_TOKEN_EXPIRE_MINUTES
        if expires_minutes is None
        else expires_minutes
    )

    claims: dict[str, Any] = dict(extra_claims or {})
    claims.update(
        {
            "sub": subject,
            "iat": now,
            "exp": now + timedelta(minutes=minutes),
            "type": TOKEN_TYPE_ACCESS,
        }
    )

    return jwt.encode(
        claims,
        _signing_secret(),
        algorithm=settings.JWT_ALGORITHM,
    )


def decode_access_token(token: str) -> dict[str, Any]:
    """Return verified token claims, or raise TokenError."""
    settings = get_settings()

    try:
        claims = jwt.decode(
            token,
            _signing_secret(),
            algorithms=[settings.JWT_ALGORITHM],
            options={"require": ["exp", "iat", "sub"]},
        )
    except jwt.ExpiredSignatureError as exc:
        raise TokenError("Token has expired.") from exc
    except jwt.InvalidTokenError as exc:
        raise TokenError("Token is invalid.") from exc

    if claims.get("type") != TOKEN_TYPE_ACCESS:
        raise TokenError("Wrong token type.")

    return claims
