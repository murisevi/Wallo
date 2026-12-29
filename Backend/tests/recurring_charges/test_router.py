"""API tests for recurring charge review endpoints.

Reuses the banking cache fixtures: the real ``get_db`` over a file-based SQLite
database, so that commit ordering is observable, and a simulated Redis that
rejects SCAN.
"""

from __future__ import annotations

import asyncio
import uuid
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient, Response
from sqlalchemy import event

from app.core import cache
from app.dependencies import get_redis
from app.main import app
from app.recurring_charges.models import RecurringCharge
from tests.banking import test_dashboard_cache as shared
from tests.banking.test_dashboard_cache import BankUser, FakeRedis, Sessions

sessions = shared.sessions
redis = shared.redis
bank = shared.bank
user = shared.user
api = shared.api

# A charge as (status, installment total), or None if it does not exist.
ChargeView = tuple[str, int | None] | None
INITIAL: ChargeView = ("possible", None)


async def _add_charge(sessions: Sessions, owner: BankUser) -> uuid.UUID:
    charge = RecurringCharge(
        id=uuid.uuid4(),
        user_id=owner.id,
        merchant_key="NETFLIX",
        display_name="Netflix",
        amount=Decimal("9.99"),
        currency="EUR",
        periodicity="MONTHLY",
        status="possible",
        occurrence_count=3,
        next_predicted_date=date.today() + timedelta(days=15),
        last_seen_date=date.today() - timedelta(days=15),
    )
    async with sessions() as db:
        db.add(charge)
        await db.commit()
    return charge.id


@pytest.fixture
async def charge_id(sessions: Sessions, user: BankUser) -> uuid.UUID:
    return await _add_charge(sessions, user)


async def _dashboard(api: AsyncClient, owner: BankUser) -> ChargeView:
    resp = await api.get("/api/v1/dashboard/", headers=owner.headers)
    assert resp.status_code == 200
    charges = resp.json()["upcoming_charges"]
    assert len(charges) <= 1
    if not charges:
        return None
    return charges[0]["status"], charges[0]["installment_total"]


async def _committed(sessions: Sessions, charge_id: uuid.UUID) -> ChargeView:
    """The stored charge, read through an independent connection."""
    async with sessions() as db:
        charge = await db.get(RecurringCharge, charge_id)
    return charge and (charge.status, charge.installment_total)


async def _run(
    api: AsyncClient, owner: BankUser, charge_id: uuid.UUID, operation: str
) -> Response:
    url, headers = f"/api/v1/recurring-charges/{charge_id}", owner.headers
    if operation == "delete":
        return await api.delete(url, headers=headers)
    body = {"installment_total": 12} if operation == "installment" else None
    return await api.patch(f"{url}/{operation}", json=body, headers=headers)


# stored: the charge in the database. shown: the same charge on the dashboard.
OPERATIONS = pytest.mark.parametrize(
    ("operation", "status_code", "stored", "shown"),
    [
        ("confirm", 200, ("confirmed", None), ("confirmed", None)),
        ("dismiss", 204, ("dismissed", None), None),
        ("installment", 200, ("possible", 12), ("possible", 12)),
        ("delete", 204, None, None),
    ],
)


@OPERATIONS
async def test_dashboard_is_fresh_as_soon_as_the_response_arrives(
    api: AsyncClient,
    sessions: Sessions,
    redis: FakeRedis,
    user: BankUser,
    charge_id: uuid.UUID,
    operation: str,
    status_code: int,
    stored: ChargeView,
    shown: ChargeView,
) -> None:
    other = await shared._create_bank_user(sessions)
    await _add_charge(sessions, other)
    assert await _dashboard(api, user) == INITIAL
    assert await _dashboard(api, other) == INITIAL
    other_entry = redis.store[other.cache_key]
    at_delete: list[ChargeView] = []
    refetched: list[ChargeView] = []

    async def read_committed() -> None:
        at_delete.append(await _committed(sessions, charge_id))

    async def app_with_eager_client(scope: Any, receive: Any, send: Any) -> None:
        async def send_then_refetch(message: Any) -> None:
            await send(message)
            if message["type"] == "http.response.start":
                refetched.append(await _dashboard(api, user))

        await app(scope, receive, send_then_refetch)

    redis.on_delete = read_committed
    transport = ASGITransport(app=app_with_eager_client)
    async with AsyncClient(transport=transport, base_url="http://test") as eager:
        resp = await _run(eager, user, charge_id, operation)

    assert resp.status_code == status_code
    assert at_delete == [stored]  # Committed before the key was deleted.
    assert refetched == [shown]
    assert await _dashboard(api, user) == shown
    assert await _committed(sessions, charge_id) == stored
    assert redis.deleted == [user.cache_key]
    assert redis.store[other.cache_key] == other_entry


