"""Performance and risk maths. Pure functions, without database or network.

Returns and ratios are fractions: 0.05 is 5 %. ``None`` means there is not enough
data for a figure worth showing.
"""

import math
import statistics
from bisect import bisect_left, bisect_right
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from itertools import pairwise
from sys import float_info

TRADING_DAYS = 252
DAYS_PER_YEAR = 365

_ZERO = Decimal(0)
_CENT = Decimal("0.01")
# Below one unit of currency there is nothing invested, only leftover cents. Their
# changes would count as gains or losses of up to 100 %.
_MIN_INVESTED = Decimal(1)
# Deviations below this are rounding noise of a constant series.
_NO_DEVIATION = 1e-12

_BISECTION_STEPS = 80
_MAX_LOG_GROWTH = math.log(float_info.max)


@dataclass(frozen=True, slots=True)
class NavPoint:
    """Value at the end of a day, and the money that came in when it started."""

    day: date
    value: Decimal
    net_flow: Decimal = _ZERO


@dataclass(frozen=True, slots=True)
class DailyReturn:
    day: date
    value: float


@dataclass(frozen=True, slots=True)
class Drawdown:
    depth: float
    peak: date
    trough: date
    recovered: date | None
    current: float


@dataclass(frozen=True, slots=True)
class BenchmarkStats:
    beta: float
    alpha: float
    correlation: float
    tracking_error: float
    information_ratio: float


@dataclass(frozen=True, slots=True)
class Concentration:
    top5: float
    hhi: float
    effective_positions: float


@dataclass(frozen=True, slots=True)
class MonthlyReturn:
    year: int
    month: int
    value: float


# ── Returns ───────────────────────────────────────────────────────────────────


def attach_flows(
    values: Mapping[date, Decimal], flows: Iterable[tuple[date, Decimal]]
) -> list[NavPoint]:
    """Join values and flows. A flow on a day without value moves to the next one."""
    days = sorted(values)
    by_day: defaultdict[date, Decimal] = defaultdict(Decimal)
    for day, amount in flows:
        position = bisect_left(days, day)
        if position < len(days):
            by_day[days[position]] += amount
    return [NavPoint(day, values[day], by_day.get(day, _ZERO)) for day in days]


def daily_returns(points: Sequence[NavPoint]) -> list[DailyReturn]:
    """Return of each day, with IBKR's convention: flows arrive when it starts.

    The first point is only the base. Days with nothing invested are skipped.
    """
    returns = []
    for previous, point in pairwise(points):
        invested = previous.value + point.net_flow
        if invested >= _MIN_INVESTED:
            returns.append(DailyReturn(point.day, float(point.value / invested) - 1))
    return returns


def _chain(returns: Iterable[DailyReturn]) -> float:
    return math.prod(1 + r.value for r in returns) - 1


def time_weighted_return(points: Sequence[NavPoint]) -> float | None:
    """Return of the portfolio, whatever the dates of the deposits."""
    returns = daily_returns(points)
    return _chain(returns) if returns else None


def money_weighted_return(points: Sequence[NavPoint]) -> float | None:
    """Return of the investor's money over the period, not annualised (XIRR)."""
    if len(points) < 2:
        return None
    first, last = points[0], points[-1]
    days = (last.day - first.day).days
    if days <= 0:
        return None
    if not any(p.net_flow for p in points[1:]):
        if first.value <= 0 or last.value < 0:
            return None
        return float(last.value / first.value - 1)

    # Solve for log(1 + period return). Discount to the first cash flow for
    # gains and compound to the last for losses, so every exponent is <= 0.
    amounts = [(first.day, -first.value)]
    amounts.extend((p.day, -p.net_flow) for p in points[1:-1] if p.net_flow)
    amounts.append((last.day, last.value - last.net_flow))
    flows = [
        ((day - first.day).days / days, float(amount))
        for day, amount in amounts
        if amount
    ]
    if len(flows) < 2:
        return None

    def balance(growth: float) -> float:
        anchor = flows[0][0] if growth >= 0 else flows[-1][0]
        return math.fsum(
            amount * math.exp((anchor - at) * growth) for at, amount in flows
        )

    # Expand in period units, independent of how short the period is.
    high = 1.0
    while True:
        low = -high
        value_at_low = balance(low)
        if value_at_low * balance(high) <= 0:
            break
        if high == _MAX_LOG_GROWTH:
            return None
        high = min(high * 2, _MAX_LOG_GROWTH)
    for _ in range(_BISECTION_STEPS):
        middle = (low + high) / 2
        value = balance(middle)
        if not value:
            break
        if value_at_low * value > 0:
            low = middle
        else:
            high = middle
    return math.expm1(middle)


def annualise(period_return: float, days: int) -> float | None:
    """Yearly rate. Shorter periods would be extrapolated, so they have none."""
    if days < DAYS_PER_YEAR:
        return None
    return float(max(1 + period_return, 0.0) ** (DAYS_PER_YEAR / days) - 1)


