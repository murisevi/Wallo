"""Reports domain service — financial analytics and CSV export."""

from __future__ import annotations

import calendar
import csv
import io
import uuid
from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from typing import Any, TypeVar

from sqlalchemy import (
    ColumnElement,
    Select,
    and_,
    case,
    func,
    literal,
    or_,
    select,
)
from sqlalchemy.ext.asyncio import AsyncSession

from app.accounting import Kind, classify
from app.banking.models import BankAccount, BankConnection
from app.categories.models import Category
from app.core.csv_utils import sanitize_csv_cell
from app.exchange_rates.service import converted, load_rates
from app.refunds.matching import is_bonus
from app.reports.schemas import (
    BalanceEvolutionPoint,
    BalanceEvolutionResponse,
    CashflowCategory,
    CashflowResponse,
    CategorySpending,
    IncomeByCategoryResponse,
    IncomeVsExpensesResponse,
    PeriodEnum,
    ReportsOverviewResponse,
    SpendingByCategoryResponse,
    TimeDataPoint,
    TransfersLeftOut,
)
from app.transactions.models import Transaction
from app.transfers.models import Transfer
from app.transfers.savings import load_savings

# What the amounts are added up by: a category, or none, or who paid.
Group = TypeVar("Group", str, Category | None)

# Reports are in euros. Movements in other currencies use the rate of their day.
_IN_EUROS = converted(Transaction.amount, Transaction.currency, Transaction.date)

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

UNCATEGORIZED_LABEL = "Sin categoría"
UNCATEGORIZED_COLOR = "#9CA3AF"
UNASSIGNED_LABEL = "Devoluciones sin asignar"

# What each movement counts as, for the CSV.
KIND_LABELS: dict[Kind, str] = {
    "cancelled": "Cancelado",
    "nothing": "Sin efecto",
    "transfer": "Traspaso",
    "returned": "Devuelto",
    "investment": "Inversión",
    "refund": "Devolución",
    "income": "Ingreso",
    "expense": "Gasto",
}

MONTH_ABBR_ES = [
    "ENE",
    "FEB",
    "MAR",
    "ABR",
    "MAY",
    "JUN",
    "JUL",
    "AGO",
    "SEP",
    "OCT",
    "NOV",
    "DIC",
]

DAY_ABBR_ES = ["LUN", "MAR", "MIÉ", "JUE", "VIE", "SÁB", "DOM"]

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _get_date_range(period: PeriodEnum, ref: date | None) -> tuple[date, date]:
    """Return (start, end) dates for the given period relative to ref.

    Week period: spans days 1-7, 8-14, 15-21, or 22-end of the month,
    determined by which 7-day block the ref date falls into.
    """
    today = ref or date.today()
    last_day_of_month = calendar.monthrange(today.year, today.month)[1]

    if period == PeriodEnum.week:
        # 0-indexed week block: 0 = days 1-7, 1 = 8-14, 2 = 15-21, 3+ = 22-end
        week_block = (today.day - 1) // 7
        start_day = week_block * 7 + 1
        end_day = min(start_day + 6, last_day_of_month)
        start = today.replace(day=start_day)
        end = today.replace(day=end_day)

    elif period == PeriodEnum.month:
        start = today.replace(day=1)
        end = today.replace(day=last_day_of_month)

    elif period == PeriodEnum.quarter:
        q = (today.month - 1) // 3  # 0-indexed quarter (0-3)
        start_month = q * 3 + 1
        end_month = start_month + 2
        start = date(today.year, start_month, 1)
        last_day = calendar.monthrange(today.year, end_month)[1]
        end = date(today.year, end_month, last_day)

    else:  # year
        start = date(today.year, 1, 1)
        end = date(today.year, 12, 31)

    return start, end


def _label(category: Category | None) -> str:
    return category.display_name if category else UNCATEGORIZED_LABEL


def _color(category: Category | None) -> str:
    return category.color if category else UNCATEGORIZED_COLOR


def _day_label(day: date) -> str:
    """Return 'Día DD' for individual-day buckets (week period)."""
    return f"Día {day.day}"


