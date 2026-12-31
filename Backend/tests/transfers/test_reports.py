"""A transfer is neither spent nor earned, but the balance needs both halves."""

import uuid
from collections.abc import AsyncGenerator
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.budgets import service as budgets
from app.budgets.models import Budget, Category
from app.reports import service as reports
from app.reports.schemas import PeriodEnum
from app.transactions.models import Transaction
from app.transfers import backfill
from app.transfers.models import Transfer
from tests.conftest import TestSessionLocal
from tests.transfers.factories import add_account, add_user, movement

TODAY = date.today()


@dataclass
class Books:
    user_id: uuid.UUID
    sent: Transaction
    received: Transaction


@pytest.fixture
async def db() -> AsyncGenerator[AsyncSession, None]:
    async with TestSessionLocal() as session:
        yield session


@pytest.fixture
async def books(db: AsyncSession) -> Books:
    """This month: 1200 earned, 80 spent and 500 moved to the other account."""
    user_id = await add_user(db)
    one, other = [await add_account(db, user_id, bank) for bank in ("Uno", "Dos")]
    category = Category(name="Varios", icon="x", type="expense")
    db.add(category)
    await db.flush()
    sent = movement(one, "-500.00", TODAY, category_id=category.id)
    # Without a category: in one of expenses it would be money given back.
    received = movement(other, "500.00", TODAY)
    db.add_all(
        [
            sent,
            received,
            movement(one, "1200.00", TODAY, other="Empresa Inventada"),
            movement(
                one, "-80.00", TODAY, other="Tienda Inventada", category_id=category.id
            ),
            Budget(
                user_id=user_id,
                category_id=category.id,
                amount_limit=1000,
                month=TODAY.month,
                year=TODAY.year,
            ),
        ]
    )
    await db.commit()
    return Books(user_id, sent, received)


async def link(db: AsyncSession, books: Books, **values: Any) -> None:
    db.add(Transfer(user_id=books.user_id, reason="own_name", **values))
    await db.commit()


async def figures(db: AsyncSession, user_id: uuid.UUID) -> dict[str, tuple[str, str]]:
    """(expenses, income) of everything that adds them up."""
    args = (db, user_id, PeriodEnum.month, TODAY)
    overview = await reports.get_overview(*args)
    points = overview.income_vs_expenses.data_points
    cashflow = await reports.get_cashflow(*args)
    summary = await budgets.get_monthly_summary(db, user_id, TODAY.month, TODAY.year)

    def add_up(amounts: list[Decimal]) -> str:
        return str(sum(amounts, Decimal(0)))

    return {
        "categories": (
            str(overview.spending.total_spending),
            str(overview.income.total_income),
        ),
        "buckets": (
            add_up([point.expenses for point in points]),
            add_up([point.income for point in points]),
        ),
        "cashflow": (
            add_up([item.amount for item in cashflow.expenses]),
            add_up([item.amount for item in cashflow.income]),
        ),
        "budgets": (str(summary.total_spent), ""),
    }


def same(expenses: str, income: str) -> dict[str, tuple[str, str]]:
    reports_figures = dict.fromkeys(
        ("categories", "buckets", "cashflow"), (expenses, income)
    )
    return {**reports_figures, "budgets": (expenses, "")}


async def test_a_transfer_does_not_count_until_it_is_undone(
    db: AsyncSession, books: Books
) -> None:
    assert await figures(db, books.user_id) == same("580.00", "1700.00")

    await backfill.run(db, "apply")
    assert await figures(db, books.user_id) == same("80.00", "1200.00")

    await backfill.run(db, "undo")
    assert await figures(db, books.user_id) == same("580.00", "1700.00")


async def test_with_only_one_half_the_rest_still_counts(
    db: AsyncSession, books: Books
) -> None:
    """The missing half is NULL, which must not discard the other movements."""
    await link(db, books, outflow_id=books.sent.id)
    assert await figures(db, books.user_id) == same("80.00", "1700.00")

    await link(db, books, inflow_id=books.received.id)
    assert await figures(db, books.user_id) == same("80.00", "1200.00")


async def test_a_rejected_transfer_counts(db: AsyncSession, books: Books) -> None:
    halves = {"outflow_id": books.sent.id, "inflow_id": books.received.id}
    await link(db, books, status="rejected", **halves)

    assert await figures(db, books.user_id) == same("580.00", "1700.00")


async def test_what_has_no_other_half_always_counts(db: AsyncSession) -> None:
    """My name on a movement is not enough: it may go to an account not in Wallo."""
    user_id = await add_user(db)
    one, other = [await add_account(db, user_id, bank) for bank in ("Uno", "Dos")]
    db.add_all(
        [
            movement(one, "-40.00", TODAY),
            movement(other, "90.00", TODAY),
            movement(one, "-25.00", TODAY, other="Juan Lopez Ruiz"),
            movement(other, "25.00", TODAY, other="Juan Lopez Ruiz"),
        ]
    )
    await db.commit()

    await backfill.run(db, "apply")

    result = await figures(db, user_id)
    assert result["categories"] == ("65.00", "115.00")


@pytest.mark.parametrize("period", PeriodEnum)
async def test_the_balance_does_not_change(
    db: AsyncSession, books: Books, period: PeriodEnum
) -> None:
    """Linking only one half, because both on the same day would cancel out."""
    args = (db, books.user_id, period, TODAY)
    alone = await reports.get_balance_evolution(*args)
    together = (await reports.get_overview(*args)).balance

    await link(db, books, outflow_id=books.sent.id)

    assert await reports.get_balance_evolution(*args) == alone
    assert (await reports.get_overview(*args)).balance == together


@pytest.mark.parametrize("today", [date(2025, 11, 20), date(2025, 12, 31)])
async def test_the_pace_of_the_budget_ignores_transfers(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch, today: date
) -> None:
    """The message compares with last month, which has a query of its own.

    It compares the same days of both: on a 31st, what is spent that day has nothing to
    be compared with in a month of 30.
    """

    class FixedDate(date):
        @classmethod
        def today(cls) -> date:
            return today

    monkeypatch.setattr(budgets, "date", FixedDate)
    user_id = await add_user(db)
    account = await add_account(db, user_id, "Uno")
    category = Category(name="Varios", icon="x", type="expense")
    db.add(category)
    await db.flush()
    month = {"month": today.month, "year": today.year}
    db.add(Budget(user_id=user_id, category_id=category.id, amount_limit=1000, **month))
    first = today.replace(day=1)
    last_month = (first - timedelta(days=1)).replace(day=1)
    for day, moved in ((first, "-500.00"), (last_month, "-300.00")):
        sent = movement(account, moved, day, category_id=category.id)
        db.add_all(
            [
                sent,
                movement(
                    account, "-80.00", day, category_id=category.id, other="Tienda"
                ),
            ]
        )
        await db.flush()
        db.add(Transfer(user_id=user_id, outflow_id=sent.id, reason="own_name"))
    await db.commit()

    summary = await budgets.get_monthly_summary(db, user_id, **month)

    assert summary.comparison_message == (
        "Has gastado lo mismo que en el mismo periodo del mes pasado."
    )
