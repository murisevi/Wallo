"""What each movement counts as, and that every figure says the same.

Every name and amount is made up.
"""

import csv
import random
import uuid
from calendar import monthrange
from collections import defaultdict
from collections.abc import AsyncGenerator
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.accounting import classify
from app.banking.models import BankAccount
from app.budgets import service as budgets
from app.budgets.models import Budget
from app.categories.models import Category
from app.categories.service import correct_category
from app.exchange_rates.models import ExchangeRate
from app.refunds.models import Refund
from app.refunds.service import (
    load_standings,
    match_refunds,
    reject_refund,
    restore_refund,
)
from app.reports import service as reports
from app.reports.schemas import PeriodEnum, ReportsOverviewResponse
from app.transactions.models import Transaction
from app.transactions.schemas import TransactionCategoryUpdate
from app.transactions.service import get_transactions, update_transaction_category
from app.transfers.models import Transfer
from tests.conftest import engine_test
from tests.refunds.factories import DAY, links, movement, sync
from tests.servers import isolated_postgres
from tests.transfers.factories import add_account, add_user

NOVEMBER = date(2025, 11, 1)
DECEMBER = date(2025, 12, 1)


@pytest.fixture(params=["sqlite", "postgres"])
async def db(request: pytest.FixtureRequest) -> AsyncGenerator[AsyncSession, None]:
    # Without autoflush, as in production.
    if request.param == "sqlite":
        maker = async_sessionmaker(engine_test, expire_on_commit=False, autoflush=False)
        async with maker() as session:
            yield session
    else:
        async with isolated_postgres() as maker, maker() as session:
            yield session


@pytest.fixture
async def account(db: AsyncSession) -> BankAccount:
    return await add_account(db, await add_user(db), "Uno")


async def add_categories(db: AsyncSession, *names: str) -> list[Category]:
    income = {"Nómina", "Devoluciones", "Retirada de inversión"}
    categories = [
        Category(name=name, icon="x", type="income" if name in income else "expense")
        for name in names
    ]
    db.add_all(categories)
    await db.flush()
    return categories


async def month_of(
    db: AsyncSession, user_id: uuid.UUID, day: date
) -> ReportsOverviewResponse:
    """The report of that month, after checking that nothing contradicts it."""
    args = (db, user_id, PeriodEnum.month, day)
    report = await reports.get_overview(*args)
    spending = report.spending
    points = report.income_vs_expenses.data_points

    in_categories = sum((c.amount for c in spending.categories), Decimal(0))
    assert in_categories - spending.unassigned_refunds == spending.total_spending
    assert sum(point.expenses for point in points) == spending.total_spending
    assert sum(point.income for point in points) == report.income.total_income
    shares = sum(category.percentage for category in spending.categories)
    assert shares == 0 or abs(shares - 100) < 1

    csv_spent: dict[str, Decimal] = defaultdict(Decimal)
    csv_earned: dict[str, Decimal] = defaultdict(Decimal)
    csv_text = (
        (await reports.export_transactions_csv(*args)).getvalue().lstrip("\ufeff")
    )
    for row in csv.DictReader(csv_text.splitlines(), delimiter=";"):
        if not row["Importe (EUR)"]:
            continue  # Without an exchange rate it does not count anywhere
        euros = Decimal(row["Importe (EUR)"].replace(",", "."))
        if row["Cuenta como"] in ("Gasto", "Devolución", "Bonificación"):
            csv_spent[row["Categoría"]] -= euros
        elif row["Cuenta como"] == "Ingreso":
            csv_earned[row["Categoría"]] += euros
    assert -csv_spent.pop("Devoluciones sin asignar", 0) == spending.unassigned_refunds
    assert csv_spent == {c.display_name: c.amount for c in spending.categories}
    assert csv_earned == {c.display_name: c.amount for c in report.income.categories}

    summary = await budgets.get_monthly_summary(db, user_id, day.month, day.year)
    spent = {category.category_id: category.amount for category in spending.categories}
    for budget in summary.budgets:
        assert budget.amount_spent == spent.get(budget.category_id, 0)
    return report