def _ordered_buckets(
    start: date, end: date, period: PeriodEnum
) -> list[tuple[str, date]]:
    """Return (label, first day) for each bucket, in chronological order."""
    if period == PeriodEnum.week:
        result: list[tuple[str, date]] = []
        current = start
        while current <= end:
            result.append((_day_label(current), current))
            current += timedelta(days=1)
        return result

    if period == PeriodEnum.month:
        last_day = calendar.monthrange(start.year, start.month)[1]
        weeks = (last_day - 1) // 7 + 1
        return [
            (f"Semana {w}", start.replace(day=(w - 1) * 7 + 1))
            for w in range(1, weeks + 1)
        ]

    # quarter or year — one bucket per calendar month
    result = []
    y, m = start.year, start.month
    while date(y, m, 1) <= end:
        result.append((MONTH_ABBR_ES[m - 1], date(y, m, 1)))
        m += 1
        if m > 12:
            m, y = 1, y + 1
    return result


def _started_buckets(
    buckets: list[tuple[str, date]], today: date
) -> list[tuple[str, date]]:
    """Return only buckets whose first day is on or before ``today``."""
    return [(label, first) for label, first in buckets if first <= today]


def _between(start: date, end: date) -> tuple[ColumnElement[bool], ColumnElement[bool]]:
    return Transaction.date >= start, Transaction.date <= end


def _in_period(
    stmt: Select[Any], user_id: uuid.UUID, start: date, end: date
) -> Select[Any]:
    """Restrict to the user's transactions in [start, end] of connected banks.

    Joins the account and, when there is one, the category.
    """
    return (
        stmt.join(BankAccount, Transaction.account_id == BankAccount.id)
        .join(BankConnection, BankAccount.connection_id == BankConnection.id)
        .outerjoin(Category, Transaction.category_id == Category.id)
        .where(
            Transaction.user_id == user_id,
            *_between(start, end),
            BankConnection.status != "disconnected",
        )
    )


@dataclass(frozen=True, slots=True)
class _BucketTotal:
    """Totals of one category of one account in one time bucket.

    ``bucket`` indexes ``_ordered_buckets``; one past the last holds what happened
    after the period. Amounts are ``None`` when there is no such movement, or no
    exchange rate for it, and the ``first_*`` dates tell which category appeared
    first, to order equal amounts.
    """

    bucket: int
    category: Category | None
    is_unassigned: bool  # Refunds of an unknown charge
    account_id: uuid.UUID
    currency: str
    income: Decimal | None  # In euros, like the expenses
    expenses: Decimal | None  # Without what was given back
    settled: Decimal | None  # Net amount up to today, in the currency of the account
    first_income: date | None
    first_expense: date | None
    pending: int  # Of the income and the expenses, those that may still change
    unconverted: int  # Of the income and expenses, those with no exchange rate


async def _load_totals(
    db: AsyncSession,
    user_id: uuid.UUID,
    period: PeriodEnum,
    start: date,
    end: date,
    *,
    until: date | None = None,
    today: date | None = None,
) -> list[_BucketTotal]:
    """Aggregate the period by time bucket, category and account in a single query.

    ``until`` extends the window beyond the period, which the balance needs.
    """
    cutoff_today = today or date.today()
    counted = classify(user_id, *_between(start, max(end, until or end)))
    day, euros = counted.c.date, counted.c.euros
    # Each bucket ends where the next one starts.
    starts = [first for _, first in _ordered_buckets(start, end, period)]
    limits = [*starts[1:], end + timedelta(days=1)]
    bucket = case(
        *((day < limit, literal(index)) for index, limit in enumerate(limits)),
        else_=len(limits),
    ).label("bucket")
    is_income = counted.c.kind == "income"
    is_expense = counted.c.kind.in_(("expense", "refund"))
    has_happened = and_(day <= cutoff_today, counted.c.kind != "cancelled")
    # In the order of _BucketTotal
    columns: list[Any] = [
        bucket,
        Category,
        counted.c.is_unassigned,
        counted.c.account_id,
        counted.c.currency,
        func.sum(case((is_income, euros))),
        func.sum(case((is_expense, -euros))),
        # The balance needs all of them, also the transfers.
        func.sum(case((has_happened, counted.c.amount))),
        func.min(case((is_income, day))),
        func.min(case((is_expense, day))),
        func.count(case((and_(counted.c.is_pending, is_income | is_expense), euros))),
        func.count(case((and_(euros.is_(None), is_income | is_expense), 1))),
    ]
    stmt = (
        select(*columns)
        .select_from(counted)
        .outerjoin(Category, Category.id == counted.c.category_id)
        .group_by(
            "bucket",
            Category.id,
            counted.c.is_unassigned,
            counted.c.account_id,
            counted.c.currency,
        )
    )
    return [_BucketTotal(*row) for row in (await db.execute(stmt)).all()]