def monthly_returns(returns: Iterable[DailyReturn]) -> list[MonthlyReturn]:
    by_month: defaultdict[tuple[int, int], list[DailyReturn]] = defaultdict(list)
    for r in returns:
        by_month[r.day.year, r.day.month].append(r)
    return [
        MonthlyReturn(year, month, _chain(days))
        for (year, month), days in sorted(by_month.items())
    ]


# ── Risk ──────────────────────────────────────────────────────────────────────


def _daily_rate(annual_rate: float) -> float:
    return float((1 + annual_rate) ** (1 / TRADING_DAYS) - 1)


def volatility(returns: Sequence[DailyReturn], *, min_obs: int = 60) -> float | None:
    if len(returns) < min_obs:
        return None
    return statistics.stdev(r.value for r in returns) * math.sqrt(TRADING_DAYS)


def sharpe(
    returns: Sequence[DailyReturn], risk_free: float, *, min_obs: int = 60
) -> float | None:
    if len(returns) < min_obs:
        return None
    values = [r.value for r in returns]
    deviation = statistics.stdev(values)
    if deviation < _NO_DEVIATION:
        return None
    excess = statistics.fmean(values) - _daily_rate(risk_free)
    return excess / deviation * math.sqrt(TRADING_DAYS)


def sortino(
    returns: Sequence[DailyReturn], risk_free: float, *, min_obs: int = 60
) -> float | None:
    """Like Sharpe, but only days below the risk-free rate count as risk."""
    if len(returns) < min_obs:
        return None
    daily_risk_free = _daily_rate(risk_free)
    excess = [r.value - daily_risk_free for r in returns]
    downside = math.sqrt(statistics.fmean(min(e, 0.0) ** 2 for e in excess))
    if downside < _NO_DEVIATION:
        return None
    return statistics.fmean(excess) / downside * math.sqrt(TRADING_DAYS)


def max_drawdown(returns: Sequence[DailyReturn]) -> Drawdown | None:
    """Worst fall from a peak, on the index of returns: withdrawals do not count."""
    if not returns:
        return None
    index = highest = 1.0
    # The peak before the first return has no date of its own.
    highest_day = returns[0].day
    depth = fall = 0.0
    peak = trough = highest_day
    recovered: date | None = highest_day
    for r in returns:
        index *= 1 + r.value
        if index >= highest:
            if recovered is None:
                recovered = r.day
            highest, highest_day = index, r.day
        fall = index / highest - 1
        if fall < depth:
            depth, peak, trough, recovered = fall, highest_day, r.day, None
    return Drawdown(depth, peak, trough, recovered, fall)


def value_at_risk_95(
    returns: Sequence[DailyReturn], *, min_obs: int = 250
) -> float | None:
    """Daily return that only 5 % of the days fall below."""
    if len(returns) < min_obs:
        return None
    return statistics.quantiles((r.value for r in returns), n=20, method="inclusive")[0]


# ── Benchmark ─────────────────────────────────────────────────────────────────


def compare_to_benchmark(
    returns: Sequence[DailyReturn],
    benchmark: Sequence[DailyReturn],
    risk_free: float,
    *,
    min_obs: int = 60,
) -> BenchmarkStats | None:
    by_day = {r.day: r.value for r in benchmark}
    common = [(r.value, by_day[r.day]) for r in returns if r.day in by_day]
    if len(common) < min_obs:
        return None
    own = [pair[0] for pair in common]
    other = [pair[1] for pair in common]
    if min(statistics.stdev(own), statistics.stdev(other)) < _NO_DEVIATION:
        return None

    daily_risk_free = _daily_rate(risk_free)
    beta = statistics.covariance(own, other) / statistics.variance(other)
    own_excess = statistics.fmean(own) - daily_risk_free
    other_excess = statistics.fmean(other) - daily_risk_free
    gaps = [a - b for a, b in common]
    tracking_error = statistics.stdev(gaps) * math.sqrt(TRADING_DAYS)
    return BenchmarkStats(
        beta=beta,
        alpha=(own_excess - beta * other_excess) * TRADING_DAYS,
        correlation=statistics.correlation(own, other),
        tracking_error=tracking_error,
        information_ratio=(
            statistics.fmean(gaps) * TRADING_DAYS / tracking_error
            if tracking_error > _NO_DEVIATION
            else 0.0
        ),
    )


def benchmark_equivalent(
    points: Sequence[NavPoint], prices: Mapping[date, Decimal]
) -> Decimal | None:
    """What the same money, on the same dates, would be worth in the benchmark."""
    if not points:
        return None
    days = sorted(prices)

    def price_on(day: date) -> Decimal | None:
        position = bisect_right(days, day)
        return prices[days[position - 1]] if position else None

    shares = _ZERO
    for i, point in enumerate(points):
        amount = point.net_flow if i else point.value
        if i and not amount:
            continue
        price = price_on(point.day)
        if not price:
            return None
        shares += amount / price
    last_price = price_on(points[-1].day)
    return None if last_price is None else (shares * last_price).quantize(_CENT)


def concentration(weights: Sequence[float]) -> Concentration | None:
    hhi = sum(w**2 for w in weights)
    if not hhi:
        return None
    return Concentration(
        top5=sum(sorted(weights, reverse=True)[:5]),
        hhi=hhi,
        effective_positions=1 / hhi,
    )
