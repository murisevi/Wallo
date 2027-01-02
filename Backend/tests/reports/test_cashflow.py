"""Tests for cashflow aggregation and Rule 5.2 Sankey balance invariants."""

from __future__ import annotations

import random
import uuid
from collections.abc import AsyncGenerator
from datetime import date
from decimal import Decimal

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.models import User
from app.auth.service import create_user_session
from app.banking.models import BankAccount, BankConnection
from app.categories.models import Category
from app.categories.seed import seed_default_categories
from app.exchange_rates.models import ExchangeRate
from app.refunds.service import match_refunds
from app.reports import service
from app.reports.schemas import CashflowCategory, CashflowResponse, PeriodEnum
from app.transactions.models import Transaction
from tests.conftest import TestSessionLocal, engine_test
from tests.dashboard.test_dashboard_queries import record_queries

DAY = date(2026, 11, 15)


@pytest.fixture
async def db() -> AsyncGenerator[AsyncSession, None]:
    async with TestSessionLocal() as session:
        yield session


async def _setup(
    db: AsyncSession,
) -> tuple[User, BankAccount, dict[str, uuid.UUID]]:
    cats = await seed_default_categories(db)
    user = User(
        email=f"{uuid.uuid4().hex}@example.com",
        hashed_password="x",  # noqa: S106
        name="Ana",
    )
    db.add(user)
    await db.flush()
    conn = BankConnection(
        user_id=user.id, bank_name="Banco", bank_country="ES", status="active"
    )
    db.add(conn)
    await db.flush()
    account = BankAccount(
        user_id=user.id,
        connection_id=conn.id,
        external_uid=uuid.uuid4().hex,
        currency="EUR",
        balance_amount=Decimal("5000.00"),
    )
    db.add(account)
    await db.flush()
    return user, account, cats


def _txn(
    account: BankAccount,
    amount: str,
    *,
    category_id: uuid.UUID | None = None,
    creditor: str | None = None,
    debtor: str | None = None,
    description: str = "Movimiento",
    code: str = "CARD_PAYMENT",
    day: date = DAY,
) -> Transaction:
    val = Decimal(amount)
    return Transaction(
        user_id=account.user_id,
        account_id=account.id,
        amount=val,
        currency=account.currency,
        date=day,
        description=description,
        creditor_name=creditor,
        debtor_name=debtor,
        bank_transaction_code=code,
        category_id=category_id,
        credit_debit_indicator="CRDT" if val > 0 else "DBIT",
        status="BOOK",
    )


def _sides_map(flow: CashflowResponse) -> tuple[dict[str, Decimal], dict[str, Decimal]]:
    left, right = service.cashflow_sides(flow)
    left_sum = sum((v for _, v in left), Decimal(0))
    right_sum = sum((v for _, v in right), Decimal(0))
    assert left_sum == right_sum
    assert all(v > 0 for _, v in left)
    assert all(v > 0 for _, v in right)
    return dict(left), dict(right)


async def test_surplus_shows_invested_and_left_in_accounts(db: AsyncSession) -> None:
    user, account, cats = await _setup(db)
    db.add_all(
        [
            _txn(
                account,
                "3000.00",
                category_id=cats["Nómina"],
                creditor="Titular Propio",
                debtor="Empresa SA",
            ),
            _txn(account, "-1200.00", category_id=cats["Vivienda"]),
            _txn(account, "-500.00", category_id=cats["Inversión"]),
        ]
    )
    await db.commit()

    with record_queries(engine_test) as log:
        flow = await service.get_cashflow(db, user.id, PeriodEnum.month, DAY)
    assert len(log.statements) == 1

    # E2: income groups by category ("Sueldo"), not creditor_name ("Titular Propio").
    left, right = _sides_map(flow)
    assert left == {"Sueldo": Decimal("3000.00")}
    assert right == {
        "Vivienda": Decimal("1200.00"),
        "Invertido": Decimal("500.00"),
        "Queda en cuentas": Decimal("1300.00"),
    }