def _sum_by(
    items: Iterable[tuple[Group, Decimal | None, date | None]],
) -> dict[Group, Decimal]:
    """Add up (group, amount, first date), keeping the order of first appearance.

    A category is a group by itself, and not by its name: the user can create another
    one that is called the same.
    """
    totals: dict[Group, Decimal] = defaultdict(Decimal)

    def when(item: tuple[Group, Decimal, date]) -> tuple[date, str, str]:
        group, _, first = item
        if isinstance(group, str):
            return first, group, ""
        return first, _label(group), str(group and group.id)

    present = [
        (group, amount, first)
        for group, amount, first in items
        if amount is not None and first is not None
    ]
    for group, amount, _ in sorted(present, key=when):
        totals[group] += amount
    return totals


def _category_shares(totals: dict[Category | None, Decimal]) -> list[CategorySpending]:
    """Largest first, with the percentage that each one represents.

    What is negative has no part in it, so that the others add up to 100.
    """
    total = sum((amount for amount in totals.values() if amount > 0), Decimal(0))
    return [
        CategorySpending(
            category_id=category.id if category else None,
            name=category.name if category else UNCATEGORIZED_LABEL,
            display_name=_label(category),
            amount=amount,
            percentage=round(float(amount / total * 100) if amount > 0 else 0.0, 1),
            color=_color(category),
        )
        for category, amount in sorted(totals.items(), key=lambda x: x[1], reverse=True)
    ]


# ---------------------------------------------------------------------------
# Report builders: pure functions over the aggregated rows
# ---------------------------------------------------------------------------


def _build_spending(
    rows: Sequence[_BucketTotal], bucket_count: int
) -> SpendingByCategoryResponse:
    totals = _sum_by(
        (row.category, row.expenses, row.first_expense)
        for row in rows
        if row.bucket < bucket_count and not row.is_unassigned
    )
    unassigned = -sum(
        (
            row.expenses
            for row in rows
            if row.bucket < bucket_count and row.is_unassigned and row.expenses
        ),
        Decimal(0),
    )
    return SpendingByCategoryResponse(
        total_spending=sum(totals.values(), Decimal(0)) - unassigned,
        categories=_category_shares(totals),
        unassigned_refunds=unassigned,
    )


def _build_income(
    rows: Sequence[_BucketTotal], bucket_count: int, start: date, end: date
) -> IncomeByCategoryResponse:
    totals = _sum_by(
        (row.category, row.income, row.first_income)
        for row in rows
        if row.bucket < bucket_count
    )
    total = sum(totals.values(), Decimal(0))
    return IncomeByCategoryResponse(
        period=f"{start.isoformat()} — {end.isoformat()}",
        total_income=total,
        categories=_category_shares(totals),
    )


def _build_income_vs_expenses(
    rows: Sequence[_BucketTotal], buckets: list[tuple[str, date]]
) -> IncomeVsExpensesResponse:
    income: dict[int, Decimal] = defaultdict(Decimal)
    expenses: dict[int, Decimal] = defaultdict(Decimal)
    for row in rows:
        if row.income is not None:
            income[row.bucket] += row.income
        if row.expenses is not None:
            expenses[row.bucket] += row.expenses
    return IncomeVsExpensesResponse(
        data_points=[
            TimeDataPoint(label=label, income=income[i], expenses=expenses[i])
            for i, (label, _) in enumerate(buckets)
        ]
    )


