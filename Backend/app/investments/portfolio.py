"""Reads the stored statements and turns them into what the API returns.

Each request loads once the rows it needs, in a ``Book``, and computes from there.
They are some 1,250 daily values at most, so there is no cache.
"""

import calendar
import uuid
from bisect import bisect_right
from collections import defaultdict
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from enum import Flag, auto
from itertools import pairwise
from typing import NamedTuple, TypeVar

from fastapi import HTTPException, status
from sqlalchemy import func, null, select, union_all
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.investments import metrics
from app.investments.benchmark import (
    MAX_PRICE_AGE,
    benchmark_name,
    load_benchmark,
)
from app.investments.fx import FxRates, load_fx_rates
from app.investments.insights import InsightContext, build_insights
from app.investments.metrics import DailyReturn, NavPoint
from app.investments.models import (
    BrokerConnection,
    InvestmentAccount,
    InvestmentCashMovement,
    InvestmentDividendAccrual,
    InvestmentNavSnapshot,
    InvestmentPosition,
    InvestmentTrade,
)
from app.investments.schemas import (
    ActivityItem,
    ActivityPage,
    AllocationResponse,
    AllocationSlice,
    BenchmarkComparison,
    BrokerCheck,
    CashflowsResponse,
    CostsResponse,
    CountryWithholding,
    IncomeResponse,
    Insight,
    InstrumentIncome,
    InvestmentSummary,
    MonthlyCost,
    MonthlyIncome,
    NavSeriesPoint,
    OverviewResponse,
    PerformancePoint,
    PerformanceResponse,
    Period,
    PortfolioResponse,
    PositionResponse,
    UpcomingDividend,
)

CONTRIBUTION_KINDS = frozenset({"deposit_withdrawal", "asset_transfer"})
DIVIDEND_KINDS = frozenset({"dividend", "payment_in_lieu"})

YEAR = timedelta(days=365)
# Largest gap with IBKR's own return, as a fraction, that counts as a match.
MAX_BROKER_GAP = 0.001
MIN_DAYS_FOR_COSTS = 30
MONTHS_SHOWN = 24

_ZERO = Decimal(0)
_Key = TypeVar("_Key")

CASH_KEY = "CASH"
FUNDS_KEY = "FUNDS"
OTHER_KEY = "OTHER"
_FUND_CLASSES = frozenset({"ETF", "FUND"})
_ASSET_LABELS = {
    "STK": "Acciones",
    "ETF": "ETFs",
    "FUND": "Fondos",
    "BOND": "Bonos",
    "BILL": "Letras",
    "OPT": "Opciones",
    "FOP": "Opciones",
    "WAR": "Warrants",
    "FUT": "Futuros",
    "CFD": "CFD",
    "CRYPTO": "Criptomonedas",
    "CMDTY": "Materias primas",
}


class Need(Flag):
    """Optional parts of a ``Book``. Values and cash movements are always loaded."""

    NOTHING_ELSE = 0
    TRADES = auto()
    POSITIONS = auto()
    ACCRUALS = auto()
    ALL = TRADES | POSITIONS | ACCRUALS


class Movement(NamedTuple):
    """What the calculations use of a cash movement."""

    report_date: date
    kind: str
    amount: Decimal
    fx_rate_to_base: Decimal
    conid: str | None
    symbol: str | None
    issuer_country: str | None


class Trade(NamedTuple):
    """What the calculations use of a trade."""

    report_date: date
    conid: str
    currency: str
    fx_rate_to_base: Decimal
    commission: Decimal
    commission_currency: str
    taxes: Decimal
    realized_pnl: Decimal


@dataclass(frozen=True)
class Book:
    """What is stored about the investments of one user."""

    accounts: Sequence[InvestmentAccount]
    base_currency: str
    # Added over accounts, oldest first.
    values: dict[date, Decimal]
    cash_by_day: dict[date, Decimal]
    movements: Sequence[Movement]
    fx: FxRates
    loaded: Need
    _trades: Sequence[Trade] = ()
    _positions: Sequence[InvestmentPosition] = ()
    _accruals: Sequence[InvestmentDividendAccrual] = ()
    _points: list[NavPoint] = field(default_factory=list)

    # A part that was not loaded must fail: it would look like an empty portfolio.
    def _require(self, part: Need) -> None:
        if part not in self.loaded:
            raise RuntimeError(f"The book was loaded without {part.name}")

    @property
    def trades(self) -> Sequence[Trade]:
        self._require(Need.TRADES)
        return self._trades

    @property
    def positions(self) -> Sequence[InvestmentPosition]:
        self._require(Need.POSITIONS)
        return self._positions

    @property
    def accruals(self) -> Sequence[InvestmentDividendAccrual]:
        self._require(Need.ACCRUALS)
        return self._accruals

    @property
    def report_date(self) -> date:
        return max(self.values)

    @property
    def cash(self) -> Decimal:
        return self.cash_by_day[self.report_date]

    def points(self, after: date | None = None) -> list[NavPoint]:
        """Daily values with their flows, from the last one up to ``after``."""
        if not self._points:
            flows = (
                (m.report_date, m.amount * m.fx_rate_to_base)
                for m in self.movements
                if m.kind in CONTRIBUTION_KINDS
            )
            self._points.extend(metrics.attach_flows(self.values, flows))
        points = self._points
        if after is None:
            return points
        start = bisect_right([p.day for p in points], after)
        return points[max(start - 1, 0) :]


