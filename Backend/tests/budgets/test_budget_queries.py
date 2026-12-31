"""The budget summary costs the same however many budgets there are."""

from __future__ import annotations

import uuid
from collections.abc import AsyncGenerator
from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.models import User
from app.banking.models import BankAccount, BankConnection
from app.budgets import service
from app.budgets.models import Budget, Category
from app.budgets.schemas import BudgetUpdate
from app.budgets.service import find_copy_source, get_monthly_summary, update_budget
from app.transactions.models import Transaction
from tests.conftest import TestSessionLocal, engine_test
from tests.dashboard.test_dashboard_queries import record_queries


@pytest.fixture
async def db() -> AsyncGenerator[AsyncSession, None]:
    async with TestSessionLocal() as session:
        yield session


async def make_user(db: AsyncSession) -> uuid.UUID:
    user = User(
        email=f"{uuid.uuid4()}@example.com",
        name="T",
        hashed_password="x",  # noqa: S106
    )
    db.add(user)
    await db.flush()
    return user.id


async def make_account(
    db: AsyncSession, user_id: uuid.UUID, status: str = "active"
) -> uuid.UUID:
    connection = BankConnection(
        user_id=user_id, bank_name="B", bank_country="ES", status=status
    )
    db.add(connection)
    await db.flush()
    account = BankAccount(
        user_id=user_id,
        connection_id=connection.id,
        external_uid=uuid.uuid4().hex,
        currency="EUR",
    )
    db.add(account)
    await db.flush()
    return account.id


def budget(
    user_id: uuid.UUID, category: Category, month: int, year: int, limit: str = "100.00"
) -> Budget:
    return Budget(
        user_id=user_id,
        category_id=category.id,
        amount_limit=Decimal(limit),
        month=month,
        year=year,
    )


async def make_categories(db: AsyncSession, count: int) -> list[Category]:
    categories = [
        Category(name=f"Cat {i}", icon="x", type="expense") for i in range(count)
    ]
    db.add_all(categories)
    await db.flush()
    return categories


async def test_summary_groups_spending_in_one_query(db: AsyncSession) -> None:
    user_id, other_id = await make_user(db), await make_user(db)
    categories = await make_categories(db, 12)
    account = await make_account(db, user_id)
    disconnected = await make_account(db, user_id, "disconnected")
    foreign = await make_account(db, other_id)
    db.add_all(budget(user_id, category, 2, 2024) for category in categories)

    def spend(
        account_id: uuid.UUID,
        owner: uuid.UUID,
        category: Category,
        amount: str,
        day: date = date(2024, 2, 29),
    ) -> Transaction:
        return Transaction(
            user_id=owner,
            account_id=account_id,
            category_id=category.id,
            amount=Decimal(amount),
            currency="EUR",
            date=day,
            credit_debit_indicator="DBIT" if amount.startswith("-") else "CRDT",
            status="BOOK",
        )

    db.add_all(
        [
            spend(account, user_id, categories[0], "-60.05"),
            spend(account, user_id, categories[0], "-30.00", date(2024, 2, 1)),
            spend(account, user_id, categories[1], "-120.00"),
            # What was given back.
            spend(account, user_id, categories[0], "10.05"),
            # None of these count.
            spend(account, user_id, categories[0], "-7.00", date(2024, 3, 1)),
            spend(disconnected, user_id, categories[0], "-7.00"),
            spend(foreign, other_id, categories[0], "-7.00"),
        ]
    )
    await db.flush()

    with record_queries(engine_test) as log:
        summary = await get_monthly_summary(db, user_id, 2, 2024)

    # The budgets, their spending and the currencies without an exchange rate.
    assert len(log.statements) == 3
    spent = {item.category_id: item.amount_spent for item in summary.budgets}
    assert spent[categories[0].id] == Decimal("80.00")
    assert spent[categories[1].id] == Decimal("120.00")
    assert spent[categories[2].id] == 0
    assert len(spent) == 12
    assert summary.total_spent == Decimal("200.00")
    assert summary.total_limit == Decimal("1200.00")