def _build_balance_evolution(
    buckets: list[tuple[str, date]],
    start_balance: Decimal,
    balances: Sequence[Decimal],
    start: date,
    end: date,
) -> BalanceEvolutionResponse:
    """``balances`` has the one at the end of each bucket."""
    cent = Decimal("0.01")
    data_points: list[BalanceEvolutionPoint] = []
    prev_balance = start_balance
    for (label, bucket_date), running_balance in zip(buckets, balances, strict=True):
        if prev_balance != 0:
            change_pct = float(
                (running_balance - prev_balance) / abs(prev_balance) * 100
            )
        else:
            change_pct = 0.0

        data_points.append(
            BalanceEvolutionPoint(
                date=bucket_date.isoformat(),
                label=label,
                balance=running_balance.quantize(cent),
                change_percent=round(change_pct, 2),
            )
        )
        prev_balance = running_balance

    end_balance = data_points[-1].balance if data_points else start_balance
    total_change = end_balance.quantize(cent) - start_balance.quantize(cent)
    total_change_pct = (
        float(total_change / abs(start_balance) * 100) if start_balance != 0 else 0.0
    )

    return BalanceEvolutionResponse(
        period=f"{start.isoformat()} — {end.isoformat()}",
        data_points=data_points,
        start_balance=start_balance.quantize(cent),
        end_balance=end_balance.quantize(cent),
        total_change=total_change.quantize(cent),
        total_change_percent=round(total_change_pct, 2),
    )


async def _load_balance_evolution(
    db: AsyncSession,
    user_id: uuid.UUID,
    rows: Sequence[_BucketTotal],
    buckets: list[tuple[str, date]],
    start: date,
    end: date,
    *,
    today: date | None = None,
) -> tuple[BalanceEvolutionResponse, list[str]]:
    """Rebuild the balance of each bucket backwards from the current one.

    Each account is rebuilt in its own currency, and what it had then is converted
    with the rate of then. Otherwise, a change in the rate would look like money that
    was already there. Also returns the currencies left out, for lack of a rate.
    """
    stmt = (
        select(BankAccount.id, BankAccount.currency, BankAccount.balance_amount)
        .join(BankConnection, BankAccount.connection_id == BankConnection.id)
        .where(
            BankAccount.user_id == user_id,
            BankConnection.status != "disconnected",
        )
    )
    accounts = (await db.execute(stmt)).all()
    currency_of = {id_: currency for id_, currency, _ in accounts}

    settled: dict[tuple[uuid.UUID, int], Decimal] = defaultdict(Decimal)
    # The current balance already reflects everything that happened up to today.
    running = {id_: balance or Decimal(0) for id_, _, balance in accounts}
    for row in rows:
        # The user may have disconnected its bank between both queries.
        if row.settled is not None and row.account_id in running:
            settled[row.account_id, row.bucket] += row.settled
            running[row.account_id] -= row.settled

    # The money put aside in Revolut left the account, but it is still there.
    savings = await load_savings(db, user_id)
    currencies = {*currency_of.values(), *(product.currency for product in savings)}

    today = today or date.today()
    # Each bucket ends the day before the next one starts.
    limits = (
        [*(first for _, first in buckets[1:]), end + timedelta(days=1)]
        if buckets
        else []
    )
    opening, *closings = (
        min(limit - timedelta(days=1), today) for limit in (start, *limits)
    )
    rates = await load_rates(db, currencies, (opening, *closings, today))

    def in_euros(day: date) -> Decimal:
        amounts = [
            rates.convert(amount, currency_of[id_], day)
            for id_, amount in running.items()
        ] + [
            rates.convert(product.balance_on(day), product.currency, day)
            for product in savings
        ]
        return sum((amount for amount in amounts if amount is not None), Decimal(0))

    start_balance = in_euros(opening)
    balances = []
    for index, day in enumerate(closings):
        for id_ in running:
            running[id_] += settled[id_, index]
        balances.append(in_euros(day))

    unconverted = {
        currency
        for currency in currencies
        if any(
            rates.convert(Decimal(0), currency, day) is None
            for day in (opening, *closings, today)
        )
    }
    evolution = _build_balance_evolution(buckets, start_balance, balances, start, end)
    return evolution, sorted(unconverted)


