"""Rules that point out what stands out in a portfolio.

Pure functions: each one reads the context and gives one insight or none. The texts
describe facts with their figures and never say what to do about them, because that
would be investment advice.
"""

from bisect import bisect_right
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal

from app.investments.schemas import (
    AllocationResponse,
    CostsResponse,
    IncomeResponse,
    Insight,
    OverviewResponse,
    PerformanceResponse,
    PositionResponse,
)

SOON = timedelta(days=30)
YEAR = timedelta(days=365)
MAX_POSITION_WEIGHT = 0.20
MAX_COST = 0.005
MIN_RETURN_GAP = 0.02
MIN_DRAWDOWN = 0.10
MAX_CASH_SHARE = 0.10
MAX_FOREIGN_SHARE = 0.50
# The treaty between Spain and the United States sets 15 %. The rest is rounding.
MAX_US_WITHHOLDING = 0.155
MIN_DIVIDEND_CHANGE = Decimal("0.10")

_LEVEL_ORDER = {"warning": 0, "positive": 1, "info": 2}


@dataclass(frozen=True)
class InsightContext:
    today: date
    overview: OverviewResponse
    performance_1y: PerformanceResponse
    positions: list[PositionResponse]
    allocation: AllocationResponse
    income: IncomeResponse
    costs: CostsResponse
    # Share of the value held in cash, for the whole history, oldest first.
    cash_history: list[tuple[date, float]]
    token_expires_at: date | None


# ── Format ────────────────────────────────────────────────────────────────────


def _number(value: float | Decimal, decimals: int) -> str:
    """Spanish format: 1.234,56"""
    text = f"{value:,.{decimals}f}"
    return text.translate(str.maketrans({",": ".", ".": ",", "-": "\u2212"}))


def _percent(fraction: float | Decimal) -> str:
    return _number(fraction * 100, 1).removesuffix(",0") + " %"


def _points(fraction: float) -> str:
    return _number(fraction * 100, 1).removesuffix(",0")


def _money(amount: Decimal, currency: str) -> str:
    return f"{_number(amount, 2)} {'€' if currency == 'EUR' else currency}"


def _day(day: date) -> str:
    return day.strftime("%d/%m/%Y")


def _company(position: PositionResponse) -> str:
    """IBKR sends names in capitals."""
    return " ".join(
        word if word == position.symbol else word.title()
        for word in position.description.split()
    )


def _at_least(value: float, threshold: float) -> bool:
    """Differences between floats fall just short of round thresholds."""
    return round(value, 9) >= threshold


# ── Rules ─────────────────────────────────────────────────────────────────────


def _token_expiry(ctx: InsightContext) -> Insight | None:
    expires = ctx.token_expires_at
    if expires is None or expires - ctx.today > SOON:
        return None
    if expires < ctx.today:
        title = "Tu token de Interactive Brokers ha caducado"
        body = (
            f"El token caducó el {_day(expires)}. Hasta que lo renueves, Wallo no "
            "puede actualizar tus inversiones."
        )
    else:
        title = "Tu token de Interactive Brokers caduca pronto"
        body = (
            f"El token caduca el {_day(expires)}. A partir de ese día, Wallo no podrá "
            "actualizar tus inversiones hasta que lo renueves."
        )
    return Insight(rule="token_expiry", level="warning", title=title, body=body)


def _margin_used(ctx: InsightContext) -> Insight | None:
    if ctx.overview.cash >= 0:
        return None
    debt = _money(-ctx.overview.cash, ctx.overview.base_currency)
    return Insight(
        rule="margin_used",
        level="warning",
        title="Estás invirtiendo con dinero prestado",
        body=(
            f"Tu efectivo es negativo: Interactive Brokers te ha prestado {debt} y "
            "cobra intereses por ese saldo."
        ),
    )