def in_categories(report: ReportsOverviewResponse) -> dict[str, str]:
    return {c.name: str(c.amount) for c in report.spending.categories}


# ── One movement of each kind ─────────────────────────────────────────────────


async def test_what_each_movement_counts_as(
    db: AsyncSession, account: BankAccount
) -> None:
    """In the order of the rules: the first one that is true wins."""
    house, invest, refunds, payroll = await add_categories(
        db, "Vivienda", "Inversión", "Devoluciones", "Nómina"
    )
    own_refunds = Category(
        name="Devoluciones",
        icon="x",
        type="income",
        is_custom=True,
        user_id=account.user_id,
    )
    db.add(own_refunds)
    await db.flush()
    expected: dict[str, tuple[str, str | None, bool]] = {}
    links: list[Any] = []

    def add(
        text: str,
        amount: str,
        kind: str,
        category: Category | None = None,
        *,
        counts_in: Category | None = None,
        unassigned: bool = False,
        **values: Any,
    ) -> Transaction:
        row = movement(
            account,
            amount,
            text=text,
            category_id=category.id if category else None,
            **values,
        )
        db.add(row)
        where = None if unassigned else counts_in or category
        expected[text] = (kind, where.name if where else None, unassigned)
        return row

    def give_back(refund: Transaction, charge: Transaction | None, state: str) -> None:
        links.append(
            Refund(
                user_id=account.user_id,
                refund_id=refund.id,
                charge_id=charge.id if charge else None,
                status=state,
            )
        )

    # Nothing else matters if the bank did not carry it out.
    add("rejected", "-1.00", "cancelled", house, status="RJCT")
    add("cancelled", "1.00", "cancelled", status=" cncl ")
    give_back(
        add("cancelled refund", "2.00", "cancelled", status="CNCL"), None, "refund"
    )
    add("zero", "0.00", "nothing", house)
    sent = add("transfer", "-3.00", "transfer", house)
    links.append(Transfer(user_id=account.user_id, reason="own", outflow_id=sent.id))
    # A bill sent back: both are in the category of the bill.
    bill = add("bill", "-4.00", "returned", house)
    give_back(
        add("bill sent back", "4.00", "returned", counts_in=house), bill, "returned"
    )
    # Investments, also what comes back from one.
    bought = add("investment", "-5.00", "investment", invest)
    give_back(
        add("investment given back", "5.00", "investment", counts_in=invest),
        bought,
        "refund",
    )
    # Put by the user in the category of an expense, with a charge or without it.
    other = add("another charge", "-6.00", "expense", payroll)
    add("friend", "6.00", "refund", house)
    give_back(add("friend of a charge", "6.00", "refund", house), other, "refund")
    # Its own category says that it is a refund, or nothing.
    charge = add("charge", "-7.00", "expense", house)
    give_back(
        add("refund", "7.00", "refund", refunds, counts_in=house), charge, "refund"
    )
    plain = add("charge without a category", "-8.00", "expense")
    give_back(add("its refund", "8.00", "refund"), plain, "refund")
    give_back(add("unknown charge", "9.00", "refund", unassigned=True), None, "refund")
    add(
        "by the user",
        "9.00",
        "refund",
        refunds,
        unassigned=True,
        is_manually_corrected=True,
    )
    add(
        "learned from the user",
        "9.00",
        "refund",
        refunds,
        unassigned=True,
        categorization_method="merchant_map",
    )
    # Incomes: what the user says goes first.
    add("by the engine", "9.00", "income", refunds)
    add("of the user", "9.00", "income", own_refunds, is_manually_corrected=True)
    give_back(add("not a refund", "9.00", "income"), None, "rejected")
    give_back(
        add("not one either", "9.00", "income", refunds, is_manually_corrected=True),
        None,
        "rejected",
    )
    third = add("a third charge", "-9.00", "expense", house)
    give_back(add("now a payroll", "9.00", "income", payroll), third, "refund")
    add("payroll", "9.00", "income", payroll)
    add("anything", "9.00", "income")
    await db.flush()
    db.add_all(links)
    await db.flush()

    counted = classify(account.user_id)
    rows = await db.execute(
        select(
            Transaction.description,
            counted.c.kind,
            Category.name,
            counted.c.is_unassigned,
        )
        .join(counted, counted.c.id == Transaction.id)
        .outerjoin(Category, Category.id == counted.c.category_id)
    )

    # As a list, so that no movement comes twice.
    found = [(text, (kind, name, bool(un))) for text, kind, name, un in rows]
    assert sorted(found, key=str) == sorted(expected.items(), key=str)


