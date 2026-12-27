"""Two requests that change the goals of the same user at the same time."""

import asyncio
import os
import uuid
from collections.abc import Awaitable, Callable
from decimal import Decimal

import pytest
from fastapi import HTTPException
from sqlalchemy import delete, func, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.auth.models import User
from app.goals.models import GoalContribution, SavingsGoal
from app.goals.schemas import ContributionCreate
from app.goals.service import add_contribution, delete_goal
from tests.goals.test_contributions import _seed_account, _seed_user

Goals = tuple[uuid.UUID, uuid.UUID]
Write = Callable[[AsyncSession, uuid.UUID, Goals], Awaitable[object]]


def _contribute(goal: int, amount: int) -> Write:
    return lambda db, user_id, goals: add_contribution(
        db, goals[goal], user_id, ContributionCreate(amount=Decimal(amount))
    )


def _delete(goal: int) -> Write:
    return lambda db, user_id, goals: delete_goal(db, goals[goal], user_id)


# The balance is 1000 and each of the two goals starts with 100 reserved.
@pytest.mark.parametrize(
    ("first", "second", "rejected_with", "amounts"),
    [
        pytest.param(
            _contribute(0, 10), _contribute(0, 10), None, [120, 100], id="deposits"
        ),
        pytest.param(
            _contribute(0, -100), _contribute(0, -100), 400, [0, 100], id="withdrawals"
        ),
        pytest.param(
            _contribute(0, 800), _contribute(1, 800), 400, [900, 100], id="limit"
        ),
        pytest.param(_delete(0), _contribute(0, 10), 404, [100], id="deleted-goal"),
    ],
)
async def test_second_write_waits_for_the_first(
    first: Write, second: Write, rejected_with: int | None, amounts: list[int]
) -> None:
    """Run on a migrated PostgreSQL test DB. SQLite ignores SELECT FOR UPDATE."""
    url = os.getenv("WALLO_TEST_POSTGRES_URL")
    if not url:
        pytest.skip("Set WALLO_TEST_POSTGRES_URL to a migrated PostgreSQL test DB")
    engine = create_async_engine(url)
    sessions = async_sessionmaker(engine, expire_on_commit=False, autoflush=False)
    user_id = None
    try:
        async with sessions() as db:
            user_id = await _seed_user(db)
            await _seed_account(db, user_id)
            goals = (uuid.uuid4(), uuid.uuid4())
            for position, goal_id in enumerate(goals):
                db.add(
                    SavingsGoal(
                        id=goal_id,
                        user_id=user_id,
                        name="Objetivo",
                        target_amount=Decimal(5000),
                        current_amount=Decimal(100),
                        priority=-position,
                    )
                )
            await db.flush()
            for goal_id in goals:
                db.add(
                    GoalContribution(
                        goal_id=goal_id, user_id=user_id, amount=Decimal(100)
                    )
                )
            await db.commit()

        async with sessions() as one, sessions() as two:
            pid = await two.scalar(text("SELECT pg_backend_pid()"))
            await first(one, user_id, goals)
            waiting = asyncio.ensure_future(second(two, user_id, goals))
            try:
                # The first request has written but not committed yet.
                async with asyncio.timeout(10):
                    while not await one.scalar(
                        text("SELECT pg_backend_pid() = ANY(pg_blocking_pids(:pid))"),
                        {"pid": pid},
                    ):
                        if waiting.done():
                            pytest.fail("The second write did not wait for the first")
                        await asyncio.sleep(0.01)
                await one.commit()
                if rejected_with is None:
                    await waiting
                    await two.commit()
                else:
                    with pytest.raises(HTTPException) as error:
                        await waiting
                    assert error.value.status_code == rejected_with
                    await two.rollback()
            finally:
                if not waiting.done():
                    waiting.cancel()
                    await asyncio.gather(waiting, return_exceptions=True)

        async with sessions() as db:
            rows = (
                await db.execute(
                    select(
                        SavingsGoal.current_amount, func.sum(GoalContribution.amount)
                    )
                    .join(GoalContribution, GoalContribution.goal_id == SavingsGoal.id)
                    .where(SavingsGoal.user_id == user_id)
                    .group_by(SavingsGoal.id)
                    .order_by(SavingsGoal.priority.desc())
                )
            ).all()
        assert [current for current, _ in rows] == amounts
        assert [history for _, history in rows] == amounts
    finally:
        if user_id is not None:
            async with sessions() as db:
                await db.execute(delete(User).where(User.id == user_id))
                await db.commit()
        await engine.dispose()
