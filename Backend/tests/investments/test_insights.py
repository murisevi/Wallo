"""Tests for the insight rules and their endpoint."""

import re
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from typing import Any

import pytest
from httpx import AsyncClient

from app.investments import portfolio
from app.investments.insights import InsightContext, build_insights
from app.investments.metrics import Drawdown
from app.investments.schemas import (
    AllocationResponse,
    AllocationSlice,
    BenchmarkComparison,
    CostsResponse,
    CountryWithholding,
    IncomeResponse,
    Insight,
    OverviewResponse,
    PerformanceResponse,
    PositionResponse,
    UpcomingDividend,
)
from tests.conftest import TestSessionLocal
from tests.investments.conftest import auth_headers
from tests.investments.factories import (
    TEST_TOKEN,
    PortfolioBuilder,
    add_connection,
    add_user,
)

TODAY = date(2026, 12, 26)
REPORT_DATE = date(2026, 12, 25)


# ── A portfolio of 1,000 EUR with nothing worth mentioning ────────────────────


def _overview(**values: Any) -> OverviewResponse:
    return OverviewResponse(
        **{
            "report_date": REPORT_DATE,
            "base_currency": "EUR",
            "nav": Decimal(1000),
            "day_change": None,
            "day_change_pct": None,
            "cash": Decimal(0),
            "net_contributions": Decimal(900),
            "period_gain": None,
            "period_twr": None,
            "dividends_12m": Decimal(0),
            "costs_12m_pct": None,
            "unrealized_pnl": Decimal(0),
            "series": [],
            **values,
        }
    )


def _performance(**values: Any) -> PerformanceResponse:
    return PerformanceResponse(
        base_currency="EUR",
        **{
            "period_from": date(2025, 12, 25),
            "period_to": REPORT_DATE,
            **dict.fromkeys(
                (
                    "twr",
                    "twr_annualised",
                    "mwr",
                    "mwr_annualised",
                    "volatility",
                    "sharpe",
                    "sortino",
                    "calmar",
                    "value_at_risk_95",
                    "max_drawdown",
                    "best_day",
                    "worst_day",
                    "positive_months_pct",
                    "benchmark",
                    "broker_check",
                )
            ),
            "risk_free_rate": 0.02,
            "series": [],
            "monthly": [],
            **values,
        },
    )


def _versus(difference: float) -> BenchmarkComparison:
    return BenchmarkComparison(
        symbol="URTH",
        name="MSCI World",
        twr=0.10,
        difference=difference,
        equivalent_value=None,
        beta=None,
        alpha=None,
        correlation=None,
        tracking_error=None,
        information_ratio=None,
    )


def _against(difference: float, **values: Any) -> PerformanceResponse:
    return _performance(twr=0.10 + difference, benchmark=_versus(difference), **values)


def _fallen(current: float) -> PerformanceResponse:
    drawdown = Drawdown(-0.30, date(2026, 2, 2), date(2026, 3, 3), None, current)
    return _performance(max_drawdown=drawdown)


def _position(value: float, **values: Any) -> PositionResponse:
    return PositionResponse(
        **{
            "conid": "1",
            "symbol": "AAPL",
            "description": "APPLE INC",
            "asset_class": "STK",
            "sub_category": "COMMON",
            "currency": "USD",
            "issuer_country": "US",
            "quantity": Decimal(1),
            "mark_price": Decimal(1),
            "value_base": Decimal(str(value)),
            "cost_base": Decimal(0),
            "unrealized_pnl_base": Decimal(0),
            "unrealized_pnl_pct": None,
            "realized_pnl_base": Decimal(0),
            "dividends_base": Decimal(0),
            "total_return_base": Decimal(0),
            "weight": value / 1000,
            **values,
        }
    )


def _allocation(**currencies: float) -> AllocationResponse:
    return AllocationResponse(
        by_asset=[],
        by_currency=[
            AllocationSlice(key=key, label=key, value=Decimal(1), weight=weight)
            for key, weight in currencies.items()
        ],
        by_country=[],
        concentration=None,
        borrowed_cash=Decimal(0),
    )


