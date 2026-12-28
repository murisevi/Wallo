"""Query-level guarantees of DashboardService.

Synthetic data on a private in-memory SQLite engine. These tests cover what the
endpoint tests cannot see: that one AsyncSession is never used concurrently, how
many round trips the dashboard costs, and how it behaves when a query fails.
"""

from __future__ import annotations

import asyncio
import json
import uuid
from collections.abc import AsyncGenerator, Iterator
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any

import pytest
from sqlalchemy import event, select
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

import app.core.cache as cache
import app.goals.service as goals_service
from app.auth.models import User
from app.banking.models import BankAccount, BankConnection
from app.dashboard.service import DashboardService
from app.database import Base
from app.goals.models import GoalContribution, SavingsGoal

NOW = datetime(2026, 1, 1, tzinfo=timezone.utc)


class QueryLog:
    def __init__(self) -> None:
        self.statements: list[str] = []
        self.in_flight = 0
        self.max_in_flight = 0


@contextmanager
def record_queries(
    engine: AsyncEngine, fail_on: str | None = None
) -> Iterator[QueryLog]:
    log = QueryLog()

    def before(_c: Any, _cur: Any, sql: str, *_: Any) -> None:
        log.statements.append(sql)
        if fail_on is not None and f"FROM {fail_on}" in " ".join(sql.split()):
            raise OperationalError(sql, None, Exception("synthetic failure"))
        log.in_flight += 1
        log.max_in_flight = max(log.max_in_flight, log.in_flight)

    def after(*_: Any) -> None:
        log.in_flight -= 1

    event.listen(engine.sync_engine, "before_cursor_execute", before)
    event.listen(engine.sync_engine, "after_cursor_execute", after)
    try:
        yield log
    finally:
        event.remove(engine.sync_engine, "before_cursor_execute", before)
        event.remove(engine.sync_engine, "after_cursor_execute", after)


