import logging
import uuid
from typing import Annotated

from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.security import TokenError, decode_access_token
from app.models import Merchant  # importing the package registers every model

logger = logging.getLogger("recovery_brain.auth")

_bearer = HTTPBearer(auto_error=False)


def _unauthorized() -> HTTPException:
    # One generic message for every failure so callers learn nothing extra.
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Not authenticated.",
        headers={"WWW-Authenticate": "Bearer"},
    )


def get_current_merchant(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
    db: Annotated[Session, Depends(get_db)],
) -> Merchant:
    """Resolve the bearer token to an active merchant, or raise 401."""
    if credentials is None or not credentials.credentials:
        raise _unauthorized()

    try:
        claims = decode_access_token(credentials.credentials)
    except TokenError as exc:
        logger.info("rejected token: %s", exc)
        raise _unauthorized() from exc

    try:
        merchant_id = uuid.UUID(str(claims["sub"]))
    except (ValueError, KeyError) as exc:
        logger.info("rejected token: subject is not a valid id")
        raise _unauthorized() from exc

    merchant = db.get(Merchant, merchant_id)
    if merchant is None or not merchant.is_active:
        logger.info("rejected token: merchant missing or inactive")
        raise _unauthorized()
    return merchant


def get_client_ip(request: Request) -> str | None:
    """Direct peer address only. X-Forwarded-For is spoofable, so it is not trusted."""
    return request.client.host if request.client else None


DbSession = Annotated[Session, Depends(get_db)]
CurrentMerchant = Annotated[Merchant, Depends(get_current_merchant)]