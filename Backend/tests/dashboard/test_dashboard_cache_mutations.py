"""Regression tests for dashboard cache invalidation across profile, transaction,
and category mutation endpoints, plus Redis lifespan failure cleanup.
"""

from __future__ import annotations

import logging
import sys
import types
import uuid
from collections.abc import AsyncGenerator
from datetime import date
from decimal import Decimal
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from app.banking.models import BankAccount, BankConnection
from app.categories.models import Category
from app.dependencies import get_db, get_redis
from app.main import app, lifespan
from app.transactions.models import Transaction
from tests.banking import test_dashboard_cache as shared
from tests.banking.test_dashboard_cache import BankUser, FakeRedis, Sessions

sessions = shared.sessions


@pytest.fixture
def redis() -> FakeRedis:
    return FakeRedis()


@pytest.fixture
async def api(
    sessions: Sessions, redis: FakeRedis, monkeypatch: pytest.MonkeyPatch
) -> AsyncGenerator[AsyncClient, None]:
    async def override_db() -> AsyncGenerator[shared.IsolatedSession, None]:
        async with sessions() as session:
            try:
                yield session
                await session.commit()
            except Exception:
                await session.rollback()
                raise

    monkeypatch.setitem(app.dependency_overrides, get_db, override_db)
    monkeypatch.setitem(app.dependency_overrides, get_redis, lambda: redis)

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:
        yield client


@pytest.fixture
async def user(sessions: Sessions) -> BankUser:
    return await shared._create_bank_user(sessions)


async def _seed_transaction_and_categories(
    sessions: Sessions, user: BankUser
) -> tuple[uuid.UUID, uuid.UUID, uuid.UUID]:
    async with sessions() as db:
        conn = BankConnection(
            user_id=user.id,
            bank_name="Test Bank",
            bank_country="ES",
            status="active",
        )
        db.add(conn)
        await db.flush()

        account = BankAccount(
            connection_id=conn.id,
            user_id=user.id,
            external_uid=f"acc-{uuid.uuid4()}",
            iban="ES1234567890123456789012",
            name="Cuenta",
            currency="EUR",
            balance_amount=Decimal("500.00"),
        )
        cat_a = Category(
            user_id=user.id,
            name=f"Food-{uuid.uuid4().hex[:6]}",
            icon="utensils",
            color="#10b981",
            type="expense",
        )
        cat_b = Category(
            user_id=user.id,
            name=f"Transport-{uuid.uuid4().hex[:6]}",
            icon="car",
            color="#3b82f6",
            type="expense",
        )
        db.add_all([account, cat_a, cat_b])
        await db.flush()

        txn = Transaction(
            account_id=account.id,
            user_id=user.id,
            entry_reference=f"ref-{uuid.uuid4()}",
            amount=Decimal("-15.00"),
            currency="EUR",
            date=date(2026, 3, 15),
            description="MERCADONA MADRID",
            credit_debit_indicator="DBIT",
            category_id=cat_a.id,
            suggested_category_id=cat_b.id,
            status="BOOK",
        )
        db.add(txn)
        await db.commit()
        return txn.id, cat_a.id, cat_b.id


async def _warm_dashboard(api: AsyncClient, user: BankUser) -> dict[str, Any]:
    resp = await api.get("/api/v1/dashboard/", headers=user.headers)
    assert resp.status_code == 200
    return resp.json()


async def test_profile_currency_change_commits_before_invalidating_dashboard(
    api: AsyncClient, sessions: Sessions, redis: FakeRedis, user: BankUser
) -> None:
    await _seed_transaction_and_categories(sessions, user)
    before = await _warm_dashboard(api, user)
    assert before["currency"] == "EUR"
    assert user.cache_key in redis.store

    # Name-only update does not affect dashboard data and leaves cache alone.
    resp_name = await api.patch(
        "/api/v1/auth/profile",
        headers=user.headers,
        json={"name": "New Name"},
    )
    assert resp_name.status_code == 200
    assert redis.deleted == []

    # Currency update commits before deleting dashboard:{user_id}.
    seen_currency: list[str] = []

    async def check_committed() -> None:
        async with sessions() as reader:
            from app.auth.models import User

            val = (
                await reader.execute(select(User.currency).where(User.id == user.id))
            ).scalar_one()
            seen_currency.append(val)

    redis.on_delete = check_committed
    resp_curr = await api.patch(
        "/api/v1/auth/profile",
        headers=user.headers,
        json={"currency": "USD"},
    )
    assert resp_curr.status_code == 200
    assert seen_currency == ["USD"]
    assert redis.deleted == [user.cache_key]

    after = await _warm_dashboard(api, user)
    assert after["currency"] == "USD"


