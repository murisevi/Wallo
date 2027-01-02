"""Movements in several currencies: they must match a row-by-row conversion."""

import csv
import random
import uuid
from collections import defaultdict
from collections.abc import AsyncGenerator, Callable, Iterable
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.models import User
from app.auth.service import create_user_session
from app.banking.models import BankAccount, BankConnection
from app.budgets.models import Budget
from app.budgets.service import get_monthly_summary
from app.categories.models import Category
from app.dashboard.service import DashboardService
from app.exchange_rates.models import ExchangeRate
from app.reports import service
from app.reports.schemas import PeriodEnum
from app.transactions.models import Transaction
from app.transactions.service import get_transactions
from tests.conftest import TestSessionLocal, engine_test
from tests.dashboard.test_dashboard_queries import record_queries

TODAY = date.today()
DAY = timedelta(days=1)
# The franc has no exchange rate, so nothing of its account may count.
BALANCES = {"EUR": "5432.10", "DKK": "1234.56", "USD": "-77.70", "XAF": "90000.00"}
FIRST_RATES = {"DKK": "7.4600", "USD": "1.0800"}
CASES = [
    (PeriodEnum.week, TODAY),
    (PeriodEnum.month, TODAY),
    (PeriodEnum.quarter, TODAY),
    (PeriodEnum.year, TODAY),
    (PeriodEnum.year, date(TODAY.year - 1, 6, 1)),
    (PeriodEnum.month, date(TODAY.year + 1, 1, 1)),
]


@dataclass
class Row:
    currency: str
    day: date
    amount: Decimal
    category: str | None
    in_euros: Decimal | None

    @property
    def is_refund(self) -> bool:
        """What comes into the category of an expense is money given back."""
        return self.amount > 0 and self.category == "Ocio"


@dataclass
class Books:
    user_id: uuid.UUID
    rows: list[Row]
    to_euros: Callable[[Decimal, str, date], Decimal | None]


@pytest.fixture
async def db() -> AsyncGenerator[AsyncSession, None]:
    async with TestSessionLocal() as session:
        yield session


async def add_accounts(db: AsyncSession, balances: dict[str, str]) -> list[BankAccount]:
    """A new user with one account in each currency."""
    user = User(email=f"{uuid.uuid4()}@example.com", name="T", hashed_password="x")  # noqa: S106
    db.add(user)
    await db.flush()
    connection = BankConnection(
        user_id=user.id, bank_name="B", bank_country="DK", status="active"
    )
    db.add(connection)
    await db.flush()
    accounts = [
        BankAccount(
            user_id=user.id,
            connection_id=connection.id,
            external_uid=uuid.uuid4().hex,
            currency=currency,
            iban="DK00",
            balance_amount=Decimal(balance),
        )
        for currency, balance in balances.items()
    ]
    db.add_all(accounts)
    await db.flush()
    return accounts


def movement(
    account: BankAccount, day: date, amount: Decimal, category: Category | None = None
) -> Transaction:
    return Transaction(
        user_id=account.user_id,
        account_id=account.id,
        amount=amount,
        currency=account.currency,
        date=day,
        description="Compra" if amount < 0 else "Abono",
        category_id=category.id if category else None,
        credit_debit_indicator="CRDT" if amount > 0 else "DBIT",
        status="BOOK",
    )


@pytest.fixture
async def books(db: AsyncSession) -> Books:
    rng = random.Random(7)  # noqa: S311 - repeatable test data
    rates: dict[str, dict[date, Decimal]] = {code: {} for code in FIRST_RATES}
    for code, first in FIRST_RATES.items():
        rate = Decimal(first)
        for offset in range(-800, 1):
            day = TODAY + offset * DAY
            rate += Decimal(rng.randint(-40, 41)).scaleb(-4)
            if day.weekday() < 5:  # As the ECB: nothing on weekends
                rates[code][day] = rate
                db.add(ExchangeRate(currency=code, rate_date=day, rate=rate))

    def to_euros(amount: Decimal, currency: str, day: date) -> Decimal | None:
        if currency == "EUR":
            return amount
        if currency not in rates:
            return None
        while day not in rates[currency]:
            day -= DAY
        value = amount / rates[currency][day]
        return value.quantize(Decimal("0.01"), ROUND_HALF_UP)

    categories = [
        Category(name=name, icon="x", type="income" if name == "Nómina" else "expense")
        for name in ("Ocio", "Nómina", "Inversión")
    ]
    db.add_all(categories)
    accounts = await add_accounts(db, BALANCES)
    rows = []
    for account in accounts:
        for _ in range(300):
            category = rng.choice([None, *categories])
            day = TODAY + rng.randint(-760, 30) * DAY
            amount = Decimal(rng.randint(-20000, 15000)).scaleb(-2)
            db.add(movement(account, day, amount, category))
            euros = to_euros(amount, account.currency, day)
            name = category.name if category else None
            rows.append(Row(account.currency, day, amount, name, euros))
    await db.commit()
    return Books(accounts[0].user_id, rows, to_euros)


