"""Tests for the income, costs and activity endpoints."""

from datetime import date, timedelta
from decimal import Decimal
from typing import Any

import pytest
from httpx import AsyncClient

from tests.conftest import TestSessionLocal
from tests.investments.conftest import auth_headers
from tests.investments.factories import PortfolioBuilder, add_user

TODAY = date(2026, 12, 25)


def _days_ago(days: int) -> date:
    return TODAY - timedelta(days=days)


async def _build() -> PortfolioBuilder:
    """The logged-in user's account, worth 1,000 today."""
    async with TestSessionLocal() as db:
        book = await PortfolioBuilder.create(db, "ana@example.com", TODAY)
    await book.nav(TODAY, 1000)
    return book


async def _get(client: AsyncClient, path: str, **params: int) -> Any:
    response = await client.get(path, params=params)
    assert response.status_code == 200, response.text
    return response.json()


# ── Income ────────────────────────────────────────────────────────────────────


async def test_dividends_are_converted_at_their_own_rate(
    user_client: AsyncClient,
) -> None:
    book = await _build()
    usd = {"symbol": "KO", "currency": "USD", "country": "US"}
    await book.cash(_days_ago(200), "dividend", 100, fx="0.90", **usd)
    await book.cash(_days_ago(200), "withholding_tax", -15, fx="0.90", **usd)
    await book.cash(_days_ago(10), "dividend", 100, fx="0.80", **usd)

    body = await _get(user_client, "/income")

    assert body["gross_12m"] == "170.00"
    assert body["withheld_12m"] == "13.50"
    assert body["net_12m"] == "156.50"
    assert body["by_instrument"] == [
        {
            "conid": "KO",
            "symbol": "KO",
            "gross": "170.00",
            "withheld": "13.50",
            "net": "156.50",
        }
    ]
    [country] = body["withholding_by_country"]
    assert (country["country"], country["gross"], country["withheld"]) == (
        "US",
        "170.00",
        "13.50",
    )
    assert country["rate"] == pytest.approx(13.5 / 170)


async def test_twelve_months_are_compared_with_the_previous_ones(
    user_client: AsyncClient,
) -> None:
    book = await _build()
    await book.cash(_days_ago(364), "dividend", 5, symbol="KO")
    await book.cash(_days_ago(365), "dividend", 20, symbol="KO")
    await book.cash(_days_ago(729), "dividend", 10, symbol="KO")
    await book.cash(_days_ago(730), "dividend", 40, symbol="KO")

    body = await _get(user_client, "/income")

    assert body["gross_12m"] == "5.00"
    assert body["previous_gross_12m"] == "30.00"


async def test_payment_in_lieu_counts_as_dividend(user_client: AsyncClient) -> None:
    book = await _build()
    await book.cash(TODAY, "payment_in_lieu", 12, symbol="KO")

    assert (await _get(user_client, "/income"))["gross_12m"] == "12.00"


async def test_withholding_refund_reduces_the_total(user_client: AsyncClient) -> None:
    book = await _build()
    await book.cash(_days_ago(40), "dividend", 100, symbol="KO")
    await book.cash(_days_ago(40), "withholding_tax", -30, symbol="KO")
    await book.cash(_days_ago(5), "withholding_tax", 15, symbol="KO")

    body = await _get(user_client, "/income")

    assert body["withheld_12m"] == "15.00"
    assert body["net_12m"] == "85.00"


async def test_withholding_on_interest_is_not_a_dividend_tax(
    user_client: AsyncClient,
) -> None:
    book = await _build()
    await book.cash(TODAY, "dividend", 100, symbol="KO")
    await book.cash(TODAY, "withholding_tax", -7)

    assert (await _get(user_client, "/income"))["withheld_12m"] == "0.00"