async def test_high_investment_draws_from_savings_example_5_2(db: AsyncSession) -> None:
    """Exact example from informe.md 5.2: income 3000, spent 2500, invested 1000."""
    user, account, cats = await _setup(db)
    db.add_all(
        [
            _txn(account, "3000.00", category_id=cats["Nómina"]),
            _txn(account, "-2500.00", category_id=cats["Vivienda"]),
            _txn(account, "-1000.00", category_id=cats["Inversión"]),
        ]
    )
    await db.commit()

    flow = await service.get_cashflow(db, user.id, PeriodEnum.month, DAY)
    left, right = _sides_map(flow)
    assert left == {"Sueldo": Decimal("3000.00"), "De tus ahorros": Decimal("500.00")}
    assert right == {"Vivienda": Decimal("2500.00"), "Invertido": Decimal("1000.00")}


async def test_deficit_draws_from_savings(db: AsyncSession) -> None:
    user, account, cats = await _setup(db)
    db.add_all(
        [
            _txn(account, "1500.00", category_id=cats["Nómina"]),
            _txn(account, "-2200.00", category_id=cats["Vivienda"]),
        ]
    )
    await db.commit()

    flow = await service.get_cashflow(db, user.id, PeriodEnum.month, DAY)
    left, right = _sides_map(flow)
    assert left == {"Sueldo": Decimal("1500.00"), "De tus ahorros": Decimal("700.00")}
    assert right == {"Vivienda": Decimal("2200.00")}


async def test_no_income_is_not_empty_and_uses_savings(db: AsyncSession) -> None:
    user, account, cats = await _setup(db)
    db.add_all(
        [
            _txn(account, "-450.00", category_id=cats["Alimentación"]),
            _txn(account, "-200.00", category_id=cats["Inversión"]),
        ]
    )
    await db.commit()

    flow = await service.get_cashflow(db, user.id, PeriodEnum.month, DAY)
    left, right = _sides_map(flow)
    assert left == {"De tus ahorros": Decimal("650.00")}
    assert right == {
        "Supermercado y alimentación": Decimal("450.00"),
        "Invertido": Decimal("200.00"),
    }


async def test_no_expenses_is_not_empty_and_stays_in_accounts(db: AsyncSession) -> None:
    user, account, cats = await _setup(db)
    db.add(_txn(account, "2000.00", category_id=cats["Nómina"]))
    await db.commit()

    flow = await service.get_cashflow(db, user.id, PeriodEnum.month, DAY)
    left, right = _sides_map(flow)
    assert left == {"Sueldo": Decimal("2000.00")}
    assert right == {"Queda en cuentas": Decimal("2000.00")}


async def test_negative_category_and_unassigned_refund_move_to_left(
    db: AsyncSession,
) -> None:
    user, account, cats = await _setup(db)
    db.add_all(
        [
            _txn(account, "2000.00", category_id=cats["Nómina"]),
            _txn(account, "-600.00", category_id=cats["Alimentación"]),
            _txn(account, "-30.00", category_id=cats["Ropa"]),
            _txn(account, "150.00", category_id=cats["Ropa"]),
            # Unassigned refund (no matching charge)
            _txn(account, "50.00", code="CARD_REFUND", description="DEVOLUCION"),
        ]
    )
    await db.flush()
    await match_refunds(db, user.id)
    await db.commit()

    flow = await service.get_cashflow(db, user.id, PeriodEnum.month, DAY)
    left, right = _sides_map(flow)
    assert left == {
        "Sueldo": Decimal("2000.00"),
        "Devolución: Ropa y calzado": Decimal("120.00"),
        "Devoluciones sin asignar": Decimal("50.00"),
    }
    assert right == {
        "Supermercado y alimentación": Decimal("600.00"),
        "Queda en cuentas": Decimal("1570.00"),
    }


async def test_net_investment_withdrawal_moves_to_left(db: AsyncSession) -> None:
    user, account, cats = await _setup(db)
    db.add_all(
        [
            _txn(account, "-200.00", category_id=cats["Inversión"]),
            _txn(account, "1000.00", category_id=cats["Retirada de inversión"]),
            _txn(account, "-300.00", category_id=cats["Alimentación"]),
        ]
    )
    await db.commit()

    flow = await service.get_cashflow(db, user.id, PeriodEnum.month, DAY)
    left, right = _sides_map(flow)
    assert left == {"Retirada de inversión": Decimal("800.00")}
    assert right == {
        "Supermercado y alimentación": Decimal("300.00"),
        "Queda en cuentas": Decimal("500.00"),
    }