async def test_pending_is_what_the_bank_has_not_confirmed(
    db: AsyncSession, account: BankAccount
) -> None:
    states = {"BOOK": False, " book": False, "PDNG": True, "OTHR": True}
    db.add_all(movement(account, "-1.00", text=s, status=s) for s in states)
    await db.flush()

    counted = classify(account.user_id)
    rows = await db.execute(
        select(Transaction.status, counted.c.is_pending).join(
            counted, counted.c.id == Transaction.id
        )
    )

    assert {state: bool(pending) for state, pending in rows} == states


async def test_the_figures_tell_how_many_payments_are_pending(
    db: AsyncSession, account: BankAccount
) -> None:
    food, clothes = await add_categories(db, "Alimentación", "Ropa")
    await add_budget(db, account, food)
    francs = await add_account(db, account.user_id, "Dos", currency="XAF")

    async def pending() -> tuple[int, int]:
        await db.flush()
        report = await month_of(db, account.user_id, NOVEMBER)
        summary = await budgets.get_monthly_summary(db, account.user_id, 11, 2025)
        return report.pending_count, summary.pending_count

    def add(of: BankAccount, amount: str, days: int = 0, **values: Any) -> Transaction:
        values = {"category_id": food.id, "status": "PDNG", **values}
        row = movement(of, amount, days, **values)
        db.add(row)
        return row

    # None of these is in the figures of the month, or may still change.
    add(account, "-10.00", status="BOOK")
    add(account, "-10.00", status="RJCT")
    add(account, "0.00")
    add(francs, "-10.00")
    add(account, "-10.00", 40)
    moved = add(account, "-10.00")
    await db.flush()
    db.add(Transfer(user_id=account.user_id, reason="own", outflow_id=moved.id))
    assert await pending() == (0, 0)

    add(account, "-10.00")
    assert await pending() == (1, 1)
    add(account, "4.00")  # Given back
    assert await pending() == (2, 2)
    # The budgets only tell about what they are for.
    add(account, "-10.00", category_id=clothes.id)
    add(account, "900.00", category_id=None)
    assert await pending() == (4, 2)


# ── The rent that is paid again from another bank ─────────────────────────────


class Rent:
    """The case that showed that Wallo counted a returned bill as spent and earned."""

    def __init__(self, db: AsyncSession, one: BankAccount, other: BankAccount) -> None:
        self.db, self.one, self.other = db, one, other
        self.user_id = one.user_id
        self.house: Category

    async def prepare(self, *rates: tuple[date, str]) -> None:
        self.house, payroll = await add_categories(self.db, "Vivienda", "Nómina")
        self.db.add_all(
            ExchangeRate(currency="DKK", rate_date=day, rate=Decimal(rate))
            for day, rate in rates or [(date(2025, 9, 1), "7.4600")]
        )
        self.db.add(
            movement(
                self.one,
                "2000.00",
                -4,
                "NOMINA",
                "SALA",
                category_id=payroll.id,
            )
        )
        self.db.add_all(
            Budget(
                user_id=self.user_id,
                category_id=self.house.id,
                amount_limit=Decimal("600.00"),
                month=month,
                year=2025,
            )
            for month in (10, 11, 12)
        )
        await self.db.flush()

    async def add(self, *rows: Transaction) -> None:
        """What a sync does with what comes in."""
        self.db.add_all(rows)
        await self.db.flush()
        await match_refunds(self.db, self.user_id)

    def bill(self, days: int = 0) -> Transaction:
        return movement(
            self.one,
            "-500.00",
            days,
            "RECIBO ALOJAMIENTO INVENTADO",
            "PMDD",
            creditor_name="Alojamiento Inventado",
            category_id=self.house.id,
        )

    def sent_back(self, days: int = 2) -> Transaction:
        return movement(
            self.one, "500.00", days, "RECIBO ALOJAMIENTO INVENTADO", "UPDD"
        )

    def paid_again(self) -> Transaction:
        return movement(
            self.other,
            "-3730.00",
            6,
            "Alojamiento Inventado",
            category_id=self.house.id,
        )

    async def month(self, day: date = NOVEMBER) -> tuple[str, str, str]:
        """Spent in the house, earned and saved."""
        report = await month_of(self.db, self.user_id, day)
        assert report.spending.unassigned_refunds == 0
        earned, spent = report.income.total_income, report.spending.total_spending
        house = in_categories(report).get("Vivienda", "0.00")
        return house, f"{earned:.2f}", f"{earned - spent:.2f}"

    async def balance(self) -> object:
        return (await month_of(self.db, self.user_id, NOVEMBER)).balance