def add_up(amounts: Iterable[Decimal | None]) -> Decimal:
    return sum((amount for amount in amounts if amount is not None), Decimal(0))


@pytest.mark.parametrize(("period", "ref"), CASES)
async def test_reports_match_the_row_by_row_conversion(
    db: AsyncSession, books: Books, period: PeriodEnum, ref: date
) -> None:
    start, end = service._get_date_range(period, ref)
    counted = [
        row
        for row in books.rows
        if start <= row.day <= end
        and row.category != "Inversión"
        and row.in_euros is not None
    ]
    spent: dict[str, Decimal] = defaultdict(Decimal)
    earned: dict[str, Decimal] = defaultdict(Decimal)
    for row in counted:
        assert row.in_euros is not None
        if row.amount < 0 or row.is_refund:
            spent[row.category or "Sin categoría"] -= row.in_euros
        elif row.amount > 0:
            earned[row.category or "Sin categoría"] += row.in_euros

    result = await service.get_overview(db, books.user_id, period, ref)

    assert {c.name: c.amount for c in result.spending.categories} == spent
    assert result.spending.total_spending == add_up(spent.values())
    assert {c.name: c.amount for c in result.income.categories} == earned
    assert result.income.total_income == add_up(earned.values())
    assert result.unconverted_currencies == ["XAF"]

    def balance_on(day: date) -> Decimal:
        """What each account had that day, at the rate of that day."""
        day = min(day, TODAY)
        return add_up(
            books.to_euros(
                Decimal(balance)
                - add_up(
                    row.amount
                    for row in books.rows
                    if row.currency == currency and day < row.day <= TODAY
                ),
                currency,
                day,
            )
            for currency, balance in BALANCES.items()
        )

    assert result.balance.start_balance == balance_on(start - DAY)
    buckets = service._ordered_buckets(start, end, period)
    limits = [first for _, first in buckets[1:]] + [end + DAY]
    started = [
        (bucket, limit)
        for bucket, limit in zip(buckets, limits, strict=True)
        if bucket[1] <= TODAY
    ]
    points = zip(
        started,
        result.income_vs_expenses.data_points,
        result.balance.data_points,
        strict=True,
    )
    for ((_, first), limit), flow, balance in points:
        inside = [row for row in counted if first <= row.day < limit]
        income = [r for r in inside if r.amount > 0 and not r.is_refund]
        assert flow.income == add_up(r.in_euros for r in income)
        assert flow.expenses == -add_up(r.in_euros for r in inside if r not in income)
        assert balance.balance == balance_on(limit - DAY)


async def test_the_reports_end_with_the_balance_of_the_dashboard(
    db: AsyncSession, books: Books
) -> None:
    report = await service.get_overview(db, books.user_id, PeriodEnum.month, TODAY)
    dashboard = await DashboardService(db).get_dashboard(books.user_id, "EUR")

    assert report.balance.end_balance == dashboard.total_balance


async def test_cashflow_and_csv_are_converted(db: AsyncSession, books: Books) -> None:
    args = (db, books.user_id, PeriodEnum.year, TODAY)
    start, end = service._get_date_range(PeriodEnum.year, TODAY)
    rows = [row for row in books.rows if start <= row.day <= end]

    cashflow = await service.get_cashflow(*args)
    non_inv = [row for row in rows if row.category != "Inversión"]
    earned = [row for row in non_inv if row.amount > 0 and not row.is_refund]
    income = add_up(row.in_euros for row in earned)
    spent: dict[str | None, Decimal] = defaultdict(Decimal)
    for row in non_inv:
        if row not in earned and row.in_euros is not None:
            spent[row.category] -= row.in_euros
    invested = -add_up(row.in_euros for row in rows if row.category == "Inversión")
    assert sum((item.amount for item in cashflow.income), Decimal(0)) == income
    assert sorted(item.amount for item in cashflow.expenses) == sorted(
        amount for amount in spent.values() if amount != 0
    )
    assert cashflow.invested == invested
    assert cashflow.left_in_accounts == income - add_up(spent.values()) - invested
    left, right = service.cashflow_sides(cashflow)
    assert sum((amount for _, amount in left), Decimal(0)) == sum(
        (amount for _, amount in right), Decimal(0)
    )

    raw_csv = (await service.export_transactions_csv(*args)).getvalue()
    assert raw_csv.startswith("\ufeff")
    header, *lines = csv.reader(raw_csv.lstrip("\ufeff").splitlines(), delimiter=";")
    assert header[4:] == ["Importe", "Moneda", "Importe (EUR)", "Cuenta como"]
    assert sorted(tuple(line[4:7]) for line in lines) == sorted(
        (
            str(row.amount).replace(".", ","),
            row.currency,
            "" if row.in_euros is None else str(row.in_euros).replace(".", ","),
        )
        for row in rows
    )


