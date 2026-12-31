"""Tests for the overview, performance, positions and allocation endpoints."""

from collections.abc import Sequence
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import select

from app.auth.models import User
from app.dashboard.service import DashboardService
from app.investments.models import InvestmentAccount
from tests.conftest import TestSessionLocal
from tests.investments.conftest import auth_headers
from tests.investments.factories import (
    PortfolioBuilder,
    add_connection,
    add_user,
)

TODAY = date(2026, 12, 25)


def _days_ago(days: int) -> date:
    return TODAY - timedelta(days=days)


async def _build(*, user: str = "ana@example.com") -> PortfolioBuilder:
    """An empty account of the logged-in user."""
    async with TestSessionLocal() as db:
        return await PortfolioBuilder.create(db, user, TODAY)


async def _get(client: AsyncClient, path: str, **params: str) -> Any:
    response = await client.get(path, params=params)
    assert response.status_code == 200, response.text
    return response.json()


# ── Overview ──────────────────────────────────────────────────────────────────


async def test_existing_mixed_currencies_are_not_summed(
    user_client: AsyncClient,
) -> None:
    book = await _build()
    other = await book.another_account()
    await book.nav(TODAY, 1120)
    await other.nav(TODAY, 1120)
    async with TestSessionLocal() as db:
        first, second = (await db.scalars(select(InvestmentAccount))).all()
        second.base_currency = "USD"
        await db.commit()
        dashboard = await DashboardService(db).get_dashboard(first.user_id, "EUR")
        assert dashboard.investments is None
        assert dashboard.net_worth == dashboard.total_balance
    for path in ("/overview", "/portfolio", "/activity"):
        assert (await user_client.get(path)).status_code == 409


async def test_overview_gain_excludes_deposits(user_client: AsyncClient) -> None:
    book = await _build()
    await book.nav(_days_ago(2), 1000)
    await book.nav(_days_ago(1), 1110, cash=300)
    await book.nav(TODAY, 1120, cash=300)
    await book.cash(_days_ago(1), "deposit_withdrawal", 100)

    body = await _get(user_client, "/overview")

    assert body["report_date"] == "2026-12-25"
    assert body["base_currency"] == "EUR"
    assert body["nav"] == "1120.00"
    assert body["cash"] == "300.00"
    assert body["period_gain"] == "20.00"
    assert body["net_contributions"] == "1100.00"
    # 1110/1100, then 1120/1110
    assert body["period_twr"] == pytest.approx(1120 / 1100 - 1)
    assert body["day_change"] == "10.00"
    assert body["day_change_pct"] == pytest.approx(10 / 1110)
    assert body["series"] == [
        {"day": "2026-12-23", "value": "1000.00", "contributed": "1000.00"},
        {"day": "2026-12-24", "value": "1110.00", "contributed": "1100.00"},
        {"day": "2026-12-25", "value": "1120.00", "contributed": "1100.00"},
    ]


async def test_asset_transfer_counts_as_a_contribution(
    user_client: AsyncClient,
) -> None:
    book = await _build()
    await book.nav(_days_ago(1), 1000)
    await book.nav(TODAY, 1500)
    await book.cash(TODAY, "asset_transfer", 500)

    assert (await _get(user_client, "/overview"))["period_gain"] == "0.00"


async def test_flows_are_converted_to_the_base_currency(
    user_client: AsyncClient,
) -> None:
    book = await _build()
    await book.nav(_days_ago(1), 1000)
    await book.nav(TODAY, 1092)
    await book.cash(TODAY, "deposit_withdrawal", 100, currency="USD", fx="0.92")

    assert (await _get(user_client, "/overview"))["period_gain"] == "0.00"


@pytest.mark.parametrize(
    ("period", "first_day"),
    [
        ("1m", date(2026, 11, 25)),
        ("3m", date(2026, 9, 25)),
        ("ytd", date(2025, 12, 31)),
        ("1y", date(2025, 12, 25)),
        ("all", date(2025, 6, 2)),
    ],
)
async def test_period_starts_at_last_value_before_it(
    user_client: AsyncClient, period: str, first_day: date
) -> None:
    book = await _build()
    for day in (
        date(2025, 6, 2),
        date(2025, 12, 25),
        date(2025, 12, 31),
        date(2026, 1, 2),
        date(2026, 9, 25),
        date(2026, 11, 25),
        date(2026, 11, 26),
        TODAY,
    ):
        await book.nav(day, 1000)

    for path in ("/overview", "/performance"):
        series = (await _get(user_client, path, period=period))["series"]
        assert series[0]["day"] == first_day.isoformat()
        assert series[-1]["day"] == TODAY.isoformat()


