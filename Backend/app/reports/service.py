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
from typing import Any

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

from app.banking.models import BankAccount, BankConnection
from app.budgets.models import Category
from app.categories.seed import NON_SPENDING_CATEGORIES
from app.core.csv_utils import sanitize_csv_cell
from app.exchange_rates.service import converted, load_rates
from app.reports.schemas import (
    BalanceEvolutionPoint,
    BalanceEvolutionResponse,
    CashflowItem,
    CashflowResponse,
    CategorySpending,
    IncomeByCategoryResponse,
    IncomeVsExpensesResponse,
    PeriodEnum,
    ReportsOverviewResponse,
    SankeyLink,
    SankeyNode,
    SankeyResponse,
    SpendingByCategoryResponse,
    TimeDataPoint,
    TransfersLeftOut,
)
from app.transactions.models import Transaction
from app.transfers.models import Transfer
from app.transfers.savings import load_savings
from app.transfers.service import is_transfer

# Reports are in euros. Movements in other currencies use the rate of their day.
_IN_EUROS = converted(Transaction.amount, Transaction.currency, Transaction.date)

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

CATEGORY_COLORS: dict[str, str] = {
    # ── Gastos (seeded colours) ──────────────────────────────────────────
    "alimentación": "#22C55E",
    "alimentacion": "#22C55E",
    "restaurantes y bares": "#F97316",
    "restaurantes": "#F97316",
    "transporte": "#3B82F6",
    "vivienda": "#8B5CF6",
    "suministros": "#EAB308",
    "salud": "#EF4444",
    "ocio": "#EC4899",
    "ropa": "#A855F7",
    "educación": "#06B6D4",
    "educacion": "#06B6D4",
    "suscripciones": "#F59E0B",
    "seguros": "#64748B",
    "mascotas": "#D946EF",
    "regalos": "#F43F5E",
    "inversión": "#0F766E",
    "inversion": "#0F766E",
    "retirada de inversión": "#0F766E",
    "otros gastos": "#6B7280",
    # ── Common variants / aliases ────────────────────────────────────────
    "supermercado": "#22C55E",
    "tecnología": "#2980B9",
    "tecnologia": "#2980B9",
    "viajes": "#0EA5E9",
    "gimnasio": "#D35400",
    "ocio y cenas": "#E74C3C",
    "ocio y entretenimiento": "#EC4899",
    # ── Ingresos ────────────────────────────────────────────────────────
    "nómina": "#10B981",
    "nomina": "#10B981",
    "salario": "#10B981",
    "freelance": "#14B8A6",
    "transferencias recibidas": "#0EA5E9",
    "devoluciones": "#84CC16",
    "otros ingresos": "#6B7280",
    "ingresos": "#27AE60",
    # ── Fallback ─────────────────────────────────────────────────────────
    "sin categoría": "#9CA3AF",
    "sin categoria": "#9CA3AF",
    "otros": "#9CA3AF",
}

# Distinct colour palette used as hash-based fallback for unknown categories
_FALLBACK_PALETTE = [
    "#F97316", "#22C55E", "#3B82F6", "#8B5CF6", "#EAB308",
    "#EF4444", "#EC4899", "#A855F7", "#06B6D4", "#F59E0B",
    "#D946EF", "#14B8A6", "#84CC16", "#F43F5E", "#0EA5E9",
    "#FF6B6B", "#4ECDC4", "#45B7D1", "#96CEB4", "#FFEAA7",
]

INCOME_COLORS: dict[str, str] = {
    "nómina": "#1A5632",
    "nomina": "#1A5632",
    "salario": "#1A5632",
    "ingresos": "#27AE60",
    "freelance": "#2ECC71",
    "inversiones": "#F39C12",
    "dividendos": "#E67E22",
    "alquiler": "#8E44AD",
    "transferencia": "#2471A3",
    "reembolso": "#5DADE2",
    "otros ingresos": "#95A5A6",
}
INCOME_DEFAULT_COLOR = "#27AE60"

UNCATEGORIZED_LABEL = "Sin categoría"

