"""
Authentication API endpoints
"""
import logging
import os
from datetime import datetime, timedelta
from typing import Any

from fastapi import APIRouter, BackgroundTasks, Depends, Request, status
from fastapi.concurrency import run_in_threadpool
from fastapi.security import OAuth2PasswordRequestForm
from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_serializer, field_validator
from sqlalchemy import delete, or_
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select

from config.datetime_utils import normalize_datetime_to_utc, utcnow
from core.error_codes import ErrorCode
from core.error_handler import APIException
from core.i18n import get_accept_language, resolve_accept_language
from core.messages import get_message
from database import get_session
from middleware.rate_limit import check_rate_limit, get_client_ip
from models import (
    ACTIVATION_EVENT_SIGNUP_SUCCESS,
    RefreshTokenRecord,
    User,
)
from services.core.auth_service import (
    ALLOW_LEGACY_REFRESH_WITHOUT_JTI,
    TOKEN_TYPE_REFRESH,
    access_token_claims,
    create_access_token,
    create_refresh_token,
    generate_token_jti,
    get_current_active_user,
    get_refresh_token_expires_at,
    hash_password,
    unique_username,
    verify_password,
    verify_token,
)
from services.core.auth_service import (
    revoke_active_refresh_tokens_for_user as _revoke_active_refresh_tokens_for_user,
)
from services.core.registration_email_policy import ensure_registration_email_allowed
from services.features import password_reset_service
from services.features.activation_event_service import activation_event_service
from services.features.registration_recovery_service import correct_registration_email
from services.features.user_preference_service import get_ui_language, normalize_ui_language, set_ui_language
from services.features.verification_service import clear_registration_verification, send_verification_code
from services.infra.email_client import InvalidRecipientError
from services.subscription.subscription_service import subscription_service
from services.usage.acquisition_service import normalize_acquisition
from utils.email_identity import email_identity_matches, normalize_email_identity, validate_registration_email
from utils.logger import get_logger, log_with_context

logger = get_logger(__name__)

router = APIRouter(prefix="/api/auth", tags=["auth"])

_REFRESH_TOKEN_CLEANUP_LAST_RUN_AT: datetime | None = None
_REFRESH_ROTATION_CONFLICT_SECONDS = 10
# Covers a writer who lost the response one day and returns at a somewhat later hour the next.
_REFRESH_LOST_RESPONSE_RECOVERY_WINDOW = timedelta(hours=36)
_REFRESH_LOST_RESPONSE_REASON = "lost_response"


# Request/Response schemas
class RegisterRequest(BaseModel):
    # Optional: email sign-ups no longer ask for one; it defaults to the email prefix.
    username: str | None = None
    email: EmailStr
    password: str
    language: str | None = "zh"  # Default to Chinese
    # First-touch acquisition from the web app (codes and a host name; normalized server-side).
    acquisition: dict[str, Any] | None = None

    @field_validator("username")
    @classmethod
    def validate_username(cls, value: str | None) -> str | None:
        if value is None or not value.strip():
            return None
        value = value.strip()
        if len(value) < 3:
            raise ValueError("username must be at least 3 characters")
        return value

    @field_validator("password")
    @classmethod
    def validate_password(cls, value: str) -> str:
        return _validate_new_password(value)


class LoginResponse(BaseModel):
    access_token: str
    refresh_token: str
    token_type: str = "bearer"
    user: dict


class UserResponse(BaseModel):
    id: str
    username: str
    email: str
    email_verified: bool
    avatar_url: str | None
    is_active: bool
    is_superuser: bool
    created_at: datetime
    updated_at: datetime
    # Interface language saved on the account (follows the user across devices); None until known.
    ui_language: str | None = None

    model_config = ConfigDict(from_attributes=True)

    @field_serializer("created_at", "updated_at")
    def _serialize_timestamp(self, value: datetime, _info):  # type: ignore[no-untyped-def]
        return normalize_datetime_to_utc(value).isoformat()


class RefreshTokenRequest(BaseModel):
    refresh_token: str


