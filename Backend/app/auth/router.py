"""Auth API router — login, bootstrap, profile, password/email security, sessions."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, HTTPException, Request, status

from app.auth.bootstrap import complete_bootstrap, mark_initialized
from app.auth.rate_limit import enforce_rate_limit
from app.auth.schemas import (
    AuthStatusResponse,
    BootstrapOwnerRequest,
    EmailChangeConfirmRequest,
    EmailChangeStartRequest,
    EmailChangeStartResponse,
    PasswordChangeRequest,
    RegisterResponse,
    RevokeAllSessionsResponse,
    SessionResponse,
    TokenResponse,
    UserCreate,
    UserLogin,
    UserProfileResponse,
    UserProfileUpdate,
    UserResponse,
)
from app.auth.service import (
    authenticate_user,
    change_password,
    confirm_email_change,
    create_user_session,
    list_active_sessions,
    register_user,
    request_email_change,
    revoke_all_sessions,
    revoke_current_session,
    revoke_session_by_id,
    update_user_profile,
)
from app.config import settings
from app.core.cache import commit_and_invalidate_dashboard
from app.dependencies import CurrentSessionJti, CurrentUser, DbSession, RedisClient

router = APIRouter(prefix="/auth", tags=["auth"])


def _client_ip(request: Request) -> str | None:
    peer = request.client.host if request.client else None
    if settings.is_trusted_proxy(peer):
        forwarded = request.headers.get("X-Forwarded-For", "").split(",")[0].strip()
        if forwarded:
            return forwarded
    return peer


def _session_label(request: Request) -> str | None:
    return request.headers.get("User-Agent")


@router.get("/status", response_model=AuthStatusResponse)
async def auth_status() -> AuthStatusResponse:
    """Return non-sensitive auth capability flags (registration open/closed)."""
    return AuthStatusResponse(registration_open=settings.allow_registration)


@router.post(
    "/bootstrap",
    response_model=RegisterResponse,
    status_code=status.HTTP_201_CREATED,
)
async def bootstrap_owner(
    body: BootstrapOwnerRequest,
    request: Request,
    db: DbSession,
    redis: RedisClient,
) -> RegisterResponse:
    """One-time atomic owner account creation authorized by a local bootstrap token."""
    await enforce_rate_limit(
        redis, action="bootstrap", client_ip=_client_ip(request), account_id=body.email
    )
    user = await complete_bootstrap(
        db,
        token=body.token,
        user_data=UserCreate(email=body.email, name=body.name, password=body.password),
    )
    token, _session = await create_user_session(
        db, user.id, label=_session_label(request)
    )
    return RegisterResponse(
        **UserResponse.model_validate(user).model_dump(),
        access_token=token,
    )


@router.post(
    "/register",
    response_model=RegisterResponse,
    status_code=status.HTTP_201_CREATED,
)
async def register(
    user_data: UserCreate,
    request: Request,
    db: DbSession,
    redis: RedisClient,
) -> RegisterResponse:
    """Create a new user account when registration is explicitly enabled."""
    if not settings.allow_registration:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="El registro público está cerrado.",
        )
    await enforce_rate_limit(
        redis,
        action="register",
        client_ip=_client_ip(request),
        account_id=user_data.email,
    )
    user = await register_user(db, user_data)
    await mark_initialized(db)
    token, _session = await create_user_session(
        db, user.id, label=_session_label(request)
    )
    return RegisterResponse(
        **UserResponse.model_validate(user).model_dump(),
        access_token=token,
    )


@router.post("/login", response_model=TokenResponse)
async def login(
    credentials: UserLogin,
    request: Request,
    db: DbSession,
    redis: RedisClient,
) -> TokenResponse:
    """Authenticate with email and password. Returns a revocable JWT access token."""
    await enforce_rate_limit(
        redis,
        action="login",
        client_ip=_client_ip(request),
        account_id=credentials.email,
    )
    return await authenticate_user(
        db,
        credentials.email,
        credentials.password,
        session_label=_session_label(request),
    )


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT, response_model=None)
async def logout(
    current_user: CurrentUser,
    current_jti: CurrentSessionJti,
    db: DbSession,
) -> None:
    """Revoke the current session immediately on the server."""
    await revoke_current_session(db, current_user.id, current_jti)


@router.get("/sessions", response_model=list[SessionResponse])
async def get_sessions(
    current_user: CurrentUser,
    current_jti: CurrentSessionJti,
    db: DbSession,
) -> list[SessionResponse]:
    """List active revocable sessions for the authenticated user."""
    return await list_active_sessions(db, current_user.id, current_jti)


@router.delete(
    "/sessions/{session_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    response_model=None,
)
async def delete_session(
    session_id: uuid.UUID,
    current_user: CurrentUser,
    db: DbSession,
) -> None:
    """Revoke one specific session owned by the authenticated user."""
    await revoke_session_by_id(db, current_user.id, session_id)


@router.post("/sessions/revoke-all", response_model=RevokeAllSessionsResponse)
async def revoke_all_user_sessions(
    current_user: CurrentUser,
    db: DbSession,
) -> RevokeAllSessionsResponse:
    """Revoke all active sessions for the authenticated user (including current)."""
    count = await revoke_all_sessions(db, current_user.id)
    return RevokeAllSessionsResponse(revoked_count=count)


@router.post("/change-password", response_model=TokenResponse)
async def post_change_password(
    body: PasswordChangeRequest,
    request: Request,
    current_user: CurrentUser,
    current_jti: CurrentSessionJti,
    db: DbSession,
    redis: RedisClient,
) -> TokenResponse:
    """Reauthenticate, change password, revoke all previous sessions, issue new one.

    A wrong current password answers 403 and leaves the session open.
    """
    await enforce_rate_limit(
        redis,
        action="change_password",
        client_ip=_client_ip(request),
        account_id=str(current_user.id),
    )
    return await change_password(
        db,
        current_user,
        body.current_password,
        body.new_password,
        current_jti=current_jti,
        session_label=_session_label(request),
    )


@router.post(
    "/email-change/request",
    response_model=EmailChangeStartResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
async def post_email_change_request(
    body: EmailChangeStartRequest,
    request: Request,
    current_user: CurrentUser,
    current_jti: CurrentSessionJti,
    db: DbSession,
    redis: RedisClient,
) -> EmailChangeStartResponse:
    """Request a verified email change (closed if no confirmation channel exists)."""
    await enforce_rate_limit(
        redis,
        action="email_change",
        client_ip=_client_ip(request),
        account_id=str(current_user.id),
    )
    notifier = getattr(request.app.state, "email_notifier", None)
    await request_email_change(
        db,
        current_user,
        body.current_password,
        str(body.new_email),
        current_jti=current_jti,
        notifier=notifier,
    )
    return EmailChangeStartResponse(
        message=(
            "Hemos enviado una confirmación al correo nuevo y un aviso a tu "
            "dirección actual. El cambio no se aplicará hasta verificarlo."
        )
    )


@router.post("/email-change/confirm", response_model=UserProfileResponse)
async def post_email_change_confirm(
    body: EmailChangeConfirmRequest,
    request: Request,
    current_user: CurrentUser,
    db: DbSession,
    redis: RedisClient,
) -> UserProfileResponse:
    """Confirm a pending email change with its single-use verification token."""
    await enforce_rate_limit(
        redis,
        action="email_change_confirm",
        client_ip=_client_ip(request),
        account_id=str(current_user.id),
    )
    return await confirm_email_change(db, current_user, body.token)


@router.get("/me", response_model=UserResponse)
async def me(current_user: CurrentUser) -> UserResponse:
    """Return the profile of the currently authenticated user."""
    return UserResponse.model_validate(current_user)


@router.get("/profile", response_model=UserProfileResponse)
async def get_profile(current_user: CurrentUser) -> UserProfileResponse:
    """Return the full profile of the authenticated user."""
    return UserProfileResponse.model_validate(current_user)


@router.patch("/profile", response_model=UserProfileResponse)
async def patch_profile(
    body: UserProfileUpdate,
    current_user: CurrentUser,
    db: DbSession,
    redis: RedisClient,
) -> UserProfileResponse:
    """Update name or currency for the authenticated user."""
    profile = await update_user_profile(db, current_user, body)
    if body.currency is not None:
        await commit_and_invalidate_dashboard(db, redis, current_user.id)
    return profile