async def _load_transfers_left_out(
    db: AsyncSession, user_id: uuid.UUID, start: date, end: date
) -> TransfersLeftOut:
    """How much the reports of the period leave out, to notice if it is too much."""
    halves = _in_period(
        select(
            # What went out, or what came in if that is the only half in the period.
            func.coalesce(
                func.max(case((Transaction.amount < 0, -_IN_EUROS))),
                func.max(_IN_EUROS),
            ).label("amount")
        ).select_from(Transaction),
        user_id,
        start,
        end,
    ).join(
        Transfer,
        and_(
            Transfer.user_id == user_id,
            Transfer.status == "active",
            or_(
                Transfer.outflow_id == Transaction.id,
                Transfer.inflow_id == Transaction.id,
            ),
        ),
    )
    transfers = halves.group_by(Transfer.id).subquery()
    count, amount = (
        await db.execute(select(func.count(), func.sum(transfers.c.amount)))
    ).one()
    return TransfersLeftOut(count=count, amount=amount or Decimal(0))


# ---------------------------------------------------------------------------
# Public service functions
# ---------------------------------------------------------------------------


async def get_overview(
    db: AsyncSession,
    user_id: uuid.UUID,
    period: PeriodEnum,
    ref_date: date | None,
) -> ReportsOverviewResponse:
    """Every report of the period except the cashflow, from one aggregation."""
    today = date.today()
    start, end = _get_date_range(period, ref_date or today)
    buckets = _ordered_buckets(start, end, period)
    started = _started_buckets(buckets, today)
    rows = await _load_totals(db, user_id, period, start, end, until=today, today=today)
    balance, balance_unconverted = await _load_balance_evolution(
        db, user_id, rows, started, start, end, today=today
    )
    counts: dict[str, int] = defaultdict(int)
    for row in rows:
        if row.bucket < len(buckets) and row.unconverted:
            counts[row.currency] += row.unconverted
    unconverted_counts = dict(sorted(counts.items()))
    unconverted_currencies = sorted({*balance_unconverted, *unconverted_counts})
    return ReportsOverviewResponse(
        spending=_build_spending(rows, len(buckets)),
        income=_build_income(rows, len(buckets), start, end),
        income_vs_expenses=_build_income_vs_expenses(rows, started),
        balance=balance,
        transfers=await _load_transfers_left_out(db, user_id, start, end),
        unconverted_currencies=unconverted_currencies,
        unconverted_counts=unconverted_counts,
        pending_count=sum(row.pending for row in rows if row.bucket < len(buckets)),
    )


async def get_spending_by_category(
    db: AsyncSession,
    user_id: uuid.UUID,
    period: PeriodEnum,
    ref_date: date | None,
) -> SpendingByCategoryResponse:
    """Group expense transactions by category and compute percentages."""
    start, end = _get_date_range(period, ref_date)
    rows = await _load_totals(db, user_id, period, start, end)
    return _build_spending(rows, len(_ordered_buckets(start, end, period)))


async def get_income_by_category(
    db: AsyncSession,
    user_id: uuid.UUID,
    period: PeriodEnum,
    ref_date: date | None,
) -> IncomeByCategoryResponse:
    """Group income transactions by category and compute percentages."""
    start, end = _get_date_range(period, ref_date)
    rows = await _load_totals(db, user_id, period, start, end)
    return _build_income(rows, len(_ordered_buckets(start, end, period)), start, end)


async def get_income_vs_expenses(
    db: AsyncSession,
    user_id: uuid.UUID,
    period: PeriodEnum,
    ref_date: date | None,
) -> IncomeVsExpensesResponse:
    """Group transactions by time bucket and split income vs expenses."""
    today = date.today()
    start, end = _get_date_range(period, ref_date or today)
    rows = await _load_totals(db, user_id, period, start, end, today=today)
    started = _started_buckets(_ordered_buckets(start, end, period), today)
    return _build_income_vs_expenses(rows, started)


