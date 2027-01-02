"""The reports are aggregated in SQL. They must match a row-by-row calculation."""

from __future__ import annotations

import csv
import random
import uuid
from collections import defaultdict
from collections.abc import AsyncGenerator
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.models import User
from app.auth.service import create_user_session
from app.banking.models import BankAccount, BankConnection
from app.categories.catalog import CATALOG, NON_SPENDING_CATEGORIES
from app.categories.models import Category
from app.reports import service
from app.reports.schemas import CategorySpending, PeriodEnum
from app.transactions.models import Transaction
from tests.conftest import TestSessionLocal, engine_test
from tests.dashboard.test_dashboard_queries import record_queries

TODAY = date.today()
BALANCE = Decimal("5432.10")
INCOME = {"Nómina", "Retirada de inversión"}
CASES = [
    (PeriodEnum.week, TODAY),
    (PeriodEnum.month, TODAY),
    (PeriodEnum.month, date(TODAY.year - 1, 2, 28)),
    (PeriodEnum.quarter, TODAY),
    (PeriodEnum.year, TODAY),
    (PeriodEnum.year, date(TODAY.year - 1, 6, 1)),
    (PeriodEnum.month, date(TODAY.year + 1, 1, 1)),
]


@dataclass
class Row:
    day: date
    amount: Decimal
    category: str | None
    payer: str

    @property
    def is_income(self) -> bool:
        """What comes into the category of an expense is money given back."""
        return self.amount > 0 and (self.category is None or self.category in INCOME)


@dataclass
class Books:
    user_id: uuid.UUID
    rows: list[Row]

    def between(self, start: date, end: date) -> list[Row]:
        return [row for row in self.rows if start <= row.day <= end]


@pytest.fixture
async def db() -> AsyncGenerator[AsyncSession, None]:
    async with TestSessionLocal() as session:
        yield session


@pytest.fixture
async def books(db: AsyncSession) -> Books:
    """Two years of movements, plus others that no report may count."""
    rng = random.Random(7)  # noqa: S311 - repeatable test data
    names = ["Ocio", "Nómina", "Ropa", *sorted(NON_SPENDING_CATEGORIES)]
    categories = [
        Category(name=name, icon="x", type="income" if name in INCOME else "expense")
        for name in names
    ]
    users = [
        User(email=f"{i}-{uuid.uuid4()}@example.com", name="T", hashed_password="x")  # noqa: S106
        for i in range(2)
    ]
    db.add_all([*categories, *users])
    await db.flush()

    accounts = []
    for user, state in [
        (users[0], "active"),
        (users[0], "disconnected"),
        (users[1], "active"),
    ]:
        connection = BankConnection(
            user_id=user.id, bank_name="B", bank_country="ES", status=state
        )
        db.add(connection)
        await db.flush()
        account = BankAccount(
            user_id=user.id,
            connection_id=connection.id,
            external_uid=uuid.uuid4().hex,
            currency="EUR",
            iban="ES00",
            balance_amount=BALANCE,
        )
        db.add(account)
        accounts.append(account)
    await db.flush()

    rows: list[Row] = []
    for account in accounts:
        for i in range(600):
            category = rng.choice([None, *categories])
            amount = Decimal(rng.randint(-20000, 15000)).scaleb(-2)
            row = Row(
                day=TODAY + timedelta(days=rng.randint(-760, 45)),
                amount=Decimal("0.00") if i % 97 == 0 else amount,
                category=category.name if category else None,
                payer=rng.choice(["Acme", "Pagador " + "largo " * 9, "Vecino"]),
            )
            db.add(
                Transaction(
                    user_id=account.user_id,
                    account_id=account.id,
                    amount=row.amount,
                    currency="EUR",
                    date=row.day,
                    description=row.payer,
                    category_id=category.id if category else None,
                    credit_debit_indicator="CRDT" if row.amount > 0 else "DBIT",
                    status="BOOK",
                )
            )
            if account is accounts[0]:
                rows.append(row)
    await db.commit()
    return Books(users[0].id, rows)


def by_label(items: list[tuple[str, Decimal]]) -> dict[str, Decimal]:
    totals: dict[str, Decimal] = defaultdict(Decimal)
    for label, amount in items:
        totals[label] += amount
    return dict(totals)


def amounts(categories: list[CategorySpending]) -> dict[str, Decimal]:
    return {item.name: item.amount for item in categories}