@OPERATIONS
async def test_failed_commit_rolls_back_and_keeps_the_cache(
    api: AsyncClient,
    sessions: Sessions,
    redis: FakeRedis,
    user: BankUser,
    charge_id: uuid.UUID,
    operation: str,
    status_code: int,
    stored: ChargeView,
    shown: ChargeView,
) -> None:
    await _dashboard(api, user)

    def fail(_: Any) -> None:
        raise RuntimeError("commit failed")

    event.listen(shared.IsolatedSession, "before_commit", fail)
    try:
        resp = await _run(api, user, charge_id, operation)
    finally:
        event.remove(shared.IsolatedSession, "before_commit", fail)

    assert resp.status_code == 500
    assert await _committed(sessions, charge_id) == INITIAL
    assert redis.deleted == []
    assert user.cache_key in redis.store


@OPERATIONS
async def test_foreign_charge_and_its_owners_cache_are_untouched(
    api: AsyncClient,
    sessions: Sessions,
    redis: FakeRedis,
    user: BankUser,
    charge_id: uuid.UUID,
    operation: str,
    status_code: int,
    stored: ChargeView,
    shown: ChargeView,
) -> None:
    other = await shared._create_bank_user(sessions)
    await _dashboard(api, user)

    resp = await _run(api, other, charge_id, operation)

    # Dismiss and delete are idempotent: they answer 204 without a match.
    assert resp.status_code == (404 if status_code == 200 else 204)
    assert await _committed(sessions, charge_id) == INITIAL
    assert user.cache_key not in redis.deleted
    assert other.cache_key not in redis.deleted
    assert user.cache_key in redis.store


@OPERATIONS
@pytest.mark.parametrize("failure", ["disabled", "error", "hang"])
async def test_redis_failure_does_not_affect_the_mutation(
    api: AsyncClient,
    sessions: Sessions,
    redis: FakeRedis,
    user: BankUser,
    charge_id: uuid.UUID,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    failure: str,
    operation: str,
    status_code: int,
    stored: ChargeView,
    shown: ChargeView,
) -> None:
    async def fail() -> None:
        if failure == "error":
            raise ConnectionError("redis://:not-for-logs@redis:6379 is down")
        await asyncio.Event().wait()

    redis.on_delete = fail
    monkeypatch.setattr(cache, "INVALIDATE_TIMEOUT", 0.05)
    if failure == "disabled":
        monkeypatch.setitem(app.dependency_overrides, get_redis, lambda: None)

    resp = await asyncio.wait_for(_run(api, user, charge_id, operation), timeout=5)

    assert resp.status_code == status_code
    assert await _committed(sessions, charge_id) == stored
    assert ("Redis DEL failed" in caplog.text) == (failure != "disabled")
    assert "not-for-logs" not in caplog.text


# After a failed read nothing is written, so each operation has to fail by itself.
@pytest.mark.parametrize(("method", "name"), [("get", "GET"), ("setex", "SET")])
async def test_dashboard_works_without_leaking_credentials_if_redis_fails(
    method: str,
    name: str,
    api: AsyncClient,
    redis: FakeRedis,
    user: BankUser,
    charge_id: uuid.UUID,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    async def fail(*args: Any) -> None:
        raise ConnectionError("redis://:not-for-logs@redis:6379 is down")

    monkeypatch.setattr(redis, method, fail)

    assert await _dashboard(api, user) == INITIAL

    assert f"Redis {name} failed" in caplog.text
    assert "ConnectionError" in caplog.text
    assert "not-for-logs" not in caplog.text