async def test_the_balance_follows_the_rate_without_movements(
    db: AsyncSession,
) -> None:
    """With today's rate for the past, January would not show what there was."""
    [account] = await add_accounts(db, {"USD": "100.00"})
    for day, rate in ((date(2025, 1, 31), "1.0000"), (date(2025, 2, 28), "1.2500")):
        db.add(ExchangeRate(currency="USD", rate_date=day, rate=Decimal(rate)))
    await db.commit()

    report = await service.get_balance_evolution(
        db, account.user_id, PeriodEnum.quarter, date(2025, 2, 1)
    )

    assert [point.balance for point in report.data_points] == [
        Decimal("100.00"),
        Decimal("80.00"),
        Decimal("80.00"),
    ]


async def test_the_rates_take_one_query(db: AsyncSession, books: Books) -> None:
    with record_queries(engine_test) as log:
        await service.get_overview(db, books.user_id, PeriodEnum.year, TODAY)

    # The aggregation, the current balance, the rates of every month, the savings and
    # the transfers.
    assert len(log.statements) == 5


async def test_budgets_count_what_was_spent_in_other_currencies(
    db: AsyncSession,
) -> None:
    euros, kroner, francs = await add_accounts(
        db, {"EUR": "0.00", "DKK": "0.00", "XAF": "0.00"}
    )
    food = Category(name="Comida", icon="x", type="expense")
    db.add(food)
    await db.flush()
    friday, sunday = date(2025, 3, 7), date(2025, 3, 9)
    db.add_all(
        [
            Budget(
                user_id=euros.user_id,
                category_id=food.id,
                amount_limit=Decimal("100.00"),
                month=3,
                year=2025,
            ),
            ExchangeRate(currency="DKK", rate_date=friday, rate=Decimal("7.5000")),
            movement(euros, friday, Decimal("-20.00"), food),
            movement(kroner, sunday, Decimal("-150.00"), food),
            movement(francs, friday, Decimal("-5000.00"), food),
        ]
    )
    await db.commit()

    summary = await get_monthly_summary(db, euros.user_id, 3, 2025)

    assert summary.total_spent == summary.budgets[0].amount_spent == Decimal("40.00")
    assert summary.percentage == 40.0
    assert summary.unconverted_currencies == ["XAF"]


