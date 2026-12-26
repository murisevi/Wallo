"""Each section reads only what it shows, and the combined ones match the others."""

import uuid

import pytest
from httpx import AsyncClient

from app.investments.portfolio import Need, load_book
from tests.conftest import TestSessionLocal, engine_test
from tests.dashboard.test_dashboard_queries import record_queries


async def test_combined_answers_match_the_separate_ones(investor: AsyncClient) -> None:
    async def get(path: str) -> object:
        response = await investor.get(path)
        assert response.status_code == 200, response.text
        return response.json()

    assert await get("/portfolio") == {
        "base_currency": "EUR",
        "positions": await get("/positions"),
        "allocation": await get("/allocation"),
    }
    assert await get("/cashflows") == {
        "base_currency": "EUR",
        "income": await get("/income"),
        "costs": await get("/costs"),
    }
    for path in ("/performance", "/activity"):
        assert (await get(path))["base_currency"] == "EUR"  # type: ignore[index]


TRADES, POSITIONS, ACCRUALS, RATES, BENCHMARK = (
    "investment_trades",
    "investment_positions",
    "investment_dividend_accruals",
    "investment_fx_rates",
    "benchmark_prices",
)


@pytest.mark.parametrize(
    ("path", "optional_tables"),
    [
        ("/overview", {TRADES, POSITIONS}),
        ("/performance", {BENCHMARK, RATES}),
        ("/portfolio", {TRADES, POSITIONS}),
        ("/cashflows", {TRADES, POSITIONS, ACCRUALS}),
        ("/insights", {TRADES, POSITIONS, ACCRUALS, BENCHMARK, RATES}),
    ],
)
async def test_tables_read_by_each_section(
    investor: AsyncClient, path: str, optional_tables: set[str]
) -> None:
    with record_queries(engine_test) as log:
        assert (await investor.get(path)).status_code == 200

    read = [
        " ".join(sql.split()).split(" FROM ")[1].split()[0] for sql in log.statements
    ]
    assert len(read) == len(set(read)), "the same table was read twice"
    optional = {TRADES, POSITIONS, ACCRUALS, RATES, BENCHMARK}
    # The accounts bring no commissions in another currency, so no rates either.
    assert set(read) & optional <= optional_tables
    assert set(read) & optional >= optional_tables - {RATES, BENCHMARK}


async def test_missing_parts_are_never_taken_for_an_empty_portfolio(
    investor: AsyncClient,
) -> None:
    connection = (await investor.get("/connection")).json()
    async with TestSessionLocal() as db:
        from app.investments.models import BrokerConnection

        stored = await db.get_one(BrokerConnection, uuid.UUID(connection["id"]))
        book = await load_book(db, stored.user_id, Need.NOTHING_ELSE)
    with pytest.raises(RuntimeError, match="without POSITIONS"):
        _ = book.positions