@pytest.mark.parametrize(
    ("today", "previous_end", "previous", "current", "expected"),
    [
        (date(2026, 1, 15), date(2025, 12, 15), "-100", "-100", "gastado lo mismo"),
        (date(2026, 1, 15), date(2025, 12, 15), "-100", "-80", "gastando un 20% menos"),
        (date(2024, 3, 31), date(2024, 2, 29), "-100", "-125", "gastando un 25% más"),
        (date(2024, 3, 31), date(2024, 2, 29), "0", "-125", "175,00 € este mes"),
    ],
)
async def test_comparison_uses_same_budgeted_expenses_and_days(
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    today: date,
    previous_end: date,
    previous: str,
    current: str,
    expected: str,
) -> None:
    class FixedDate(date):
        @classmethod
        def today(cls) -> date:
            return today

    monkeypatch.setattr(service, "date", FixedDate)
    user_id = await make_user(db)
    account = await make_account(db, user_id)
    food, investment, other = await make_categories(db, 3)
    investment.name = "Inversión"
    db.add_all(
        budget(user_id, category, today.month, today.year)
        for category in (food, investment)
    )

    def debit(category: Category, day: date, amount: str) -> Transaction:
        return Transaction(
            user_id=user_id,
            account_id=account,
            category_id=category.id,
            amount=Decimal(amount),
            currency="EUR",
            date=day,
            credit_debit_indicator="DBIT",
            status="BOOK",
        )

    current_end = today.replace(day=previous_end.day)
    db.add_all(
        [
            debit(food, previous_end, previous),
            debit(food, current_end, current),
            debit(investment, previous_end, "-100"),
            debit(investment, current_end, "-100"),
            debit(other, previous_end, "-40"),
            debit(other, current_end, "-60"),
            debit(food, current_end.replace(day=current_end.day + 1), "-50"),
        ]
    )
    if previous_end.day == 15:
        db.add(debit(food, previous_end.replace(day=16), "-90"))
    await db.flush()

    with record_queries(engine_test) as log:
        summary = await get_monthly_summary(db, user_id, today.month, today.year)
    assert len(log.statements) == 4
    assert expected in summary.comparison_message
    # Individual budgets still track the full month, including planned investments.
    assert summary.total_spent == abs(Decimal(current)) + Decimal("150")


@pytest.mark.parametrize(
    ("previous", "current", "expected"),
    [
        # The money of a refund is no base to compare with, nor does it grow with days.
        ("30", "-100", "gastar 200,00 € este mes"),
        ("30", "0.40", "gastar 0,00 € este mes"),
        ("30", "80", "Las devoluciones y bonificaciones superan lo gastado"),
        ("-100", "80", "Las devoluciones y bonificaciones superan lo gastado"),
        ("-100", "0.40", "gastando un 100% menos"),
    ],
)
async def test_the_pace_with_more_given_back_than_spent(
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    previous: str,
    current: str,
    expected: str,
) -> None:
    class FixedDate(date):
        @classmethod
        def today(cls) -> date:
            return date(2025, 11, 15)

    monkeypatch.setattr(service, "date", FixedDate)
    user_id = await make_user(db)
    [food] = await make_categories(db, 1)
    account = await make_account(db, user_id)
    db.add(budget(user_id, food, 11, 2025))
    db.add_all(
        Transaction(
            user_id=user_id,
            account_id=account,
            category_id=food.id,
            amount=Decimal(amount),
            currency="EUR",
            date=day,
            credit_debit_indicator="DBIT" if amount.startswith("-") else "CRDT",
            status="BOOK",
        )
        for day, amount in ((date(2025, 10, 3), previous), (date(2025, 11, 3), current))
    )
    await db.flush()

    summary = await get_monthly_summary(db, user_id, 11, 2025)

    assert expected in summary.comparison_message


@pytest.mark.parametrize(
    ("target", "expected"),
    [((3, 2025), (12, 2024)), ((6, 2025), (12, 2024)), ((7, 2025), None)],
)
async def test_copy_source_looks_back_six_months(
    db: AsyncSession, target: tuple[int, int], expected: tuple[int, int] | None
) -> None:
    user_id = await make_user(db)
    first, second = await make_categories(db, 2)
    db.add_all(
        [
            budget(user_id, first, 11, 2024, "999.00"),
            budget(user_id, first, 12, 2024, "100.10"),
            budget(user_id, second, 12, 2024, "50.20"),
            budget(user_id, first, target[0], target[1]),  # The target itself
            budget(await make_user(db), first, 2, 2025),
        ]
    )
    await db.flush()

    with record_queries(engine_test) as log:
        source = await find_copy_source(db, user_id, *target)

    if expected is None:
        assert len(log.statements) == 1
        assert source is None
        return
    assert len(log.statements) == 2  # Also what cannot be copied
    assert source is not None
    assert (source.month, source.year) == expected
    assert (source.budget_count, source.total_limit) == (2, Decimal("150.30"))


async def test_saving_the_same_limit_writes_nothing(db: AsyncSession) -> None:
    user_id = await make_user(db)
    [category] = await make_categories(db, 1)
    item = budget(user_id, category, 2, 2024)
    db.add(item)
    await db.commit()

    with record_queries(engine_test) as log:
        await update_budget(
            db, user_id, item.id, BudgetUpdate(amount_limit=Decimal("100"))
        )
    assert not [sql for sql in log.statements if sql.startswith("UPDATE")]