def _income(**values: Any) -> IncomeResponse:
    return IncomeResponse(
        **{
            "gross_12m": Decimal(0),
            "withheld_12m": Decimal(0),
            "net_12m": Decimal(0),
            "previous_gross_12m": Decimal(0),
            "yield_on_value": None,
            "yield_on_cost": None,
            "monthly": [],
            "by_instrument": [],
            "withholding_by_country": [],
            "upcoming": [],
            **values,
        }
    )


def _withheld(rate: float, country: str = "US") -> IncomeResponse:
    row = CountryWithholding(
        country=country, gross=Decimal(100), withheld=Decimal(1), rate=rate
    )
    return _income(withholding_by_country=[row])


def _dividend(pay_date: date | None, symbol: str = "KO") -> UpcomingDividend:
    return UpcomingDividend(
        symbol=symbol,
        description=symbol,
        ex_date=None,
        pay_date=pay_date,
        gross=Decimal(10),
        tax=Decimal("1.5"),
        net=Decimal("8.5"),
    )


def _announced(*pay_dates: date | None) -> IncomeResponse:
    return _income(upcoming=[_dividend(day) for day in pay_dates])


def _compared(gross: str, previous: str) -> IncomeResponse:
    return _income(gross_12m=Decimal(gross), previous_gross_12m=Decimal(previous))


def _costs(percentage: float | None) -> CostsResponse:
    return CostsResponse(
        total_12m=Decimal("12.34"),
        pct_of_average_value=percentage,
        commissions=Decimal(0),
        taxes=Decimal(0),
        fees=Decimal(0),
        interest_paid=Decimal(0),
        interest_received=Decimal(0),
        monthly=[],
    )


def _cash(share: float, days: int, before: float = 0.0) -> list[tuple[date, float]]:
    """Two years of ``before`` and then ``share`` since that many days ago."""
    return [
        (
            REPORT_DATE - timedelta(days=n),
            share if n <= days else before,
        )
        for n in range(730, -1, -1)
    ]


NEUTRAL = InsightContext(
    today=TODAY,
    overview=_overview(),
    performance_1y=_performance(),
    positions=[],
    allocation=_allocation(EUR=1.0),
    income=_income(),
    costs=_costs(None),
    cash_history=_cash(0.0, 0),
    token_expires_at=None,
)


def _insights(**changes: Any) -> dict[str, Insight]:
    return {i.rule: i for i in build_insights(replace(NEUTRAL, **changes))}


# ── Thresholds ────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("rule", "level", "active", "inactive"),
    [
        (
            "token_expiry",
            "warning",
            {"token_expires_at": TODAY + timedelta(days=30)},
            {"token_expires_at": TODAY + timedelta(days=31)},
        ),
        (
            "margin_used",
            "warning",
            {"overview": _overview(cash=Decimal("-0.01"))},
            {"overview": _overview(cash=Decimal(0))},
        ),
        (
            "concentration",
            "warning",
            {"positions": [_position(200.1)]},
            {"positions": [_position(200)]},
        ),
        ("cost_drag", "warning", {"costs": _costs(0.0051)}, {"costs": _costs(0.005)}),
        (
            "benchmark_gap",
            "positive",
            {"performance_1y": _against(0.02)},
            {"performance_1y": _against(0.0199)},
        ),
        (
            "benchmark_gap",
            "info",
            {"performance_1y": _against(-0.02)},
            {"performance_1y": _against(-0.0199)},
        ),
        (
            "timing_gap",
            "info",
            {"performance_1y": _performance(twr=0.12, mwr=0.10)},
            {"performance_1y": _performance(twr=0.12, mwr=0.1001)},
        ),
        (
            "drawdown",
            "info",
            {"performance_1y": _fallen(-0.10)},
            {"performance_1y": _fallen(-0.0999)},
        ),
        (
            "idle_cash",
            "info",
            {"cash_history": _cash(0.101, 30)},
            {"cash_history": _cash(0.10, 30)},
        ),
        (
            "idle_cash",
            "info",
            {"cash_history": _cash(0.5, 30)},
            {"cash_history": _cash(0.5, 29)},
        ),
        (
            "currency_exposure",
            "info",
            {"allocation": _allocation(EUR=0.3, CASH=0.199, USD=0.4, GBP=0.101)},
            {"allocation": _allocation(EUR=0.3, CASH=0.2, USD=0.4, GBP=0.1)},
        ),
        (
            "us_withholding",
            "info",
            {"income": _withheld(0.156)},
            {"income": _withheld(0.155)},
        ),
        (
            "upcoming_dividends",
            "positive",
            {"income": _announced(TODAY + timedelta(days=30))},
            {"income": _announced(TODAY + timedelta(days=31))},
        ),
        (
            "dividend_growth",
            "positive",
            {"income": _compared("110", "100")},
            {"income": _compared("109.99", "100")},
        ),
        (
            "dividend_growth",
            "info",
            {"income": _compared("90", "100")},
            {"income": _compared("90.01", "100")},
        ),
    ],
)
def test_rule_threshold(
    rule: str, level: str, active: dict[str, Any], inactive: dict[str, Any]
) -> None:
    [insight] = build_insights(replace(NEUTRAL, **active))
    assert (insight.rule, insight.level) == (rule, level)
    assert build_insights(replace(NEUTRAL, **inactive)) == []