@pytest.fixture
async def rent(db: AsyncSession, account: BankAccount) -> Rent:
    other = await add_account(db, account.user_id, "Dos", currency="DKK")
    return Rent(db, account, other)


async def test_a_bill_sent_back_and_paid_again_counts_once(rent: Rent) -> None:
    await rent.prepare()
    rent.db.add_all([rent.bill(), rent.sent_back(), rent.paid_again()])
    await rent.db.flush()
    assert await rent.month() == ("1000.00", "2500.00", "1500.00")
    before = await rent.balance()

    await match_refunds(rent.db, rent.user_id)

    assert await rent.month() == ("500.00", "2000.00", "1500.00")
    assert await rent.balance() == before


async def test_a_bill_sent_back_the_month_after(rent: Rent) -> None:
    await rent.prepare()
    await rent.add(rent.bill(), rent.sent_back(27), rent.paid_again())

    assert await rent.month() == ("500.00", "2000.00", "1500.00")
    assert await rent.month(DECEMBER) == ("0.00", "0.00", "0.00")


async def test_the_money_comes_before_the_bill(rent: Rent) -> None:
    await rent.prepare()
    await rent.add(rent.sent_back())
    await rent.add(rent.bill(), rent.paid_again())

    assert await rent.month() == ("500.00", "2000.00", "1500.00")


async def test_the_bill_is_paid_again_from_the_same_bank(rent: Rent) -> None:
    await rent.prepare()
    await rent.add(rent.bill(), rent.sent_back(), rent.bill(6))

    assert await rent.month() == ("500.00", "2000.00", "1500.00")


async def test_the_last_bill_is_the_one_sent_back(rent: Rent) -> None:
    await rent.prepare()
    await rent.add(rent.bill(-31), rent.bill(), rent.sent_back(), rent.paid_again())

    assert await rent.month(date(2025, 10, 1)) == ("500.00", "0.00", "-500.00")
    assert await rent.month() == ("500.00", "2000.00", "1500.00")


async def test_the_user_says_that_it_was_not_sent_back(rent: Rent) -> None:
    await rent.prepare()
    money = rent.sent_back()
    await rent.add(rent.bill(), money, rent.paid_again())

    await reject_refund(rent.db, rent.user_id, money.id)
    assert await rent.month() == ("1000.00", "2500.00", "1500.00")

    await restore_refund(rent.db, rent.user_id, money.id)
    assert await rent.month() == ("500.00", "2000.00", "1500.00")


async def test_the_user_rejects_what_is_in_the_category_of_an_expense(
    rent: Rent,
) -> None:
    """What the user rejects goes before the category, and can be taken back."""
    await rent.prepare()
    money = rent.sent_back(30)
    money.category_id = rent.house.id
    await rent.add(rent.bill(), money)
    assert await rent.month() == ("0.00", "2000.00", "2000.00")

    async def state() -> tuple[str, bool]:
        found = (await load_standings(rent.db, rent.user_id, [money.id]))[money.id]
        assert found.refund
        return found.refund.kind, found.refund.can_reject

    await reject_refund(rent.db, rent.user_id, money.id)
    assert await rent.month() == ("500.00", "2000.00", "1500.00")
    assert await rent.month(DECEMBER) == ("0.00", "500.00", "500.00")
    assert await state() == ("rejected", False)

    await restore_refund(rent.db, rent.user_id, money.id)
    assert await rent.month() == ("0.00", "2000.00", "2000.00")
    assert await rent.month(DECEMBER) == ("0.00", "0.00", "0.00")
    assert await state() == ("returned", True)