def test_cashflow_sides_always_balance_across_one_thousand_random_periods() -> None:
    """Rule 5.2 must balance to the exact cent across 1,000 random periods."""
    rng = random.Random(42)  # noqa: S311 - deterministic property test

    for _ in range(1000):
        n_income = rng.randint(0, 6)
        n_expense = rng.randint(0, 12)
        income = [
            CashflowCategory(
                category_id=uuid.uuid4() if i > 0 else None,
                label=f"Ingreso {i}",
                amount=Decimal(rng.randint(1, 500000)).scaleb(-2),
                color="#10B981",
            )
            for i in range(n_income)
        ]
        expenses: list[CashflowCategory] = []
        for i in range(n_expense):
            cents = rng.randint(-150000, 300000)
            if cents == 0:
                continue
            expenses.append(
                CashflowCategory(
                    category_id=uuid.uuid4() if i > 0 else None,
                    label=f"Gasto {i}",
                    amount=Decimal(cents).scaleb(-2),
                    color="#3B82F6",
                )
            )
        unassigned = (
            Decimal(rng.randint(0, 50000)).scaleb(-2)
            if rng.random() < 0.4
            else Decimal("0")
        )
        invested = (
            Decimal(rng.randint(-200000, 300000)).scaleb(-2)
            if rng.random() < 0.6
            else Decimal("0")
        )
        total_income = sum((item.amount for item in income), Decimal(0))
        net_spending = sum((item.amount for item in expenses), Decimal(0)) - unassigned
        left_in_accounts = total_income - net_spending - invested

        flow = CashflowResponse(
            income=income,
            expenses=expenses,
            unassigned_refunds=unassigned,
            invested=invested,
            left_in_accounts=left_in_accounts,
        )
        left, right = service.cashflow_sides(flow)
        left_total = sum((v for _, v in left), Decimal(0))
        right_total = sum((v for _, v in right), Decimal(0))
        assert left_total == right_total
        assert all(v > 0 for _, v in left)
        assert all(v > 0 for _, v in right)
        has_any = bool(income or expenses or unassigned != 0 or invested != 0)
        if has_any:
            assert left and right
            assert left_total > 0
        else:
            assert left == [] and right == []


async def test_cashflow_matches_overview_with_multicurrency_and_404_removed_sankey(
    client: AsyncClient, db: AsyncSession
) -> None:
    user, eur_account, cats = await _setup(db)
    dkk_account = BankAccount(
        user_id=user.id,
        connection_id=eur_account.connection_id,
        external_uid=uuid.uuid4().hex,
        currency="DKK",
        balance_amount=Decimal("7500.00"),
    )
    xaf_account = BankAccount(
        user_id=user.id,
        connection_id=eur_account.connection_id,
        external_uid=uuid.uuid4().hex,
        currency="XAF",
        balance_amount=Decimal("50000.00"),
    )
    custom_income = Category(
        name="Nómina",
        icon="x",
        type="income",
        is_custom=True,
        user_id=user.id,
        color="#ABCDEF",
    )
    db.add_all(
        [
            dkk_account,
            xaf_account,
            custom_income,
            ExchangeRate(currency="DKK", rate_date=DAY, rate=Decimal("7.5000")),
        ]
    )
    await db.flush()
    db.add_all(
        [
            _txn(eur_account, "2000.00", category_id=cats["Nómina"]),
            _txn(dkk_account, "750.00", category_id=custom_income.id),
            _txn(dkk_account, "-150.00", category_id=cats["Alimentación"]),
            _txn(dkk_account, "-750.00", category_id=cats["Inversión"]),
            # XAF has no rate: must never be added 1:1.
            _txn(xaf_account, "-9999.00", category_id=cats["Ocio"]),
        ]
    )
    token, _ = await create_user_session(db, user.id, label="test")
    await db.commit()

    overview = await service.get_overview(db, user.id, PeriodEnum.month, DAY)
    flow = await service.get_cashflow(db, user.id, PeriodEnum.month, DAY)

    assert sum((i.amount for i in flow.income), Decimal(0)) == (
        overview.income.total_income
    )
    assert len(flow.income) == 2  # system Nómina and custom Nómina stay distinct
    assert sum((e.amount for e in flow.expenses), Decimal(0)) == (
        overview.spending.total_spending + overview.spending.unassigned_refunds
    )
    assert flow.invested == Decimal("100.00")
    assert flow.left_in_accounts == Decimal("1980.00")
    _sides_map(flow)

    resp = await client.get(
        "/api/v1/reports/cashflow-sankey?period=month",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 404