def displayed(name: str | None) -> str:
    """What the user reads for a category of the system."""
    entries = {entry.name: entry.display_name for entry in CATALOG}
    return entries[name] if name else "Sin categoría"


@pytest.mark.parametrize(("period", "ref"), CASES)
async def test_overview_matches_the_row_by_row_calculation(
    db: AsyncSession, books: Books, period: PeriodEnum, ref: date
) -> None:
    start, end = service._get_date_range(period, ref)
    counted = [
        row
        for row in books.between(start, end)
        if row.category not in NON_SPENDING_CATEGORIES
    ]

    result = await service.get_overview(db, books.user_id, period, ref)

    expected = by_label(
        [
            (r.category or "Sin categoría", -r.amount)
            for r in counted
            if r.amount and not r.is_income
        ]
    )
    assert amounts(result.spending.categories) == expected
    assert result.spending.total_spending == sum(expected.values(), Decimal(0))
    assert result.spending.unassigned_refunds == 0
    ranking = [item.amount for item in result.spending.categories]
    assert ranking == sorted(ranking, reverse=True)

    expected = by_label(
        [(r.category or "Sin categoría", r.amount) for r in counted if r.is_income]
    )
    assert amounts(result.income.categories) == expected
    assert result.income.total_income == sum(expected.values(), Decimal(0))

    buckets = service._ordered_buckets(start, end, period)
    limits = [first for _, first in buckets[1:]] + [end + timedelta(days=1)]
    started = [
        (bucket, limit)
        for bucket, limit in zip(buckets, limits, strict=True)
        if bucket[1] <= TODAY
    ]
    settled = [row for row in books.rows if start <= row.day <= TODAY]
    opening = BALANCE - sum((row.amount for row in settled), Decimal(0))
    assert result.balance.start_balance == opening
    points = zip(
        started,
        result.income_vs_expenses.data_points,
        result.balance.data_points,
        strict=True,
    )
    for ((label, first), limit), flow, balance in points:
        inside = [row for row in counted if first <= row.day < limit]
        assert flow.label == balance.label == label
        assert flow.income == sum((r.amount for r in inside if r.is_income), Decimal(0))
        assert flow.expenses == -sum(
            (r.amount for r in inside if not r.is_income), Decimal(0)
        )
        until = sum((row.amount for row in settled if row.day < limit), Decimal(0))
        assert balance.balance == opening + until


async def test_single_reports_agree_with_the_overview(
    db: AsyncSession, books: Books
) -> None:
    args = (db, books.user_id, PeriodEnum.quarter, TODAY)
    overview = await service.get_overview(*args)

    assert overview.spending == await service.get_spending_by_category(*args)
    assert overview.income == await service.get_income_by_category(*args)
    assert overview.income_vs_expenses == await service.get_income_vs_expenses(*args)
    assert overview.balance == await service.get_balance_evolution(*args)


async def test_cashflow_matches_row_by_row_and_balances(
    db: AsyncSession, books: Books
) -> None:
    args = (db, books.user_id, PeriodEnum.year, TODAY)
    rows = books.between(*service._get_date_range(PeriodEnum.year, TODAY))

    cashflow = await service.get_cashflow(*args)

    counted = [r for r in rows if r.category not in NON_SPENDING_CATEGORIES]
    income = {
        label: amount
        for label, amount in by_label(
            [(displayed(r.category), r.amount) for r in counted if r.is_income]
        ).items()
        if amount != 0
    }
    assert {item.label: item.amount for item in cashflow.income} == income
    expenses = {
        label: amount
        for label, amount in by_label(
            [
                (displayed(r.category), -r.amount)
                for r in counted
                if r.amount and not r.is_income
            ]
        ).items()
        if amount != 0
    }
    assert {item.label: item.amount for item in cashflow.expenses} == expenses
    expected_invested = -sum(
        (r.amount for r in rows if r.category in NON_SPENDING_CATEGORIES),
        Decimal(0),
    )
    assert cashflow.unassigned_refunds == Decimal(0)
    assert cashflow.invested == expected_invested
    assert cashflow.left_in_accounts == (
        sum(income.values(), Decimal(0))
        - sum(expenses.values(), Decimal(0))
        - expected_invested
    )
    left, right = service.cashflow_sides(cashflow)
    assert sum((amount for _, amount in left), Decimal(0)) == sum(
        (amount for _, amount in right), Decimal(0)
    )


