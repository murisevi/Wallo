"""Tests that broker transfers count as investments and not as spending."""

from __future__ import annotations

import uuid
from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.models import User
from app.banking.models import BankAccount, BankConnection
from app.budgets.service import _total_spent_for_period
from app.categories.models import Category
from app.categories.seed import seed_default_categories
from app.categories.service import categorize_batch, correct_category
from app.reports.schemas import PeriodEnum
from app.reports.service import (
    get_cashflow,
    get_income_vs_expenses,
    get_spending_by_category,
)
from app.transactions.models import Transaction
from tests.conftest import TestSessionLocal

DAY = date(2026, 12, 10)


async def _setup_user_and_account(
    db: AsyncSession,
) -> tuple[User, BankAccount, dict[str, uuid.UUID]]:
    cats = await seed_default_categories(db)
    user = User(
        email=f"{uuid.uuid4().hex}@example.com",
        hashed_password="x",  # noqa: S106
        name="Elena",
    )
    db.add(user)
    await db.flush()

    conn = BankConnection(
        user_id=user.id,
        bank_name="BBVA",
        bank_country="ES",
        status="active",
    )
    db.add(conn)
    await db.flush()

    acc = BankAccount(
        user_id=user.id,
        connection_id=conn.id,
        external_uid=uuid.uuid4().hex,
        currency="EUR",
        balance_amount=Decimal("2000.00"),
    )
    db.add(acc)
    await db.flush()
    return user, acc, cats


def _make_txn(
    user_id: uuid.UUID,
    account_id: uuid.UUID,
    description: str,
    amount: Decimal,
    *,
    category_id: uuid.UUID | None = None,
    day: date = DAY,
) -> Transaction:
    return Transaction(
        account_id=account_id,
        user_id=user_id,
        amount=amount,
        currency="EUR",
        date=day,
        description=description,
        credit_debit_indicator="CRDT" if amount > 0 else "DBIT",
        status="BOOK",
        category_id=category_id,
    )


async def _category_name(db: AsyncSession, category_id: uuid.UUID | None) -> str | None:
    if category_id is None:
        return None
    return await db.scalar(select(Category.name).where(Category.id == category_id))


@pytest.mark.parametrize(
    "description",
    [
        "TRANSFERENCIA A INTERACTIVE BROKERS IRELAND LIMITED",
        "TRANSFERENCIA A IBKR CENTRAL EUROPE",
    ],
)
async def test_transfer_to_ibkr_is_categorised_as_investment(
    description: str,
) -> None:
    async with TestSessionLocal() as db:
        user, acc, _ = await _setup_user_and_account(db)
        txn = _make_txn(user.id, acc.id, description, Decimal("-500.00"))
        db.add(txn)
        await db.flush()

        await categorize_batch(db, [txn], user.id)

        assert await _category_name(db, txn.category_id) == "Inversión"


@pytest.mark.parametrize(
    "description",
    [
        "TRANSFERENCIA DE INTERACTIVE BROKERS IRELAND LIMITED",
        "TRANSFERENCIA IBKR",
    ],
)
async def test_transfer_from_ibkr_is_a_withdrawal(description: str) -> None:
    async with TestSessionLocal() as db:
        user, acc, _ = await _setup_user_and_account(db)
        txn = _make_txn(user.id, acc.id, description, Decimal("500.00"))
        db.add(txn)
        await db.flush()

        await categorize_batch(db, [txn], user.id)

        assert await _category_name(db, txn.category_id) == "Retirada de inversión"


async def test_investment_is_not_spending_by_category() -> None:
    async with TestSessionLocal() as db:
        user, acc, cats = await _setup_user_and_account(db)
        db.add_all(
            [
                _make_txn(
                    user.id,
                    acc.id,
                    "MERCADONA",
                    Decimal("-80.00"),
                    category_id=cats["Alimentación"],
                ),
                _make_txn(
                    user.id,
                    acc.id,
                    "TRANSFERENCIA A INTERACTIVE BROKERS IRELAND LIMITED",
                    Decimal("-500.00"),
                    category_id=cats["Inversión"],
                ),
            ]
        )
        await db.commit()

        result = await get_spending_by_category(db, user.id, PeriodEnum.month, DAY)

        assert result.total_spending == Decimal("80.00")
        assert [c.name for c in result.categories] == ["Alimentación"]


