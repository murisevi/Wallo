"""Simultaneous requests for the same monthly budget on PostgreSQL."""

import asyncio
from decimal import Decimal

import pytest
from fastapi import HTTPException
from sqlalchemy import text

from app.budgets.schemas import BudgetCreate
from app.budgets.service import copy_previous_month, create_budget, get_monthly_summary
from tests.budgets.test_budget_queries import budget, make_categories, make_user
from tests.servers import isolated_postgres


@pytest.mark.parametrize("copy", [False, True], ids=["create", "copy"])
async def test_two_requests_for_the_same_budget(copy: bool) -> None:
    async with isolated_postgres() as sessions:
        async with sessions() as db:
            user = await make_user(db)
            [category] = await make_categories(db, 1)
            db.add(budget(user, category, 3, 2025))
            await db.commit()

        data = BudgetCreate(
            category_id=category.id, month=4, year=2025, amount_limit=Decimal(200)
        )

        async with sessions() as first, sessions() as second, asyncio.timeout(10):
            pid = await second.scalar(text("SELECT pg_backend_pid()"))

            async def second_request() -> None:
                if copy:
                    summary = await copy_previous_month(second, user, 4, 2025)
                    assert len(summary.budgets) == 1
                else:
                    with pytest.raises(HTTPException) as error:
                        await create_budget(second, user, data)
                    assert error.value.status_code == 409

            if copy:
                await copy_previous_month(first, user, 4, 2025)
            else:
                await create_budget(first, user, data)

            # Wait for the second insert to reach the same unique key.
            task = asyncio.create_task(second_request())
            try:
                while not await first.scalar(
                    text("SELECT pg_backend_pid() = ANY(pg_blocking_pids(:pid))"),
                    {"pid": pid},
                ):
                    if task.done():
                        await task
                        pytest.fail("The requests did not overlap")
                    await asyncio.sleep(0.01)
                await first.commit()
                await task
                await second.commit()
            finally:
                if not task.done():
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)

        async with sessions() as db:
            summary = await get_monthly_summary(db, user, 4, 2025)
            assert len(summary.budgets) == 1
            assert summary.total_limit == (100 if copy else 200)