async def test_cashflow_is_empty_without_movements(
    db: AsyncSession, books: Books
) -> None:
    args = (db, books.user_id, PeriodEnum.month, date(2001, 1, 1))
    assert (await service.get_cashflow(*args)).model_dump() == {
        "income": [],
        "expenses": [],
        "unassigned_refunds": Decimal("0"),
        "invested": Decimal("0"),
        "left_in_accounts": Decimal("0"),
    }


async def test_csv_contains_every_movement(db: AsyncSession, books: Books) -> None:
    content = await service.export_transactions_csv(
        db, books.user_id, PeriodEnum.year, TODAY
    )
    raw = content.getvalue()
    assert raw.startswith("\ufeff")
    header, *lines = csv.reader(raw.lstrip("\ufeff").splitlines(), delimiter=";")
    rows = books.between(*service._get_date_range(PeriodEnum.year, TODAY))

    assert header[0] == "Fecha"
    assert header[-1] == "Cuenta como"
    assert [line[0] for line in lines] == sorted(line[0] for line in lines)

    def counts_as(row: Row) -> str:
        if row.amount == 0:
            return "Sin efecto"
        if row.category in NON_SPENDING_CATEGORIES:
            return "Inversión"
        if row.is_income:
            return "Ingreso"
        return "Gasto" if row.amount < 0 else "Devolución"

    assert sorted((*line[:3], line[4], line[-1]) for line in lines) == sorted(
        (
            r.day.isoformat(),
            r.payer,
            displayed(r.category),
            str(r.amount).replace(".", ","),
            counts_as(r),
        )
        for r in rows
    )


def test_csv_filename_uses_real_period() -> None:
    assert (
        service.csv_filename(PeriodEnum.month, date(2025, 11, 15))
        == "wallo_movimientos_2025-11.csv"
    )
    assert (
        service.csv_filename(PeriodEnum.quarter, date(2025, 10, 1))
        == "wallo_movimientos_2025-T4.csv"
    )
    assert (
        service.csv_filename(PeriodEnum.year, date(2025, 6, 1))
        == "wallo_movimientos_2025.csv"
    )
    assert (
        service.csv_filename(PeriodEnum.week, date(2026, 3, 10))
        == "wallo_movimientos_2026-03-08_2026-03-14.csv"
    )
    assert (
        service.csv_filename(PeriodEnum.week, date(2026, 2, 25))
        == "wallo_movimientos_2026-02-22_2026-02-28.csv"
    )


