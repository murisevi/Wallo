"""Auth domain service — passwords, JWT sessions, revocation, and verified identity."""

from __future__ import annotations

import asyncio
import hashlib
import logging
import secrets
import uuid
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta, timezone
from typing import Any

import bcrypt
import jwt
from fastapi import HTTPException, status
from jwt import InvalidTokenError
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.models import EmailChangeRequest, User, UserSession
from app.auth.passwords import MAX_PASSWORD_UTF8_BYTES, validate_new_password
from app.auth.schemas import (
    SessionResponse,
    TokenResponse,
    UserCreate,
    UserProfileResponse,
    UserProfileUpdate,
    UserResponse,
)
from app.config import SessionSecretError, settings
from app.core.logging_utils import opaque_ref

logger = logging.getLogger(__name__)

# Pre-computed dummy hash to equalize timing when authenticating unknown emails.
_DUMMY_BCRYPT_HASH = bcrypt.hashpw(
    b"wallo-constant-time-dummy-secret", bcrypt.gensalt(rounds=12)
).decode()

EMAIL_CHANGE_TTL = timedelta(minutes=30)

EmailNotifier = Callable[[str, str, str, str], Awaitable[None]]


def _as_aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def _hash_token(raw: str) -> str:
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _sanitize_label(user_agent: str | None) -> str | None:
    if not user_agent:
        return None
    cleaned = " ".join(user_agent.split())
    return cleaned[:120] or None


# bcrypt is slow on purpose. It releases the GIL, so from a worker thread it does not
# stop the requests of everyone else: await these through ``asyncio.to_thread``.


def hash_password(password: str) -> str:
    encoded = password.encode("utf-8")
    if len(encoded) > MAX_PASSWORD_UTF8_BYTES:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=(
                f"La contraseña supera el máximo de {MAX_PASSWORD_UTF8_BYTES} bytes "
                "en UTF-8."
            ),
        )
    return bcrypt.hashpw(encoded, bcrypt.gensalt()).decode()


def verify_password(plain_password: str, hashed_password: str) -> bool:
    encoded = plain_password.encode("utf-8")
    if len(encoded) > MAX_PASSWORD_UTF8_BYTES or b"\x00" in encoded:
        # Run dummy verify so timing stays consistent without raising bcrypt ValueError.
        bcrypt.checkpw(b"oversized-password-rejected", hashed_password.encode("utf-8"))
        return False
    return bcrypt.checkpw(encoded, hashed_password.encode("utf-8"))


def _encode_access_token(
    data: dict[str, Any], *, expires_at: datetime | None = None
) -> str:
    secret = settings.require_valid_session_secret()
    now = datetime.now(timezone.utc)
    expire = expires_at or (
        now + timedelta(minutes=settings.access_token_expire_minutes)
    )
    to_encode: dict[str, Any] = data.copy()
    to_encode.setdefault("jti", uuid.uuid4().hex)
    to_encode["iat"] = now
    to_encode["exp"] = expire
    to_encode["iss"] = settings.jwt_issuer
    to_encode["aud"] = settings.jwt_audience
    to_encode["typ"] = "access"
    return str(
        jwt.encode(
            to_encode,
            secret,
            algorithm=settings.jwt_algorithm,
        )
    )


def create_access_token(
    data: dict[str, Any], *, expires_at: datetime | None = None
) -> str:
    return _encode_access_token(data, expires_at=expires_at)


def decode_access_token(token: str) -> dict[str, Any]:
    try:
        secret = settings.require_valid_session_secret()
    except SessionSecretError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Authentication service is misconfigured",
        ) from exc

    try:
        payload: dict[str, Any] = jwt.decode(
            token,
            secret,
            algorithms=[settings.jwt_algorithm],
            audience=settings.jwt_audience,
            issuer=settings.jwt_issuer,
            options={"require": ["exp", "iat", "sub", "typ", "aud", "iss", "jti"]},
        )
    except InvalidTokenError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired token",
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc

    if payload.get("typ") != "access":
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired token",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return payload


async def _lock_password_hash(db: AsyncSession, user_id: uuid.UUID) -> str | None:
    """Current hash, while the other logins and password changes wait for the commit.

    bcrypt is slow enough for the password to change in the meantime, so what it
    verified only counts if the hash is still the same. ``key_share`` (FOR NO KEY
    UPDATE) does not block the rows that refer to the user.
    """
    return await db.scalar(
        select(User.hashed_password)
        .where(User.id == user_id)
        .with_for_update(key_share=True)
    )


def _wrong_current_password() -> HTTPException:
    # Not 401: the session is still valid, and clients close it when they get one.
    return HTTPException(
        status_code=status.HTTP_403_FORBIDDEN,
        detail="La contraseña actual no es correcta.",
    )