async def test_period_boundary_without_value_uses_the_previous_one(
    user_client: AsyncClient,
) -> None:
    book = await _build()
    # A month ago there was no value: neither on the 25th nor on the 24th.
    for day in (date(2026, 11, 20), date(2026, 11, 23), date(2026, 11, 26), TODAY):
        await book.nav(day, 1000)

    series = (await _get(user_client, "/overview", period="1m"))["series"]
    assert [p["day"] for p in series] == ["2026-11-23", "2026-11-26", "2026-12-25"]


async def test_unknown_period_is_422(investor: AsyncClient) -> None:
    assert (await investor.get("/overview", params={"period": "5y"})).status_code == 422


async def test_money_is_rounded_to_cents(user_client: AsyncClient) -> None:
    book = await _build()
    await book.nav(TODAY, 1000)
    await book.position("AAPL", value="100.005678", cost="90.001", pnl="10.004678")

    [position] = await _get(user_client, "/positions")
    assert position["value_base"] == "100.01"
    assert position["unrealized_pnl_base"] == "10.00"
    assert (await _get(user_client, "/overview"))["unrealized_pnl"] == "10.00"


async def test_single_value_has_no_changes(user_client: AsyncClient) -> None:
    book = await _build()
    await book.nav(TODAY, 1000)

    body = await _get(user_client, "/overview")
    assert body["nav"] == "1000.00"
    for field in ("day_change", "day_change_pct", "period_gain", "period_twr"):
        assert body[field] is None


# ── Positions ─────────────────────────────────────────────────────────────────


async def test_position_in_another_currency(user_client: AsyncClient) -> None:
    book = await _build()
    await book.nav(TODAY, 1000, cash=540)
    await book.position(
        "AAPL", value=500, cost=400, pnl=100, quantity=2, currency="USD", fx="0.92"
    )
    # A past sale and its dividend count at the rate of their own day.
    await book.trade(_days_ago(30), "AAPL", realized=10, currency="USD", fx="0.90")
    await book.cash(
        _days_ago(20), "dividend", 5, symbol="AAPL", currency="USD", fx="0.80"
    )
    await book.cash(
        _days_ago(20), "withholding_tax", -1, symbol="AAPL", currency="USD", fx="0.80"
    )

    [position] = await _get(user_client, "/positions")

    assert position["symbol"] == "AAPL"
    assert Decimal(position["quantity"]) == 2
    assert position["value_base"] == "460.00"
    assert position["cost_base"] == "368.00"
    assert position["unrealized_pnl_base"] == "92.00"
    assert position["unrealized_pnl_pct"] == pytest.approx(0.25)
    assert position["realized_pnl_base"] == "9.00"
    assert position["dividends_base"] == "3.20"
    assert position["total_return_base"] == "104.20"
    assert position["weight"] == pytest.approx(0.46)


async def test_positions_only_use_the_latest_date(user_client: AsyncClient) -> None:
    book = await _build()
    await book.nav(TODAY, 1000)
    # End of the previous window of the history.
    await book.position("OLD", value=500, day=_days_ago(365))
    await book.position("AAPL", value=300)
    await book.position("MSFT", value=700)

    positions = await _get(user_client, "/positions")
    assert [p["symbol"] for p in positions] == ["MSFT", "AAPL"]


async def test_sold_position_is_not_listed_but_its_gain_counts(
    user_client: AsyncClient,
) -> None:
    book = await _build()
    await book.nav(_days_ago(1), 1000)
    await book.nav(TODAY, 1050, cash=1050)
    await book.position("AAPL", value=500, day=_days_ago(365))
    await book.trade(TODAY, "AAPL", realized=50)

    assert await _get(user_client, "/positions") == []
    assert (await _get(user_client, "/overview"))["period_gain"] == "50.00"


# ── Allocation ────────────────────────────────────────────────────────────────


def _weights(slices: Sequence[dict[str, Any]]) -> dict[str, float]:
    return {s["key"]: round(s["weight"], 6) for s in slices}