async def test_the_bill_is_never_paid_again(rent: Rent) -> None:
    await rent.prepare()
    await rent.add(rent.bill(), rent.sent_back())

    assert await rent.month() == ("0.00", "2000.00", "2000.00")


async def test_the_exchange_rate_changes_in_between(rent: Rent) -> None:
    """The savings lose the 2.02 euros that were only a difference in the rate."""
    await rent.prepare((date(2025, 9, 1), "7.4600"), (date(2025, 11, 6), "7.4300"))
    rent.one, euros = rent.other, rent.one
    bill, money = rent.bill(), rent.sent_back()
    bill.amount, money.amount = Decimal("-3730.00"), Decimal("3730.00")
    rent.db.add_all([bill, money])
    await rent.db.flush()
    assert await rent.month() == ("500.00", "2502.02", "2002.02")

    await match_refunds(rent.db, rent.user_id)

    assert await rent.month() == ("0.00", "2000.00", "2000.00")
    assert euros.currency == "EUR"


# ── What is taken off the expenses ────────────────────────────────────────────


async def add_budget(db: AsyncSession, account: BankAccount, *of: Category) -> None:
    db.add_all(
        Budget(
            user_id=account.user_id,
            category_id=category.id,
            amount_limit=Decimal("100.00"),
            month=11,
            year=2025,
        )
        for category in of
    )
    await db.flush()


async def test_more_is_given_back_than_spent(
    db: AsyncSession, account: BankAccount
) -> None:
    clothes, food = await add_categories(db, "Ropa", "Alimentación")
    await add_budget(db, account, clothes, food)
    db.add_all(
        [
            movement(account, "-80.00", -20, category_id=clothes.id),
            movement(account, "80.00", 1),
            movement(account, "-30.00", 2, category_id=clothes.id),
        ]
    )
    await db.flush()
    await match_refunds(db, account.user_id)

    report = await month_of(db, account.user_id, NOVEMBER)

    assert in_categories(report) == {"Ropa": "-50.00"}
    assert report.spending.total_spending == Decimal("-50.00")
    assert report.spending.categories[0].percentage == 0
    assert report.income.total_income == 0
    summary = await budgets.get_monthly_summary(db, account.user_id, 11, 2025)
    assert summary.total_spent == Decimal("-50.00")

    # What is negative has no part in what was spent.
    db.add(movement(account, "-20.00", 3, category_id=food.id))
    await db.flush()
    report = await month_of(db, account.user_id, NOVEMBER)
    assert {c.name: c.percentage for c in report.spending.categories} == {
        "Alimentación": 100.0,
        "Ropa": 0.0,
    }


async def test_a_refund_of_an_unknown_charge_is_only_in_the_total(
    db: AsyncSession, account: BankAccount
) -> None:
    [food] = await add_categories(db, "Alimentación")
    await add_budget(db, account, food)
    db.add_all(
        [
            movement(account, "-60.00", category_id=food.id),
            movement(account, "-5.00", text="OTRA COSA"),
            movement(account, "12.00", 1),
        ]
    )
    await db.flush()
    await match_refunds(db, account.user_id)

    report = await month_of(db, account.user_id, NOVEMBER)

    assert in_categories(report) == {"Alimentación": "60.00", "Sin categoría": "5.00"}
    assert report.spending.unassigned_refunds == Decimal("12.00")
    assert report.spending.total_spending == Decimal("53.00")
    cashflow = await reports.get_cashflow(
        db, account.user_id, PeriodEnum.month, NOVEMBER
    )
    assert [(item.label, item.amount) for item in cashflow.expenses] == [
        ("Supermercado y alimentación", Decimal("60.00")),
        ("Sin categoría", Decimal("5.00")),
    ]
    assert cashflow.unassigned_refunds == Decimal("12.00")
    assert cashflow.left_in_accounts == Decimal("-53.00")