async def _verify_current_password(user: User, password: str) -> str:
    """Return the hash that the password matches, for ``_lock_verified``."""
    verified_hash = user.hashed_password
    if not await asyncio.to_thread(verify_password, password, verified_hash):
        raise _wrong_current_password()
    return verified_hash


async def _lock_verified(
    db: AsyncSession, user_id: uuid.UUID, verified_hash: str, current_jti: str
) -> None:
    """Lock the credentials and check that neither they nor the session changed."""
    current_hash = await _lock_password_hash(db, user_id)
    active_session = await db.scalar(
        select(UserSession.id).where(
            UserSession.user_id == user_id,
            UserSession.jti == current_jti,
            UserSession.revoked_at.is_(None),
            UserSession.expires_at > datetime.now(timezone.utc),
        )
    )
    if active_session is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or revoked session",
            headers={"WWW-Authenticate": "Bearer"},
        )
    if current_hash != verified_hash:
        raise _wrong_current_password()


async def create_user_session(
    db: AsyncSession,
    user_id: uuid.UUID,
    *,
    label: str | None = None,
) -> tuple[str, UserSession]:
    """Persist a revocable session record and return its signed access token."""
    now = datetime.now(timezone.utc)
    expires_at = now + timedelta(minutes=settings.access_token_expire_minutes)
    jti = uuid.uuid4().hex
    session = UserSession(
        user_id=user_id,
        jti=jti,
        label=_sanitize_label(label),
        expires_at=expires_at,
    )
    db.add(session)
    await db.flush()
    token = _encode_access_token(
        {"sub": str(user_id), "jti": jti}, expires_at=expires_at
    )
    return token, session


async def register_user(db: AsyncSession, user_data: UserCreate) -> User:
    if settings.enforce_password_policy:
        validate_new_password(
            user_data.password, email=user_data.email, name=user_data.name
        )

    result = await db.execute(select(User).where(User.email == user_data.email))
    if result.scalar_one_or_none() is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Email already registered",
        )

    user = User(
        email=user_data.email,
        name=user_data.name,
        hashed_password=await asyncio.to_thread(hash_password, user_data.password),
    )
    db.add(user)
    try:
        await db.flush()
    except IntegrityError as exc:  # Registered by another request meanwhile
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Email already registered",
        ) from exc
    await db.refresh(user)
    return user


async def authenticate_user(
    db: AsyncSession,
    email: str,
    password: str,
    *,
    session_label: str | None = None,
) -> TokenResponse:
    result = await db.execute(select(User).where(User.email == email))
    user = result.scalar_one_or_none()

    # Always run bcrypt verification to minimize user-existence timing differences.
    stored_hash = user.hashed_password if user is not None else _DUMMY_BCRYPT_HASH
    valid = await asyncio.to_thread(verify_password, password, stored_hash)

    if (
        user is None
        or not valid
        # The password may have been changed while bcrypt was running.
        or await _lock_password_hash(db, user.id) != stored_hash
    ):
        logger.info("auth_login_failed ref=%s", opaque_ref(email.casefold()))
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid email or password",
        )

    token, _session = await create_user_session(db, user.id, label=session_label)
    logger.info("auth_login_ok ref=%s", opaque_ref(user.id))
    return TokenResponse(
        access_token=token,
        user=UserResponse.model_validate(user),
    )


async def list_active_sessions(
    db: AsyncSession, user_id: uuid.UUID, current_jti: str
) -> list[SessionResponse]:
    now = datetime.now(timezone.utc)
    rows = (
        await db.scalars(
            select(UserSession)
            .where(
                UserSession.user_id == user_id,
                UserSession.revoked_at.is_(None),
                UserSession.expires_at > now,
            )
            .order_by(UserSession.created_at.desc())
        )
    ).all()
    return [
        SessionResponse(
            id=row.id,
            label=row.label,
            created_at=row.created_at,
            expires_at=row.expires_at,
            is_current=row.jti == current_jti,
        )
        for row in rows
    ]


async def revoke_current_session(
    db: AsyncSession, user_id: uuid.UUID, current_jti: str
) -> None:
    now = datetime.now(timezone.utc)
    await db.execute(
        update(UserSession)
        .where(
            UserSession.user_id == user_id,
            UserSession.jti == current_jti,
            UserSession.revoked_at.is_(None),
        )
        .values(revoked_at=now)
    )
    await db.flush()


async def revoke_session_by_id(
    db: AsyncSession, user_id: uuid.UUID, session_id: uuid.UUID
) -> None:
    now = datetime.now(timezone.utc)
    res = await db.execute(
        update(UserSession)
        .where(
            UserSession.id == session_id,
            UserSession.user_id == user_id,
            UserSession.revoked_at.is_(None),
        )
        .values(revoked_at=now)
    )
    if res.rowcount != 1:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Sesión no encontrada.",
        )
    await db.flush()