async def test_patch_transaction_category_invalidates_dashboard_after_commit(
    api: AsyncClient, sessions: Sessions, redis: FakeRedis, user: BankUser
) -> None:
    txn_id, _cat_a, cat_b = await _seed_transaction_and_categories(sessions, user)
    await _warm_dashboard(api, user)

    seen_category: list[uuid.UUID | None] = []

    async def check_committed() -> None:
        async with sessions() as reader:
            val = (
                await reader.execute(
                    select(Transaction.category_id).where(Transaction.id == txn_id)
                )
            ).scalar_one()
            seen_category.append(val)

    redis.on_delete = check_committed
    resp = await api.patch(
        f"/api/v1/transactions/{txn_id}",
        headers=user.headers,
        json={"category_id": str(cat_b)},
    )
    assert resp.status_code == 200
    assert seen_category == [cat_b]
    assert redis.deleted == [user.cache_key]

    after = await _warm_dashboard(api, user)
    assert after["recent_transactions"][0]["category_id"] == str(cat_b)


async def test_category_mutation_endpoints_invalidate_dashboard(
    api: AsyncClient, sessions: Sessions, redis: FakeRedis, user: BankUser
) -> None:
    txn_id, _cat_a, cat_b = await _seed_transaction_and_categories(sessions, user)

    # 1. PATCH /categories/transactions/{id}/category
    await _warm_dashboard(api, user)
    r1 = await api.patch(
        f"/api/v1/categories/transactions/{txn_id}/category",
        headers=user.headers,
        json={"category_id": str(cat_b)},
    )
    assert r1.status_code == 200
    assert user.cache_key in redis.deleted

    # 2. POST /categories/suggestions/accept
    redis.deleted.clear()
    await _warm_dashboard(api, user)
    r2 = await api.post(
        "/api/v1/categories/suggestions/accept",
        headers=user.headers,
        json={"transaction_ids": [str(txn_id)]},
    )
    assert r2.status_code == 200
    assert user.cache_key in redis.deleted

    # 3. POST /categories/recategorize
    redis.deleted.clear()
    await _warm_dashboard(api, user)
    r3 = await api.post("/api/v1/categories/recategorize", headers=user.headers)
    assert r3.status_code == 200
    assert user.cache_key in redis.deleted


async def test_lifespan_closes_redis_client_when_ping_fails(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    fake_client = MagicMock()
    fake_client.ping = AsyncMock(
        side_effect=ConnectionError("redis://:secret-pass@redis:6379/0 refused")
    )
    fake_client.aclose = AsyncMock()

    fake_aioredis = types.ModuleType("redis.asyncio")
    fake_aioredis.from_url = MagicMock(return_value=fake_client)  # type: ignore[attr-defined]
    fake_redis_pkg = types.ModuleType("redis")
    fake_redis_pkg.asyncio = fake_aioredis  # type: ignore[attr-defined]

    monkeypatch.setitem(sys.modules, "redis", fake_redis_pkg)
    monkeypatch.setitem(sys.modules, "redis.asyncio", fake_aioredis)

    dummy_session = MagicMock()
    dummy_cm = AsyncMock()
    dummy_cm.__aenter__.return_value = dummy_session
    dummy_cm.__aexit__.return_value = False

    with (
        patch("app.config.Settings.check_enable_banking"),
        patch("app.banking.client.EnableBankingClient", return_value=None),
        patch("app.database.AsyncSessionLocal", return_value=dummy_cm),
        patch(
            "app.categories.seed.seed_default_categories",
            new=AsyncMock(return_value={}),
        ),
        patch("app.main.engine", MagicMock(dispose=AsyncMock())),
        caplog.at_level(logging.WARNING, logger="app.main"),
    ):
        async with lifespan(app):
            assert app.state.redis is None

    fake_client.aclose.assert_awaited_once()
    assert "secret-pass" not in caplog.text
    assert "ConnectionError" in caplog.text
