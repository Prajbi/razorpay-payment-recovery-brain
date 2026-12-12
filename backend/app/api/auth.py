import logging

from fastapi import APIRouter, HTTPException, Request, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.api.deps import CurrentMerchant, DbSession, get_client_ip
from app.core.config import get_settings
from app.core.security import create_access_token, hash_password, verify_password
from app.models import ActorType, Merchant
from app.schemas.auth import (
    LoginRequest,
    MerchantPublic,
    RegisterRequest,
    TokenResponse,
)
from app.services.audit import log_audit

logger = logging.getLogger("recovery_brain.auth")

router = APIRouter(prefix="/api/auth", tags=["auth"])


def _token_response(merchant: Merchant) -> TokenResponse:
    settings = get_settings()
    return TokenResponse(
        access_token=create_access_token(str(merchant.id)),
        expires_in=settings.ACCESS_TOKEN_EXPIRE_MINUTES * 60,
        merchant=MerchantPublic.model_validate(merchant),
    )


@router.post("/register", response_model=TokenResponse, status_code=status.HTTP_201_CREATED)
def register(payload: RegisterRequest, request: Request, db: DbSession) -> TokenResponse:
    email = payload.email  # already trimmed and lowercased by the schema
    ip = get_client_ip(request)

    existing = db.scalar(select(Merchant.id).where(Merchant.email == email))
    if existing is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="An account with this email already exists.",
        )

    merchant = Merchant(
        business_name=payload.business_name,
        email=email,
        password_hash=hash_password(payload.password.get_secret_value()),
    )
    db.add(merchant)
    try:
        db.flush()
    except IntegrityError as exc:
        # Two simultaneous registrations for the same email: the DB constraint wins.
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="An account with this email already exists.",
        ) from exc

    log_audit(
        db,
        merchant_id=merchant.id,
        actor_type=ActorType.MERCHANT,
        actor_id=merchant.email,
        action="auth.registered",
        entity_type="merchant",
        entity_id=merchant.id,
        details={"business_name": merchant.business_name},
        ip_address=ip,
    )
    db.commit()
    db.refresh(merchant)  # load server-generated timestamps
    logger.info("merchant registered")
    return _token_response(merchant)


@router.post("/login", response_model=TokenResponse)
def login(payload: LoginRequest, request: Request, db: DbSession) -> TokenResponse:
    ip = get_client_ip(request)
    merchant = db.scalar(select(Merchant).where(Merchant.email == payload.email))

    # Always runs one bcrypt comparison, even for unknown emails.
    password_ok = verify_password(
        payload.password.get_secret_value(),
        merchant.password_hash if merchant is not None else None,
    )

    if merchant is not None and password_ok and merchant.is_active:
        log_audit(
            db,
            merchant_id=merchant.id,
            actor_type=ActorType.MERCHANT,
            actor_id=merchant.email,
            action="auth.login_succeeded",
            entity_type="merchant",
            entity_id=merchant.id,
            ip_address=ip,
        )
        db.commit()
        db.refresh(merchant)
        return _token_response(merchant)

    if merchant is not None:
        reason = (
            "inactive_account" if password_ok and not merchant.is_active else "bad_credentials"
        )
        log_audit(
            db,
            merchant_id=merchant.id,
            actor_type=ActorType.MERCHANT,
            actor_id=merchant.email,
            action="auth.login_failed",
            entity_type="merchant",
            entity_id=merchant.id,
            details={"reason": reason},
            ip_address=ip,
        )
        db.commit()  # commit BEFORE raising, or the rollback would erase the audit row
    else:
        # No merchant_id exists, so this cannot go in audit_logs. The email is
        # deliberately not logged: people sometimes type passwords into it.
        logger.info("login failed: unknown account", extra={"extra_fields": {"ip": ip}})

    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Invalid email or password.",
        headers={"WWW-Authenticate": "Bearer"},
    )


@router.get("/me", response_model=MerchantPublic)
def me(merchant: CurrentMerchant) -> Merchant:
    return merchant