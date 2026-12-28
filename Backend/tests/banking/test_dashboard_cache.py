"""The cached dashboard must not outlive a completed banking operation.

These tests run the real ``get_db`` dependency against a file-based SQLite
database. The shared ``:memory:`` engine uses a single connection, so there an
uncommitted change is visible to everyone and commit ordering cannot be tested.
Redis and Enable Banking are always simulated.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncGenerator, Awaitable, Callable
from decimal import Decimal
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from httpx import ASGITransport, AsyncClient, Response
from sqlalchemy import event, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import Session

from app.auth.models import User
from app.auth.service import create_user_session
from app.banking.exceptions import EnableBankingAPIError
from app.banking.models import BankAccount, BankConnection
from app.banking.router import get_eb_client
from app.core import cache
from app.database import Base
from app.dependencies import get_db, get_redis
from app.main import app

OLD_BALANCE = Decimal("100.00")
NEW_BALANCE = Decimal("250.00")

Sessions = async_sessionmaker[AsyncSession]


class IsolatedSession(Session):
    """Own class, so that event listeners do not reach other tests' sessions."""


class FakeRedis:
    """The few commands the cache uses, plus hooks to observe or break DEL."""

    def __init__(self) -> None:
        self.store: dict[str, str] = {}
        self.deleted: list[str] = []
        self.on_delete: Callable[[], Awaitable[None]] | None = None

    async def get(self, key: str) -> str | None:
        return self.store.get(key)

    async def setex(self, key: str, ttl: int, value: str) -> None:
        self.store[key] = value

    async def delete(self, *keys: str) -> int:
        if self.on_delete is not None:
            await self.on_delete()
        self.deleted.extend(keys)
        return sum(self.store.pop(key, None) is not None for key in keys)

    async def scan(self, *args: Any, **kwargs: Any) -> None:
        raise AssertionError("SCAN is not needed to delete a known key")


class BankUser:
    """A user with one connected account."""

    def __init__(self) -> None:
        self.id = uuid.uuid4()
        self.connection_id = uuid.uuid4()
        self.account_uid = f"acc-{self.id}"
        self.cache_key = f"dashboard:{self.id}"
        self.headers: dict[str, str] = {}


@pytest.fixture
async def sessions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> AsyncGenerator[Sessions, None]:
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'wallo.db'}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    maker = async_sessionmaker(
        bind=engine,
        expire_on_commit=False,
        autoflush=False,
        sync_session_class=IsolatedSession,
    )
    # Use the production get_db (commit/rollback included), not the test override.
    monkeypatch.delitem(app.dependency_overrides, get_db, raising=False)
    monkeypatch.setattr("app.dependencies.AsyncSessionLocal", maker)
    yield maker
    await engine.dispose()


@pytest.fixture
def redis(monkeypatch: pytest.MonkeyPatch) -> FakeRedis:
    fake = FakeRedis()
    monkeypatch.setitem(app.dependency_overrides, get_redis, lambda: fake)
    return fake


@pytest.fixture
def bank(monkeypatch: pytest.MonkeyPatch) -> MagicMock:
    mock = MagicMock()
    mock.get_account_balances = AsyncMock(
        return_value=[
            {"balance_type": "ITAV", "amount": NEW_BALANCE, "currency": "EUR"}
        ]
    )
    mock.get_all_transactions = AsyncMock(return_value=[])
    mock.start_authorization = AsyncMock(
        return_value={"url": "https://mock", "authorization_id": "auth-cache"}
    )
    mock.create_session = AsyncMock(
        return_value={
            "session_id": "session-new",
            "accounts": [{"uid": "acc-new", "currency": "EUR"}],
            "aspsp": {"name": "Mock ASPSP", "country": "ES"},
        }
    )
    mock.delete_session = AsyncMock(return_value=None)
    mock.list_aspsps = AsyncMock(return_value=[])
    monkeypatch.setitem(app.dependency_overrides, get_eb_client, lambda: mock)
    return mock


