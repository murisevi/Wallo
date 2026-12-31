import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, Field, StringConstraints

from app.investments.metrics import (
    Concentration,
    DailyReturn,
    Drawdown,
    MonthlyReturn,
)

# repr=False: a schema that ends up in a log must not reveal the token.
FlexToken = Annotated[
    str, StringConstraints(strip_whitespace=True, pattern=r"^\d{10,64}$")
]
FlexQueryId = Annotated[
    str, StringConstraints(strip_whitespace=True, pattern=r"^\d{1,20}$")
]


class InvestmentConnectionCreate(BaseModel):
    token: FlexToken = Field(repr=False)
    query_id: FlexQueryId
    token_expires_at: date | None = None


class InvestmentConnectionUpdate(BaseModel):
    token: FlexToken | None = Field(default=None, repr=False)
    query_id: FlexQueryId | None = None
    token_expires_at: date | None = None


class InvestmentConnectionResponse(BaseModel):
    id: uuid.UUID
    broker: str
    query_id: str
    status: str
    sync_status: str
    last_synced_at: datetime | None
    last_report_date: date | None
    history_from: date | None
    history_complete: bool
    last_error_code: int | None
    last_error_message: str | None
    token_expires_at: date | None
    empty_sections: list[str]
    needs_sync: bool
    is_demo: bool


# ── Portfolio ─────────────────────────────────────────────────────────────────
# Money is rounded to cents. Percentages, weights and ratios are fractions: 0.05 is 5 %.

Period = Literal["1m", "3m", "ytd", "1y", "all"]

Money = Annotated[
    Decimal, AfterValidator(lambda value: value.quantize(Decimal("0.01")))
]


class NavSeriesPoint(BaseModel):
    day: date
    value: Money
    # Value at the start of the series plus what came in since.
    contributed: Money


class OverviewResponse(BaseModel):
    report_date: date
    base_currency: str
    nav: Money
    day_change: Money | None
    day_change_pct: float | None
    cash: Money
    net_contributions: Money
    period_gain: Money | None
    period_twr: float | None
    dividends_12m: Money
    costs_12m_pct: float | None
    unrealized_pnl: Money
    series: list[NavSeriesPoint]


class PerformancePoint(BaseModel):
    """Both lines start at 100."""

    day: date
    portfolio: float
    benchmark: float | None
    drawdown: float


class BrokerCheck(BaseModel):
    """Wallo's return against the one IBKR reports for the same dates."""

    period_from: date
    period_to: date
    computed: float
    reported: float
    difference: float
    matches: bool


class BenchmarkComparison(BaseModel):
    symbol: str
    name: str
    twr: float
    difference: float
    equivalent_value: Money | None
    beta: float | None
    alpha: float | None
    correlation: float | None
    tracking_error: float | None
    information_ratio: float | None


class PerformanceResponse(BaseModel):
    base_currency: str
    period_from: date
    period_to: date
    twr: float | None
    twr_annualised: float | None
    mwr: float | None
    mwr_annualised: float | None
    volatility: float | None
    sharpe: float | None
    sortino: float | None
    calmar: float | None
    value_at_risk_95: float | None
    risk_free_rate: float
    max_drawdown: Drawdown | None
    best_day: DailyReturn | None
    worst_day: DailyReturn | None
    positive_months_pct: float | None
    series: list[PerformancePoint]
    monthly: list[MonthlyReturn]
    benchmark: BenchmarkComparison | None
    broker_check: BrokerCheck | None


class PositionResponse(BaseModel):
    conid: str
    symbol: str
    description: str
    asset_class: str
    sub_category: str | None
    currency: str
    issuer_country: str | None
    quantity: Decimal
    mark_price: Decimal
    value_base: Money
    cost_base: Money
    unrealized_pnl_base: Money
    unrealized_pnl_pct: float | None
    realized_pnl_base: Money
    # After withholding tax.
    dividends_base: Money
    total_return_base: Money
    weight: float


class AllocationSlice(BaseModel):
    key: str
    label: str
    value: Money
    weight: float


class AllocationResponse(BaseModel):
    by_asset: list[AllocationSlice]
    by_currency: list[AllocationSlice]
    by_country: list[AllocationSlice]
    concentration: Concentration | None
    borrowed_cash: Money


class PortfolioResponse(BaseModel):
    base_currency: str
    positions: list[PositionResponse]
    allocation: AllocationResponse


# ── Income, costs and activity ────────────────────────────────────────────────


class MonthlyIncome(BaseModel):
    # First day of the month.
    month: date
    gross: Money
    withheld: Money
    net: Money


class InstrumentIncome(BaseModel):
    conid: str
    symbol: str
    gross: Money
    withheld: Money
    net: Money


class CountryWithholding(BaseModel):
    country: str | None
    gross: Money
    withheld: Money
    rate: float | None


class UpcomingDividend(BaseModel):
    """Dividend announced and not paid yet, in base currency."""

    symbol: str
    description: str
    ex_date: date | None
    pay_date: date | None
    gross: Money
    tax: Money
    net: Money


class IncomeResponse(BaseModel):
    gross_12m: Money
    withheld_12m: Money
    net_12m: Money
    previous_gross_12m: Money
    yield_on_value: float | None
    yield_on_cost: float | None
    monthly: list[MonthlyIncome]
    by_instrument: list[InstrumentIncome]
    withholding_by_country: list[CountryWithholding]
    upcoming: list[UpcomingDividend]


class MonthlyCost(BaseModel):
    month: date
    commissions: Money
    missing_commission_rates: int = 0
    taxes: Money
    fees: Money
    interest_paid: Money
    total: Money


class CostsResponse(BaseModel):
    """Money paid, as positive amounts in base currency."""

    total_12m: Money
    pct_of_average_value: float | None
    commissions: Money
    # Non-zero commissions omitted from the 12-month totals for lack of FX.
    missing_commission_rates: int = 0
    taxes: Money
    fees: Money
    interest_paid: Money
    interest_received: Money
    monthly: list[MonthlyCost]


class CashflowsResponse(BaseModel):
    base_currency: str
    income: IncomeResponse
    costs: CostsResponse


class ActivityItem(BaseModel):
    # "buy", "sell" or the kind of cash movement.
    kind: str
    day: date
    symbol: str | None
    description: str | None
    quantity: Decimal | None
    price: Decimal | None
    amount: Decimal
    currency: str
    amount_base: Money


class ActivityPage(BaseModel):
    base_currency: str
    items: list[ActivityItem]
    total: int
    page: int
    page_size: int
    total_pages: int


# ── Insights ──────────────────────────────────────────────────────────────────


class Insight(BaseModel):
    rule: str
    level: Literal["warning", "info", "positive"]
    title: str
    body: str


class InvestmentSummary(BaseModel):
    value: Money
    currency: str
    day_change: Money | None
    day_change_pct: float | None
    report_date: date
