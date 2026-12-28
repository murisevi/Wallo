"""T3.6 — Passwords that change while bcrypt is still checking the previous one."""

from __future__ import annotations

import asyncio
import threading
import uuid
from collections.abc import Awaitable, Callable

import pytest
from fastapi import HTTPException
from httpx import AsyncClient, Response
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.auth import service
from app.auth.models import User, UserSession
from tests.conftest import TestSessionLocal
from tests.servers import isolated_postgres

EMAIL = "race@example.com"
OLD = "Tranquilidad-Verde-9482!"
NEW = "Montaña-Azul-Segura-7319!"
OTHER = "Riachuelo-Gris-Sereno-5526!"

Sessions = async_sessionmaker[AsyncSession]


async def _seed(sessions: Sessions) -> tuple[uuid.UUID, str, str]:
    """A user with one session. Returns the user, its token and the jti."""
    async with sessions() as db:
        user = User(
            email=EMAIL, name="Race", hashed_password=service.hash_password(OLD)
        )
        db.add(user)
        await db.flush()
        token, session = await service.create_user_session(db, user.id)
        await db.commit()
        return user.id, token, session.jti


async def _active_sessions(sessions: Sessions) -> int:
    async with sessions() as db:
        count = await db.scalar(
            select(func.count())
            .select_from(UserSession)
            .where(UserSession.revoked_at.is_(None))
        )
        return count or 0


async def _password_is(sessions: Sessions, password: str) -> bool:
    async with sessions() as db:
        stored = await db.scalar(select(User.hashed_password))
    assert stored is not None
    return service.verify_password(password, stored)


def _change(client: AsyncClient, token: str, new: str) -> Awaitable[Response]:
    return client.post(
        "/api/v1/auth/change-password",
        json={"current_password": OLD, "new_password": new},
        headers={"Authorization": f"Bearer {token}"},
    )


def _run_after_the_check(
    monkeypatch: pytest.MonkeyPatch, interruption: Callable[[], Awaitable[None]]
) -> None:
    """Run it when bcrypt has accepted the password but nobody has used the answer."""
    original = service.verify_password
    loop = asyncio.get_running_loop()

    def verify_and_wait(password: str, hashed: str) -> bool:
        monkeypatch.setattr(service, "verify_password", original)
        valid = original(password, hashed)

        async def interrupt() -> None:
            await interruption()

        asyncio.run_coroutine_threadsafe(interrupt(), loop).result(timeout=30)
        return valid

    monkeypatch.setattr(service, "verify_password", verify_and_wait)


async def test_login_suspended_during_a_password_change_opens_no_session(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, token, _ = await _seed(TestSessionLocal)
    changes: list[Response] = []

    async def change() -> None:
        changes.append(await _change(client, token, NEW))

    _run_after_the_check(monkeypatch, change)
    late = await client.post(
        "/api/v1/auth/login", json={"email": EMAIL, "password": OLD}
    )

    assert changes[0].status_code == 200
    assert late.status_code == 401
    assert late.json() == {"detail": "Invalid email or password"}
    # Only the one that the change of password opened.
    assert await _active_sessions(TestSessionLocal) == 1
    login = await client.post(
        "/api/v1/auth/login", json={"email": EMAIL, "password": NEW}
    )
    assert login.status_code == 200


async def test_second_of_two_password_changes_is_rejected(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, token, _ = await _seed(TestSessionLocal)
    changes: list[Response] = []

    async def change() -> None:
        changes.append(await _change(client, token, NEW))

    _run_after_the_check(monkeypatch, change)
    late = await _change(client, token, OTHER)

    assert changes[0].status_code == 200
    # The first one closed the session of both.
    assert late.status_code == 401
    assert await _password_is(TestSessionLocal, NEW)
    assert await _active_sessions(TestSessionLocal) == 1


async def test_password_change_whose_session_is_closed_meanwhile_is_rejected(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, token, _ = await _seed(TestSessionLocal)

    async def log_out() -> None:
        response = await client.post(
            "/api/v1/auth/logout", headers={"Authorization": f"Bearer {token}"}
        )
        assert response.status_code == 204

    _run_after_the_check(monkeypatch, log_out)
    late = await _change(client, token, NEW)

    assert late.status_code == 401
    assert await _password_is(TestSessionLocal, OLD)
    assert await _active_sessions(TestSessionLocal) == 0


async def test_postgres_login_waits_for_the_password_change() -> None:
    """SQLite ignores the locks, so only PostgreSQL shows that they work."""
    async with isolated_postgres() as sessions:
        user_id, _, jti = await _seed(sessions)
        async with sessions() as changing, sessions() as logging_in:
            user = await changing.get_one(User, user_id)
            await service.change_password(changing, user, OLD, NEW, current_jti=jti)

            # The change is not committed: the login still reads the old password.
            login = asyncio.create_task(
                service.authenticate_user(logging_in, EMAIL, OLD)
            )
            _, waiting = await asyncio.wait({login}, timeout=3)
            assert waiting, "The login did not wait for the change of password"
            await changing.commit()

            with pytest.raises(HTTPException) as error:
                await login
            assert error.value.status_code == 401

        assert await _active_sessions(sessions) == 1


async def test_postgres_accepts_one_of_two_simultaneous_password_changes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    original = service.verify_password
    both_checked = threading.Barrier(2, timeout=30)

    def verify_together(password: str, hashed: str) -> bool:
        valid = original(password, hashed)
        both_checked.wait()
        return valid

    async with isolated_postgres() as sessions:
        user_id, _, jti = await _seed(sessions)

        async def change(new: str) -> int:
            async with sessions() as db:
                user = await db.get_one(User, user_id)
                try:
                    await service.change_password(db, user, OLD, new, current_jti=jti)
                    await db.commit()
                except HTTPException as error:
                    await db.rollback()
                    return error.status_code
                return 200

        with monkeypatch.context() as patch:
            patch.setattr(service, "verify_password", verify_together)
            outcomes = await asyncio.gather(change(NEW), change(OTHER))

        assert sorted(outcomes) == [200, 401]
        assert await _password_is(sessions, NEW if outcomes[0] == 200 else OTHER)
        assert await _active_sessions(sessions) == 1


async def test_postgres_revoke_all_waits_for_concurrent_login() -> None:
    """Global revocation locks the user row so an uncommitted login cannot survive."""
    async with isolated_postgres() as sessions:
        user_id, _, _ = await _seed(sessions)
        async with sessions() as logging_in, sessions() as revoking:
            # Login acquires the user row lock and inserts a new session, uncommitted.
            await service.authenticate_user(logging_in, EMAIL, OLD)

            revoke_task = asyncio.create_task(
                service.revoke_all_sessions(revoking, user_id)
            )
            _, waiting = await asyncio.wait({revoke_task}, timeout=1.5)
            assert waiting, "revoke_all_sessions did not wait for the concurrent login"

            await logging_in.commit()
            revoked_count = await revoke_task
            await revoking.commit()

            assert revoked_count == 2
        assert await _active_sessions(sessions) == 0