async def test_months_without_dividends_are_zero(user_client: AsyncClient) -> None:
    book = await _build()
    await book.cash(date(2026, 3, 9), "dividend", 10, symbol="KO")
    await book.cash(date(2026, 3, 9), "withholding_tax", -2, symbol="KO")
    # The month before the first one shown.
    await book.cash(date(2024, 12, 31), "dividend", 99, symbol="KO")

    monthly = (await _get(user_client, "/income"))["monthly"]

    assert len(monthly) == 24
    assert monthly[0]["month"] == "2025-01-01"
    assert monthly[-1]["month"] == "2026-12-01"
    assert [m for m in monthly if m["gross"] != "0.00"] == [
        {"month": "2026-03-01", "gross": "10.00", "withheld": "2.00", "net": "8.00"}
    ]


async def test_yield_uses_the_positions(user_client: AsyncClient) -> None:
    book = await _build()
    await book.position("KO", value=500, cost=400, currency="USD", fx="0.80")
    await book.cash(TODAY, "dividend", 20, symbol="KO")

    body = await _get(user_client, "/income")

    assert body["yield_on_value"] == pytest.approx(20 / 400)
    assert body["yield_on_cost"] == pytest.approx(20 / 320)


async def test_yield_without_dividends_is_null(user_client: AsyncClient) -> None:
    book = await _build()
    await book.position("KO", value=500, cost=400)

    body = await _get(user_client, "/income")

    assert body["yield_on_value"] is None
    assert body["yield_on_cost"] is None


async def test_upcoming_dividends_are_sorted_by_date(user_client: AsyncClient) -> None:
    book = await _build()
    await book.accrual("KO", None, gross=1)
    await book.accrual("SAN", date(2027, 2, 1), gross=10)
    await book.accrual(
        "MSFT", date(2027, 1, 4), gross=10, tax="1.5", currency="USD", fx="0.80"
    )

    upcoming = (await _get(user_client, "/income"))["upcoming"]

    assert [u["symbol"] for u in upcoming] == ["MSFT", "SAN", "KO"]
    assert (upcoming[0]["gross"], upcoming[0]["tax"], upcoming[0]["net"]) == (
        "8.00",
        "1.20",
        "6.80",
    )


# ── Costs ─────────────────────────────────────────────────────────────────────


async def test_costs_are_positive_and_exclude_received_interest(
    user_client: AsyncClient,
) -> None:
    book = await _build()
    await book.trade(TODAY, "KO", commission=-2, taxes="-0.5")
    await book.cash(TODAY, "fee", -3)
    await book.cash(TODAY, "interest_paid", -4)
    await book.cash(TODAY, "interest_received", 7)
    # Neither of these is a cost.
    await book.cash(TODAY, "withholding_tax", -9, symbol="KO")
    await book.cash(TODAY, "deposit_withdrawal", -50)
    # More than a year old.
    await book.cash(_days_ago(365), "fee", -100)

    body = await _get(user_client, "/costs")

    expected = {
        "commissions": "2.00",
        "missing_commission_rates": 0,
        "taxes": "0.50",
        "fees": "3.00",
        "interest_paid": "4.00",
    }
    assert body.items() >= expected.items()
    assert body["total_12m"] == "9.50"
    assert body["interest_received"] == "7.00"
    assert len(body["monthly"]) == 24
    assert body["monthly"][-1] == {
        "month": "2026-12-01",
        "total": "9.50",
        **expected,
    }


async def test_commission_in_another_currency_is_converted(
    user_client: AsyncClient,
) -> None:
    book = await _build()
    # The rate of the 20th is still the last known one on the 24th.
    await book.fx(date(2026, 12, 20), "USD", "0.90")
    await book.fx(TODAY, "USD", "0.50")
    traded_on = date(2026, 12, 24)
    await book.trade(
        traded_on, "BP", commission=-10, commission_currency="USD", currency="GBP", fx=2
    )
    await book.trade(
        traded_on, "BP", commission=-1, commission_currency="EUR", currency="GBP", fx=2
    )
    await book.trade(traded_on, "BP", commission=-3, currency="GBP", fx=2)

    # 10 x 0.90, 1 x 1 and 3 x 2
    assert (await _get(user_client, "/costs"))["commissions"] == "16.00"