async def _create_bank_user(sessions: Sessions) -> BankUser:
    user = BankUser()
    async with sessions() as db:
        db.add(
            User(
                id=user.id,
                email=f"{user.id}@example.com",
                name="Test",
                hashed_password="unused",  # noqa: S106
            )
        )
        await db.flush()
        token, _session = await create_user_session(db, user.id, label="test")
        user.headers = {"Authorization": f"Bearer {token}"}
        db.add(
            BankConnection(
                id=user.connection_id,
                user_id=user.id,
                bank_name="Mock ASPSP",
                bank_country="ES",
                status="active",
            )
        )
        await db.flush()
        db.add(
            BankAccount(
                connection_id=user.connection_id,
                user_id=user.id,
                external_uid=user.account_uid,
                currency="EUR",
                balance_amount=OLD_BALANCE,
            )
        )
        await db.commit()
    return user


@pytest.fixture
async def user(sessions: Sessions, redis: FakeRedis, bank: MagicMock) -> BankUser:
    return await _create_bank_user(sessions)


@pytest.fixture
async def api() -> AsyncGenerator[AsyncClient, None]:
    # Server errors come back as 500 responses, as a real client sees them.
    transport = ASGITransport(app=app, raise_app_exceptions=False)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        yield client


async def _dashboard_total(api: AsyncClient, user: BankUser) -> Decimal:
    resp = await api.get("/api/v1/dashboard/", headers=user.headers)
    assert resp.status_code == 200
    return Decimal(resp.json()["total_balance"])


async def _stored_total(sessions: Sessions, user: BankUser) -> Decimal:
    """Committed total, read through an independent connection."""
    async with sessions() as db:
        rows = await db.scalars(
            select(BankAccount.balance_amount)
            .join(BankConnection, BankAccount.connection_id == BankConnection.id)
            .where(
                BankAccount.user_id == user.id,
                BankConnection.status != "disconnected",
            )
        )
        return sum((amount or Decimal(0) for amount in rows), Decimal(0))


async def _run(
    api: AsyncClient,
    user: BankUser,
    operation: str,
    *,
    callback_state: str | None = None,
) -> Response:
    if operation == "sync":
        return await api.post("/api/v1/banking/sync", headers=user.headers)
    if operation == "callback":
        state = callback_state
        if state is None:
            init = await api.post(
                "/api/v1/banking/connect",
                json={"bank_name": "Mock ASPSP", "bank_country": "ES"},
                headers=user.headers,
            )
            assert init.status_code == 200
            state = init.json()["state"]
        return await api.post(
            "/api/v1/banking/callback",
            json={"code": "code", "state": state},
            headers=user.headers,
        )
    return await api.delete(
        f"/api/v1/banking/connections/{user.connection_id}", headers=user.headers
    )


OPERATIONS = pytest.mark.parametrize(
    ("operation", "status_code", "expected"),
    [
        ("sync", 204, NEW_BALANCE),
        ("callback", 200, OLD_BALANCE + NEW_BALANCE),
        ("disconnect", 204, Decimal(0)),
    ],
)


@OPERATIONS
async def test_dashboard_is_fresh_after_operation(
    api: AsyncClient,
    sessions: Sessions,
    redis: FakeRedis,
    user: BankUser,
    operation: str,
    status_code: int,
    expected: Decimal,
) -> None:
    other = await _create_bank_user(sessions)
    assert await _dashboard_total(api, user) == OLD_BALANCE
    assert await _dashboard_total(api, other) == OLD_BALANCE
    other_entry = redis.store[other.cache_key]

    resp = await _run(api, user, operation)

    assert resp.status_code == status_code
    assert await _dashboard_total(api, user) == expected
    assert redis.deleted == [user.cache_key]
    assert redis.store[other.cache_key] == other_entry


@OPERATIONS
async def test_change_is_committed_before_the_key_is_deleted(
    api: AsyncClient,
    sessions: Sessions,
    redis: FakeRedis,
    user: BankUser,
    operation: str,
    status_code: int,
    expected: Decimal,
) -> None:
    seen: list[Decimal] = []

    async def read_committed() -> None:
        seen.append(await _stored_total(sessions, user))

    redis.on_delete = read_committed
    await _run(api, user, operation)

    assert seen == [expected]