# ── Cases that must stay silent ───────────────────────────────────────────────


def test_missing_metrics_do_not_trigger_rules() -> None:
    assert build_insights(NEUTRAL) == []
    assert build_insights(replace(NEUTRAL, cash_history=[])) == []


@pytest.mark.parametrize(
    "fund", [{"sub_category": "ETF"}, {"asset_class": "FUND", "sub_category": None}]
)
def test_etf_does_not_trigger_concentration(fund: dict[str, Any]) -> None:
    assert _insights(positions=[_position(900, **fund)]) == {}
    # Nor does it hide a stock behind it.
    both = [_position(500, **fund), _position(340)]
    assert "concentration" in _insights(positions=both)


def test_benchmark_gap_needs_a_whole_year() -> None:
    recent = _against(0.05, period_from=date(2025, 12, 26))
    assert _insights(performance_1y=recent) == {}


def test_dividend_growth_needs_two_years_of_history() -> None:
    income = _compared("200", "100")
    assert "dividend_growth" in _insights(income=income)
    # Last year's dividends are incomplete.
    recent = _cash(0.0, 0)[1:]
    assert _insights(income=income, cash_history=recent) == {}


def test_first_dividends_are_not_a_growth() -> None:
    assert _insights(income=_compared("100", "0")) == {}


def test_idle_cash_needs_30_days_of_history() -> None:
    assert _insights(cash_history=_cash(0.5, 30)[-30:]) == {}
    assert "idle_cash" in _insights(cash_history=_cash(0.5, 30)[-31:])


def test_one_day_below_the_limit_resets_idle_cash() -> None:
    history = _cash(0.5, 60)
    history[-10] = (history[-10][0], 0.05)
    assert _insights(cash_history=history) == {}


def test_other_countries_do_not_trigger_us_withholding() -> None:
    assert _insights(income=_withheld(0.30, country="CH")) == {}


def test_paid_and_undated_dividends_are_not_upcoming() -> None:
    assert _insights(income=_announced(TODAY - timedelta(days=1), None)) == {}


# ── Texts ─────────────────────────────────────────────────────────────────────


def test_concentration_text() -> None:
    insight = _insights(positions=[_position(340)])["concentration"]
    assert insight.body == (
        "Apple Inc pesa un 34 % de tu cartera. Si cae un 10 %, tu cartera cae un 3,4 %."
    )


def test_concentration_falls_more_with_borrowed_money() -> None:
    insight = _insights(
        positions=[_position(340)], overview=_overview(nav=Decimal(500))
    )["concentration"]
    assert insight.body.endswith("tu cartera cae un 6,8 %.")


def test_expired_token_text() -> None:
    soon = _insights(token_expires_at=TODAY + timedelta(days=1))["token_expiry"]
    assert "27/12/2026" in soon.body
    expired = _insights(token_expires_at=TODAY - timedelta(days=1))["token_expiry"]
    assert "caducó el 25/12/2026" in expired.body