MONTH_ABBR_ES = [
    "ENE", "FEB", "MAR", "ABR", "MAY", "JUN",
    "JUL", "AGO", "SEP", "OCT", "NOV", "DIC",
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
        q = (today.month - 1) // 3  # 0-indexed quarter (0–3)
        start_month = q * 3 + 1
        end_month = start_month + 2
        start = date(today.year, start_month, 1)
        last_day = calendar.monthrange(today.year, end_month)[1]
        end = date(today.year, end_month, last_day)

    else:  # year
        start = date(today.year, 1, 1)
        end = date(today.year, 12, 31)

    return start, end


def _category_color(name: str) -> str:
    """Return a deterministic colour for a category name, never plain gray."""
    color = CATEGORY_COLORS.get(name.lower())
    if color:
        return color
    # Hash-based fallback — consistent color per unknown name
    idx = sum(ord(c) for c in name) % len(_FALLBACK_PALETTE)
    return _FALLBACK_PALETTE[idx]


def _income_category_color(name: str) -> str:
    return INCOME_COLORS.get(name.lower(), INCOME_DEFAULT_COLOR)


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
            Transaction.date >= start,
            Transaction.date <= end,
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
    category: str | None
    account_id: uuid.UUID
    income: Decimal | None  # In euros, like the expenses
    expenses: Decimal | None
    settled: Decimal | None  # Net amount up to today, in the currency of the account
    first_income: date | None
    first_expense: date | None


async def _load_totals(
    db: AsyncSession,
    user_id: uuid.UUID,
    period: PeriodEnum,
    start: date,
    end: date,
    *,
    until: date | None = None,
) -> list[_BucketTotal]:
    """Aggregate the period by time bucket, category and account in a single query.

    ``until`` extends the window beyond the period, which the balance needs.
    """
    amount, day = Transaction.amount, Transaction.date
    # Each bucket ends where the next one starts.
    starts = [first for _, first in _ordered_buckets(start, end, period)]
    limits = [*starts[1:], end + timedelta(days=1)]
    bucket = case(
        *((day < limit, literal(index)) for index, limit in enumerate(limits)),
        else_=len(limits),
    ).label("bucket")
    # Only the balance, which is ``settled``, needs the transfers.
    is_income = and_(amount > 0, ~is_transfer())
    is_expense = and_(amount < 0, ~is_transfer())

    stmt = _in_period(
        select(
            bucket,
            Category.name,
            Transaction.account_id,
            func.sum(case((is_income, _IN_EUROS))),
            func.sum(case((is_expense, -_IN_EUROS))),
            func.sum(case((day <= date.today(), amount))),
            func.min(case((is_income, day))),
            func.min(case((is_expense, day))),
        ).select_from(Transaction),
        user_id,
        start,
        max(end, until or end),
    ).group_by("bucket", Category.name, Transaction.account_id)
    return [_BucketTotal(*row) for row in (await db.execute(stmt)).all()]


def _sum_by_label(
    items: Iterable[tuple[str, Decimal | None, date | None]],
) -> dict[str, Decimal]:
    """Add up (label, amount, first date), keeping the order of first appearance."""
    totals: dict[str, Decimal] = defaultdict(Decimal)
    present = [
        (first, label, amount)
        for label, amount, first in items
        if amount is not None and first is not None
    ]
    for _, label, amount in sorted(present):
        totals[label] += amount
    return totals


def _category_shares(
    totals: dict[str, Decimal], total: Decimal, colors: dict[str, str]
) -> list[CategorySpending]:
    """Largest first, with the percentage of the total each one represents."""
    return [
        CategorySpending(
            name=name,
            amount=amount,
            percentage=round(float(amount / total * 100) if total else 0.0, 1),
            color=colors[name],
        )
        for name, amount in sorted(totals.items(), key=lambda x: x[1], reverse=True)
    ]


# ---------------------------------------------------------------------------
# Report builders: pure functions over the aggregated rows
# ---------------------------------------------------------------------------


def _build_spending(
    rows: Sequence[_BucketTotal], bucket_count: int
) -> SpendingByCategoryResponse:
    totals = _sum_by_label(
        (row.category or UNCATEGORIZED_LABEL, row.expenses, row.first_expense)
        for row in rows
        if row.bucket < bucket_count and row.category not in NON_SPENDING_CATEGORIES
    )
    total = sum(totals.values(), Decimal(0))
    colors = {name: _category_color(name) for name in totals}
    return SpendingByCategoryResponse(
        total_spending=total, categories=_category_shares(totals, total, colors)
    )


def _build_income(
    rows: Sequence[_BucketTotal], bucket_count: int, start: date, end: date
) -> IncomeByCategoryResponse:
    totals = _sum_by_label(
        (row.category or "Ingresos", row.income, row.first_income)
        for row in rows
        if row.bucket < bucket_count and row.category not in NON_SPENDING_CATEGORIES
    )
    total = sum(totals.values(), Decimal(0))
    colors = {name: _income_category_color(name) for name in totals}
    return IncomeByCategoryResponse(
        period=f"{start.isoformat()} — {end.isoformat()}",
        total_income=total,
        categories=_category_shares(totals, total, colors),
    )


def _build_income_vs_expenses(
    rows: Sequence[_BucketTotal], buckets: list[tuple[str, date]]
) -> IncomeVsExpensesResponse:
    income: dict[int, Decimal] = defaultdict(Decimal)
    expenses: dict[int, Decimal] = defaultdict(Decimal)
    for row in rows:
        if row.category in NON_SPENDING_CATEGORIES:
            continue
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

    today = date.today()
    # Each bucket ends the day before the next one starts.
    limits = [*(first for _, first in buckets[1:]), end + timedelta(days=1)]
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
        if rates.convert(Decimal(0), currency, today) is None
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
    start, end = _get_date_range(period, ref_date)
    buckets = _ordered_buckets(start, end, period)
    rows = await _load_totals(db, user_id, period, start, end, until=date.today())
    balance, unconverted = await _load_balance_evolution(
        db, user_id, rows, buckets, start, end
    )
    return ReportsOverviewResponse(
        spending=_build_spending(rows, len(buckets)),
        income=_build_income(rows, len(buckets), start, end),
        income_vs_expenses=_build_income_vs_expenses(rows, buckets),
        balance=balance,
        transfers=await _load_transfers_left_out(db, user_id, start, end),
        unconverted_currencies=unconverted,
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
    start, end = _get_date_range(period, ref_date)
    rows = await _load_totals(db, user_id, period, start, end)
    return _build_income_vs_expenses(rows, _ordered_buckets(start, end, period))


async def get_balance_evolution(
    db: AsyncSession,
    user_id: uuid.UUID,
    period: PeriodEnum,
    ref_date: date | None,
) -> BalanceEvolutionResponse:
    """Reconstruct the balance at each time bucket from the current balance."""
    start, end = _get_date_range(period, ref_date)
    rows = await _load_totals(db, user_id, period, start, end, until=date.today())
    buckets = _ordered_buckets(start, end, period)
    balance, _ = await _load_balance_evolution(db, user_id, rows, buckets, start, end)
    return balance


async def _load_cashflow(
    db: AsyncSession,
    user_id: uuid.UUID,
    period: PeriodEnum,
    ref_date: date | None,
) -> tuple[dict[str, Decimal], dict[str, Decimal]]:
    """Return (income by payer, expenses by category) for the period.

    Both are empty when either side is, as there is no flow to draw.
    """
    start, end = _get_date_range(period, ref_date)

    async def grouped(
        label: ColumnElement[Any], amount: ColumnElement[Any], sign: ColumnElement[bool]
    ) -> list[tuple[str | None, Decimal | None, date]]:
        stmt = _in_period(
            select(
                label.label("label"), func.sum(amount), func.min(Transaction.date)
            ).select_from(Transaction),
            user_id,
            start,
            end,
        )
        rows = await db.execute(stmt.where(sign, ~is_transfer()).group_by("label"))
        return [(name, total, first) for name, total, first in rows]

    # Prefer the counterparty's name, fall back to the description.
    payer = func.coalesce(
        func.nullif(Transaction.creditor_name, ""),
        func.nullif(Transaction.debtor_name, ""),
        func.nullif(Transaction.description, ""),
        "Ingreso",
    )
    income_rows = await grouped(payer, _IN_EUROS, Transaction.amount > 0)
    expense_rows = await grouped(Category.name, -_IN_EUROS, Transaction.amount < 0)
    income = _sum_by_label(
        # Truncate long labels for readability
        (name[:37] + "…" if len(name) > 40 else name, total, first)
        for name, total, first in income_rows
        if name is not None
    )
    expenses = _sum_by_label(
        (name or UNCATEGORIZED_LABEL, total, first)
        for name, total, first in expense_rows
    )
    return (income, expenses) if income and expenses else ({}, {})


async def get_cashflow(
    db: AsyncSession,
    user_id: uuid.UUID,
    period: PeriodEnum,
    ref_date: date | None,
) -> CashflowResponse:
    """Totals for the cashflow diagram: who paid in and where it was spent."""
    income, expenses = await _load_cashflow(db, user_id, period, ref_date)

    def items(totals: dict[str, Decimal]) -> list[CashflowItem]:
        ranked = sorted(totals.items(), key=lambda x: x[1], reverse=True)
        return [CashflowItem(label=label, amount=amount) for label, amount in ranked]

    return CashflowResponse(income=items(income), expenses=items(expenses))


async def get_cashflow_sankey(
    db: AsyncSession,
    user_id: uuid.UUID,
    period: PeriodEnum,
    ref_date: date | None,
) -> SankeyResponse:
    """Build a Sankey graph: income sources → expense categories.

    One link per source and category. ``get_cashflow`` carries the same
    information without that product.
    """
    income, expenses = await _load_cashflow(db, user_id, period, ref_date)
    if not income or not expenses:
        return SankeyResponse(nodes=[], links=[])

    total_expenses = sum(expenses.values(), Decimal(0))
    nodes = [SankeyNode(id=f"income_{name}", label=name) for name in income]
    nodes += [SankeyNode(id=f"cat_{name}", label=name) for name in expenses]

    # Link each income source to each expense category, proportionally.
    links: list[SankeyLink] = []
    for source, income_total in income.items():
        for category, category_total in expenses.items():
            value = income_total * (category_total / total_expenses)
            if value > Decimal("0.01"):
                links.append(
                    SankeyLink(
                        source=f"income_{source}",
                        target=f"cat_{category}",
                        value=value.quantize(Decimal("0.01")),
                    )
                )

    return SankeyResponse(nodes=nodes, links=links)


async def export_transactions_csv(
    db: AsyncSession,
    user_id: uuid.UUID,
    period: PeriodEnum,
    ref_date: date | None,
) -> io.StringIO:
    """Generate CSV content for all transactions in the period."""
    start, end = _get_date_range(period, ref_date)
    stmt = _in_period(
        select(
            Transaction.date,
            Transaction.description,
            Transaction.creditor_name,
            Transaction.debtor_name,
            Category.name,
            BankAccount.iban,
            Transaction.amount,
            Transaction.currency,
            _IN_EUROS,
        ).select_from(Transaction),
        user_id,
        start,
        end,
    ).order_by(Transaction.date.asc())
    rows = (await db.execute(stmt)).all()

    output = io.StringIO()
    writer = csv.writer(output)

    writer.writerow(
        [
            "Fecha",
            "Concepto",
            "Categoría",
            "Cuenta (IBAN)",
            "Importe",
            "Moneda",
            "Importe (EUR)",
        ]
    )

    for row in rows:
        day, description, creditor, debtor, category, iban, amount, currency, eur = row
        writer.writerow(
            [
                day.isoformat(),
                sanitize_csv_cell(description or creditor or debtor or "—"),
                sanitize_csv_cell(category or UNCATEGORIZED_LABEL),
                sanitize_csv_cell(iban or "—"),
                str(amount),
                sanitize_csv_cell(currency),
                "" if eur is None else str(eur),
            ]
        )

    output.seek(0)
    return output