async def get_balance_evolution(
    db: AsyncSession,
    user_id: uuid.UUID,
    period: PeriodEnum,
    ref_date: date | None,
) -> BalanceEvolutionResponse:
    """Reconstruct the balance at each time bucket from the current balance."""
    today = date.today()
    start, end = _get_date_range(period, ref_date or today)
    rows = await _load_totals(db, user_id, period, start, end, until=today, today=today)
    started = _started_buckets(_ordered_buckets(start, end, period), today)
    balance, _ = await _load_balance_evolution(
        db, user_id, rows, started, start, end, today=today
    )
    return balance


def cashflow_sides(
    flow: CashflowResponse,
) -> tuple[list[tuple[str, Decimal]], list[tuple[str, Decimal]]]:
    """Split a cashflow into its balanced (left, right) positive entries.

    Rule 5.2: positive items stay on their natural side and negative ones (along
    with unassigned refunds) move to the opposite side, so both sides always add
    up to the exact same total.
    """
    left: list[tuple[str, Decimal]] = []
    right: list[tuple[str, Decimal]] = []

    for item in flow.income:
        if item.amount > 0:
            left.append((item.label, item.amount))
        elif item.amount < 0:
            right.append((item.label, -item.amount))

    for item in flow.expenses:
        if item.amount > 0:
            right.append((item.label, item.amount))
        elif item.amount < 0:
            left.append((f"Devolución: {item.label}", -item.amount))

    if flow.unassigned_refunds > 0:
        left.append((UNASSIGNED_LABEL, flow.unassigned_refunds))
    elif flow.unassigned_refunds < 0:
        right.append((UNASSIGNED_LABEL, -flow.unassigned_refunds))

    if flow.invested > 0:
        right.append(("Invertido", flow.invested))
    elif flow.invested < 0:
        left.append(("Retirada de inversión", -flow.invested))

    if flow.left_in_accounts > 0:
        right.append(("Queda en cuentas", flow.left_in_accounts))
    elif flow.left_in_accounts < 0:
        left.append(("De tus ahorros", -flow.left_in_accounts))

    return left, right


async def get_cashflow(
    db: AsyncSession,
    user_id: uuid.UUID,
    period: PeriodEnum,
    ref_date: date | None,
) -> CashflowResponse:
    """Totals for the cashflow diagram: income, expenses, investments and balance."""
    start, end = _get_date_range(period, ref_date)

    counted = classify(user_id, *_between(start, end))
    euros = counted.c.euros
    is_income = counted.c.kind == "income"
    is_expense = and_(
        counted.c.kind.in_(("expense", "refund")),
        ~counted.c.is_unassigned,
    )
    is_unassigned = and_(counted.c.kind == "refund", counted.c.is_unassigned)
    is_investment = counted.c.kind == "investment"

    stmt = (
        select(
            Category,
            func.sum(case((is_income, euros))),
            func.sum(case((is_expense, -euros))),
            func.sum(case((is_unassigned, euros))),
            func.sum(case((is_investment, -euros))),
            func.min(case((is_income, counted.c.date))),
            func.min(case((is_expense, counted.c.date))),
        )
        .select_from(counted)
        .outerjoin(Category, Category.id == counted.c.category_id)
        .where(counted.c.kind.in_(("income", "expense", "refund", "investment")))
        .group_by(Category.id)
    )
    rows = (await db.execute(stmt)).all()

    income_totals = {
        category: total
        for category, total in _sum_by(
            (category, inc, first_inc) for category, inc, _, _, _, first_inc, _ in rows
        ).items()
        if total != 0
    }
    expense_totals = {
        category: total
        for category, total in _sum_by(
            (category, exp, first_exp) for category, _, exp, _, _, _, first_exp in rows
        ).items()
        if total != 0
    }
    unassigned = sum(
        (amount for _, _, _, amount, _, _, _ in rows if amount is not None),
        Decimal(0),
    )
    invested = sum(
        (amount for _, _, _, _, amount, _, _ in rows if amount is not None),
        Decimal(0),
    )

    total_income = sum(income_totals.values(), Decimal(0))
    net_spending = sum(expense_totals.values(), Decimal(0)) - unassigned
    left_in_accounts = total_income - net_spending - invested

    return CashflowResponse(
        income=[
            CashflowCategory(
                category_id=category.id if category else None,
                label=_label(category),
                amount=amount,
                color=_color(category),
            )
            for category, amount in sorted(
                income_totals.items(), key=lambda x: x[1], reverse=True
            )
        ],
        expenses=[
            CashflowCategory(
                category_id=category.id if category else None,
                label=_label(category),
                amount=amount,
                color=_color(category),
            )
            for category, amount in sorted(
                expense_totals.items(), key=lambda x: x[1], reverse=True
            )
        ],
        unassigned_refunds=unassigned,
        invested=invested,
        left_in_accounts=left_in_accounts,
    )