async def test_allocation_by_asset_currency_and_country(
    user_client: AsyncClient,
) -> None:
    book = await _build()
    await book.nav(TODAY, 1000, cash=100)
    await book.position("AAPL", value=250, currency="USD", fx=2, country="US")
    await book.position("SAN", value=100, country="ES")
    await book.position("VWCE", value=300, sub_category="ETF", country="IE")

    body = await _get(user_client, "/allocation")

    assert _weights(body["by_asset"]) == {"STK": 0.6, "ETF": 0.3, "CASH": 0.1}
    assert _weights(body["by_currency"]) == {"USD": 0.5, "EUR": 0.4, "CASH": 0.1}
    assert _weights(body["by_country"]) == {
        "US": 0.5,
        "FUNDS": 0.3,
        "ES": 0.1,
        "CASH": 0.1,
    }
    assert body["by_asset"][0] == {
        "key": "STK",
        "label": "Acciones",
        "value": "600.00",
        "weight": pytest.approx(0.6),
    }
    assert body["borrowed_cash"] == "0.00"


async def test_etfs_are_not_assigned_to_a_country(user_client: AsyncClient) -> None:
    book = await _build()
    await book.nav(TODAY, 1000)
    await book.position("VWCE", value=600, sub_category="ETF", country="IE")
    await book.position("FND", value=400, asset_class="FUND", country="LU")

    [only] = (await _get(user_client, "/allocation"))["by_country"]
    assert only["label"] == "ETFs y fondos (sin desglose)"
    assert only["weight"] == pytest.approx(1)


async def test_negative_cash_is_reported_as_debt(user_client: AsyncClient) -> None:
    book = await _build()
    await book.nav(TODAY, 800, cash=-200)
    await book.position("AAPL", value=600)
    await book.position("MSFT", value=400)

    body = await _get(user_client, "/allocation")

    assert body["borrowed_cash"] == "200.00"
    for name in ("by_asset", "by_currency", "by_country"):
        weights = [s["weight"] for s in body[name]]
        assert min(weights) > 0
        assert sum(weights) == pytest.approx(1)


async def test_short_position_does_not_make_negative_slices(
    user_client: AsyncClient,
) -> None:
    book = await _build()
    await book.nav(TODAY, 900, cash=200)
    await book.position("AAPL", value=800)
    await book.position("TSLA", value=-100, quantity=-1)

    body = await _get(user_client, "/allocation")
    assert _weights(body["by_asset"]) == {"STK": 0.8, "CASH": 0.2}


async def test_concentration_ignores_cash(user_client: AsyncClient) -> None:
    book = await _build()
    await book.nav(TODAY, 1000, cash=500)
    await book.position("AAPL", value=250)
    await book.position("MSFT", value=250)

    concentration = (await _get(user_client, "/allocation"))["concentration"]
    # Two equal positions are two, however much cash there is beside them.
    assert concentration["effective_positions"] == pytest.approx(2)
    # But the largest weigh what the positions table says.
    assert concentration["top5"] == pytest.approx(0.5)


async def test_only_cash_has_no_concentration(user_client: AsyncClient) -> None:
    book = await _build()
    await book.nav(TODAY, 1000, cash=1000)

    body = await _get(user_client, "/allocation")
    assert body["concentration"] is None
    assert _weights(body["by_asset"]) == {"CASH": 1}


# ── Performance ───────────────────────────────────────────────────────────────


async def test_performance_of_a_small_portfolio(user_client: AsyncClient) -> None:
    book = await _build()
    for days, value in ((4, 1000), (3, 1100), (2, 990), (1, 1210), (0, 1089)):
        await book.nav(_days_ago(days), value)

    body = await _get(user_client, "/performance")

    assert (body["period_from"], body["period_to"]) == ("2026-12-21", "2026-12-25")
    assert body["twr"] == pytest.approx(0.089)
    assert body["risk_free_rate"] == 0.02
    assert body["max_drawdown"]["depth"] == pytest.approx(-0.1)
    assert body["best_day"]["day"] == "2026-12-24"
    assert body["best_day"]["value"] == pytest.approx(1210 / 990 - 1)
    assert body["worst_day"]["value"] == pytest.approx(-0.1)
    assert body["positive_months_pct"] == 1
    assert body["monthly"] == [
        {"year": 2026, "month": 12, "value": pytest.approx(0.089)}
    ]
    assert body["benchmark"] is None
    assert [p["portfolio"] for p in body["series"]] == [
        pytest.approx(v) for v in (100, 110, 99, 121, 108.9)
    ]
    assert [p["drawdown"] for p in body["series"]] == [
        pytest.approx(v) for v in (0, 0, -0.1, 0, -0.1)
    ]