async def test_each_movement_comes_with_its_amount_in_euros(
    client: AsyncClient, db: AsyncSession
) -> None:
    euros, kroner, francs = await add_accounts(
        db, {"EUR": "0.00", "DKK": "0.00", "XAF": "0.00"}
    )
    day = date(2025, 3, 7)
    db.add_all(
        [
            ExchangeRate(currency="DKK", rate_date=day, rate=Decimal("7.5000")),
            movement(euros, day, Decimal("-20.00")),
            movement(kroner, day, Decimal("-150.00")),
            movement(francs, day, Decimal("-5000.00")),
        ]
    )
    await db.commit()
    expected = {"EUR": "-20.00", "DKK": "-20.00", "XAF": "None"}

    listed = await get_transactions(db, euros.user_id)
    dashboard = await DashboardService(db).get_dashboard(euros.user_id, "EUR")
    for items in (listed.transactions, dashboard.recent_transactions):
        assert {item.currency: str(item.amount_eur) for item in items} == expected

    # Also in the answer to a change of category, which replaces the one on screen.
    id_ = await db.scalar(select(Transaction.id).where(Transaction.currency == "DKK"))
    token, _ = await create_user_session(db, euros.user_id)
    await db.commit()
    response = await client.patch(
        f"/api/v1/transactions/{id_}",
        json={"category_id": None},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert response.status_code == 200
    body = response.json()
    assert (body["amount"], body["amount_eur"]) == ("-150.00", "-20.00")
    assert body["account_iban"] == "DK00"


async def test_unconverted_movements_reported_even_without_account_in_that_currency(
    db: AsyncSession,
) -> None:
    """E9: a EUR account with 3 SEK movements without a rate must report SEK: 3."""
    from app.transfers.models import Transfer

    [eur_account] = await add_accounts(db, {"EUR": "1000.00"})
    march = date(2025, 3, 15)

    def sek(day: date, amount: str, status: str = "BOOK") -> Transaction:
        val = Decimal(amount)
        return Transaction(
            user_id=eur_account.user_id,
            account_id=eur_account.id,
            amount=val,
            currency="SEK",
            date=day,
            description="Compra SEK",
            credit_debit_indicator="CRDT" if val > 0 else "DBIT",
            status=status,
        )

    transfer_out = sek(date(2025, 3, 10), "-200.00")
    transfer_in = sek(date(2025, 3, 10), "200.00")
    db.add_all(
        [
            # 3 counting movements in March (2 expenses + 1 income)
            sek(date(2025, 3, 5), "-100.00"),
            sek(date(2025, 3, 6), "-50.00"),
            sek(date(2025, 3, 7), "30.00"),
            # Non-counting SEK movements in March must NOT inflate the count
            sek(date(2025, 3, 8), "-75.00", status="CNCL"),
            sek(date(2025, 3, 9), "0.00"),
            transfer_out,
            transfer_in,
            # SEK movement in another month must NOT be counted in March
            sek(date(2025, 2, 20), "-80.00"),
            # Ordinary EUR movement in March
            movement(eur_account, date(2025, 3, 12), Decimal("-40.00")),
        ]
    )
    await db.flush()
    db.add(
        Transfer(
            user_id=eur_account.user_id,
            outflow_id=transfer_out.id,
            inflow_id=transfer_in.id,
            status="active",
            reason="manual",
        )
    )
    await db.commit()

    overview = await service.get_overview(
        db, eur_account.user_id, PeriodEnum.month, march
    )
    assert overview.spending.total_spending == Decimal("40.00")
    assert overview.unconverted_currencies == ["SEK"]
    assert overview.unconverted_counts == {"SEK": 3}

    # In April (no SEK movements and no SEK account), no warning at all.
    april = await service.get_overview(
        db, eur_account.user_id, PeriodEnum.month, date(2025, 4, 15)
    )
    assert april.unconverted_currencies == []
    assert april.unconverted_counts == {}


async def test_unconverted_combines_account_balances_and_period_movements(
    db: AsyncSession,
) -> None:
    """An unconverted XAF account plus SEK movements and a historical DKK gap."""
    eur_account, _xaf_account = await add_accounts(
        db, {"EUR": "500.00", "XAF": "10000.00"}
    )
    # DKK only has a rate from March 15 onwards, so March 1 has no rate.
    db.add(
        ExchangeRate(
            currency="DKK", rate_date=date(2025, 3, 15), rate=Decimal("7.4600")
        )
    )
    db.add_all(
        [
            Transaction(
                user_id=eur_account.user_id,
                account_id=eur_account.id,
                amount=Decimal("-100.00"),
                currency="SEK",
                date=date(2025, 3, 2),
                description="SEK 1",
                credit_debit_indicator="DBIT",
                status="BOOK",
            ),
            Transaction(
                user_id=eur_account.user_id,
                account_id=eur_account.id,
                amount=Decimal("-50.00"),
                currency="SEK",
                date=date(2025, 3, 3),
                description="SEK 2",
                credit_debit_indicator="DBIT",
                status="BOOK",
            ),
            Transaction(
                user_id=eur_account.user_id,
                account_id=eur_account.id,
                amount=Decimal("-74.60"),
                currency="DKK",
                date=date(2025, 3, 1),
                description="DKK before first rate",
                credit_debit_indicator="DBIT",
                status="BOOK",
            ),
            Transaction(
                user_id=eur_account.user_id,
                account_id=eur_account.id,
                amount=Decimal("-74.60"),
                currency="DKK",
                date=date(2025, 3, 16),
                description="DKK after first rate",
                credit_debit_indicator="DBIT",
                status="BOOK",
            ),
        ]
    )
    await db.commit()

    overview = await service.get_overview(
        db, eur_account.user_id, PeriodEnum.month, date(2025, 3, 15)
    )
    assert overview.spending.total_spending == Decimal("10.00")
    assert overview.unconverted_currencies == ["DKK", "SEK", "XAF"]
    assert overview.unconverted_counts == {"DKK": 1, "SEK": 2}