async def test_what_comes_back_from_an_investment_is_not_spending(
    db: AsyncSession, account: BankAccount
) -> None:
    [invest] = await add_categories(db, "Inversión")
    charge = movement(account, "-90.00", category_id=invest.id)
    money = movement(account, "90.00", 1)
    db.add_all([charge, money])
    await db.flush()
    db.add(
        Refund(
            user_id=account.user_id,
            refund_id=money.id,
            charge_id=charge.id,
            status="refund",
        )
    )
    await db.flush()

    report = await month_of(db, account.user_id, NOVEMBER)

    assert report.spending.total_spending == report.income.total_income == 0


async def test_the_refund_follows_the_category_of_its_charge(
    db: AsyncSession, account: BankAccount
) -> None:
    clothes, food = await add_categories(db, "Ropa", "Alimentación")
    charge = movement(account, "-80.00", -20, category_id=clothes.id)
    db.add_all([charge, movement(account, "80.00", 1)])
    await db.flush()
    await match_refunds(db, account.user_id)

    charge.category_id = food.id
    await db.flush()

    report = await month_of(db, account.user_id, NOVEMBER)
    assert in_categories(report) == {"Alimentación": "-80.00"}


async def test_the_category_of_the_user_does_not_take_the_charge_of_another(
    db: AsyncSession, account: BankAccount
) -> None:
    clothes, food = await add_categories(db, "Ropa", "Alimentación")
    charge = movement(account, "-50.00", category_id=clothes.id)
    by_hand = movement(account, "50.00", 1, category_id=food.id)
    refund = movement(account, "50.00", 2)
    db.add_all([charge, by_hand, refund])
    await db.flush()

    await match_refunds(db, account.user_id)

    assert await links(db, account.user_id) == {(refund.id, charge.id, "refund")}
    report = await month_of(db, account.user_id, NOVEMBER)
    assert in_categories(report) == {"Ropa": "0.00", "Alimentación": "-50.00"}
    assert report.spending.unassigned_refunds == 0


# ── What the user changes ─────────────────────────────────────────────────────


@dataclass
class Books:
    """A bill sent back, a purchase given back, and two pairs that are in doubt."""

    db: AsyncSession
    account: BankAccount
    rows: dict[str, Transaction]
    categories: dict[str, Category]

    async def figures(self) -> object:
        """All that Wallo says, without anything left to store."""
        user_id = self.account.user_id
        await self.db.flush()
        counted = classify(user_id)
        columns: list[Any] = [counted.c.id, counted.c.kind, counted.c.category_id]
        rows = await self.db.execute(select(*columns, counted.c.is_unassigned))
        months = [await month_of(self.db, user_id, m) for m in (NOVEMBER, DECEMBER)]
        found = [(month.spending, month.income) for month in months]
        return {id_: tuple(rest) for id_, *rest in rows}, found

    async def kind(self, name: str) -> str:
        counted = classify(self.account.user_id, Transaction.id == self.rows[name].id)
        return str(await self.db.scalar(select(counted.c.kind)))