def _now() -> datetime:
    return datetime.now(timezone.utc)


# ── Loading ───────────────────────────────────────────────────────────────────


async def _nothing_to_show(db: AsyncSession, user_id: uuid.UUID) -> HTTPException:
    connected = await db.scalar(
        select(BrokerConnection.id).where(BrokerConnection.user_id == user_id)
    )
    return HTTPException(
        status_code=status.HTTP_404_NOT_FOUND,
        detail=(
            "Todavía no hay datos de tus inversiones."
            if connected
            else "No tienes ninguna cuenta de inversión conectada."
        ),
    )


def _single_currency(currencies: Iterable[str]) -> str:
    """Reject mixed accounts already persisted by an earlier import."""
    distinct = set(currencies)
    if len(distinct) != 1:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="No se pueden combinar cuentas con distintas divisas base.",
        )
    return distinct.pop()


async def load_book(db: AsyncSession, user_id: uuid.UUID, need: Need) -> Book:
    """Load the user's rows. Raises 404 if there is nothing to show yet."""
    accounts = (
        await db.scalars(
            select(InvestmentAccount).where(InvestmentAccount.user_id == user_id)
        )
    ).all()
    if not accounts:
        raise await _nothing_to_show(db, user_id)
    base_currency = _single_currency(a.base_currency for a in accounts)
    navs = (
        await db.execute(
            select(
                InvestmentNavSnapshot.report_date,
                func.sum(InvestmentNavSnapshot.total),
                func.sum(InvestmentNavSnapshot.cash),
            )
            .where(InvestmentNavSnapshot.user_id == user_id)
            .group_by(InvestmentNavSnapshot.report_date)
            .order_by(InvestmentNavSnapshot.report_date)
        )
    ).all()
    if not navs:
        raise await _nothing_to_show(db, user_id)

    movements = await db.execute(
        select(*(getattr(InvestmentCashMovement, name) for name in Movement._fields))
        .where(InvestmentCashMovement.user_id == user_id)
        .order_by(InvestmentCashMovement.report_date)
    )
    fx = FxRates(base_currency)
    trades: list[Trade] = []
    if Need.TRADES in need:
        rows = await db.execute(
            select(*(getattr(InvestmentTrade, name) for name in Trade._fields))
            .where(InvestmentTrade.user_id == user_id)
            .order_by(InvestmentTrade.report_date)
        )
        trades = [Trade._make(row) for row in rows]
        # The rate of each trade is stored with it. Only commissions paid in
        # another currency need the daily ones.
        await load_fx_rates(
            db,
            user_id,
            fx,
            {t.commission_currency for t in trades if _needs_daily_rate(t)},
        )

    return Book(
        accounts=accounts,
        base_currency=base_currency,
        values={day: total for day, total, _ in navs},
        cash_by_day={day: cash for day, _, cash in navs},
        movements=[Movement._make(row) for row in movements],
        fx=fx,
        loaded=need,
        _trades=trades,
        _positions=(
            await _current_positions(db, user_id) if Need.POSITIONS in need else ()
        ),
        _accruals=(await _accruals(db, user_id) if Need.ACCRUALS in need else ()),
    )


async def _accruals(
    db: AsyncSession, user_id: uuid.UUID
) -> Sequence[InvestmentDividendAccrual]:
    return (
        await db.scalars(
            select(InvestmentDividendAccrual)
            .where(InvestmentDividendAccrual.user_id == user_id)
            .order_by(
                InvestmentDividendAccrual.pay_date.nulls_last(),
                InvestmentDividendAccrual.symbol,
            )
        )
    ).all()


async def _current_positions(
    db: AsyncSession, user_id: uuid.UUID
) -> Sequence[InvestmentPosition]:
    """Positions of the latest statement.

    Older statements left theirs too, each at the end of its own dates. Looking for
    the latest date instead would bring one of those back once everything is sold.
    """
    return (
        await db.scalars(
            select(InvestmentPosition)
            .join(
                InvestmentAccount, InvestmentAccount.id == InvestmentPosition.account_id
            )
            .where(
                InvestmentPosition.user_id == user_id,
                InvestmentPosition.report_date.between(
                    InvestmentAccount.reported_twr_from,
                    InvestmentAccount.reported_twr_to,
                ),
            )
        )
    ).all()