async def revoke_all_sessions(
    db: AsyncSession,
    user_id: uuid.UUID,
    *,
    except_jti: str | None = None,
) -> int:
    # Serialize with authenticate_user so an in-flight login cannot commit a fresh
    # session right after global revocation misses it under READ COMMITTED.
    await _lock_password_hash(db, user_id)
    now = datetime.now(timezone.utc)
    stmt = update(UserSession).where(
        UserSession.user_id == user_id,
        UserSession.revoked_at.is_(None),
    )
    if except_jti is not None:
        stmt = stmt.where(UserSession.jti != except_jti)
    res = await db.execute(stmt.values(revoked_at=now))
    await db.flush()
    return int(res.rowcount or 0)


async def change_password(
    db: AsyncSession,
    user: User,
    current_password: str,
    new_password: str,
    *,
    current_jti: str,
    session_label: str | None = None,
) -> TokenResponse:
    """Reauthenticate, enforce T3.6 policy, rotate password, revoke prior sessions."""
    verified_hash = await _verify_current_password(user, current_password)
    validate_new_password(new_password, email=user.email, name=user.name)
    new_hash = await asyncio.to_thread(hash_password, new_password)

    # Of two simultaneous changes, the second one finds its session already revoked.
    await _lock_verified(db, user.id, verified_hash, current_jti)
    user.hashed_password = new_hash
    await db.flush()

    # Invalidate every previous session across all tabs/devices, then issue a fresh one.
    await revoke_all_sessions(db, user.id)
    token, _session = await create_user_session(db, user.id, label=session_label)
    logger.info("auth_password_changed ref=%s", opaque_ref(user.id))
    return TokenResponse(
        access_token=token,
        user=UserResponse.model_validate(user),
    )


async def update_user_profile(
    db: AsyncSession, user: User, data: UserProfileUpdate
) -> UserProfileResponse:
    if data.email is not None and data.email != user.email:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                "El cambio de correo requiere reautenticación y verificación "
                "mediante el flujo específico."
            ),
        )

    if data.full_name is not None:
        user.name = data.full_name

    if data.currency is not None:
        user.currency = data.currency

    await db.flush()
    return UserProfileResponse.model_validate(user)


async def request_email_change(
    db: AsyncSession,
    user: User,
    current_password: str,
    new_email: str,
    *,
    current_jti: str,
    notifier: EmailNotifier | None = None,
) -> None:
    """Start verified email change; kept closed if no verification channel exists."""
    if not settings.email_verification_enabled or notifier is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=(
                "El cambio de correo está desactivado hasta configurar un canal "
                "de verificación."
            ),
        )

    verified_hash = await _verify_current_password(user, current_password)
    await _lock_verified(db, user.id, verified_hash, current_jti)

    normalized_new = new_email.strip().lower()
    if normalized_new == user.email.lower():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="El nuevo correo coincide con el actual.",
        )

    # Invalidate prior pending email change requests for this user.
    now = datetime.now(timezone.utc)
    await db.execute(
        update(EmailChangeRequest)
        .where(
            EmailChangeRequest.user_id == user.id,
            EmailChangeRequest.consumed_at.is_(None),
        )
        .values(consumed_at=now)
    )

    raw_token = secrets.token_urlsafe(32)
    req = EmailChangeRequest(
        user_id=user.id,
        new_email=normalized_new,
        token_hash=_hash_token(raw_token),
        expires_at=now + EMAIL_CHANGE_TTL,
    )
    db.add(req)
    await db.flush()

    # Keep old email active until confirmation; notify old address and verify new one.
    await notifier(user.email, normalized_new, raw_token, str(req.id))
    logger.info("auth_email_change_requested ref=%s", opaque_ref(user.id))


async def confirm_email_change(
    db: AsyncSession, user: User, token: str
) -> UserProfileResponse:
    now = datetime.now(timezone.utc)
    token_hash = _hash_token(token.strip())

    # Fetch pending request first to validate ownership and uniqueness cleanly.
    pending = (
        await db.execute(
            select(EmailChangeRequest)
            .where(
                EmailChangeRequest.user_id == user.id,
                EmailChangeRequest.token_hash == token_hash,
                EmailChangeRequest.consumed_at.is_(None),
                EmailChangeRequest.expires_at > now,
            )
            .with_for_update()
        )
    ).scalar_one_or_none()
    if pending is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Enlace de verificación inválido o caducado.",
        )

    conflict = await db.scalar(
        select(User.id).where(User.email == pending.new_email, User.id != user.id)
    )
    if conflict is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="El correo indicado no está disponible.",
        )

    pending.consumed_at = now
    user.email = pending.new_email
    await db.flush()
    logger.info("auth_email_change_confirmed ref=%s", opaque_ref(user.id))
    return UserProfileResponse.model_validate(user)
