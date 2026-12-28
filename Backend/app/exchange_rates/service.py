"""Convert amounts between currencies with the reference rates of the ECB.

Amounts are always stored in their own currency and converted when adding them up:
a movement with the rate of its day, and a balance with the latest one. Every sum of
amounts that may be in several currencies goes through ``converted`` or ``Rates``.

Without a rate the result is empty, never the amount as it was: taking 100 kroner for
100 euros is the mistake that this module prevents.
"""

import asyncio
import logging
import uuid
from collections.abc import Iterable
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

import httpx
from sqlalchemy import (
    ColumnElement,
    Date,
    Numeric,
    ScalarSelect,
    SQLColumnExpression,
    case,
    func,
    insert,
    literal,
    select,
)
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.banking.models import BankAccount, BankConnection
from app.config import settings
from app.exchange_rates.client import download_history, parse_history
from app.exchange_rates.models import ExchangeRate

logger = logging.getLogger(__name__)

# The ECB gives units of each currency per euro.
EURO = "EUR"

# Deterministic synthetic rates for isolated demo mode (zero external HTTP calls).
DEMO_RATES_PER_EURO: dict[str, Decimal] = {
    "USD": Decimal("1.0850"),
    "GBP": Decimal("0.8540"),
    "DKK": Decimal("7.4580"),
    "SEK": Decimal("11.3200"),
    "CHF": Decimal("0.9420"),
    "NOK": Decimal("11.6100"),
    "PLN": Decimal("4.2950"),
}

# It publishes at about 16:00 on working days.
REFRESH_EVERY = timedelta(hours=6)
RETRY_AFTER = timedelta(minutes=15)

_CENT = Decimal("0.01")
_MONEY = Numeric(12, 2)


# ── Download ──────────────────────────────────────────────────────────────────


async def seed_demo_rates(db: AsyncSession, days: int = 400) -> int:
    """Populate deterministic synthetic exchange rates locally without network I/O."""
    stored = await db.execute(
        select(ExchangeRate.currency, func.max(ExchangeRate.rate_date)).group_by(
            ExchangeRate.currency
        )
    )
    last_day = {currency: day for currency, day in stored}
    today = date.today()
    missing: list[dict[str, Any]] = []
    for offset in range(days, -1, -1):
        day = today - timedelta(days=offset)
        for currency, base_rate in DEMO_RATES_PER_EURO.items():
            if currency not in last_day or day > last_day[currency]:
                missing.append(
                    {"currency": currency, "rate_date": day, "rate": base_rate}
                )
    if missing:
        await db.execute(insert(ExchangeRate), missing)
        await db.commit()
        logger.info("Stored %d synthetic demo exchange rates", len(missing))
    return len(missing)


async def refresh_rates(
    db: AsyncSession, transport: httpx.AsyncBaseTransport | None = None
) -> int:
    """Store the rates that are missing and return how many there were. Commits.

    The file has the whole history, so days missed with the server off are recovered.
    In isolated demo mode, synthetic rates are stored locally with zero outbound HTTP.
    """
    if settings.wallo_isolated_demo or settings.exchange_rates_mode == "demo":
        return await seed_demo_rates(db)

    # Before using the session, so that no connection is held meanwhile.
    content = await download_history(transport)
    history = await asyncio.to_thread(parse_history, content)

    stored = await db.execute(
        select(ExchangeRate.currency, func.max(ExchangeRate.rate_date)).group_by(
            ExchangeRate.currency
        )
    )
    last_day = {currency: day for currency, day in stored}
    missing = [
        {"currency": currency, "rate_date": day, "rate": rate}
        for currency, day, rate in history
        if currency not in last_day or day > last_day[currency]
    ]
    if missing:
        await db.execute(insert(ExchangeRate), missing)
        await db.commit()
        logger.info("Stored %d exchange rates", len(missing))
    return len(missing)


async def run_rate_updates(session_factory: async_sessionmaker[AsyncSession]) -> None:
    """Runs as long as the server does. If it fails, the stored rates still apply."""
    while True:
        wait = REFRESH_EVERY
        try:
            async with session_factory() as db:
                await refresh_rates(db)
        except Exception as exc:
            # Type only: a database error can include its connection or its data.
            logger.warning(
                "Could not update the exchange rates: %s", type(exc).__name__
            )
            wait = RETRY_AFTER
        await asyncio.sleep(wait.total_seconds())


# ── Conversion ────────────────────────────────────────────────────────────────


def _rate_on(
    currency: SQLColumnExpression[str], day: SQLColumnExpression[date]
) -> ScalarSelect[Decimal]:
    """The rate of that day or, on weekends and holidays, of the last one before."""
    return (
        select(ExchangeRate.rate)
        .where(ExchangeRate.currency == currency, ExchangeRate.rate_date <= day)
        .order_by(ExchangeRate.rate_date.desc())
        .limit(1)
        .scalar_subquery()
    )


def converted(
    amount: SQLColumnExpression[Any],
    currency: SQLColumnExpression[str],
    day: SQLColumnExpression[date],
    to: str = EURO,
) -> ColumnElement[Any]:
    """SQL expression with the amount in the currency ``to``, or NULL without a rate.

    Rounded to cents row by row, so that a total is the sum of what the user sees.
    """
    result: ColumnElement[Any] = amount / _rate_on(currency, day)
    if to != EURO:
        target = _rate_on(literal(to), day)
        result = case((currency == EURO, amount * target), else_=result * target)
    return case((currency == to, amount), else_=func.round(result, 2, type_=_MONEY))


def converted_balance(to: str = EURO) -> ColumnElement[Any]:
    """``converted`` for the balance of a BankAccount, with the latest rate."""
    today = literal(date.today(), Date)
    return converted(BankAccount.balance_amount, BankAccount.currency, today, to)


class Rates:
    """Rates of some days, for amounts that are not converted in SQL."""

    def __init__(self, per_euro: dict[tuple[str, date], Decimal | None]) -> None:
        self._per_euro = per_euro

    def _on(self, currency: str, day: date) -> Decimal | None:
        return Decimal(1) if currency == EURO else self._per_euro[currency, day]

    def convert(
        self, amount: Decimal, currency: str, day: date, to: str = EURO
    ) -> Decimal | None:
        """Same as ``converted``. The currencies and the day must have been loaded."""
        if currency == to:
            return amount
        source, target = self._on(currency, day), self._on(to, day)
        if source is None or target is None:
            return None
        return (amount / source * target).quantize(_CENT, ROUND_HALF_UP)


async def load_rates(
    db: AsyncSession, currencies: Iterable[str], days: Iterable[date]
) -> Rates:
    """Load the rates of each currency on each day. With only euros, no query."""
    days = set(days)
    keys = [(c, day) for c in sorted(set(currencies) - {EURO}) for day in sorted(days)]
    if not keys:
        return Rates({})
    row = await db.execute(
        select(*(_rate_on(literal(currency), literal(day)) for currency, day in keys))
    )
    return Rates(dict(zip(keys, row.one(), strict=True)))


async def currencies_without_rate(db: AsyncSession, user_id: uuid.UUID) -> list[str]:
    """Currencies of the user's accounts that are left out of the totals."""
    currencies = await db.scalars(
        select(BankAccount.currency)
        .join(BankConnection, BankAccount.connection_id == BankConnection.id)
        .where(
            BankAccount.user_id == user_id,
            BankConnection.status != "disconnected",
            BankAccount.currency != EURO,
            ~select(ExchangeRate.id)
            .where(ExchangeRate.currency == BankAccount.currency)
            .exists(),
        )
        .distinct()
        .order_by(BankAccount.currency)
    )
    return list(currencies)