# ── Periods ───────────────────────────────────────────────────────────────────


def _months_before(day: date, months: int) -> date:
    month_index = day.year * 12 + day.month - 1 - months
    year, month = divmod(month_index, 12)
    last_day = calendar.monthrange(year, month + 1)[1]
    return date(year, month + 1, min(day.day, last_day))


def _period_base(period: Period, end: date) -> date | None:
    """Day whose value the period is measured against. None for the whole history."""
    if period == "1m":
        return _months_before(end, 1)
    if period == "3m":
        return _months_before(end, 3)
    if period == "ytd":
        return date(end.year - 1, 12, 31)
    if period == "1y":
        return end - YEAR
    return None


def _period_points(book: Book, period: Period) -> list[NavPoint]:
    return book.points(_period_base(period, book.report_date))


# ── Overview ──────────────────────────────────────────────────────────────────


async def get_overview(
    db: AsyncSession, user_id: uuid.UUID, period: Period
) -> OverviewResponse:
    book = await load_book(db, user_id, Need.TRADES | Need.POSITIONS)
    return build_overview(book, period)


def build_overview(book: Book, period: Period) -> OverviewResponse:
    points = _period_points(book, period)
    series = _contributed_series(points)
    whole = _contributed_series(book.points())
    last = points[-1]
    previous = points[-2] if len(points) > 1 else None
    last_return = metrics.daily_returns(points[-2:])
    year_ago = book.report_date - YEAR
    return OverviewResponse(
        report_date=book.report_date,
        base_currency=book.base_currency,
        nav=last.value,
        day_change=last.value - previous.value - last.net_flow if previous else None,
        day_change_pct=last_return[0].value if last_return else None,
        cash=book.cash,
        net_contributions=whole[-1].contributed,
        period_gain=last.value - series[-1].contributed if previous else None,
        period_twr=metrics.time_weighted_return(points),
        dividends_12m=_sum_dividends(
            _dividend_movements(book, year_ago, book.report_date)
        ).gross,
        costs_12m_pct=_cost_ratio(book, _sum_costs(book, year_ago)),
        unrealized_pnl=sum(
            (p.unrealized_pnl * p.fx_rate_to_base for p in book.positions), _ZERO
        ),
        series=series,
    )


def _contributed_series(points: Sequence[NavPoint]) -> list[NavSeriesPoint]:
    contributed = _ZERO
    series = []
    for i, point in enumerate(points):
        contributed += point.net_flow if i else point.value
        series.append(
            NavSeriesPoint(day=point.day, value=point.value, contributed=contributed)
        )
    return series


# ── Income ────────────────────────────────────────────────────────────────────


@dataclass
class _Dividends:
    gross: Decimal = _ZERO
    # Positive. Refunds subtract from it.
    withheld: Decimal = _ZERO

    @property
    def net(self) -> Decimal:
        return self.gross - self.withheld

    def add(self, movement: Movement) -> None:
        amount = movement.amount * movement.fx_rate_to_base
        if movement.kind in DIVIDEND_KINDS:
            self.gross += amount
        else:
            self.withheld -= amount


def _dividend_movements(book: Book, after: date, until: date) -> list[Movement]:
    """Dividends and their tax. Tax withheld on interest names no security."""
    return [
        m
        for m in book.movements
        if after < m.report_date <= until
        and (m.kind in DIVIDEND_KINDS or (m.kind == "withholding_tax" and m.conid))
    ]


def _sum_dividends(movements: Iterable[Movement]) -> _Dividends:
    total = _Dividends()
    for movement in movements:
        total.add(movement)
    return total


def _last_months(day: date) -> list[date]:
    """First day of the months shown, oldest first."""
    this_month = day.replace(day=1)
    return [_months_before(this_month, n) for n in reversed(range(MONTHS_SHOWN))]


async def get_income(db: AsyncSession, user_id: uuid.UUID) -> IncomeResponse:
    return build_income(await load_book(db, user_id, Need.POSITIONS | Need.ACCRUALS))


