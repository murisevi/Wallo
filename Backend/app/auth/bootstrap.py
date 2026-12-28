"""T2.7 — Atomic one-time owner bootstrap when public registration is closed.

Guarantees:
- Only ONE owner initialization can ever succeed, even under concurrent requests.
- Existing installations with users are treated as already initialized.
- Deleting the last user NEVER resets ``initialized`` or reopens registration.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import secrets
from datetime import datetime, timedelta, timezone

from fastapi import HTTPException, status
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.models import AppBootstrapState, User
from app.auth.passwords import validate_new_password
from app.auth.schemas import UserCreate
from app.auth.service import hash_password
from app.config import settings


def _hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _as_aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


async def ensure_bootstrap_row(db: AsyncSession) -> AppBootstrapState:
    """Ensure singleton row id=1 exists and reflects pre-existing users."""
    row = await db.get(AppBootstrapState, 1)
    if row is None:
        has_users = (await db.scalar(select(User.id).limit(1))) is not None
        row = AppBootstrapState(
            id=1,
            initialized=has_users,
            initialized_at=datetime.now(timezone.utc) if has_users else None,
        )
        try:
            async with db.begin_nested():
                # Inside: begin_nested() flushes first, and an error there would abort
                # the whole transaction instead of the savepoint.
                db.add(row)
                await db.flush()
        except IntegrityError:
            row = await db.get(AppBootstrapState, 1)
            assert row is not None  # noqa: S101
    elif not row.initialized:
        has_users = (await db.scalar(select(User.id).limit(1))) is not None
        if has_users:
            row.initialized = True
            row.initialized_at = datetime.now(timezone.utc)
            row.bootstrap_token_hash = None
            row.bootstrap_token_expires_at = None
            await db.flush()
    return row


async def mark_initialized(db: AsyncSession) -> None:
    row = await ensure_bootstrap_row(db)
    if not row.initialized:
        row.initialized = True
        row.initialized_at = datetime.now(timezone.utc)
        row.bootstrap_token_hash = None
        row.bootstrap_token_expires_at = None
        await db.flush()


async def issue_bootstrap_token(db: AsyncSession, *, ttl_minutes: int = 15) -> str:
    """Issue a single-use local owner bootstrap token on an uninitialized DB."""
    await ensure_bootstrap_row(db)
    locked = (
        await db.execute(
            select(AppBootstrapState).where(AppBootstrapState.id == 1).with_for_update()
        )
    ).scalar_one()

    has_users = (await db.scalar(select(User.id).limit(1))) is not None
    if locked.initialized or has_users:
        if not locked.initialized and has_users:
            locked.initialized = True
            locked.initialized_at = datetime.now(timezone.utc)
            await db.flush()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="La instalación ya está inicializada.",
        )

    raw_token = secrets.token_urlsafe(32)
    locked.bootstrap_token_hash = _hash_token(raw_token)
    locked.bootstrap_token_expires_at = datetime.now(timezone.utc) + timedelta(
        minutes=ttl_minutes
    )
    await db.flush()
    return raw_token


async def complete_bootstrap(
    db: AsyncSession,
    *,
    token: str,
    user_data: UserCreate,
) -> User:
    """Atomically consume the single-use bootstrap token and create the first owner."""
    if not token or not token.strip():
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Inicialización no autorizada.",
        )

    if settings.enforce_password_policy:
        validate_new_password(
            user_data.password, email=user_data.email, name=user_data.name
        )

    await ensure_bootstrap_row(db)
    now = datetime.now(timezone.utc)
    token_hash = _hash_token(token.strip())

    # Atomic conditional UPDATE under row lock: guarantees at most ONE caller wins.
    stmt = (
        update(AppBootstrapState)
        .where(
            AppBootstrapState.id == 1,
            AppBootstrapState.initialized.is_(False),
            AppBootstrapState.bootstrap_token_hash == token_hash,
            AppBootstrapState.bootstrap_token_expires_at.is_not(None),
            AppBootstrapState.bootstrap_token_expires_at > now,
        )
        .values(
            initialized=True,
            initialized_at=now,
            bootstrap_token_hash=None,
            bootstrap_token_expires_at=None,
        )
    )
    res = await db.execute(stmt)
    if res.rowcount != 1:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Inicialización no autorizada o ya completada.",
        )

    # Double-check zero users inside the same transaction.
    if (await db.scalar(select(User.id).limit(1))) is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="La instalación ya está inicializada.",
        )

    hashed = await asyncio.to_thread(hash_password, user_data.password)
    user = User(
        email=user_data.email,
        name=user_data.name,
        hashed_password=hashed,
    )
    db.add(user)
    await db.flush()
    await db.refresh(user)
    return user


async def _cli_main(args: argparse.Namespace) -> int:
    from app.database import AsyncSessionLocal, engine

    try:
        async with AsyncSessionLocal() as db:
            token = await issue_bootstrap_token(db, ttl_minutes=args.ttl_minutes)
            await db.commit()
            print(token)
            return 0
    finally:
        await engine.dispose()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="Emitir token local de un solo uso para el alta inicial (T2.7)."
    )
    parser.add_argument("--ttl-minutes", type=int, default=15)
    raise SystemExit(asyncio.run(_cli_main(parser.parse_args())))