def _concentration(ctx: InsightContext) -> Insight | None:
    stocks = [
        p for p in ctx.positions if p.asset_class == "STK" and p.sub_category != "ETF"
    ]
    largest = max(stocks, key=lambda p: p.weight, default=None)
    if largest is None or largest.weight <= MAX_POSITION_WEIGHT:
        return None
    body = f"{_company(largest)} pesa un {_percent(largest.weight)} de tu cartera."
    if ctx.overview.nav > 0:
        # Over what is really yours: with borrowed money the fall is larger.
        fall = largest.value_base / ctx.overview.nav / 10
        body += f" Si cae un 10 %, tu cartera cae un {_percent(fall)}."
    return Insight(
        rule="concentration",
        level="warning",
        title=f"Mucho peso en {largest.symbol}",
        body=body,
    )


def _cost_drag(ctx: InsightContext) -> Insight | None:
    share = ctx.costs.pct_of_average_value
    if share is None or share <= MAX_COST:
        return None
    total = _money(ctx.costs.total_12m, ctx.overview.base_currency)
    return Insight(
        rule="cost_drag",
        level="warning",
        title="Los costes restan rentabilidad",
        body=(
            f"En los últimos 12 meses has pagado {total} en comisiones, tasas e "
            f"intereses, un {_percent(share)} del valor medio de tu cartera."
        ),
    )


def _benchmark_gap(ctx: InsightContext) -> Insight | None:
    performance = ctx.performance_1y
    benchmark = performance.benchmark
    if (
        benchmark is None
        or performance.twr is None
        or performance.period_to - performance.period_from < YEAR
        or not _at_least(abs(benchmark.difference), MIN_RETURN_GAP)
    ):
        return None
    ahead = benchmark.difference > 0
    gap = _points(abs(benchmark.difference))
    return Insight(
        rule="benchmark_gap",
        level="positive" if ahead else "info",
        title=(
            f"Tu cartera supera al {benchmark.name}"
            if ahead
            else f"Tu cartera queda por debajo del {benchmark.name}"
        ),
        body=(
            f"En el último año tu cartera ha rentado un {_percent(performance.twr)} y "
            f"el {benchmark.name}, un {_percent(benchmark.twr)}: {gap} puntos "
            f"{'más' if ahead else 'menos'}."
        ),
    )


def _timing_gap(ctx: InsightContext) -> Insight | None:
    twr, mwr = ctx.performance_1y.twr, ctx.performance_1y.mwr
    if twr is None or mwr is None or not _at_least(twr - mwr, MIN_RETURN_GAP):
        return None
    return Insight(
        rule="timing_gap",
        level="info",
        title="Las fechas de tus aportaciones han restado",
        body=(
            f"Desde el {_day(ctx.performance_1y.period_from)} tu cartera ha rentado un "
            f"{_percent(twr)}, pero tu dinero, un {_percent(mwr)}. La diferencia viene "
            "de cuándo entró y salió el dinero."
        ),
    )


def _drawdown(ctx: InsightContext) -> Insight | None:
    drawdown = ctx.performance_1y.max_drawdown
    if drawdown is None or not _at_least(-drawdown.current, MIN_DRAWDOWN):
        return None
    return Insight(
        rule="drawdown",
        level="info",
        title="Tu cartera está por debajo de su máximo",
        body=(
            f"Está un {_percent(-drawdown.current)} por debajo de su máximo de los "
            "últimos 12 meses, sin contar aportaciones ni retiradas."
        ),
    )


def _idle_cash(ctx: InsightContext) -> Insight | None:
    history = ctx.cash_history
    if not history:
        return None
    last_day, share = history[-1]
    # The value in force 30 days ago can be from the day before.
    start = bisect_right([day for day, _ in history], last_day - SOON) - 1
    if start < 0 or any(s <= MAX_CASH_SHARE for _, s in history[start:]):
        return None
    cash = _money(ctx.overview.cash, ctx.overview.base_currency)
    return Insight(
        rule="idle_cash",
        level="info",
        title="Tienes efectivo sin invertir",
        body=(
            f"El efectivo lleva al menos 30 días por encima del "
            f"{_percent(MAX_CASH_SHARE)} de tu cartera. Ahora es un {_percent(share)}: "
            f"{cash}."
        ),
    )