async def test_new_account_has_no_risk_metrics(user_client: AsyncClient) -> None:
    book = await _build()
    for days in range(20):
        await book.nav(_days_ago(days), 1000 + days % 3)

    body = await _get(user_client, "/performance")

    assert body["twr"] is not None
    for field in (
        "volatility",
        "sharpe",
        "sortino",
        "calmar",
        "value_at_risk_95",
        "twr_annualised",
        "mwr_annualised",
    ):
        assert body[field] is None


async def test_a_whole_year_is_annualised(investor: AsyncClient) -> None:
    body = await _get(investor, "/performance", period="1y")

    assert body["twr_annualised"] == pytest.approx(body["twr"])
    assert body["mwr_annualised"] == pytest.approx(body["mwr"])
    for field in ("volatility", "sharpe", "sortino", "value_at_risk_95"):
        assert body[field] is not None
    assert body["calmar"] == pytest.approx(
        body["twr_annualised"] / -body["max_drawdown"]["depth"]
    )


async def test_broker_check_scales_the_reported_percentage(
    user_client: AsyncClient,
) -> None:
    book = await _build()
    await book.nav(_days_ago(3), 500)  # before the reported dates
    await book.nav(_days_ago(2), 1000)
    await book.nav(_days_ago(1), 1010)
    await book.nav(TODAY, 1019)
    await book.report_twr("1.9", _days_ago(1), TODAY)

    check = (await _get(user_client, "/performance"))["broker_check"]

    assert check["period_from"] == _days_ago(1).isoformat()
    assert check["period_to"] == TODAY.isoformat()
    assert check["computed"] == pytest.approx(0.019)
    assert check["reported"] == pytest.approx(0.019)
    assert check["difference"] == pytest.approx(0, abs=1e-9)
    assert check["matches"] is True


@pytest.mark.parametrize(("reported", "matches"), [("1.99", True), ("2.01", False)])
async def test_broker_check_allows_a_tenth_of_a_point(
    user_client: AsyncClient, reported: str, matches: bool
) -> None:
    book = await _build()
    await book.nav(_days_ago(1), 1000)
    await book.nav(TODAY, 1019)
    await book.report_twr(reported, TODAY, TODAY)

    check = (await _get(user_client, "/performance"))["broker_check"]
    assert check["matches"] is matches


async def test_demo_account_matches_its_own_report(investor: AsyncClient) -> None:
    for period in ("1m", "all"):
        check = (await _get(investor, "/performance", period=period))["broker_check"]
        assert check["matches"] is True


# ── Accounts and users ────────────────────────────────────────────────────────


async def test_two_accounts_are_added_together(user_client: AsyncClient) -> None:
    first = await _build()
    second = await first.another_account()
    for book in (first, second):
        await book.nav(_days_ago(1), 1000)
        await book.nav(TODAY, 1100, cash=100)
        await book.position("AAPL", value=500, cost=400, pnl=100, quantity=2)
        await book.report_twr("10", TODAY, TODAY)

    overview = await _get(user_client, "/overview")
    assert (overview["nav"], overview["period_gain"]) == ("2200.00", "200.00")
    [position] = await _get(user_client, "/positions")
    assert position["value_base"] == "1000.00"
    assert Decimal(position["quantity"]) == 4
    assert (await _get(user_client, "/performance"))["broker_check"] is None


PATHS = ("/overview", "/performance", "/positions", "/allocation")


@pytest.mark.parametrize("path", PATHS)
async def test_connected_without_data_returns_404_with_message(
    user_client: AsyncClient, path: str
) -> None:
    response = await user_client.get(path)
    assert response.status_code == 404
    assert "conectada" in response.json()["detail"]

    async with TestSessionLocal() as db:
        user = (await db.scalars(select(User))).one()
        await add_connection(db, user)
        await db.commit()
    response = await user_client.get(path)
    assert response.status_code == 404
    assert "Todavía no hay datos" in response.json()["detail"]


@pytest.mark.parametrize("path", PATHS)
async def test_users_cannot_see_each_other(investor: AsyncClient, path: str) -> None:
    async with TestSessionLocal() as db:
        other = await add_user(db, "luis@example.com")
        await db.commit()
    mine = await _get(investor, path)

    headers = await auth_headers(other.id)
    assert (await investor.get(path, headers=headers)).status_code == 404

    book = await _build(user="luis@example.com")
    await book.nav(TODAY, 7, cash=7)
    theirs = await investor.get(path, headers=headers)
    assert theirs.status_code == 200
    assert theirs.json() != mine
    assert await _get(investor, path) == mine
