"""Tests for the benchmark: download, storage, conversion and comparison."""

import logging
import uuid
from collections.abc import Iterator
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

import httpx
import pytest
from httpx import AsyncClient
from sqlalchemy import select

from app.config import settings
from app.investments.benchmark import (
    BenchmarkProvider,
    TiingoProvider,
    build_benchmark_provider,
    load_benchmark,
    refresh_benchmark,
)
from app.investments.demo import DemoBenchmarkProvider
from app.investments.models import BenchmarkPrice, BrokerConnection
from app.investments.router import get_benchmark_provider
from app.main import app
from tests.conftest import TestSessionLocal
from tests.investments.conftest import ScriptedFlex, auth_headers
from tests.investments.factories import TEST_TOKEN, PortfolioBuilder, add_user

TODAY = date(2026, 12, 25)
SYMBOL = "URTH"
TIINGO_TOKEN = "tiingo-secret-token"  # noqa: S105

Prices = list[tuple[date, Decimal]]


def _days_ago(days: int) -> date:
    return TODAY - timedelta(days=days)


class FakeProvider:
    """Answers with fixed prices and records what was asked."""

    currency = "USD"

    def __init__(self, prices: dict[date, int] | None = None) -> None:
        self.prices = prices or {}
        self.error: Exception | None = None
        self.requested: list[tuple[str, date, date]] = []

    async def fetch(self, symbol: str, start: date, end: date) -> Prices:
        self.requested.append((symbol, start, end))
        if self.error:
            raise self.error
        return [(day, Decimal(price)) for day, price in self.prices.items()]

    async def close(self) -> None:
        return None


async def _store(provider: BenchmarkProvider, start: date = _days_ago(30)) -> None:
    async with TestSessionLocal() as db:
        await refresh_benchmark(db, provider, SYMBOL, start, TODAY)
        await db.commit()


async def _stored() -> dict[date, Decimal]:
    async with TestSessionLocal() as db:
        rows = await db.scalars(
            select(BenchmarkPrice).order_by(BenchmarkPrice.price_date)
        )
        return {row.price_date: row.close for row in rows}


# ── Tiingo ────────────────────────────────────────────────────────────────────