def build_income(book: Book) -> IncomeResponse:
    today = book.report_date
    year = _dividend_movements(book, today - YEAR, today)
    total = _sum_dividends(year)
    previous = _sum_dividends(_dividend_movements(book, today - 2 * YEAR, today - YEAR))

    by_instrument: defaultdict[str, _Dividends] = defaultdict(_Dividends)
    by_country: defaultdict[str | None, _Dividends] = defaultdict(_Dividends)
    symbols: dict[str, str] = {}
    for m in year:
        conid = m.conid or ""
        by_instrument[conid].add(m)
        by_country[m.issuer_country].add(m)
        symbols[conid] = m.symbol or symbols.get(conid, "")

    months = {month: _Dividends() for month in _last_months(today)}
    for m in _dividend_movements(book, min(months) - timedelta(days=1), today):
        months[m.report_date.replace(day=1)].add(m)

    value = _in_base((p.position_value, p) for p in book.positions)
    cost = _in_base((p.cost_basis, p) for p in book.positions)
    return IncomeResponse(
        gross_12m=total.gross,
        withheld_12m=total.withheld,
        net_12m=total.net,
        previous_gross_12m=previous.gross,
        yield_on_value=_yield(total.gross, value),
        yield_on_cost=_yield(total.gross, cost),
        monthly=[
            MonthlyIncome(month=month, gross=d.gross, withheld=d.withheld, net=d.net)
            for month, d in months.items()
        ],
        by_instrument=[
            InstrumentIncome(
                conid=conid,
                symbol=symbols[conid],
                gross=d.gross,
                withheld=d.withheld,
                net=d.net,
            )
            for conid, d in _largest_first(by_instrument)
        ],
        withholding_by_country=[
            CountryWithholding(
                country=country,
                gross=d.gross,
                withheld=d.withheld,
                rate=float(d.withheld / d.gross) if d.gross > 0 else None,
            )
            for country, d in _largest_first(by_country)
        ],
        upcoming=[
            UpcomingDividend(
                symbol=a.symbol,
                description=a.description,
                ex_date=a.ex_date,
                pay_date=a.pay_date,
                gross=a.gross_amount * a.fx_rate_to_base,
                tax=a.tax * a.fx_rate_to_base,
                net=a.net_amount * a.fx_rate_to_base,
            )
            for a in book.accruals
        ],
    )


def _yield(dividends: Decimal, amount: Decimal) -> float | None:
    return float(dividends / amount) if dividends > 0 and amount > 0 else None


def _largest_first(
    groups: Mapping[_Key, _Dividends],
) -> list[tuple[_Key, _Dividends]]:
    return sorted(groups.items(), key=lambda item: item[1].gross, reverse=True)


# ── Costs ─────────────────────────────────────────────────────────────────────


@dataclass
class _Costs:
    """Money paid, as positive amounts in base currency. Refunds subtract."""

    commissions: Decimal = _ZERO
    missing_commission_rates: int = 0
    taxes: Decimal = _ZERO
    fees: Decimal = _ZERO
    interest_paid: Decimal = _ZERO

    @property
    def total(self) -> Decimal:
        return self.commissions + self.taxes + self.fees + self.interest_paid

    def __iadd__(self, other: "_Costs") -> "_Costs":
        self.commissions += other.commissions
        self.missing_commission_rates += other.missing_commission_rates
        self.taxes += other.taxes
        self.fees += other.fees
        self.interest_paid += other.interest_paid
        return self


def _costs_by_entry(book: Book, after: date) -> Iterator[tuple[date, _Costs]]:
    for trade in book.trades:
        if after < trade.report_date <= book.report_date:
            commission = _commission(book, trade)
            yield (
                trade.report_date,
                _Costs(
                    commissions=commission if commission is not None else _ZERO,
                    missing_commission_rates=int(commission is None),
                    taxes=-trade.taxes * trade.fx_rate_to_base,
                ),
            )
    for m in book.movements:
        if not after < m.report_date <= book.report_date:
            continue
        amount = -m.amount * m.fx_rate_to_base
        if m.kind == "fee":
            yield m.report_date, _Costs(fees=amount)
        elif m.kind == "interest_paid":
            yield m.report_date, _Costs(interest_paid=amount)


def _needs_daily_rate(trade: Trade) -> bool:
    return bool(trade.commission) and trade.commission_currency != trade.currency


def _commission(book: Book, trade: Trade) -> Decimal | None:
    rate: Decimal | None = trade.fx_rate_to_base
    if _needs_daily_rate(trade):
        rate = book.fx.last_known(trade.commission_currency, trade.report_date)
    return None if rate is None else -trade.commission * rate


def _sum_costs(book: Book, after: date) -> _Costs:
    total = _Costs()
    for _, costs in _costs_by_entry(book, after):
        total += costs
    return total


def _cost_ratio(book: Book, paid: _Costs) -> float | None:
    """Costs of the last year, over its average value. Needs 30 days of values."""
    if paid.missing_commission_rates:
        return None
    after = book.report_date - YEAR
    values = {day: value for day, value in book.values.items() if day > after}
    if (max(values) - min(values)).days + 1 < MIN_DAYS_FOR_COSTS:
        return None
    average = sum(values.values(), _ZERO) / len(values)
    return float(paid.total / average) if average > 0 else None