class FakeRedis:
    def __init__(self) -> None:
        self.store: dict[str, str] = {}
        self.deleted: list[str] = []

    async def get(self, key: str) -> str | None:
        return self.store.get(key)

    async def setex(self, key: str, _ttl: int, value: str) -> None:
        self.store[key] = value

    async def delete(self, *keys: str) -> int:
        self.deleted.extend(keys)
        return sum(1 for key in keys if self.store.pop(key, None) is not None)

    async def scan(self, *_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("SCAN must not be used for single-key invalidation")


@pytest.fixture
async def engine() -> AsyncGenerator[AsyncEngine, None]:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    yield engine
    await engine.dispose()


@pytest.fixture
async def db(engine: AsyncEngine) -> AsyncGenerator[AsyncSession, None]:
    async with async_sessionmaker(engine, expire_on_commit=False)() as session:
        yield session


async def seed_user(db: AsyncSession, balance: str = "1000.10") -> uuid.UUID:
    user = User(
        email=f"{uuid.uuid4().hex}@example.com",
        hashed_password="hashed",  # noqa: S106 - synthetic fixture
        name="Synthetic",
    )
    db.add(user)
    await db.flush()
    connection = BankConnection(
        user_id=user.id,
        bank_name="Synthetic Bank",
        bank_country="ES",
        status="active",
    )
    db.add(connection)
    await db.flush()
    db.add(
        BankAccount(
            user_id=user.id,
            connection_id=connection.id,
            external_uid=uuid.uuid4().hex,
            currency="EUR",
            balance_amount=Decimal(balance),
        )
    )
    await db.commit()
    return user.id


async def seed_goal(
    db: AsyncSession,
    user_id: uuid.UUID,
    name: str,
    amount: str,
    *,
    status: str = "active",
    priority: int = 0,
    contributions: int = 0,
) -> None:
    goal = SavingsGoal(
        user_id=user_id,
        name=name,
        target_amount=Decimal("5000"),
        current_amount=Decimal(amount),
        status=status,
        priority=priority,
        created_at=NOW,
    )
    db.add(goal)
    await db.flush()
    db.add_all(
        GoalContribution(
            goal_id=goal.id,
            user_id=user_id,
            amount=Decimal(i + 1),
            created_at=NOW + timedelta(days=i),
        )
        for i in range(contributions)
    )
    await db.commit()


async def test_session_is_never_used_concurrently(
    engine: AsyncEngine, db: AsyncSession
) -> None:
    user_id = await seed_user(db)
    await seed_goal(db, user_id, "Viaje", "10.00", contributions=1)

    with record_queries(engine) as log:
        await DashboardService(db).get_dashboard(user_id, "EUR")

    assert log.max_in_flight == 1


async def test_dashboard_round_trips(engine: AsyncEngine, db: AsyncSession) -> None:
    """Accounts, transactions, charges, goal + reserve, contributions, investments."""
    user_id = await seed_user(db)

    with record_queries(engine) as without_goal:
        await DashboardService(db).get_dashboard(user_id, "EUR")
    for i in range(4):
        await seed_goal(db, user_id, f"Goal {i}", "1.00", contributions=2)
    with record_queries(engine) as with_goals:
        await DashboardService(db).get_dashboard(user_id, "EUR")

    without_selects = [
        sql
        for sql in without_goal.statements
        if sql.lstrip().upper().startswith("SELECT")
    ]
    with_selects = [
        sql
        for sql in with_goals.statements
        if sql.lstrip().upper().startswith("SELECT")
    ]
    assert len(without_selects) == 5
    assert len(with_selects) == 6
    assert any("SAVEPOINT" in sql.upper() for sql in with_goals.statements)


async def test_reserve_is_exact_and_isolated_per_user_and_status(
    db: AsyncSession,
) -> None:
    user_id = await seed_user(db)
    other_id = await seed_user(db, balance="77.77")
    await seed_goal(db, user_id, "Low", "0.10", priority=1)
    await seed_goal(db, user_id, "Top", "0.20", priority=9, contributions=7)
    await seed_goal(db, user_id, "Mid", "333.33", priority=5)
    await seed_goal(db, user_id, "Done", "400.00", status="completed", priority=99)
    await seed_goal(db, user_id, "Gone", "50.00", status="cancelled", priority=99)
    await seed_goal(db, other_id, "Foreign", "7.77", priority=100)

    mine = await DashboardService(db).get_dashboard(user_id, "EUR")
    other = await DashboardService(db).get_dashboard(other_id, "EUR")

    assert mine.total_balance == Decimal("1000.10")
    assert mine.reserved_for_goals == Decimal("333.63")
    assert mine.available_balance == Decimal("666.47")
    assert mine.active_goal is not None
    assert mine.active_goal.name == "Top"
    assert [c.amount for c in mine.active_goal.recent_contributions] == [
        Decimal(n) for n in (7, 6, 5, 4, 3)
    ]
    assert other.reserved_for_goals == Decimal("7.77")
    assert other.available_balance == Decimal("70.00")
    assert other.active_goal is not None
    assert other.active_goal.name == "Foreign"


async def test_only_inactive_goals_reserve_nothing(db: AsyncSession) -> None:
    user_id = await seed_user(db)
    await seed_goal(db, user_id, "Done", "400.00", status="completed")

    result = await DashboardService(db).get_dashboard(user_id, "EUR")

    assert str(result.reserved_for_goals) == "0"
    assert result.available_balance == Decimal("1000.10")
    assert result.active_goal is None


@pytest.mark.parametrize("broken", ["contributions", "goal_response"])
async def test_goal_card_failure_keeps_exact_reserve(
    engine: AsyncEngine,
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    broken: str,
) -> None:
    """A broken goal card is hidden, but money figures must stay right."""
    user_id = await seed_user(db)
    await seed_goal(db, user_id, "Viaje", "250.05", contributions=1)
    if broken == "goal_response":

        def explode(*_: Any) -> None:
            raise ValueError("synthetic")

        monkeypatch.setattr(goals_service, "_build_goal_response", explode)

    redis = FakeRedis()
    fail_on = "goal_contributions" if broken == "contributions" else None
    with record_queries(engine, fail_on=fail_on):
        result = await DashboardService(db, redis).get_dashboard(user_id, "EUR")

    assert result.active_goal is None
    assert result.reserved_for_goals == Decimal("250.05")
    assert result.available_balance == Decimal("750.05")
    # Degraded fallback must never be pinned in Redis.
    assert redis.store == {}
    # Savepoint rolled back cleanly, leaving the session usable for follow-ups & commit.
    remaining = (
        (
            await db.execute(
                select(SavingsGoal.name).where(SavingsGoal.user_id == user_id)
            )
        )
        .scalars()
        .all()
    )
    assert remaining == ["Viaje"]
    await db.commit()


async def test_reserve_failure_is_raised_and_not_cached(
    engine: AsyncEngine, db: AsyncSession
) -> None:
    """Never show (or cache) an overstated available balance."""
    user_id = await seed_user(db)
    await seed_goal(db, user_id, "Viaje", "250.00")
    redis = FakeRedis()

    with record_queries(engine, fail_on="savings_goals"):
        with pytest.raises(OperationalError, match="synthetic failure"):
            await DashboardService(db, redis).get_dashboard(user_id, "EUR")

    assert redis.store == {}


async def test_cache_hit_skips_database_and_is_per_user(
    engine: AsyncEngine, db: AsyncSession
) -> None:
    user_id = await seed_user(db)
    other_id = await seed_user(db, balance="5.55")
    await seed_goal(db, user_id, "Viaje", "250.05", contributions=2)
    redis = FakeRedis()
    svc = DashboardService(db, redis)

    miss = await svc.get_dashboard(user_id, "EUR")
    with record_queries(engine) as log:
        hit = await svc.get_dashboard(user_id, "EUR")
    other = await svc.get_dashboard(other_id, "EUR")

    assert log.statements == []
    assert hit == miss
    assert other.total_balance == Decimal("5.55")
    assert other.active_goal is None
    assert set(redis.store) == {f"dashboard:{user_id}", f"dashboard:{other_id}"}


async def test_legacy_dashboard_is_recomputed_and_replaced(
    engine: AsyncEngine, db: AsyncSession
) -> None:
    user_id = await seed_user(db)
    redis = FakeRedis()
    key = f"dashboard:{user_id}"
    service = DashboardService(db, redis)
    original = await service.get_dashboard(user_id, "EUR")
    legacy = original.model_dump(mode="json", exclude={"net_worth", "investments"})
    legacy["total_balance"] = "42.00"
    redis.store[key] = json.dumps(legacy)

    fresh = await service.get_dashboard(user_id, "EUR")
    assert fresh == original
    assert json.loads(redis.store[key])["net_worth"] == "1000.10"
    with record_queries(engine) as log:
        assert await service.get_dashboard(user_id, "EUR") == fresh
    assert log.statements == []


@pytest.mark.parametrize("stored_version", [None, 0, 999])
async def test_dashboard_cached_by_another_version_is_recomputed(
    db: AsyncSession, stored_version: int | None
) -> None:
    user_id = await seed_user(db)
    redis = FakeRedis()
    key = f"dashboard:{user_id}"
    service = DashboardService(db, redis)
    original = await service.get_dashboard(user_id, "EUR")
    current_entry = redis.store[key]

    # It has every field, so only the version tells that it cannot be used.
    other = json.loads(current_entry)
    del other["cache_version"]
    other["total_balance"] = "42.00"
    if stored_version is not None:
        other = {"cache_version": stored_version, **other}
    redis.store[key] = json.dumps(other, separators=(",", ":"))

    assert await service.get_dashboard(user_id, "EUR") == original
    assert redis.store[key] == current_entry


async def test_dashboard_cached_in_another_currency_is_recomputed(
    db: AsyncSession,
) -> None:
    """A request that read the user before the change can store it afterwards."""
    user_id = await seed_user(db)
    redis = FakeRedis()
    service = DashboardService(db, redis)
    assert (await service.get_dashboard(user_id, "EUR")).currency == "EUR"

    assert (await service.get_dashboard(user_id, "USD")).currency == "USD"
    assert json.loads(redis.store[f"dashboard:{user_id}"])["currency"] == "USD"


async def test_cached_response_times_out_on_hung_redis(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    writes: list[str] = []

    class HungRedis:
        async def get(self, _key: str) -> str | None:
            await asyncio.Event().wait()
            return None

        async def setex(self, key: str, _ttl: int, _val: str) -> None:
            writes.append(key)
            await asyncio.Event().wait()

    monkeypatch.setattr(cache, "CACHE_TIMEOUT", 0.05)

    async def fetch() -> dict[str, str]:
        return {"status": "fresh"}

    result = await asyncio.wait_for(
        cache.cached_response(HungRedis(), "dashboard:u1", 120, fetch),
        timeout=2.0,
    )
    assert result == {"status": "fresh"}
    assert writes == []  # One wait per request, not two


async def test_dashboard_invalidate_uses_delete_not_scan(db: AsyncSession) -> None:
    user_id = await seed_user(db)
    redis = FakeRedis()
    svc = DashboardService(db, redis)

    await svc.get_dashboard(user_id, "EUR")
    assert f"dashboard:{user_id}" in redis.store

    await svc.invalidate(user_id)
    assert redis.deleted == [f"dashboard:{user_id}"]
    assert f"dashboard:{user_id}" not in redis.store