@pytest.fixture
async def books(db: AsyncSession, account: BankAccount) -> Books:
    names = "Vivienda", "Ropa", "Ocio", "Inversión", "Nómina", "Devoluciones"
    found = dict(zip(names, await add_categories(db, *names), strict=True))

    def add(
        amount: str, days: int, text: str, code: str, name: str = ""
    ) -> Transaction:
        category_id = found[name].id if name else None
        return movement(account, amount, days, text, code, category_id=category_id)

    rows = {
        "bill": add("-500.00", 0, "RECIBO CASA", "PMDD", "Vivienda"),
        "its money": add("500.00", 30, "RECIBO CASA", "UPDD"),
        "charge": add("-80.00", 1, "Tienda Inventada", "CARD_PAYMENT", "Ropa"),
        "its refund": add("80.00", 28, "Tienda Inventada", "CARD_REFUND"),
        "one bill": add("-60.00", 1, "RECIBO UNO", "PMDD", "Ocio"),
        "another bill": add("-60.00", 2, "RECIBO DOS", "PMDD", "Vivienda"),
        "money of a bill": add("60.00", 9, "Movimiento", "UPDD"),
        "one charge": add("-7.00", 10, "Cuota Uno", "CARD_PAYMENT", "Ocio"),
        "another charge": add("-7.00", 11, "Cuota Dos", "CARD_PAYMENT", "Ropa"),
        "bonus": add("7.00", 11, "BONIFICACION", "OTRO", "Devoluciones"),
    }
    db.add_all(rows.values())
    await db.flush()
    books = Books(db, account, rows, found)
    await match_refunds(db, account.user_id)
    assert await books.kind("its money") == "returned"
    assert await books.kind("its refund") == "refund"
    assert await books.kind("bonus") == "income"
    return books


async def assert_a_sync_changes_nothing(books: Books) -> None:
    before = await books.figures()
    for _ in range(2):
        await sync(books.db, books.account)
        assert await books.figures() == before


EVERY_CATEGORY = "Ocio", "Inversión", "Nómina", "Devoluciones", None


@pytest.mark.parametrize(
    "name",
    [
        "bill",
        "its money",
        "charge",
        "its refund",
        "one bill",
        "another charge",
        "bonus",
    ],
)
async def test_a_sync_after_changing_a_category_changes_nothing(
    books: Books, name: str
) -> None:
    """Whatever follows from the change is done at once."""
    db, user_id, id_ = books.db, books.account.user_id, books.rows[name].id
    for category in EVERY_CATEGORY:
        category_id = books.categories[category].id if category else None
        change = TransactionCategoryUpdate(category_id=category_id)
        await update_transaction_category(db, user_id, id_, change)
        await assert_a_sync_changes_nothing(books)
        if category_id:
            await correct_category(db, user_id, id_, category_id, apply_to_similar=True)
            await assert_a_sync_changes_nothing(books)
        # A bill and what came back from it never count, whatever their categories are.
        assert await books.kind("bill") == await books.kind("its money") == "returned"


@pytest.mark.parametrize("name", ["its money", "its refund", "money of a bill"])
async def test_a_rejection_stays_whatever_the_category_is(
    books: Books, name: str
) -> None:
    db, user_id, row = books.db, books.account.user_id, books.rows[name]
    before = await books.figures()
    await reject_refund(db, user_id, row.id)
    assert await books.kind(name) == "income"
    await assert_a_sync_changes_nothing(books)

    for category in EVERY_CATEGORY:
        category_id = books.categories[category].id if category else None
        change = TransactionCategoryUpdate(category_id=category_id)
        shown = await update_transaction_category(db, user_id, row.id, change)

        assert shown.refund and shown.refund.kind == "rejected"  # So it can be undone
        expected = "investment" if category == "Inversión" else "income"
        assert await books.kind(name) == expected
        await assert_a_sync_changes_nothing(books)

    await restore_refund(db, user_id, row.id)
    assert await books.figures() == before
    await assert_a_sync_changes_nothing(books)


async def test_what_the_bank_cancelled_does_not_change_the_balance(
    db: AsyncSession, account: BankAccount
) -> None:
    db.add(movement(account, "-80.00"))
    await db.flush()
    before = await month_of(db, account.user_id, NOVEMBER)

    db.add(movement(account, "-30.00", status="RJCT"))
    await db.flush()

    assert await month_of(db, account.user_id, NOVEMBER) == before