async def get_costs(db: AsyncSession, user_id: uuid.UUID) -> CostsResponse:
    return build_costs(await load_book(db, user_id, Need.TRADES))


async def get_cashflows(db: AsyncSession, user_id: uuid.UUID) -> CashflowsResponse:
    """Income and costs together, which are shown on the same page."""
    book = await load_book(db, user_id, Need.ALL)
    return CashflowsResponse(
        base_currency=book.base_currency,
        income=build_income(book),
        costs=build_costs(book),
    )


def build_costs(book: Book) -> CostsResponse:
    year_ago = book.report_date - YEAR
    year = _sum_costs(book, year_ago)
    months = {month: _Costs() for month in _last_months(book.report_date)}
    for day, costs in _costs_by_entry(book, min(months) - timedelta(days=1)):
        months[day.replace(day=1)] += costs
    return CostsResponse(
        total_12m=year.total,
        pct_of_average_value=_cost_ratio(book, year),
        commissions=year.commissions,
        missing_commission_rates=year.missing_commission_rates,
        taxes=year.taxes,
        fees=year.fees,
        interest_paid=year.interest_paid,
        interest_received=sum(
            (
                m.amount * m.fx_rate_to_base
                for m in book.movements
                if m.kind == "interest_received" and m.report_date > year_ago
            ),
            _ZERO,
        ),
        monthly=[
            MonthlyCost(
                month=month,
                commissions=c.commissions,
                missing_commission_rates=c.missing_commission_rates,
                taxes=c.taxes,
                fees=c.fees,
                interest_paid=c.interest_paid,
                total=c.total,
            )
            for month, c in months.items()
        ],
    )


# ── Activity ──────────────────────────────────────────────────────────────────