def _tiingo(answer: httpx.Response, requests: list[httpx.Request]) -> TiingoProvider:
    def handle(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return answer

    return TiingoProvider(TIINGO_TOKEN, transport=httpx.MockTransport(handle))


async def test_tiingo_request() -> None:
    requests: list[httpx.Request] = []
    answer = httpx.Response(
        200,
        json=[
            {"date": "2026-12-23T00:00:00.000Z", "close": 200.0, "adjClose": 190.12},
            {"date": "2026-12-24T00:00:00.000Z", "close": 201.0, "adjClose": 191},
        ],
    )
    provider = _tiingo(answer, requests)

    prices = await provider.fetch(SYMBOL, date(2021, 12, 26), date(2026, 12, 25))
    await provider.close()

    assert provider.currency == "USD"
    # Exact decimals: going through float would give 190.1200000000000045…
    assert prices == [
        (date(2026, 12, 23), Decimal("190.12")),
        (date(2026, 12, 24), Decimal(191)),
    ]
    [request] = requests
    assert request.url.path == "/tiingo/daily/URTH/prices"
    assert dict(request.url.params) == {
        "startDate": "2021-12-26",
        "endDate": "2026-12-25",
    }
    assert request.headers["Authorization"] == f"Token {TIINGO_TOKEN}"
    assert request.headers["User-Agent"] == "Wallo/1.0"
    assert TIINGO_TOKEN not in str(request.url)


async def test_tiingo_error_is_raised_without_the_token() -> None:
    provider = _tiingo(httpx.Response(401, json={"detail": "Invalid token."}), [])

    with pytest.raises(httpx.HTTPStatusError) as error:
        await provider.fetch(SYMBOL, _days_ago(5), TODAY)

    assert TIINGO_TOKEN not in str(error.value)


@pytest.mark.parametrize(
    ("environment", "token", "expected"),
    [
        ("sandbox", "", DemoBenchmarkProvider),
        ("production", TIINGO_TOKEN, TiingoProvider),
        ("production", "", type(None)),
    ],
)
async def test_provider_depends_on_the_settings(
    monkeypatch: pytest.MonkeyPatch, environment: str, token: str, expected: type
) -> None:
    monkeypatch.setattr(settings, "ibkr_flex_environment", environment)
    monkeypatch.setattr(settings, "tiingo_api_token", token)

    provider = build_benchmark_provider()

    assert type(provider) is expected
    if provider:
        await provider.close()


async def test_demo_prices_agree_between_downloads() -> None:
    provider = DemoBenchmarkProvider()

    long = dict(await provider.fetch(SYMBOL, date(2020, 1, 1), TODAY))
    short = dict(await provider.fetch(SYMBOL, _days_ago(30), TODAY))

    assert min(long) == date(2024, 1, 2)
    assert max(long) == TODAY
    assert short == {day: p for day, p in long.items() if day >= _days_ago(30)}
    assert all(price > 0 for price in long.values())


# ── Storage ───────────────────────────────────────────────────────────────────


async def test_refresh_replaces_the_whole_series() -> None:
    await _store(FakeProvider({_days_ago(3): 100, _days_ago(2): 101, _days_ago(1): 99}))
    # A dividend lowers every earlier adjusted close, and a day disappears.
    await _store(FakeProvider({_days_ago(3): 98, _days_ago(1): 97, TODAY: 99}))

    assert await _stored() == {_days_ago(3): 98, _days_ago(1): 97, TODAY: 99}


async def test_empty_answer_keeps_previous_prices() -> None:
    await _store(FakeProvider({TODAY: 100}))
    await _store(FakeProvider())

    assert await _stored() == {TODAY: 100}


async def test_refresh_never_shortens_the_history_of_other_users() -> None:
    await _store(FakeProvider({_days_ago(900): 80, TODAY: 100}), start=_days_ago(900))
    provider = FakeProvider({_days_ago(900): 80, TODAY: 100})

    await _store(provider, start=_days_ago(30))

    assert provider.requested == [(SYMBOL, _days_ago(900), TODAY)]


# ── Conversion ────────────────────────────────────────────────────────────────


async def _load(
    user_id: uuid.UUID, start: date, base_currency: str = "EUR"
) -> dict[date, Decimal]:
    async with TestSessionLocal() as db:
        return await load_benchmark(db, user_id, SYMBOL, base_currency, start, TODAY)


async def test_prices_are_converted_to_base_currency() -> None:
    async with TestSessionLocal() as db:
        user = await add_user(db)
        await db.commit()
        book = await PortfolioBuilder.create(db, user.email, TODAY)
    await book.fx(_days_ago(3), "USD", "0.90")
    await book.fx(_days_ago(1), "USD", "0.80")
    await _store(
        FakeProvider({_days_ago(3): 100, _days_ago(2): 110, _days_ago(1): 120})
    )

    # Two days ago there was no rate: the one of the day before is used.
    assert await _load(user.id, _days_ago(3)) == {
        _days_ago(3): 90,
        _days_ago(2): 99,
        _days_ago(1): 96,
    }
    assert (await _load(user.id, _days_ago(3), "USD"))[_days_ago(2)] == 110


async def test_prices_without_any_rate_are_left_out() -> None:
    async with TestSessionLocal() as db:
        user = await add_user(db)
        await db.commit()
    await _store(FakeProvider({TODAY: 100}))

    assert await _load(user.id, TODAY) == {}


# ── Sync ──────────────────────────────────────────────────────────────────────


@pytest.fixture
def provider(flex: ScriptedFlex) -> Iterator[FakeProvider]:
    fake = FakeProvider()
    app.dependency_overrides[get_benchmark_provider] = lambda: fake
    yield fake
    del app.dependency_overrides[get_benchmark_provider]


async def _connect(client: AsyncClient) -> None:
    response = await client.post(
        "/connection", json={"token": TEST_TOKEN, "query_id": "42"}
    )
    assert response.status_code == 201, response.text


async def test_sync_downloads_the_benchmark(
    provider: FakeProvider, user_client: AsyncClient
) -> None:
    provider.prices = {TODAY: 100}

    await _connect(user_client)

    [(symbol, start, end)] = provider.requested
    assert symbol == SYMBOL
    # Older than any value Wallo will load.
    assert start < date(2021, 12, 26)
    assert end == TODAY
    assert await _stored() == {TODAY: 100}

    await user_client.post("/sync")
    assert len(provider.requested) == 2


async def test_benchmark_failure_does_not_break_the_sync(
    provider: FakeProvider, user_client: AsyncClient, caplog: pytest.LogCaptureFixture
) -> None:
    provider.error = httpx.ConnectError(f"boom {TIINGO_TOKEN}")

    with caplog.at_level(logging.DEBUG):
        await _connect(user_client)

    async with TestSessionLocal() as db:
        connection = (await db.scalars(select(BrokerConnection))).one()
    assert connection.sync_status == "idle"
    assert connection.status == "active"
    assert connection.last_error_message is None
    assert connection.last_report_date == TODAY
    assert connection.history_complete
    assert "ConnectError" in caplog.text
    assert TIINGO_TOKEN not in caplog.text


# ── Comparison ────────────────────────────────────────────────────────────────


async def _performance(client: AsyncClient, **params: str) -> Any:
    response = await client.get("/performance", params=params)
    assert response.status_code == 200, response.text
    return response.json()


async def _small_book(client: AsyncClient) -> PortfolioBuilder:
    """1,000 four days ago; 500 more two days later; 1,620 today."""
    async with TestSessionLocal() as db:
        book = await PortfolioBuilder.create(db, "ana@example.com", TODAY)
    await book.nav(_days_ago(4), 1000)
    await book.nav(_days_ago(2), 1600)
    await book.nav(TODAY, 1620)
    await book.cash(_days_ago(2), "deposit_withdrawal", 500)
    await book.fx(_days_ago(4), "USD", "0.50")
    return book


async def test_performance_without_token_omits_benchmark(investor: AsyncClient) -> None:
    body = await _performance(investor)

    assert body["benchmark"] is None
    assert all(point["benchmark"] is None for point in body["series"])


async def test_performance_with_benchmark(user_client: AsyncClient) -> None:
    await _small_book(user_client)
    # Nothing on the first day of the portfolio: the previous price is used.
    await _store(
        FakeProvider({_days_ago(5): 200, _days_ago(2): 220, _days_ago(1): 231})
    )

    body = await _performance(user_client)

    benchmark = body["benchmark"]
    assert benchmark["symbol"] == SYMBOL
    assert benchmark["name"] == "MSCI World"
    assert benchmark["twr"] == pytest.approx(231 / 200 - 1)
    assert benchmark["difference"] == pytest.approx(body["twr"] - benchmark["twr"])
    # 1,000 at 100 EUR and 500 at 110 EUR, now at 115.50 EUR.
    assert benchmark["equivalent_value"] == "1680.00"
    # Three days are too few for these.
    for metric in ("beta", "alpha", "correlation", "tracking_error"):
        assert benchmark[metric] is None
    assert [p["benchmark"] for p in body["series"]] == [
        pytest.approx(v) for v in (100, 110, 115.5)
    ]


@pytest.mark.parametrize(
    "prices",
    [
        # Starts after the portfolio.
        {_days_ago(3): 200, TODAY: 210},
        # Not downloaded for weeks.
        {_days_ago(20): 200, _days_ago(12): 210},
    ],
)
async def test_benchmark_that_does_not_cover_the_period_is_omitted(
    user_client: AsyncClient, prices: dict[date, int]
) -> None:
    await _small_book(user_client)
    await _store(FakeProvider(prices))

    body = await _performance(user_client)

    assert body["benchmark"] is None
    assert all(point["benchmark"] is None for point in body["series"])


async def test_risk_is_measured_between_days_that_both_have(
    user_client: AsyncClient,
) -> None:
    """The portfolio copies the benchmark, which has no price one day in five."""
    async with TestSessionLocal() as db:
        book = await PortfolioBuilder.create(db, "ana@example.com", TODAY)
    await book.fx(_days_ago(90), "USD", 1)
    prices = {}
    for n in range(91):
        price = 1000 + (-1) ** n * (10 + n)
        await book.nav(_days_ago(90 - n), price)
        if n % 5 != 2:
            prices[_days_ago(90 - n)] = price
    await _store(FakeProvider(prices))

    benchmark = (await _performance(user_client))["benchmark"]

    assert benchmark["beta"] == pytest.approx(1)
    assert benchmark["correlation"] == pytest.approx(1)
    assert benchmark["alpha"] == pytest.approx(0, abs=1e-9)
    assert benchmark["tracking_error"] == pytest.approx(0, abs=1e-9)


async def test_demo_is_compared_with_its_benchmark(
    provider: FakeProvider, user_client: AsyncClient
) -> None:
    app.dependency_overrides[get_benchmark_provider] = DemoBenchmarkProvider
    await _connect(user_client)

    for period in ("1m", "1y", "all"):
        body = await _performance(user_client, period=period)
        benchmark = body["benchmark"]
        assert benchmark["difference"] == pytest.approx(body["twr"] - benchmark["twr"])
        assert Decimal(benchmark["equivalent_value"]) > 0
    # A portfolio of world ETFs and large companies follows the world.
    assert 0.5 < benchmark["correlation"] < 1
    assert 0.5 < benchmark["beta"] < 1.5


async def test_users_do_not_share_rates(investor: AsyncClient) -> None:
    async with TestSessionLocal() as db:
        other = await add_user(db, "luis@example.com")
        await db.commit()
        book = await PortfolioBuilder.create(db, "luis@example.com", TODAY)
    await book.nav(_days_ago(1), 100)
    await book.nav(TODAY, 100)
    await _store(FakeProvider({_days_ago(1): 100, TODAY: 101}))

    # Luis has no dollar rate, and Ana's is not used instead.
    headers = await auth_headers(other.id)
    response = await investor.get("/performance", headers=headers)
    assert response.json()["benchmark"] is None