async def test_the_diagram_balances_negative_categories_and_unassigned_refunds(
    db: AsyncSession, account: BankAccount
) -> None:
    clothes, food = await add_categories(db, "Ropa", "Alimentación")
    db.add_all(
        [
            movement(account, "900.00", text="NOMINA", code="SALA"),
            movement(account, "-60.00", category_id=food.id),
            movement(account, "15.00", category_id=food.id),
            movement(account, "20.00", category_id=clothes.id),
            movement(account, "7.00"),
        ]
    )
    await db.flush()
    await match_refunds(db, account.user_id)

    flow = await reports.get_cashflow(db, account.user_id, PeriodEnum.month, NOVEMBER)

    assert [(item.label, str(item.amount)) for item in flow.income] == [
        ("Sin categoría", "900.00")
    ]
    assert [(item.label, str(item.amount)) for item in flow.expenses] == [
        ("Supermercado y alimentación", "45.00"),
        ("Ropa y calzado", "-20.00"),
    ]
    assert flow.unassigned_refunds == Decimal("7.00")
    assert flow.invested == Decimal("0")
    assert flow.left_in_accounts == Decimal("882.00")
    left, right = reports.cashflow_sides(flow)
    assert sum((amount for _, amount in left), Decimal(0)) == Decimal("927.00")
    assert sum((amount for _, amount in right), Decimal(0)) == Decimal("927.00")


@pytest.mark.parametrize("seed", range(4))
async def test_every_figure_agrees(
    db: AsyncSession, account: BankAccount, seed: int
) -> None:
    """With movements of every kind, several currencies and links at random."""
    rng = random.Random(seed)  # noqa: S311 - repeatable test data
    categories = await add_categories(
        db, "Ropa", "Alimentación", "Inversión", "Nómina", "Devoluciones"
    )
    await add_budget(db, account, *categories[:3])
    accounts = [
        account,
        await add_account(db, account.user_id, "Dos", currency="DKK"),
        await add_account(db, account.user_id, "Tres", currency="XAF"),
        await add_account(db, account.user_id, "Cuatro", status="disconnected"),
    ]
    for days in range(-40, 40, 3):
        rate = Decimal(rng.randint(74000, 75000)).scaleb(-4)
        day = DAY + timedelta(days=days)
        db.add(ExchangeRate(currency="DKK", rate_date=day, rate=rate))
    rows = [
        movement(
            rng.choice(accounts),
            str(Decimal(rng.randint(-9000, 9000)).scaleb(-2)),
            rng.randint(-30, 50),
            status=rng.choice(["BOOK", "BOOK", "BOOK", "PDNG", "RJCT"]),
            category_id=rng.choice([None, *(c.id for c in categories)]),
            is_manually_corrected=rng.random() < 0.3,
        )
        for _ in range(300)
    ]
    db.add_all(rows)
    await db.flush()
    charges = [row for row in rows if row.amount < 0]
    rng.shuffle(charges)
    for row in rows:
        if row.amount > 0 and rng.random() < 0.6:
            state = rng.choice(["returned", "refund", "refund", "rejected"])
            has_charge = state == "returned" or (
                state == "refund" and rng.random() < 0.6
            )
            db.add(
                Refund(
                    user_id=account.user_id,
                    refund_id=row.id,
                    charge_id=charges.pop().id if has_charge else None,
                    status=state,
                )
            )
    await db.flush()

    for month in (date(2025, 10, 1), NOVEMBER, DECEMBER):
        report = await month_of(db, account.user_id, month)
        await check_the_list(db, account.user_id, month, report)


async def check_the_list(
    db: AsyncSession, user_id: uuid.UUID, month: date, report: ReportsOverviewResponse
) -> None:
    """Each category of the report links to its movements, which add up to the same."""
    net: dict[uuid.UUID | None, Decimal] = defaultdict(Decimal)
    for category in report.income.categories:
        net[category.category_id] += category.amount
    for category in report.spending.categories:
        net[category.category_id] -= category.amount

    for category_id, amount in net.items():
        listed = await get_transactions(
            db,
            user_id,
            page_size=100,
            date_from=month,
            date_to=month + timedelta(days=monthrange(month.year, month.month)[1] - 1),
            category_id=str(category_id or "uncategorized"),
        )
        assert listed.total == len(listed.transactions)
        assert sum(row.amount_eur or 0 for row in listed.transactions) == amount
        marks = [row.refund.kind for row in listed.transactions if row.refund]
        assert "returned" not in marks