@OPERATIONS
async def test_client_refetching_on_response_gets_fresh_data(
    api: AsyncClient,
    redis: FakeRedis,
    user: BankUser,
    operation: str,
    status_code: int,
    expected: Decimal,
) -> None:
    """The frontend refetches as soon as the response arrives.

    FastAPI runs the code after ``yield`` in ``get_db`` once the response has
    been sent, so relying on that commit would let the refetch cache old data.
    """
    await _dashboard_total(api, user)
    callback_state: str | None = None
    if operation == "callback":
        init = await api.post(
            "/api/v1/banking/connect",
            json={"bank_name": "Mock ASPSP", "bank_country": "ES"},
            headers=user.headers,
        )
        assert init.status_code == 200
        callback_state = init.json()["state"]
    refetched: list[Decimal] = []

    async def app_with_eager_client(scope: Any, receive: Any, send: Any) -> None:
        async def send_then_refetch(message: Any) -> None:
            await send(message)
            if message["type"] == "http.response.start":
                refetched.append(await _dashboard_total(api, user))

        await app(scope, receive, send_then_refetch)

    transport = ASGITransport(app=app_with_eager_client)
    async with AsyncClient(transport=transport, base_url="http://test") as eager:
        resp = await _run(eager, user, operation, callback_state=callback_state)

    assert resp.status_code == status_code
    assert refetched == [expected]
    assert await _dashboard_total(api, user) == expected


@OPERATIONS
async def test_failed_commit_rolls_back_and_keeps_the_cache(
    api: AsyncClient,
    sessions: Sessions,
    redis: FakeRedis,
    user: BankUser,
    operation: str,
    status_code: int,
    expected: Decimal,
) -> None:
    await _dashboard_total(api, user)
    callback_state: str | None = None
    if operation == "callback":
        init = await api.post(
            "/api/v1/banking/connect",
            json={"bank_name": "Mock ASPSP", "bank_country": "ES"},
            headers=user.headers,
        )
        assert init.status_code == 200
        callback_state = init.json()["state"]

    def fail(_: Any) -> None:
        raise RuntimeError("commit failed")

    event.listen(IsolatedSession, "before_commit", fail)
    try:
        resp = await _run(api, user, operation, callback_state=callback_state)
    finally:
        event.remove(IsolatedSession, "before_commit", fail)

    assert resp.status_code == 500
    assert await _stored_total(sessions, user) == OLD_BALANCE
    assert redis.deleted == []
    assert user.cache_key in redis.store


async def test_bank_error_on_callback_keeps_the_cache(
    api: AsyncClient,
    sessions: Sessions,
    redis: FakeRedis,
    bank: MagicMock,
    user: BankUser,
) -> None:
    await _dashboard_total(api, user)
    bank.create_session.side_effect = EnableBankingAPIError(400, "invalid code")

    resp = await _run(api, user, "callback")

    assert resp.status_code == 502
    assert await _stored_total(sessions, user) == OLD_BALANCE
    assert redis.deleted == []


async def test_disconnecting_a_foreign_connection_touches_no_cache(
    api: AsyncClient, sessions: Sessions, redis: FakeRedis, user: BankUser
) -> None:
    other = await _create_bank_user(sessions)

    resp = await api.delete(
        f"/api/v1/banking/connections/{other.connection_id}", headers=user.headers
    )

    assert resp.status_code == 404
    assert await _stored_total(sessions, other) == OLD_BALANCE
    assert redis.deleted == []


@OPERATIONS
@pytest.mark.parametrize("failure", ["disabled", "error", "hang"])
async def test_redis_failure_does_not_affect_the_operation(
    api: AsyncClient,
    sessions: Sessions,
    redis: FakeRedis,
    user: BankUser,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    failure: str,
    operation: str,
    status_code: int,
    expected: Decimal,
) -> None:
    async def fail() -> None:
        if failure == "error":
            raise ConnectionError("redis://:not-for-logs@redis:6379 is down")
        await asyncio.Event().wait()

    redis.on_delete = fail
    monkeypatch.setattr(cache, "INVALIDATE_TIMEOUT", 0.05)
    if failure == "disabled":
        monkeypatch.setitem(app.dependency_overrides, get_redis, lambda: None)

    resp = await asyncio.wait_for(_run(api, user, operation), timeout=5)

    assert resp.status_code == status_code
    assert await _stored_total(sessions, user) == expected
    assert ("Redis DEL failed" in caplog.text) == (failure != "disabled")
    assert "not-for-logs" not in caplog.text