def _currency_exposure(ctx: InsightContext) -> Insight | None:
    base = ctx.overview.base_currency
    foreign = [s for s in ctx.allocation.by_currency if s.key not in (base, "CASH")]
    share = sum(s.weight for s in foreign)
    if round(share, 9) <= MAX_FOREIGN_SHARE:
        return None
    largest = max(foreign, key=lambda s: s.weight)
    return Insight(
        rule="currency_exposure",
        level="info",
        title="Más de la mitad de tu cartera está en otra divisa",
        body=(
            f"Un {_percent(share)} de tu cartera cotiza en una divisa distinta de "
            f"{base}, sobre todo en {largest.label} ({_percent(largest.weight)}). Su "
            f"valor en {base} también cambia con el tipo de cambio."
        ),
    )


def _us_withholding(ctx: InsightContext) -> Insight | None:
    rate = next(
        (c.rate for c in ctx.income.withholding_by_country if c.country == "US"), None
    )
    if rate is None or rate <= MAX_US_WITHHOLDING:
        return None
    return Insight(
        rule="us_withholding",
        level="info",
        title="Retención alta en dividendos de EE. UU.",
        body=(
            f"En los últimos 12 meses te han retenido un {_percent(rate)} de tus "
            "dividendos de Estados Unidos. El convenio con España lo limita al 15 % "
            "para quien ha presentado el formulario W-8BEN."
        ),
    )


def _upcoming_dividends(ctx: InsightContext) -> Insight | None:
    soon = [
        (d.pay_date, d)
        for d in ctx.income.upcoming
        if d.pay_date and ctx.today <= d.pay_date <= ctx.today + SOON
    ]
    if not soon:
        return None
    total = sum((d.net for _, d in soon), Decimal(0))
    first_day, first = min(soon, key=lambda item: item[0])
    amount = _money(total, ctx.overview.base_currency)
    if len(soon) == 1:
        body = f"{first.symbol} paga {amount} netos el {_day(first_day)}."
    else:
        body = (
            f"Hay {len(soon)} dividendos anunciados para los próximos 30 días, "
            f"{amount} netos en total. El primero es de {first.symbol}, el "
            f"{_day(first_day)}."
        )
    return Insight(
        rule="upcoming_dividends",
        level="positive",
        title="Vas a cobrar dividendos",
        body=body,
    )


def _dividend_growth(ctx: InsightContext) -> Insight | None:
    current, previous = ctx.income.gross_12m, ctx.income.previous_gross_12m
    history = ctx.cash_history
    # With less history, the previous year would lack some of its dividends.
    if previous <= 0 or not history or history[-1][0] - history[0][0] < 2 * YEAR:
        return None
    change = current / previous - 1
    if abs(change) < MIN_DIVIDEND_CHANGE:
        return None
    grew = change > 0
    currency = ctx.overview.base_currency
    return Insight(
        rule="dividend_growth",
        level="positive" if grew else "info",
        title=f"Tus dividendos {'crecen' if grew else 'bajan'}",
        body=(
            f"En los últimos 12 meses has cobrado {_money(current, currency)} brutos, "
            f"un {_percent(abs(change))} {'más' if grew else 'menos'} que en los 12 "
            f"anteriores ({_money(previous, currency)})."
        ),
    )


RULES: Sequence[Callable[[InsightContext], Insight | None]] = (
    _token_expiry,
    _margin_used,
    _concentration,
    _cost_drag,
    _benchmark_gap,
    _timing_gap,
    _drawdown,
    _idle_cash,
    _currency_exposure,
    _us_withholding,
    _upcoming_dividends,
    _dividend_growth,
)


def build_insights(ctx: InsightContext) -> list[Insight]:
    """Most important first and, within a level, in the order of the rules."""
    insights = [insight for rule in RULES if (insight := rule(ctx))]
    return sorted(insights, key=lambda i: _LEVEL_ORDER[i.level])