def test_amounts_use_the_spanish_format() -> None:
    overview = _overview(cash=Decimal("-1234567.8"))
    assert "1.234.567,80 €" in _insights(overview=overview)["margin_used"].body
    overview = _overview(cash=Decimal("-1234.5"), base_currency="USD")
    assert "1.234,50 USD" in _insights(overview=overview)["margin_used"].body


def test_upcoming_dividends_text() -> None:
    dates = [TODAY + timedelta(days=n) for n in (5, 10, 40)]
    body = _insights(income=_announced(*dates))["upcoming_dividends"].body
    assert "2 dividendos" in body
    assert "17,00 €" in body
    assert "31/12/2026" in body


EVERYTHING = replace(
    NEUTRAL,
    token_expires_at=TODAY,
    overview=_overview(cash=Decimal(-100)),
    positions=[_position(340)],
    costs=_costs(0.02),
    performance_1y=_against(0.05, mwr=0.01, max_drawdown=_fallen(-0.2).max_drawdown),
    cash_history=_cash(0.5, 60),
    allocation=_allocation(USD=0.8, EUR=0.2),
    income=_income(
        gross_12m=Decimal(200),
        previous_gross_12m=Decimal(100),
        withholding_by_country=_withheld(0.3).withholding_by_country,
        upcoming=[_dividend(TODAY)],
    ),
)


def test_texts_never_give_advice() -> None:
    worse = replace(
        EVERYTHING,
        token_expires_at=TODAY - timedelta(days=1),
        performance_1y=_against(-0.05),
        income=_compared("50", "100"),
    )
    insights = build_insights(EVERYTHING) + build_insights(worse)
    assert len({i.rule for i in insights}) == 12
    advice = re.compile(
        r"debes|deberías|compra|vende|recomendamos|te conviene", re.IGNORECASE
    )
    for insight in insights:
        assert not advice.search(f"{insight.title} {insight.body}"), insight


def test_warnings_come_first() -> None:
    assert [i.rule for i in build_insights(EVERYTHING)] == [
        "token_expiry",
        "margin_used",
        "concentration",
        "cost_drag",
        "benchmark_gap",
        "upcoming_dividends",
        "dividend_growth",
        "timing_gap",
        "drawdown",
        "idle_cash",
        "currency_exposure",
        "us_withholding",
    ]


# ── Endpoint ──────────────────────────────────────────────────────────────────


async def test_endpoint_reads_the_portfolio(user_client: AsyncClient) -> None:
    async with TestSessionLocal() as db:
        book = await PortfolioBuilder.create(db, "ana@example.com", REPORT_DATE)
    for days in (31, 30, 15, 0):
        await book.nav(REPORT_DATE - timedelta(days=days), 1000, cash=400)
    await book.position("AAPL", value=600)

    response = await user_client.get("/insights")

    assert response.status_code == 200, response.text
    body = response.json()
    assert [(i["rule"], i["level"]) for i in body] == [
        ("concentration", "warning"),
        ("idle_cash", "info"),
    ]
    assert all(i["title"] and i["body"] for i in body)


async def test_endpoint_warns_about_the_token(
    user_client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    await user_client.post(
        "/connection",
        json={
            "token": TEST_TOKEN,
            "query_id": "42",
            "token_expires_at": "2027-03-01",
        },
    )
    rules = [i["rule"] for i in (await user_client.get("/insights")).json()]
    assert "token_expiry" not in rules

    # The last statement is still from December: what counts is today's date.
    later = datetime(2027, 2, 15, tzinfo=timezone.utc)
    monkeypatch.setattr(portfolio, "_now", lambda: later)
    rules = [i["rule"] for i in (await user_client.get("/insights")).json()]
    assert rules[0] == "token_expiry"


async def test_users_cannot_see_each_other(investor: AsyncClient) -> None:
    async with TestSessionLocal() as db:
        other = await add_user(db, "luis@example.com")
        await db.commit()
    headers = await auth_headers(other.id)
    response = await investor.get("/insights", headers=headers)
    assert response.status_code == 404
    assert "conectada" in response.json()["detail"]

    async with TestSessionLocal() as db:
        await add_connection(db, other)
        await db.commit()
    response = await investor.get("/insights", headers=headers)
    assert response.status_code == 404
    assert "Todavía no hay datos" in response.json()["detail"]
