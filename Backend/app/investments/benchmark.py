"""Benchmark the portfolio is compared with: a world ETF, from Tiingo.

Prices are adjusted for dividends, because the portfolio's return includes its own.
"""

import json
import logging
import uuid
from datetime import date, timedelta
from decimal import Decimal
from typing import Protocol

import httpx
from sqlalchemy import delete, func, insert, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.investments.demo import DemoBenchmarkProvider
from app.investments.fx import FxRates, load_fx_rates
from app.investments.models import BenchmarkPrice

logger = logging.getLogger(__name__)

TIINGO_URL = "https://api.tiingo.com"
TIMEOUT_SECONDS = 20.0

# Long enough for any run of holidays, short enough not to compare with old prices.
MAX_PRICE_AGE = timedelta(days=7)

_NAMES = {"URTH": "MSCI World"}


class BenchmarkProvider(Protocol):
    currency: str

    async def fetch(
        self, symbol: str, start: date, end: date
    ) -> list[tuple[date, Decimal]]: ...

    async def close(self) -> None: ...


class TiingoProvider:
    # Tiingo quotes securities listed in the United States.
    currency = "USD"

    def __init__(
        self, token: str, *, transport: httpx.AsyncBaseTransport | None = None
    ) -> None:
        self._http = httpx.AsyncClient(
            base_url=TIINGO_URL,
            # As a header, the token stays out of URLs, which end up in logs.
            headers={"Authorization": f"Token {token}", "User-Agent": "Wallo/1.0"},
            timeout=TIMEOUT_SECONDS,
            transport=transport,
        )

    async def fetch(
        self, symbol: str, start: date, end: date
    ) -> list[tuple[date, Decimal]]:
        response = await self._http.get(
            f"/tiingo/daily/{symbol}/prices",
            params={"startDate": start.isoformat(), "endDate": end.isoformat()},
        )
        response.raise_for_status()
        rows = json.loads(response.content, parse_float=Decimal)
        return [
            (date.fromisoformat(row["date"][:10]), Decimal(row["adjClose"]))
            for row in rows
        ]

    async def close(self) -> None:
        await self._http.aclose()


def build_benchmark_provider() -> BenchmarkProvider | None:
    """None if there is no token: the comparison is optional."""
    if settings.ibkr_flex_environment == "sandbox":
        return DemoBenchmarkProvider()
    if settings.tiingo_api_token:
        return TiingoProvider(settings.tiingo_api_token)
    return None


def benchmark_name(symbol: str) -> str:
    return _NAMES.get(symbol, symbol)


async def refresh_benchmark(
    db: AsyncSession, provider: BenchmarkProvider, symbol: str, start: date, end: date
) -> None:
    """Replace the whole series: each dividend changes every earlier price.

    Every user shares it, so it never starts later than before. The caller commits.
    """
    stored_from = await db.scalar(
        select(func.min(BenchmarkPrice.price_date)).where(
            BenchmarkPrice.symbol == symbol
        )
    )
    if stored_from:
        start = min(start, stored_from)
    prices = dict(await provider.fetch(symbol, start, end))
    if not prices:
        logger.warning("The benchmark has no prices for the requested dates")
        return
    await db.execute(delete(BenchmarkPrice).where(BenchmarkPrice.symbol == symbol))
    await db.execute(
        insert(BenchmarkPrice),
        [
            {
                "symbol": symbol,
                "price_date": day,
                "close": close,
                "currency": provider.currency,
            }
            for day, close in prices.items()
        ],
    )


async def load_benchmark(
    db: AsyncSession,
    user_id: uuid.UUID,
    symbol: str,
    base_currency: str,
    start: date,
    end: date,
    fx: FxRates | None = None,
) -> dict[date, Decimal]:
    """Prices in the user's base currency, at the last known rate of each day.

    The first ones are from some days before ``start``, which may be a holiday.
    ``fx`` avoids loading again the rates that the caller already has.
    """
    prices = (
        await db.execute(
            select(
                BenchmarkPrice.price_date, BenchmarkPrice.close, BenchmarkPrice.currency
            )
            .where(
                BenchmarkPrice.symbol == symbol,
                BenchmarkPrice.price_date.between(start - MAX_PRICE_AGE, end),
            )
            .order_by(BenchmarkPrice.price_date)
        )
    ).all()
    fx = fx or FxRates(base_currency)
    await load_fx_rates(db, user_id, fx, {currency for _, _, currency in prices})
    converted = {}
    initial_quote = max((day for day, _, _ in prices if day <= start), default=None)
    for day, close, currency in prices:
        rate = fx.last_known(currency, day)
        if rate is None and day == initial_quote:
            # IBKR's opening NAV can precede its first rate by one day. Value
            # only that opening balance, even if its quote predates a holiday.
            day = start
            rate = fx.last_known(currency, min(end, start + timedelta(days=1)))
        if rate is not None:
            converted[day] = close * rate
    return converted