class UpdateUserRequest(BaseModel):
    username: str | None = None
    email: EmailStr | None = None
    avatar_url: str | None = None

    @field_validator("username")
    @classmethod
    def validate_username(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = value.strip()
        if len(value) < 3:
            raise ValueError("username must be at least 3 characters")
        return value


class PasswordResetRequest(BaseModel):
    email: EmailStr
    language: str | None = "zh"


class PasswordResetConfirmRequest(BaseModel):
    email: EmailStr
    code: str
    new_password: str

    @field_validator("new_password")
    @classmethod
    def validate_new_password(cls, value: str) -> str:
        return _validate_new_password(value)


class RegistrationEmailRequest(BaseModel):
    email: EmailStr
    password: str
    new_email: EmailStr
    language: str = "zh"


def _validate_new_password(value: str) -> str:
    if len(value) < 6:
        raise ValueError("password must be at least 6 characters")
    if len(value.encode("utf-8")) > 72:
        raise ValueError("password must be at most 72 bytes")
    return value


def _is_truthy(value: str | None) -> bool:
    return (value or "").strip().lower() in {"1", "true", "yes", "on"}


def _safe_int_from_env(name: str, default: int, *, minimum: int) -> int:
    raw = os.getenv(name, str(default)).strip()
    try:
        return max(minimum, int(raw))
    except (TypeError, ValueError):
        return default


def _is_auth_rate_limit_enabled() -> bool:
    """Whether auth rate limiting is enabled."""
    return _is_truthy(os.getenv("AUTH_RATE_LIMIT_ENABLED", "true"))


def _enforce_auth_rate_limit(
    *,
    http_request: Request,
    key: str,
    max_requests: int,
    window_seconds: int,
    endpoint: str,
    identifier: str | None = None,
    include_client_ip: bool = True,
    error_code: str = ErrorCode.AUTH_RATE_LIMIT_EXCEEDED,
) -> None:
    """Apply per-IP auth rate limit with security logging."""
    allowed, _remaining = check_rate_limit(
        http_request,
        key=key,
        max_requests=max_requests,
        window_seconds=window_seconds,
        include_client_ip=include_client_ip,
    )
    if allowed:
        return

    log_with_context(
        logger,
        logging.WARNING,
        "Auth rate limit exceeded",
        endpoint=endpoint,
        client_ip=get_client_ip(http_request),
        identifier=identifier,
        max_requests=max_requests,
        window_seconds=window_seconds,
    )
    raise APIException(
        error_code=error_code,
        status_code=status.HTTP_429_TOO_MANY_REQUESTS,
    )


def _get_refresh_token_retention_days() -> int:
    return _safe_int_from_env("AUTH_REFRESH_TOKEN_RETENTION_DAYS", 30, minimum=1)


def _get_refresh_token_cleanup_interval_seconds() -> int:
    return _safe_int_from_env("AUTH_REFRESH_TOKEN_CLEANUP_INTERVAL_SECONDS", 3600, minimum=60)


def _maybe_cleanup_refresh_token_records(session: Session) -> int:
    """
    Best-effort cleanup for stale refresh token records.

    Deletes old revoked/expired records to keep table size bounded.
    """
    global _REFRESH_TOKEN_CLEANUP_LAST_RUN_AT

    now = utcnow()
    if _REFRESH_TOKEN_CLEANUP_LAST_RUN_AT is not None:
        elapsed_seconds = (now - _REFRESH_TOKEN_CLEANUP_LAST_RUN_AT).total_seconds()
        if elapsed_seconds < _get_refresh_token_cleanup_interval_seconds():
            return 0

    retention_cutoff = now - timedelta(days=_get_refresh_token_retention_days())

    delete_stmt = delete(RefreshTokenRecord).where(
        or_(
            RefreshTokenRecord.expires_at < retention_cutoff,
            (
                RefreshTokenRecord.revoked_at.is_not(None)
                & (RefreshTokenRecord.revoked_at < retention_cutoff)
            ),
        )
    )
    result = session.exec(delete_stmt)
    session.commit()
    deleted_count = max(int(result.rowcount or 0), 0)
    if deleted_count > 0:
        log_with_context(
            logger,
            logging.INFO,
            "Refresh token cleanup completed",
            deleted_count=deleted_count,
            retention_days=_get_refresh_token_retention_days(),
        )

    _REFRESH_TOKEN_CLEANUP_LAST_RUN_AT = now
    return deleted_count


def _run_refresh_token_housekeeping(session: Session) -> None:
    """Run cleanup without impacting user-facing auth flows."""
    try:
        _maybe_cleanup_refresh_token_records(session)
    except Exception as exc:  # pragma: no cover - defensive
        session.rollback()
        log_with_context(
            logger,
            logging.WARNING,
            "Refresh token cleanup failed",
            error=str(exc),
            error_type=type(exc).__name__,
        )


def _ensure_user_free_subscription_and_quota(
    session: Session,
    user_id: str,
    source: str,
) -> None:
    """Ensure user baseline records (free subscription + quota) exist."""
    subscription_service.ensure_user_subscription_and_quota(
        session=session,
        user_id=user_id,
        source=source,
    )


def _create_refresh_record(
    session: Session,
    *,
    user_id: str,
    token_jti: str,
    family_id: str,
) -> RefreshTokenRecord:
    """Persist refresh token metadata for rotation/revocation."""
    record = RefreshTokenRecord(
        user_id=user_id,
        token_jti=token_jti,
        family_id=family_id,
        issued_at=utcnow(),
        expires_at=get_refresh_token_expires_at(),
    )
    session.add(record)
    return record


def _revoke_refresh_family(session: Session, *, family_id: str, reason: str) -> int:
    """Revoke all active refresh tokens in the same family."""
    now = utcnow()
    records = session.exec(
        select(RefreshTokenRecord).where(
            RefreshTokenRecord.family_id == family_id,
            RefreshTokenRecord.revoked_at.is_(None),
        )
    ).all()
    for record in records:
        record.revoked_at = now
        record.revoke_reason = reason
        record.updated_at = now
        session.add(record)
    return len(records)


def _lock_direct_successor(session: Session, record: RefreshTokenRecord) -> RefreshTokenRecord | None:
    """Lock the record a rotated token was replaced by (caller already holds the User row)."""
    if record.revoke_reason != "rotated" or not record.replaced_by_jti:
        return None
    return session.exec(
        select(RefreshTokenRecord)
        .where(
            RefreshTokenRecord.token_jti == record.replaced_by_jti,
            RefreshTokenRecord.user_id == record.user_id,
            RefreshTokenRecord.family_id == record.family_id,
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    ).first()


# Endpoints
@router.post("/register")
async def register(
    request: RegisterRequest,
    session: Session = Depends(get_session),
    _accept_language: str = Depends(get_accept_language)
):
    """
    Register a new user.

    - Creates a new user account with email_verified=False
    - Sends verification code to user's email
    - User must verify email before logging in
    """
    normalized_email = normalize_email_identity(str(request.email))

    try:
        validate_registration_email(normalized_email)
    except ValueError:
        raise APIException(error_code=ErrorCode.AUTH_EMAIL_UNDELIVERABLE, status_code=400) from None

    # Before any lookup, so the answer does not depend on whether the address is taken.
    ensure_registration_email_allowed(normalized_email, entry="register")

    def _validate_and_reserve_username() -> str:
        # A chosen username must be free; otherwise derive one from the email prefix.
        if request.username is not None:
            existing_user = session.exec(
                select(User).where(User.username == request.username)
            ).first()
            if existing_user:
                raise APIException(
                    error_code=ErrorCode.AUTH_USERNAME_EXISTS,
                    status_code=status.HTTP_400_BAD_REQUEST,
                )
            resolved_username = request.username
        else:
            resolved_username = unique_username(session, normalized_email.split("@")[0])

        # Check if email already exists
        existing_email = session.exec(
            select(User).where(email_identity_matches(User.email, normalized_email))
        ).first()
        if existing_email:
            raise APIException(
                error_code=ErrorCode.AUTH_EMAIL_EXISTS,
                status_code=status.HTTP_400_BAD_REQUEST,
            )
        return resolved_username

    username = await run_in_threadpool(_validate_and_reserve_username)

    # Create new user with email_verified=False
    # bcrypt is CPU-bound (~0.3s); keep it off the event loop.
    hashed_password = await run_in_threadpool(hash_password, request.password)
    new_user = User(
        username=username,
        email=normalized_email,
        hashed_password=hashed_password,
        email_verified=False
    )

    session.add(new_user)
    # Reserve uniqueness before sending, but keep a rejected recipient out of
    # the database and avoid committing any subscription side effects.
    await run_in_threadpool(session.flush)
    try:
        # An abandoned correction may have left code/cooldown under this address.
        # Keep the unique reservation until no former owner code can verify it.
        await clear_registration_verification(normalized_email)
    except Exception:
        await run_in_threadpool(session.rollback)
        raise APIException(error_code=ErrorCode.AUTH_RESEND_FAILED, status_code=503) from None
    explicit_language = (
        request.language.strip()
        if "language" in request.model_fields_set and isinstance(request.language, str) and request.language.strip()
        else None
    )
    resolved_language = explicit_language or _accept_language or "zh"
    try:
        success, error = await send_verification_code(normalized_email, language=resolved_language)
    except InvalidRecipientError:
        await run_in_threadpool(session.rollback)
        raise APIException(error_code=ErrorCode.AUTH_EMAIL_UNDELIVERABLE, status_code=400) from None

    def _finalize_registration() -> None:
        from services.first_work_service import enroll_new_user

        enroll_new_user(session, new_user)
        set_ui_language(session, new_user.id, resolved_language)
        session.commit()
        session.refresh(new_user)

        try:
            _ensure_user_free_subscription_and_quota(
                session=session,
                user_id=new_user.id,
                source="registration",
            )
        except Exception as e:
            # Recover failed SQL before logging expired attributes or continuing signup.
            session.rollback()
            # Log but don't fail registration
            log_with_context(
                logger,
                logging.WARNING,
                "Failed to bootstrap subscription/quota for new user",
                user_id=new_user.id,
                error=str(e),
                error_type=type(e).__name__,
            )

    await run_in_threadpool(_finalize_registration)

    if not success:
        # Keep registration successful to avoid "account created but API failed" inconsistency.
        # User can request a new code via /api/auth/resend-verification.
        log_with_context(
            logger,
            logging.WARNING,
            "Verification code send failed after successful registration",
            email=normalized_email,
            user_id=new_user.id,
            error=error,
        )

    # Activation milestone: signup completed.
    await run_in_threadpool(
        activation_event_service.record_once_best_effort,
        session,
        user_id=new_user.id,
        event_name=ACTIVATION_EVENT_SIGNUP_SUCCESS,
        event_metadata={
            "source": "register_api",
            "acquisition": normalize_acquisition(request.acquisition),
        },
    )

    return {
        "message": get_message("auth_register_success" if success else "auth_register_delivery_pending", _accept_language),
        "email": normalized_email,
        "email_verified": False,
        "verification_sent": success,
    }


@router.post("/registration-email")
async def change_registration_email(
    request: RegistrationEmailRequest,
    http_request: Request,
    session: Session = Depends(get_session),
):
    if _is_auth_rate_limit_enabled():
        await run_in_threadpool(
            _enforce_auth_rate_limit, http_request=http_request, key="registration_email_ip",
            max_requests=10, window_seconds=600, endpoint="registration-email",
        )
        await run_in_threadpool(
            _enforce_auth_rate_limit,
            http_request=http_request, key=f"registration_email:{normalize_email_identity(str(request.email))}",
            max_requests=5, window_seconds=600, endpoint="registration-email", include_client_ip=False,
        )
    explicit_language = (
        request.language.strip()
        if "language" in request.model_fields_set and isinstance(request.language, str) and request.language.strip()
        else None
    )
    resolved_language = explicit_language or resolve_accept_language(
        http_request.headers.get("accept-language")
    )
    corrected = await correct_registration_email(
        session, email=str(request.email), password=request.password,
        new_email=str(request.new_email), language=resolved_language,
    )
    return {"email": corrected, "verification_sent": True}


@router.post("/login", response_model=LoginResponse)
def login(
    http_request: Request,
    form_data: OAuth2PasswordRequestForm = Depends(),
    session: Session = Depends(get_session),
    _accept_language: str = Depends(get_accept_language)
):
    """
    Login with username/email and password.

    - Accepts username OR email in the username field
    - Returns access token and refresh token
    - Uses OAuth2 password flow
    - Requires email verification for regular login
    """
    log_with_context(
        logger,
        logging.INFO,
        "Login attempt",
        identifier=form_data.username,
        client_ip=get_client_ip(http_request),
    )

    # Find user by username or email
    identifier = form_data.username.strip()
    normalized_identifier = identifier.lower()

    if _is_auth_rate_limit_enabled():
        _enforce_auth_rate_limit(
            http_request=http_request,
            key="auth_login_ip",
            max_requests=_safe_int_from_env(
                "AUTH_LOGIN_RATE_LIMIT_PER_MINUTE",
                30,
                minimum=1,
            ),
            window_seconds=60,
            endpoint="login",
            identifier=normalized_identifier,
        )

        if normalized_identifier:
            _enforce_auth_rate_limit(
                http_request=http_request,
                key=f"auth_login_identifier:{normalized_identifier}",
                max_requests=_safe_int_from_env(
                    "AUTH_LOGIN_IDENTIFIER_RATE_LIMIT_PER_10_MIN",
                    20,
                    minimum=1,
                ),
                window_seconds=600,
                endpoint="login",
                identifier=normalized_identifier,
                include_client_ip=False,
            )

    user = session.exec(
        select(User).where(
            (User.username == identifier) | email_identity_matches(User.email, identifier)
        )
    ).first()

    password_ok = bool(user) and verify_password(form_data.password, user.hashed_password)
    if not user or not password_ok:
        log_with_context(
            logger,
            logging.WARNING,
            "Login failed: invalid credentials",
            identifier=identifier,
            client_ip=get_client_ip(http_request),
        )
        raise APIException(
            error_code=ErrorCode.AUTH_INVALID_CREDENTIALS,
            status_code=status.HTTP_401_UNAUTHORIZED,
            headers={"WWW-Authenticate": "Bearer"},
        )

    if not user.is_active:
        log_with_context(
            logger,
            logging.WARNING,
            "Login failed: inactive user",
            user_id=user.id,
            username=user.username,
            client_ip=get_client_ip(http_request),
        )
        raise APIException(
            error_code=ErrorCode.AUTH_INACTIVE_USER,
            status_code=status.HTTP_400_BAD_REQUEST
        )

    # Check email verification status
    # Skip verification check if user registered via OAuth (has empty hashed_password)
    if not user.email_verified and user.hashed_password:
        log_with_context(
            logger,
            logging.WARNING,
            "Login failed: email not verified",
            user_id=user.id,
            email=user.email,
            client_ip=get_client_ip(http_request),
        )
        # The password is proven here, so naming the address lets a username
        # login continue to the verification page.
        raise APIException(
            error_code=ErrorCode.AUTH_EMAIL_NOT_VERIFIED,
            status_code=status.HTTP_403_FORBIDDEN,
            detail={"email": user.email},
        )

    # Generate tokens (refresh token is one-time-use with rotation metadata)
    access_token = create_access_token(data=access_token_claims(user))
    refresh_token_jti = generate_token_jti()
    refresh_family_id = generate_token_jti()
    refresh_token = create_refresh_token(
        data={"sub": user.id, "jti": refresh_token_jti, "family_id": refresh_family_id}
    )
    _create_refresh_record(
        session,
        user_id=user.id,
        token_jti=refresh_token_jti,
        family_id=refresh_family_id,
    )
    session.commit()
    _run_refresh_token_housekeeping(session)

    log_with_context(
        logger,
        logging.INFO,
        "User logged in successfully",
        user_id=user.id,
        username=user.username,
        email_verified=user.email_verified,
    )

    return {
        "access_token": access_token,
        "refresh_token": refresh_token,
        "token_type": "bearer",
        "user": {
            "id": user.id,
            "username": user.username,
            "email": user.email,
            "avatar_url": user.avatar_url,
            "is_active": user.is_active,
            "is_superuser": user.is_superuser,
            "email_verified": user.email_verified,
            "created_at": normalize_datetime_to_utc(user.created_at),
            "updated_at": normalize_datetime_to_utc(user.updated_at),
            "ui_language": get_ui_language(session, user.id),
        }
    }


@router.post("/refresh", response_model=LoginResponse)
def refresh_token(
    request: RefreshTokenRequest,
    http_request: Request,
    session: Session = Depends(get_session),
    _accept_language: str = Depends(get_accept_language)
):
    """
    Refresh access token using refresh token.

    - Accepts refresh token
    - Returns new access token and refresh token
    """
    if _is_auth_rate_limit_enabled():
        _enforce_auth_rate_limit(
            http_request=http_request,
            key="auth_refresh_ip",
            max_requests=_safe_int_from_env(
                "AUTH_REFRESH_RATE_LIMIT_PER_MINUTE",
                60,
                minimum=1,
            ),
            window_seconds=60,
            endpoint="refresh",
        )

    payload = verify_token(request.refresh_token, expected_type=TOKEN_TYPE_REFRESH)
    if payload is None:
        log_with_context(
            logger,
            logging.WARNING,
            "Refresh token rejected: invalid payload",
            client_ip=get_client_ip(http_request),
        )
        raise APIException(
            error_code=ErrorCode.AUTH_TOKEN_INVALID,
            status_code=status.HTTP_401_UNAUTHORIZED
        )

    user_id = payload.get("sub")
    if user_id is None:
        log_with_context(
            logger,
            logging.WARNING,
            "Refresh token rejected: missing subject",
            client_ip=get_client_ip(http_request),
        )
        raise APIException(
            error_code=ErrorCode.AUTH_TOKEN_INVALID,
            status_code=status.HTTP_401_UNAUTHORIZED
        )

    token_jti = payload.get("jti")
    family_id = payload.get("family_id")

    if (not token_jti or not family_id) and not ALLOW_LEGACY_REFRESH_WITHOUT_JTI:
        log_with_context(
            logger,
            logging.WARNING,
            "Refresh token rejected: missing jti/family_id",
            client_ip=get_client_ip(http_request),
            user_id=user_id,
        )
        raise APIException(
            error_code=ErrorCode.AUTH_TOKEN_INVALID,
            status_code=status.HTTP_401_UNAUTHORIZED,
        )

    # Serialize rotation with logout/password revocation before locking a JTI.
    user = session.exec(
        select(User).where(User.id == user_id).with_for_update()
        .execution_options(populate_existing=True)
    ).first()
    if not user or not user.is_active:
        log_with_context(
            logger,
            logging.WARNING,
            "Refresh token rejected: user missing or inactive",
            client_ip=get_client_ip(http_request),
            user_id=user_id,
        )
        raise APIException(
            error_code=ErrorCode.AUTH_UNAUTHORIZED,
            status_code=status.HTTP_401_UNAUTHORIZED
        )

    now = utcnow()
    refresh_record: RefreshTokenRecord | None = None
    # The record that the new pair replaces: the presented one, or its unused successor.
    retired_record: RefreshTokenRecord | None = None
    recovered_after: timedelta | None = None

    if token_jti:
        refresh_record = session.exec(
            select(RefreshTokenRecord)
            .where(
                RefreshTokenRecord.token_jti == token_jti,
                RefreshTokenRecord.user_id == user.id,
            )
            .with_for_update()
            .execution_options(populate_existing=True)
        ).first()

        if not refresh_record:
            log_with_context(
                logger,
                logging.WARNING,
                "Refresh token rejected: jti not found",
                client_ip=get_client_ip(http_request),
                user_id=user.id,
                token_jti=token_jti,
            )
            raise APIException(
                error_code=ErrorCode.AUTH_TOKEN_INVALID,
                status_code=status.HTTP_401_UNAUTHORIZED,
            )

        if normalize_datetime_to_utc(refresh_record.expires_at) <= now:
            refresh_record.revoked_at = now
            refresh_record.revoke_reason = "expired"
            refresh_record.updated_at = now
            session.add(refresh_record)
            session.commit()
            log_with_context(
                logger,
                logging.WARNING,
                "Refresh token rejected: token expired",
                client_ip=get_client_ip(http_request),
                user_id=user.id,
                token_jti=token_jti,
            )
            raise APIException(
                error_code=ErrorCode.AUTH_TOKEN_EXPIRED,
                status_code=status.HTTP_401_UNAUTHORIZED,
            )

        retired_record = refresh_record
        if refresh_record.revoked_at is not None:
            successor = _lock_direct_successor(session, refresh_record)
            # When this token last yielded a pair: its rotation, or its single recovery.
            last_exchanged_at = refresh_record.revoked_at
            if (
                successor is not None
                and successor.revoked_at is not None
                and successor.revoke_reason == _REFRESH_LOST_RESPONSE_REASON
            ):
                last_exchanged_at = successor.revoked_at
            elapsed = now - normalize_datetime_to_utc(last_exchanged_at)
            if (
                refresh_record.revoke_reason == "rotated"
                and refresh_record.replaced_by_jti
                and timedelta(0) <= elapsed <= timedelta(seconds=_REFRESH_ROTATION_CONFLICT_SECONDS)
                and session.exec(select(RefreshTokenRecord.id).where(
                    RefreshTokenRecord.user_id == user.id,
                    RefreshTokenRecord.family_id == refresh_record.family_id,
                    RefreshTokenRecord.revoked_at.is_(None),
                    RefreshTokenRecord.expires_at > now,
                )).first() is not None
            ):
                # The winner owns the only credentials. Do not mint a sibling,
                # extend the original window, or revoke its active descendant.
                raise APIException(error_code=ErrorCode.RESOURCE_CONFLICT, status_code=409)
            if (
                successor is not None
                and successor.revoked_at is None
                and successor.replaced_by_jti is None
                and normalize_datetime_to_utc(successor.expires_at) > now
                and timedelta(0) <= elapsed <= _REFRESH_LOST_RESPONSE_RECOVERY_WINDOW
            ):
                # No refresh ever presented the successor, so its response was most likely
                # lost. Replace that successor once. Its revoke reason is not "rotated", so
                # a client that did hold it still triggers family revocation below, and the
                # presented token has no unused successor left for a second recovery.
                retired_record = successor
                recovered_after = elapsed
            else:
                revoke_reason = refresh_record.revoke_reason
                revoked_count = _revoke_refresh_family(
                    session,
                    family_id=refresh_record.family_id,
                    reason="replay_detected",
                )
                session.commit()
                log_with_context(
                    logger,
                    logging.WARNING,
                    "Refresh token replay detected; family revoked",
                    client_ip=get_client_ip(http_request),
                    user_id=user.id,
                    family_id=refresh_record.family_id,
                    revoke_reason=revoke_reason,
                    revoked_count=revoked_count,
                )
                raise APIException(
                    error_code=ErrorCode.AUTH_TOKEN_INVALID,
                    status_code=status.HTTP_401_UNAUTHORIZED,
                )

        family_id = refresh_record.family_id

    # Rotate refresh token
    access_token = create_access_token(data=access_token_claims(user))
    new_refresh_jti = generate_token_jti()
    resolved_family_id = family_id or generate_token_jti()
    new_refresh_token = create_refresh_token(
        data={"sub": user.id, "jti": new_refresh_jti, "family_id": resolved_family_id}
    )

    if retired_record is not None:
        retired_record.revoked_at = now
        retired_record.revoke_reason = "rotated" if recovered_after is None else _REFRESH_LOST_RESPONSE_REASON
        retired_record.replaced_by_jti = new_refresh_jti
        retired_record.updated_at = now
        session.add(retired_record)

    _create_refresh_record(
        session,
        user_id=user.id,
        token_jti=new_refresh_jti,
        family_id=resolved_family_id,
    )
    session.commit()
    if recovered_after is not None:
        log_with_context(
            logger,
            logging.WARNING,
            "Refresh token recovered after an unused rotation",
            client_ip=get_client_ip(http_request),
            user_id=user.id,
            family_id=resolved_family_id,
            seconds_since_rotation=int(recovered_after.total_seconds()),
        )
    _run_refresh_token_housekeeping(session)

    return {
        "access_token": access_token,
        "refresh_token": new_refresh_token,
        "token_type": "bearer",
        "user": {
            "id": user.id,
            "username": user.username,
            "email": user.email,
            "avatar_url": user.avatar_url,
            "is_active": user.is_active,
            "is_superuser": user.is_superuser,
            "email_verified": user.email_verified,
            "created_at": normalize_datetime_to_utc(user.created_at),
            "updated_at": normalize_datetime_to_utc(user.updated_at),
            "ui_language": get_ui_language(session, user.id),
        }
    }


def _user_response(session: Session, user: User) -> UserResponse:
    return UserResponse.model_validate(user).model_copy(
        update={"ui_language": get_ui_language(session, user.id)}
    )


@router.get("/me", response_model=UserResponse)
def get_current_user_info(
    current_user: User = Depends(get_current_active_user),
    session: Session = Depends(get_session),
):
    """
    Get current user information.

    - Requires authentication
    - Returns current user profile
    """
    return _user_response(session, current_user)


@router.put("/me", response_model=UserResponse)
def update_current_user(
    request: UpdateUserRequest,
    current_user: User = Depends(get_current_active_user),
    session: Session = Depends(get_session)
):
    """
    Update current user information.

    - Requires authentication
    - Updates user profile
    - Username and email must be unique
    """
    # Check if username is being changed and is unique
    if request.username and request.username != current_user.username:
        existing_user = session.exec(
            select(User).where(User.username == request.username)
        ).first()
        if existing_user:
            raise APIException(
                error_code=ErrorCode.AUTH_USERNAME_EXISTS,
                status_code=status.HTTP_400_BAD_REQUEST
            )
        current_user.username = request.username

    # Check if email is being changed and is unique
    if request.email:
        normalized_email = normalize_email_identity(str(request.email))
        current_normalized_email = normalize_email_identity(current_user.email)
        if normalized_email != current_normalized_email:
            ensure_registration_email_allowed(normalized_email, entry="profile_email")
            existing_email = session.exec(
                select(User).where(email_identity_matches(User.email, normalized_email))
            ).first()
            if existing_email:
                raise APIException(
                    error_code=ErrorCode.AUTH_EMAIL_EXISTS,
                    status_code=status.HTTP_400_BAD_REQUEST
                )
            current_user.email = normalized_email
            current_user.email_verified = False
        elif current_user.email != normalized_email:
            current_user.email = normalized_email

    # Update avatar URL
    if request.avatar_url is not None:
        current_user.avatar_url = request.avatar_url

    # Update timestamp
    current_user.updated_at = utcnow()

    session.add(current_user)
    session.commit()
    session.refresh(current_user)

    return _user_response(session, current_user)


class UserPreferencesResponse(BaseModel):
    ui_language: str | None


class UpdateUserPreferencesRequest(BaseModel):
    ui_language: str = Field(min_length=2, max_length=16)
    only_if_unset: bool = False


@router.put("/me/preferences", response_model=UserPreferencesResponse)
def update_current_user_preferences(
    request: UpdateUserPreferencesRequest,
    current_user: User = Depends(get_current_active_user),
    session: Session = Depends(get_session),
):
    """Store the interface language; unsupported values are ignored.

    When `only_if_unset=True`, only writes when no supported language is stored yet
    and always returns the actual stored value.
    """
    if normalize_ui_language(request.ui_language) is None:
        return UserPreferencesResponse(ui_language=get_ui_language(session, current_user.id))
    try:
        stored = set_ui_language(
            session,
            current_user.id,
            request.ui_language,
            only_if_unset=request.only_if_unset,
        )
        session.commit()
    except IntegrityError:
        # Two first saves raced to create the row: the other one won.
        session.rollback()
        stored = set_ui_language(
            session,
            current_user.id,
            request.ui_language,
            only_if_unset=request.only_if_unset,
        )
        session.commit()
    return UserPreferencesResponse(ui_language=stored)


@router.post("/password-reset/request")
async def request_password_reset(
    request: PasswordResetRequest,
    http_request: Request,
    background_tasks: BackgroundTasks,
    session: Session = Depends(get_session),
    accept_language: str = Depends(get_accept_language),
):
    """
    Email a password reset code.

    Always answers 200 with the same message, whether or not the address
    belongs to an account (only rate limits answer 429).
    """
    normalized_email = normalize_email_identity(str(request.email))
    if _is_auth_rate_limit_enabled():
        def _enforce_reset_request_limits() -> None:
            _enforce_auth_rate_limit(
                http_request=http_request,
                key="auth_password_reset_request_ip",
                max_requests=_safe_int_from_env("AUTH_PASSWORD_RESET_IP_PER_10_MIN", 5, minimum=1),
                window_seconds=600,
                endpoint="password_reset_request",
                error_code=ErrorCode.AUTH_PASSWORD_RESET_TOO_MANY_REQUESTS,
            )
            _enforce_auth_rate_limit(
                http_request=http_request,
                key=f"auth_password_reset_request_email:{normalized_email}",
                max_requests=_safe_int_from_env("AUTH_PASSWORD_RESET_EMAIL_PER_HOUR", 3, minimum=1),
                window_seconds=3600,
                endpoint="password_reset_request",
                include_client_ip=False,
                error_code=ErrorCode.AUTH_PASSWORD_RESET_TOO_MANY_REQUESTS,
            )

        await run_in_threadpool(_enforce_reset_request_limits)

    explicit_language = (
        request.language.strip()
        if "language" in request.model_fields_set and isinstance(request.language, str) and request.language.strip()
        else None
    )
    resolved_language = explicit_language or accept_language
    await password_reset_service.request_reset(
        session,
        normalized_email,
        resolved_language,
        background_tasks,
    )
    return {
        "message": get_message("auth_password_reset_requested", accept_language).format(
            minutes=password_reset_service.code_ttl_minutes(),
        ),
    }


@router.post("/password-reset/confirm")
async def confirm_password_reset(
    request: PasswordResetConfirmRequest,
    http_request: Request,
    session: Session = Depends(get_session),
    accept_language: str = Depends(get_accept_language),
):
    """
    Set a new password with an emailed code.

    Signs out every session (refresh tokens revoked, older access tokens
    rejected); the user then logs in with the new password.
    """
    if _is_auth_rate_limit_enabled():
        await run_in_threadpool(
            _enforce_auth_rate_limit,
            http_request=http_request,
            key="auth_password_reset_confirm_ip",
            max_requests=_safe_int_from_env("AUTH_PASSWORD_RESET_CONFIRM_IP_PER_10_MIN", 20, minimum=1),
            window_seconds=600,
            endpoint="password_reset_confirm",
            error_code=ErrorCode.AUTH_PASSWORD_RESET_TOO_MANY_REQUESTS,
        )

    await password_reset_service.confirm_reset(
        session,
        str(request.email),
        request.code,
        request.new_password,
    )
    return {"message": get_message("auth_password_reset_success", accept_language)}


@router.post("/logout")
def logout(
    current_user: User = Depends(get_current_active_user),
    session: Session = Depends(get_session),
    _accept_language: str = Depends(get_accept_language)
):
    """
    Logout current user.

    - Requires authentication
    - Note: JWT tokens are stateless, so this is mainly for client-side cleanup
    - In production, consider using a token blacklist
    """
    revoked_count = _revoke_active_refresh_tokens_for_user(
        session,
        user_id=current_user.id,
        reason="logout",
    )
    if revoked_count > 0:
        session.commit()
        _run_refresh_token_housekeeping(session)

    return {"message": get_message("auth_logout_success", _accept_language)}