@pytest.mark.parametrize(("first_day", "expected"), [(29, 0.005), (28, None)])
async def test_cost_percentage_needs_30_days(
    user_client: AsyncClient, first_day: int, expected: float | None
) -> None:
    book = await _build()
    await book.nav(_days_ago(first_day), 3000)
    await book.cash(TODAY, "fee", -10)

    percentage = (await _get(user_client, "/costs"))["pct_of_average_value"]
    assert percentage == (expected and pytest.approx(expected))


async def test_costs_match_the_overview(investor: AsyncClient) -> None:
    costs = await _get(investor, "/costs")
    overview = await _get(investor, "/overview")

    assert costs["pct_of_average_value"] == overview["costs_12m_pct"] > 0
    parts = ("commissions", "taxes", "fees", "interest_paid")
    total = sum(Decimal(costs[part]) for part in parts)
    assert abs(total - Decimal(costs["total_12m"])) <= Decimal("0.02")


# ── Activity ──────────────────────────────────────────────────────────────────


async def test_activity_mixes_trades_and_cash_newest_first(
    user_client: AsyncClient,
) -> None:
    book = await _build()
    await book.cash(_days_ago(3), "deposit_withdrawal", 500)
    await book.trade(_days_ago(2), "KO", currency="USD", fx="0.90")
    await book.cash(
        _days_ago(1), "dividend", "10.5", symbol="KO", currency="USD", fx="0.80"
    )

    body = await _get(user_client, "/activity")

    assert (body["total"], body["page"], body["total_pages"]) == (3, 1, 1)
    dividend, trade, deposit = body["items"]
    assert dividend["kind"] == "dividend"
    assert dividend["day"] == "2026-12-24"
    assert dividend["quantity"] is None
    assert dividend["price"] is None
    assert Decimal(dividend["amount"]) == Decimal("10.5")
    assert dividend["currency"] == "USD"
    assert dividend["amount_base"] == "8.40"
    assert trade["kind"] == "sell"
    assert trade["symbol"] == "KO"
    assert Decimal(trade["quantity"]) == -1
    assert Decimal(trade["price"]) == 100
    assert trade["amount_base"] == "90.00"
    assert deposit["kind"] == "deposit_withdrawal"
    assert deposit["symbol"] is None


async def test_activity_pagination(user_client: AsyncClient) -> None:
    book = await _build()
    # Several on the same day: no row may repeat or go missing between pages.
    for amount in range(1, 6):
        await book.cash(TODAY, "deposit_withdrawal", amount)

    pages = [
        await _get(user_client, "/activity", page=page, page_size=2)
        for page in (1, 2, 3, 4)
    ]

    assert [len(p["items"]) for p in pages] == [2, 2, 1, 0]
    assert {p["total_pages"] for p in pages} == {3}
    amounts = [float(item["amount"]) for p in pages for item in p["items"]]
    assert sorted(amounts) == [1, 2, 3, 4, 5]


async def test_activity_page_size_defaults_to_20_and_allows_100(
    investor: AsyncClient,
) -> None:
    assert len((await _get(investor, "/activity"))["items"]) == 20
    assert len((await _get(investor, "/activity", page_size=100))["items"]) == 100
    too_many = await investor.get("/activity", params={"page_size": 101})
    assert too_many.status_code == 422


async def test_account_without_activity_has_an_empty_page(
    user_client: AsyncClient,
) -> None:
    await _build()

    body = await _get(user_client, "/activity")

    assert (body["items"], body["total"], body["total_pages"]) == ([], 0, 1)


# ── Access ────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("path", ["/income", "/costs", "/activity"])
async def test_users_cannot_see_each_other(investor: AsyncClient, path: str) -> None:
    async with TestSessionLocal() as db:
        other = await add_user(db, "luis@example.com")
        await db.commit()
    headers = await auth_headers(other.id)

    assert (await investor.get(path, headers=headers)).status_code == 404

    async with TestSessionLocal() as db:
        theirs = await PortfolioBuilder.create(db, "luis@example.com", TODAY)
    await theirs.nav(TODAY, 1000)
    body = (await investor.get(path, headers=headers)).json()
    empty = {"/income": "gross_12m", "/costs": "total_12m", "/activity": "total"}
    assert float(body[empty[path]]) == 0
