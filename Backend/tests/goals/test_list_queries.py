"""Query-level guarantees of list_goals.

Synthetic data on a private in-memory SQLite engine: how many round trips the
list costs, how many contributions it loads, and that batching them changes
neither the order, the filters, the money figures nor the user isolation.
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncGenerator, Iterator
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any

import pytest
from sqlalchemy import event
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.auth.models import User
from app.banking.models import BankAccount, BankConnection
from app.database import Base
from app.goals.models import GoalContribution, SavingsGoal
from app.goals.service import list_goals

NOW = datetime(2026, 1, 1, tzinfo=timezone.utc)


@contextmanager
def record_queries(engine: AsyncEngine) -> Iterator[list[str]]:
    statements: list[str] = []

    def before(_c: Any, _cur: Any, sql: str, *_: Any) -> None:
        statements.append(sql)

    event.listen(engine.sync_engine, "before_cursor_execute", before)
    try:
        yield statements
    finally:
        event.remove(engine.sync_engine, "before_cursor_execute", before)


@contextmanager
def count_loaded_contributions() -> Iterator[list[uuid.UUID]]:
    """Collect the contributions fetched from the database as ORM rows."""
    loaded: list[uuid.UUID] = []

    def on_load(contribution: GoalContribution, _context: Any) -> None:
        loaded.append(contribution.id)

    event.listen(GoalContribution, "load", on_load)
    try:
        yield loaded
    finally:
        event.remove(GoalContribution, "load", on_load)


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
    amount: str = "0.00",
    *,
    status: str = "active",
    priority: int = 0,
    age_days: int = 0,
    contributions: list[str] | None = None,
) -> None:
    """Create a goal; contributions are given from oldest to newest."""
    goal = SavingsGoal(
        user_id=user_id,
        name=name,
        target_amount=Decimal("500.00"),
        current_amount=Decimal(amount),
        status=status,
        priority=priority,
        created_at=NOW - timedelta(days=age_days),
    )
    db.add(goal)
    await db.flush()
    dated = [
        (NOW + timedelta(hours=i), value) for i, value in enumerate(contributions or [])
    ]
    # Inserted newest first, so insertion order cannot pass for date order.
    db.add_all(
        GoalContribution(
            goal_id=goal.id, user_id=user_id, amount=Decimal(value), created_at=when
        )
        for when, value in reversed(dated)
    )
    await db.commit()
    # The code under test must read from the database, not from this session.
    db.expunge_all()


@pytest.mark.parametrize("goal_count", [1, 20])
async def test_round_trips_do_not_depend_on_goal_count(
    engine: AsyncEngine, db: AsyncSession, goal_count: int
) -> None:
    """Goals, recent contributions, bank balance and savings.

    The reserve is reused from the active goals.
    """
    user_id = await seed_user(db)
    for i in range(goal_count):
        await seed_goal(db, user_id, f"Goal {i}", contributions=["1.00"] * 2)

    with record_queries(engine) as statements:
        result = await list_goals(db, user_id)

    assert len(result.goals) == goal_count
    assert len(statements) == 4

    with record_queries(engine) as completed_statements:
        completed = await list_goals(db, user_id, status_filter="completed")

    assert completed.goals == []
    assert completed.reserved_for_goals == result.reserved_for_goals
    assert (
        len(completed_statements) == 4
    )  # no completed goals -> skips contributions query


async def test_no_goals_skips_contributions_query(
    engine: AsyncEngine, db: AsyncSession
) -> None:
    user_id = await seed_user(db)

    with record_queries(engine) as statements:
        result = await list_goals(db, user_id)

    assert result.goals == []
    assert result.available_to_reserve == Decimal("1000.10")
    assert not any("goal_contributions" in sql for sql in statements)


async def test_long_histories_load_only_the_latest_five_per_goal(
    db: AsyncSession,
) -> None:
    user_id = await seed_user(db)
    await seed_goal(
        db,
        user_id,
        "Long",
        priority=4,
        contributions=[f"{n}.01" for n in range(1, 301)],
    )
    await seed_goal(
        db,
        user_id,
        "Also long",
        priority=3,
        contributions=[f"{n}.02" for n in range(1, 41)],
    )
    await seed_goal(db, user_id, "Short", priority=2, contributions=["9.99", "-3.33"])
    await seed_goal(db, user_id, "Empty", priority=1)

    with count_loaded_contributions() as loaded:
        result = await list_goals(db, user_id)

    recent = {
        g.name: [str(c.amount) for c in g.recent_contributions] for g in result.goals
    }
    assert recent == {
        "Long": ["300.01", "299.01", "298.01", "297.01", "296.01"],
        "Also long": ["40.02", "39.02", "38.02", "37.02", "36.02"],
        "Short": ["-3.33", "9.99"],
        "Empty": [],
    }
    for goal in result.goals:
        assert {c.goal_id for c in goal.recent_contributions} <= {goal.id}
    assert len(loaded) == 12


async def test_order_filters_and_exact_totals(db: AsyncSession) -> None:
    user_id = await seed_user(db)
    await seed_goal(db, user_id, "Old", "0.10", priority=5, age_days=9)
    await seed_goal(db, user_id, "New", "0.20", priority=5, age_days=1)
    await seed_goal(db, user_id, "Low", "333.33", contributions=["333.33"])
    await seed_goal(
        db,
        user_id,
        "Done",
        "500.00",
        status="completed",
        priority=9,
        contributions=["499.99", "0.01"],
    )
    await seed_goal(db, user_id, "Gone", "50.00", status="cancelled", priority=7)

    names: dict[str, list[str]] = {}
    for status in ("all", "active", "completed", "cancelled"):
        result = await list_goals(db, user_id, status_filter=status)
        names[status] = [g.name for g in result.goals]
        # The balances describe the whole account, whatever the filter.
        assert result.total_balance == Decimal("1000.10")
        assert result.reserved_for_goals == Decimal("333.63")
        assert result.available_to_reserve == Decimal("666.47")

    assert names == {
        "all": ["Done", "Gone", "New", "Old", "Low"],
        "active": ["New", "Old", "Low"],
        "completed": ["Done"],
        "cancelled": ["Gone"],
    }
    everything = await list_goals(db, user_id)
    assert everything.total_saved == Decimal("333.63")
    assert everything.total_target == Decimal("1500.00")
    assert (everything.active_count, everything.completed_count) == (3, 1)
    completed = await list_goals(db, user_id, status_filter="completed")
    assert [str(c.amount) for c in completed.goals[0].recent_contributions] == [
        "0.01",
        "499.99",
    ]


async def test_users_never_see_each_other(db: AsyncSession) -> None:
    user_id = await seed_user(db)
    other_id = await seed_user(db, balance="77.77")
    await seed_goal(db, user_id, "Mine", "10.00", contributions=["1.11"] * 7)
    await seed_goal(db, other_id, "Theirs", "7.77", contributions=["2.22"] * 7)

    mine = await list_goals(db, user_id)
    theirs = await list_goals(db, other_id)

    for result, owner, name, amount, available in (
        (mine, user_id, "Mine", "1.11", "990.10"),
        (theirs, other_id, "Theirs", "2.22", "70.00"),
    ):
        assert [g.name for g in result.goals] == [name]
        assert result.goals[0].user_id == owner
        recent = result.goals[0].recent_contributions
        assert [str(c.amount) for c in recent] == [amount] * 5
        assert result.available_to_reserve == Decimal(available)