def _format_csv_amount(value: Decimal | None) -> str:
    """Format a monetary Decimal with a decimal comma for Spanish Excel.

    Never pass amounts through ``sanitize_csv_cell``: spreadsheets would treat
    negative numbers as text.
    """
    return "" if value is None else str(value).replace(".", ",")


def csv_filename(period: PeriodEnum, ref_date: date | None) -> str:
    """Return a CSV download filename reflecting the actual exported period."""
    start, end = _get_date_range(period, ref_date)
    if period == PeriodEnum.year:
        suffix = f"{start.year}"
    elif period == PeriodEnum.quarter:
        quarter = (start.month - 1) // 3 + 1
        suffix = f"{start.year}-T{quarter}"
    elif period == PeriodEnum.month:
        suffix = f"{start.year}-{start.month:02d}"
    else:  # week
        suffix = f"{start.isoformat()}_{end.isoformat()}"
    return f"wallo_movimientos_{suffix}.csv"


async def export_transactions_csv(
    db: AsyncSession,
    user_id: uuid.UUID,
    period: PeriodEnum,
    ref_date: date | None,
) -> io.StringIO:
    """Generate CSV content for all transactions in the period.

    Its categories and its last column add up to the same as the reports.
    """
    start, end = _get_date_range(period, ref_date)
    counted = classify(user_id, *_between(start, end))
    stmt = (
        select(
            Transaction.date,
            Transaction.description,
            Transaction.creditor_name,
            Transaction.debtor_name,
            Transaction.bank_transaction_code,
            Transaction.merchant_category_code,
            Category,
            BankAccount.iban,
            counted.c.amount,
            Transaction.currency,
            counted.c.euros,
            counted.c.kind,
            counted.c.is_unassigned,
        )
        .select_from(counted)
        .join(Transaction, Transaction.id == counted.c.id)
        .join(BankAccount, BankAccount.id == counted.c.account_id)
        .outerjoin(Category, Category.id == counted.c.category_id)
        .order_by(Transaction.date.asc())
    )
    rows = (await db.execute(stmt)).all()

    output = io.StringIO()
    # UTF-8 BOM so Excel in Spanish opens accents without mojibake.
    output.write("\ufeff")
    writer = csv.writer(output, delimiter=";")

    writer.writerow(
        [
            "Fecha",
            "Concepto",
            "Categoría",
            "Cuenta (IBAN)",
            "Importe",
            "Moneda",
            "Importe (EUR)",
            "Cuenta como",
        ]
    )

    for (
        day,
        description,
        creditor,
        debtor,
        code,
        mcc,
        category,
        iban,
        amount,
        currency,
        eur,
        kind,
        is_unassigned,
    ) in rows:
        counted_as = (
            "Bonificación"
            if kind == "refund" and is_bonus(description, code, mcc)
            else KIND_LABELS[kind]
        )
        writer.writerow(
            [
                day.isoformat(),
                sanitize_csv_cell(description or creditor or debtor or "—"),
                sanitize_csv_cell(
                    UNASSIGNED_LABEL if is_unassigned else _label(category)
                ),
                sanitize_csv_cell(iban or "—"),
                _format_csv_amount(amount),
                sanitize_csv_cell(currency),
                _format_csv_amount(eur),
                counted_as,
            ]
        )

    output.seek(0)
    return output