async def test_overview_endpoint_cost_and_isolation(
    client: AsyncClient, books: Books
) -> None:
    tokens: dict[uuid.UUID, str] = {}

    async def ensure_token(user_id: uuid.UUID) -> str:
        if user_id not in tokens:
            async with TestSessionLocal() as db:
                tok, _ = await create_user_session(db, user_id, label="test")
                await db.commit()
            tokens[user_id] = tok
        return tokens[user_id]

    await ensure_token(books.user_id)

    async def get(user_id: uuid.UUID, path: str) -> dict[str, object]:
        token = await ensure_token(user_id)
        response = await client.get(
            f"/api/v1/reports/{path}?period=quarter",
            headers={"Authorization": f"Bearer {token}"},
        )
        assert response.status_code == 200
        body: dict[str, object] = response.json()
        return body

    with record_queries(engine_test) as log:
        body = await get(books.user_id, "overview")
    # Authentication, the aggregation, the current balance, savings and transfers.
    assert len(log.statements) == 5
    assert set(body) == {
        "spending",
        "income",
        "income_vs_expenses",
        "balance",
        "transfers",
        "unconverted_currencies",
        "unconverted_counts",
        "pending_count",
    }

    async with TestSessionLocal() as db:
        stranger = User(email="s@example.com", name="S", hashed_password="x")  # noqa: S106
        db.add(stranger)
        await db.commit()
    assert await get(stranger.id, "cashflow") == {
        "income": [],
        "expenses": [],
        "unassigned_refunds": "0",
        "invested": "0",
        "left_in_accounts": "0",
    }

    token = await ensure_token(books.user_id)
    removed = await client.get(
        "/api/v1/reports/cashflow-sankey?period=quarter",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert removed.status_code == 404


async def test_future_buckets_are_omitted_mid_period(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Mid-period charts only include buckets whose first day is on or before today."""
    fixed_today = date(2026, 5, 10)

    class FixedDate(date):
        @classmethod
        def today(cls) -> FixedDate:
            return cls(fixed_today.year, fixed_today.month, fixed_today.day)

    monkeypatch.setattr(service, "date", FixedDate)

    user = User(email=f"{uuid.uuid4()}@example.com", name="T", hashed_password="x")  # noqa: S106
    db.add(user)
    await db.flush()
    connection = BankConnection(
        user_id=user.id, bank_name="B", bank_country="ES", status="active"
    )
    db.add(connection)
    await db.flush()
    account = BankAccount(
        user_id=user.id,
        connection_id=connection.id,
        external_uid=uuid.uuid4().hex,
        currency="EUR",
        iban="ES00",
        balance_amount=Decimal("1000.00"),
    )
    db.add(account)
    await db.flush()
    db.add_all(
        [
            Transaction(
                user_id=user.id,
                account_id=account.id,
                amount=Decimal("500.00"),
                currency="EUR",
                date=date(2026, 4, 5),
                description="Ingreso abril",
                credit_debit_indicator="CRDT",
                status="BOOK",
            ),
            Transaction(
                user_id=user.id,
                account_id=account.id,
                amount=Decimal("-120.00"),
                currency="EUR",
                date=date(2026, 5, 8),
                description="Gasto mayo",
                credit_debit_indicator="DBIT",
                status="BOOK",
            ),
        ]
    )
    await db.commit()

    expected_labels = [
        (PeriodEnum.quarter, fixed_today, ["ABR", "MAY"]),
        (PeriodEnum.year, fixed_today, ["ENE", "FEB", "MAR", "ABR", "MAY"]),
        (PeriodEnum.month, fixed_today, ["Semana 1", "Semana 2"]),
        (PeriodEnum.week, fixed_today, ["Día 8", "Día 9", "Día 10"]),
    ]
    for period, ref, labels in expected_labels:
        overview = await service.get_overview(db, user.id, period, ref)
        assert [p.label for p in overview.income_vs_expenses.data_points] == labels
        assert [p.label for p in overview.balance.data_points] == labels
        assert overview.balance.end_balance == Decimal("1000.00")
        assert overview.income_vs_expenses == await service.get_income_vs_expenses(
            db, user.id, period, ref
        )
        assert overview.balance == await service.get_balance_evolution(
            db, user.id, period, ref
        )


async def test_completely_future_period_returns_empty_series_without_error(
    client: AsyncClient, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A period wholly in the future produces empty time series and HTTP 200."""
    fixed_today = date(2026, 5, 10)

    class FixedDate(date):
        @classmethod
        def today(cls) -> FixedDate:
            return cls(fixed_today.year, fixed_today.month, fixed_today.day)

    monkeypatch.setattr(service, "date", FixedDate)

    user = User(email=f"{uuid.uuid4()}@example.com", name="T", hashed_password="x")  # noqa: S106
    db.add(user)
    await db.flush()
    connection = BankConnection(
        user_id=user.id, bank_name="B", bank_country="ES", status="active"
    )
    db.add(connection)
    await db.flush()
    account = BankAccount(
        user_id=user.id,
        connection_id=connection.id,
        external_uid=uuid.uuid4().hex,
        currency="EUR",
        iban="ES00",
        balance_amount=Decimal("2500.00"),
    )
    db.add(account)
    token, _ = await create_user_session(db, user.id, label="test")
    await db.commit()

    future_cases = [
        (PeriodEnum.week, date(2026, 5, 22)),
        (PeriodEnum.month, date(2026, 6, 1)),
        (PeriodEnum.quarter, date(2026, 7, 1)),
        (PeriodEnum.year, date(2027, 1, 1)),
    ]
    for period, ref in future_cases:
        overview = await service.get_overview(db, user.id, period, ref)
        assert overview.income_vs_expenses.data_points == []
        assert overview.balance.data_points == []
        assert overview.balance.start_balance == Decimal("2500.00")
        assert overview.balance.end_balance == Decimal("2500.00")
        assert overview.balance.total_change == Decimal("0.00")
        assert overview.balance.total_change_percent == 0.0

    response = await client.get(
        "/api/v1/reports/overview?period=quarter&date=2026-07-01",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["income_vs_expenses"]["data_points"] == []
    assert body["balance"]["data_points"] == []