async def get_activity(
    db: AsyncSession, user_id: uuid.UUID, page: int, page_size: int
) -> ActivityPage:
    """Trades and cash movements together, newest first."""
    trades = select(
        InvestmentTrade.id,
        func.lower(InvestmentTrade.side).label("kind"),
        InvestmentTrade.report_date.label("day"),
        InvestmentTrade.traded_at.label("at"),
        InvestmentTrade.symbol,
        InvestmentTrade.description,
        InvestmentTrade.quantity,
        InvestmentTrade.price,
        InvestmentTrade.proceeds.label("amount"),
        InvestmentTrade.currency,
        InvestmentTrade.fx_rate_to_base,
    ).where(InvestmentTrade.user_id == user_id)
    movements = select(
        InvestmentCashMovement.id,
        InvestmentCashMovement.kind,
        InvestmentCashMovement.report_date,
        null(),
        InvestmentCashMovement.symbol,
        InvestmentCashMovement.description,
        null(),
        null(),
        InvestmentCashMovement.amount,
        InvestmentCashMovement.currency,
        InvestmentCashMovement.fx_rate_to_base,
    ).where(InvestmentCashMovement.user_id == user_id)
    entries = union_all(trades, movements).subquery()

    currencies = select(
        func.min(InvestmentAccount.base_currency),
        func.max(InvestmentAccount.base_currency),
        select(func.count()).select_from(entries).scalar_subquery(),
    ).where(InvestmentAccount.user_id == user_id)
    first, last, total = (await db.execute(currencies)).one()
    if first is None:
        raise await _nothing_to_show(db, user_id)
    currency = _single_currency((first, last))
    rows = await db.execute(
        select(entries)
        # The id makes the order total, so that pages neither repeat nor skip rows.
        .order_by(entries.c.day.desc(), entries.c.at.desc().nulls_last(), entries.c.id)
        .offset((page - 1) * page_size)
        .limit(page_size)
    )
    return ActivityPage(
        base_currency=currency,
        items=[
            ActivityItem(
                kind=row.kind,
                day=row.day,
                symbol=row.symbol,
                description=row.description,
                quantity=row.quantity,
                price=row.price,
                amount=row.amount,
                currency=row.currency,
                amount_base=row.amount * row.fx_rate_to_base,
            )
            for row in rows
        ],
        total=total,
        page=page,
        page_size=page_size,
        total_pages=max(1, -(-total // page_size)),
    )


# ── Performance ───────────────────────────────────────────────────────────────


async def get_performance(
    db: AsyncSession, user_id: uuid.UUID, period: Period
) -> PerformanceResponse:
    book = await load_book(db, user_id, Need.NOTHING_ELSE)
    return build_performance(book, period, await _benchmark_prices(db, user_id, book))


async def _benchmark_prices(
    db: AsyncSession, user_id: uuid.UUID, book: Book
) -> dict[date, Decimal]:
    return await load_benchmark(
        db,
        user_id,
        settings.investments_benchmark_symbol,
        book.base_currency,
        min(book.values),
        book.report_date,
        book.fx,
    )


def build_performance(
    book: Book, period: Period, prices: Mapping[date, Decimal]
) -> PerformanceResponse:
    """``prices`` are those of the benchmark, or empty to leave it out."""
    points = _period_points(book, period)
    returns = metrics.daily_returns(points)
    days = (points[-1].day - points[0].day).days
    risk_free = settings.investments_risk_free_rate

    twr = metrics.time_weighted_return(points)
    mwr = metrics.money_weighted_return(points)
    twr_annualised = None if twr is None else metrics.annualise(twr, days)
    drawdown = metrics.max_drawdown(returns)
    monthly = metrics.monthly_returns(returns)
    index = _return_index(points, returns)
    benchmark = _benchmark_index(list(index), prices)
    return PerformanceResponse(
        base_currency=book.base_currency,
        period_from=points[0].day,
        period_to=points[-1].day,
        twr=twr,
        twr_annualised=twr_annualised,
        mwr=mwr,
        mwr_annualised=None if mwr is None else metrics.annualise(mwr, days),
        volatility=metrics.volatility(returns),
        sharpe=metrics.sharpe(returns, risk_free),
        sortino=metrics.sortino(returns, risk_free),
        calmar=(
            twr_annualised / -drawdown.depth
            if twr_annualised is not None and drawdown and drawdown.depth
            else None
        ),
        value_at_risk_95=metrics.value_at_risk_95(returns),
        risk_free_rate=risk_free,
        max_drawdown=drawdown,
        best_day=max(returns, key=lambda r: r.value, default=None),
        worst_day=min(returns, key=lambda r: r.value, default=None),
        positive_months_pct=(
            sum(m.value > 0 for m in monthly) / len(monthly) if monthly else None
        ),
        series=_performance_series(index, benchmark),
        monthly=monthly,
        benchmark=_compare(points, twr, index, benchmark, prices),
        broker_check=_broker_check(book),
    )


def _return_index(
    points: Sequence[NavPoint], returns: Sequence[DailyReturn]
) -> dict[date, float]:
    """Value over time of 100 invested on the first day."""
    by_day = {r.day: r.value for r in returns}
    level = 100.0
    index = {}
    for point in points:
        level *= 1 + by_day.get(point.day, 0.0)
        index[point.day] = level
    return index


def _performance_series(
    index: Mapping[date, float], benchmark: Mapping[date, float]
) -> list[PerformancePoint]:
    highest = 0.0
    series = []
    for day, level in index.items():
        highest = max(highest, level)
        series.append(
            PerformancePoint(
                day=day,
                portfolio=level,
                benchmark=benchmark.get(day),
                drawdown=level / highest - 1,
            )
        )
    return series


# ── Benchmark ─────────────────────────────────────────────────────────────────


def _benchmark_index(
    days: Sequence[date], prices: Mapping[date, Decimal]
) -> dict[date, float]:
    """Value on each day of 100 invested on the first one, at the last known price.

    Empty if the prices do not cover those days.
    """
    priced = sorted(prices)
    if not priced or priced[0] > days[0] or priced[-1] < days[-1] - MAX_PRICE_AGE:
        return {}
    levels = [prices[priced[bisect_right(priced, day) - 1]] for day in days]
    return {
        day: float(100 * level / levels[0])
        for day, level in zip(days, levels, strict=True)
    }


def _compare(
    points: Sequence[NavPoint],
    twr: float | None,
    index: Mapping[date, float],
    benchmark: Mapping[date, float],
    prices: Mapping[date, Decimal],
) -> BenchmarkComparison | None:
    if twr is None or not benchmark:
        return None
    first, *_, last = benchmark.values()
    benchmark_twr = last / first - 1
    # Without a price that day, the benchmark would seem not to have moved.
    common = [day for day in index if day in prices]
    stats = metrics.compare_to_benchmark(
        _index_returns(index, common),
        _index_returns(benchmark, common),
        settings.investments_risk_free_rate,
    )
    symbol = settings.investments_benchmark_symbol
    return BenchmarkComparison(
        symbol=symbol,
        name=benchmark_name(symbol),
        twr=benchmark_twr,
        difference=twr - benchmark_twr,
        equivalent_value=metrics.benchmark_equivalent(points, prices),
        beta=stats.beta if stats else None,
        alpha=stats.alpha if stats else None,
        correlation=stats.correlation if stats else None,
        tracking_error=stats.tracking_error if stats else None,
        information_ratio=stats.information_ratio if stats else None,
    )


def _index_returns(
    index: Mapping[date, float], days: Sequence[date]
) -> list[DailyReturn]:
    return [
        DailyReturn(day, index[day] / index[previous] - 1)
        for previous, day in pairwise(days)
        if index[previous] > 0
    ]


def _broker_check(book: Book) -> BrokerCheck | None:
    """IBKR reports one return per account, and those cannot be added."""
    if len(book.accounts) != 1:
        return None
    [account] = book.accounts
    start, end = account.reported_twr_from, account.reported_twr_to
    if account.reported_twr is None or start is None or end is None:
        return None
    points = [p for p in book.points(start - timedelta(days=1)) if p.day <= end]
    computed = metrics.time_weighted_return(points)
    if computed is None:
        return None
    reported = float(account.reported_twr) / 100
    difference = computed - reported
    return BrokerCheck(
        period_from=start,
        period_to=end,
        computed=computed,
        reported=reported,
        difference=difference,
        matches=abs(difference) <= MAX_BROKER_GAP,
    )


# ── Positions and allocation ──────────────────────────────────────────────────


async def get_positions(db: AsyncSession, user_id: uuid.UUID) -> list[PositionResponse]:
    return build_positions(await load_book(db, user_id, Need.TRADES | Need.POSITIONS))


def build_positions(book: Book) -> list[PositionResponse]:
    """Current positions, largest first. The same security counts once."""
    realized: defaultdict[str, Decimal] = defaultdict(Decimal)
    for trade in book.trades:
        realized[trade.conid] += trade.realized_pnl * trade.fx_rate_to_base
    dividends: defaultdict[str, Decimal] = defaultdict(Decimal)
    for m in book.movements:
        if m.conid and (m.kind in DIVIDEND_KINDS or m.kind == "withholding_tax"):
            dividends[m.conid] += m.amount * m.fx_rate_to_base

    by_conid: defaultdict[str, list[InvestmentPosition]] = defaultdict(list)
    for row in book.positions:
        by_conid[row.conid].append(row)

    assets = _positive_assets(book)
    positions = []
    for conid, rows in by_conid.items():
        first = rows[0]
        value = _in_base((r.position_value, r) for r in rows)
        cost = _in_base((r.cost_basis, r) for r in rows)
        unrealized = _in_base((r.unrealized_pnl, r) for r in rows)
        positions.append(
            PositionResponse(
                conid=conid,
                symbol=first.symbol,
                description=first.description,
                asset_class=first.asset_class,
                sub_category=first.sub_category,
                currency=first.currency,
                issuer_country=first.issuer_country,
                quantity=sum((r.quantity for r in rows), _ZERO),
                mark_price=first.mark_price,
                value_base=value,
                cost_base=cost,
                unrealized_pnl_base=unrealized,
                unrealized_pnl_pct=float(unrealized / abs(cost)) if cost else None,
                realized_pnl_base=realized[conid],
                dividends_base=dividends[conid],
                total_return_base=unrealized + realized[conid] + dividends[conid],
                weight=float(value / assets) if assets else 0.0,
            )
        )
    return sorted(positions, key=lambda p: p.value_base, reverse=True)


def _in_base(amounts: Iterable[tuple[Decimal, InvestmentPosition]]) -> Decimal:
    return sum((amount * row.fx_rate_to_base for amount, row in amounts), _ZERO)


def _positive_assets(book: Book) -> Decimal:
    """What weights are measured against: debts and short positions do not subtract."""
    values = (p.position_value * p.fx_rate_to_base for p in book.positions)
    return sum((v for v in values if v > 0), max(book.cash, _ZERO))


async def get_allocation(db: AsyncSession, user_id: uuid.UUID) -> AllocationResponse:
    book = await load_book(db, user_id, Need.TRADES | Need.POSITIONS)
    return build_allocation(book, build_positions(book))


async def get_portfolio(db: AsyncSession, user_id: uuid.UUID) -> PortfolioResponse:
    """Positions and their allocation together, which are shown on the same page."""
    book = await load_book(db, user_id, Need.TRADES | Need.POSITIONS)
    positions = build_positions(book)
    return PortfolioResponse(
        base_currency=book.base_currency,
        positions=positions,
        allocation=build_allocation(book, positions),
    )


def build_allocation(
    book: Book, positions: Sequence[PositionResponse]
) -> AllocationResponse:
    """``positions`` are those of ``build_positions``."""
    held = [p for p in positions if p.value_base > 0]
    invested = float(sum((p.value_base for p in held), _ZERO))
    concentration = metrics.concentration(
        [float(p.value_base) / invested for p in held]
    )
    if concentration:
        # Same weights as the positions table, where cash also counts.
        largest = sum(p.weight for p in held[:5])
        concentration = replace(concentration, top5=largest)

    def slices(keys: Iterable[tuple[str, str]]) -> list[AllocationSlice]:
        return _slices(book, list(zip(keys, held, strict=True)))

    return AllocationResponse(
        by_asset=slices(_asset_key(p) for p in held),
        by_currency=slices((p.currency, p.currency) for p in held),
        by_country=slices(_country_key(p) for p in held),
        concentration=concentration,
        borrowed_cash=max(-book.cash, _ZERO),
    )


def _asset_class(position: PositionResponse) -> str:
    """IBKR files ETFs under stocks, with a sub-category of their own."""
    is_etf = position.asset_class == "STK" and position.sub_category == "ETF"
    return "ETF" if is_etf else position.asset_class


def is_fund(position: PositionResponse) -> bool:
    return _asset_class(position) in _FUND_CLASSES


def _asset_key(position: PositionResponse) -> tuple[str, str]:
    key = _asset_class(position)
    label = _ASSET_LABELS.get(key)
    return (key, label) if label else (OTHER_KEY, "Otros")


def _country_key(position: PositionResponse) -> tuple[str, str]:
    if is_fund(position):
        # The country of a fund is where it is registered, not where it invests.
        return FUNDS_KEY, "ETFs y fondos (sin desglose)"
    if position.issuer_country:
        return position.issuer_country, position.issuer_country
    return OTHER_KEY, "Sin país informado"


def _slices(
    book: Book, keyed: Sequence[tuple[tuple[str, str], PositionResponse]]
) -> list[AllocationSlice]:
    values: defaultdict[tuple[str, str], Decimal] = defaultdict(Decimal)
    for key, position in keyed:
        values[key] += position.value_base
    if book.cash > 0:
        # IBKR gives its total in base currency, not how much there is of each.
        values[CASH_KEY, "Efectivo"] += book.cash
    total = sum(values.values(), _ZERO)
    slices = [
        AllocationSlice(key=key, label=label, value=v, weight=float(v / total))
        for (key, label), v in values.items()
    ]
    return sorted(slices, key=lambda s: s.value, reverse=True)


# ── Insights ──────────────────────────────────────────────────────────────────


async def get_insights(db: AsyncSession, user_id: uuid.UUID) -> list[Insight]:
    book = await load_book(db, user_id, Need.ALL)
    prices = await _benchmark_prices(db, user_id, book)
    token_expires_at = await db.scalar(
        select(BrokerConnection.token_expires_at).where(
            BrokerConnection.user_id == user_id
        )
    )
    positions = build_positions(book)
    return build_insights(
        InsightContext(
            today=_now().date(),
            overview=build_overview(book, "1y"),
            performance_1y=build_performance(book, "1y", prices),
            positions=positions,
            allocation=build_allocation(book, positions),
            income=build_income(book),
            costs=build_costs(book),
            cash_history=[
                (day, float(book.cash_by_day[day] / value))
                for day, value in book.values.items()
                if value > 0
            ],
            token_expires_at=token_expires_at,
        )
    )


# ── Dashboard summary ─────────────────────────────────────────────────────────


async def get_dashboard_summary(
    db: AsyncSession, user_id: uuid.UUID
) -> InvestmentSummary | None:
    """Latest portfolio value and last day's change for the main dashboard."""
    currencies = await db.scalars(
        select(InvestmentAccount.base_currency)
        .where(InvestmentAccount.user_id == user_id)
        .distinct()
        .limit(2)
    )
    values = currencies.all()
    if not values:
        return None
    currency = _single_currency(values)

    rows = (
        await db.execute(
            select(
                InvestmentNavSnapshot.report_date,
                func.sum(InvestmentNavSnapshot.total),
            )
            .where(InvestmentNavSnapshot.user_id == user_id)
            .group_by(InvestmentNavSnapshot.report_date)
            .order_by(InvestmentNavSnapshot.report_date.desc())
            .limit(2)
        )
    ).all()
    if not rows:
        return None

    last_day, last_total = rows[0]
    value = Decimal(str(last_total))
    day_change: Decimal | None = None
    day_change_pct: float | None = None
    if len(rows) == 2:
        prev_day, prev_total = rows[1]
        previous = Decimal(str(prev_total))
        flow_rows = (
            await db.execute(
                select(
                    InvestmentCashMovement.amount,
                    InvestmentCashMovement.fx_rate_to_base,
                ).where(
                    InvestmentCashMovement.user_id == user_id,
                    InvestmentCashMovement.kind.in_(CONTRIBUTION_KINDS),
                    InvestmentCashMovement.report_date > prev_day,
                    InvestmentCashMovement.report_date <= last_day,
                )
            )
        ).all()
        flow = sum((amount * rate for amount, rate in flow_rows), _ZERO)
        day_change = value - previous - flow
        last_return = metrics.daily_returns(
            [NavPoint(prev_day, previous), NavPoint(last_day, value, flow)]
        )
        day_change_pct = last_return[0].value if last_return else None

    return InvestmentSummary(
        value=value,
        currency=currency,
        day_change=day_change,
        day_change_pct=day_change_pct,
        report_date=last_day,
    )