async def test_investment_is_not_income_nor_expense() -> None:
    async with TestSessionLocal() as db:
        user, acc, cats = await _setup_user_and_account(db)
        db.add_all(
            [
                _make_txn(
                    user.id,
                    acc.id,
                    "NOMINA EMPRESA",
                    Decimal("2000.00"),
                    category_id=cats["Nómina"],
                ),
                _make_txn(
                    user.id,
                    acc.id,
                    "MERCADONA",
                    Decimal("-100.00"),
                    category_id=cats["Alimentación"],
                ),
                _make_txn(
                    user.id,
                    acc.id,
                    "TRANSFERENCIA A INTERACTIVE BROKERS IRELAND LIMITED",
                    Decimal("-500.00"),
                    category_id=cats["Inversión"],
                ),
                _make_txn(
                    user.id,
                    acc.id,
                    "TRANSFERENCIA DE INTERACTIVE BROKERS IRELAND LIMITED",
                    Decimal("300.00"),
                    category_id=cats["Retirada de inversión"],
                ),
            ]
        )
        await db.commit()

        result = await get_income_vs_expenses(db, user.id, PeriodEnum.month, DAY)

        total_income = sum((p.income for p in result.data_points), Decimal(0))
        total_expenses = sum((p.expenses for p in result.data_points), Decimal(0))
        assert total_income == Decimal("2000.00")
        assert total_expenses == Decimal("100.00")


async def test_cashflow_reports_investment_separately() -> None:
    async with TestSessionLocal() as db:
        user, acc, cats = await _setup_user_and_account(db)
        db.add_all(
            [
                _make_txn(
                    user.id,
                    acc.id,
                    "NOMINA",
                    Decimal("2000.00"),
                    category_id=cats["Nómina"],
                ),
                _make_txn(
                    user.id,
                    acc.id,
                    "MERCADONA",
                    Decimal("-100.00"),
                    category_id=cats["Alimentación"],
                ),
                _make_txn(
                    user.id,
                    acc.id,
                    "TRANSFERENCIA A INTERACTIVE BROKERS IRELAND LIMITED",
                    Decimal("-500.00"),
                    category_id=cats["Inversión"],
                ),
                _make_txn(
                    user.id,
                    acc.id,
                    "TRANSFERENCIA DE INTERACTIVE BROKERS IRELAND LIMITED",
                    Decimal("200.00"),
                    category_id=cats["Retirada de inversión"],
                ),
            ]
        )
        await db.commit()

        result = await get_cashflow(db, user.id, PeriodEnum.month, DAY)

        assert [(i.label, i.amount) for i in result.income] == [
            ("Sueldo", Decimal("2000.00"))
        ]
        assert [(e.label, e.amount) for e in result.expenses] == [
            ("Supermercado y alimentación", Decimal("100.00"))
        ]
        assert result.invested == Decimal("300.00")
        assert result.left_in_accounts == Decimal("1600.00")


async def test_budget_pace_ignores_investment() -> None:
    async with TestSessionLocal() as db:
        user, acc, cats = await _setup_user_and_account(db)
        db.add_all(
            [
                _make_txn(
                    user.id,
                    acc.id,
                    "MERCADONA",
                    Decimal("-120.00"),
                    category_id=cats["Alimentación"],
                ),
                # Uncategorised expense still counts.
                _make_txn(
                    user.id,
                    acc.id,
                    "COMPRA SIN CATEGORIA",
                    Decimal("-30.00"),
                    category_id=None,
                ),
                _make_txn(
                    user.id,
                    acc.id,
                    "TRANSFERENCIA A INTERACTIVE BROKERS IRELAND LIMITED",
                    Decimal("-500.00"),
                    category_id=cats["Inversión"],
                ),
            ]
        )
        await db.commit()

        spent = await _total_spent_for_period(
            db, user.id, date(2026, 12, 1), date(2026, 12, 31)
        )

        assert spent == Decimal("150.00")


async def test_user_correction_still_wins() -> None:
    async with TestSessionLocal() as db:
        user, acc, cats = await _setup_user_and_account(db)
        first = _make_txn(
            user.id,
            acc.id,
            "TRANSFERENCIA A INTERACTIVE BROKERS IRELAND LIMITED",
            Decimal("-500.00"),
        )
        db.add(first)
        await db.flush()
        await categorize_batch(db, [first], user.id)
        assert await _category_name(db, first.category_id) == "Inversión"

        # User manually overrides the merchant to "Otros gastos".
        await correct_category(
            db, user.id, first.id, cats["Otros gastos"], apply_to_similar=True
        )

        second = _make_txn(
            user.id,
            acc.id,
            "TRANSFERENCIA A INTERACTIVE BROKERS IRELAND LIMITED",
            Decimal("-250.00"),
        )
        db.add(second)
        await db.flush()
        await categorize_batch(db, [second], user.id)

        assert await _category_name(db, second.category_id) == "Otros gastos"
        assert second.categorization_method == "merchant_map"
