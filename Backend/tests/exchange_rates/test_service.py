"""Storing the rates and converting with them, in SQL and in Python."""

import asyncio
import os
import uuid
from collections.abc import AsyncGenerator
from datetime import date, timedelta
from decimal import Decimal
from unittest.mock import AsyncMock

import httpx
import pytest
from sqlalchemy import Date, Numeric, String, literal, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from app.auth.models import User
from app.banking.models import BankAccount, BankConnection
from app.exchange_rates import service
from app.exchange_rates.models import ExchangeRate
from app.exchange_rates.service import (
    converted,
    currencies_without_rate,
    load_rates,
    refresh_rates,
    run_rate_updates,
)
from tests.conftest import TestSessionLocal, engine_test
from tests.dashboard.test_dashboard_queries import record_queries
from tests.exchange_rates.test_client import zipped

FRIDAY = date(2026, 12, 18)
SUNDAY = date(2026, 12, 20)
MONDAY = date(2026, 12, 21)

RATES = [
    ("DKK", FRIDAY, "7.4756"),
    ("DKK", MONDAY, "7.5000"),
    ("USD", FRIDAY, "1.0704"),
]

# (amount, currency, day, to, expected)
CASES = [
    ("-100.00", "DKK", FRIDAY, "EUR", "-13.38"),
    ("-100.00", "DKK", SUNDAY, "EUR", "-13.38"),  # The rate of Friday
    ("-100.00", "DKK", MONDAY, "EUR", "-13.33"),
    ("-100.00", "DKK", MONDAY + timedelta(days=400), "EUR", "-13.33"),
    ("0.00", "DKK", FRIDAY, "EUR", "0.00"),
    ("-42.50", "EUR", FRIDAY, "EUR", "-42.50"),
    ("100.00", "EUR", FRIDAY, "DKK", "747.56"),
    ("100.00", "DKK", FRIDAY, "USD", "14.32"),
    ("100.00", "DKK", FRIDAY, "DKK", "100.00"),
    # Without a rate there is no amount: not the original, nor zero.
    ("100.00", "DKK", FRIDAY - timedelta(days=1), "EUR", None),
    ("100.00", "XAF", FRIDAY, "EUR", None),
    ("100.00", "EUR", FRIDAY, "XAF", None),
    # The same currency needs no rate.
    ("100.00", "XAF", FRIDAY, "XAF", "100.00"),
]


@pytest.fixture
async def db() -> AsyncGenerator[AsyncSession, None]:
    async with TestSessionLocal() as session:
        yield session


def _add_rates(db: AsyncSession) -> None:
    db.add_all(
        ExchangeRate(currency=currency, rate_date=day, rate=Decimal(rate))
        for currency, day, rate in RATES
    )


async def _check_conversions(db: AsyncSession) -> None:
    """Every case, in SQL and in Python: both must give the same."""
    for amount, currency, day, to, expected in CASES:
        value = Decimal(amount)
        expression = converted(
            literal(value, Numeric(12, 2)),
            literal(currency, String(3)),
            literal(day, Date),
            to,
        )
        result = None if expected is None else Decimal(expected)
        case = (amount, currency, day, to)
        assert await db.scalar(select(expression)) == result, case
        rates = await load_rates(db, [currency, to], [day])
        assert rates.convert(value, currency, day, to) == result, case


def _ecb(*lines: str) -> httpx.MockTransport:
    content = zipped("\n".join(("Date,USD,DKK,", *lines)))
    return httpx.MockTransport(lambda _: httpx.Response(200, content=content))


async def _stored(db: AsyncSession) -> list[tuple[str, date, Decimal]]:
    rows = await db.execute(
        select(ExchangeRate.currency, ExchangeRate.rate_date, ExchangeRate.rate)
        # The most recent first, like the file.
        .order_by(ExchangeRate.rate_date.desc(), ExchangeRate.currency)
    )
    return [(currency, day, rate) for currency, day, rate in rows]


# ── Download ──────────────────────────────────────────────────────────────────


async def test_stores_only_what_is_missing(db: AsyncSession) -> None:
    first = "2026-12-18,1.0704,7.4756,"

    assert await refresh_rates(db, _ecb(first)) == 2
    assert await refresh_rates(db, _ecb(first)) == 0
    # The server was off on Monday, and on Tuesday it finds both days.
    later = ("2026-12-22,1.0690,7.4757,", "2026-12-21,1.0707,7.4757,", first)
    assert await refresh_rates(db, _ecb(*later)) == 4

    assert await _stored(db) == [
        ("DKK", date(2026, 12, 22), Decimal("7.4757")),
        ("USD", date(2026, 12, 22), Decimal("1.0690")),
        ("DKK", MONDAY, Decimal("7.4757")),
        ("USD", MONDAY, Decimal("1.0707")),
        ("DKK", FRIDAY, Decimal("7.4756")),
        ("USD", FRIDAY, Decimal("1.0704")),
    ]


async def test_a_currency_that_was_missing_gets_its_whole_history(
    db: AsyncSession,
) -> None:
    await refresh_rates(db, _ecb("2026-12-18,1.0704,N/A,"))

    lines = ("2026-12-21,1.0707,7.4757,", "2026-12-18,1.0704,7.4756,")
    assert await refresh_rates(db, _ecb(*lines)) == 3


async def test_a_failure_keeps_the_stored_rates(db: AsyncSession) -> None:
    _add_rates(db)
    await db.commit()
    before = await _stored(db)

    broken = httpx.MockTransport(lambda _: httpx.Response(200, content=b"<html>"))
    with pytest.raises(ValueError, match="ECB"):
        await refresh_rates(db, broken)

    assert await _stored(db) == before


async def test_a_rate_of_zero_cannot_be_stored(db: AsyncSession) -> None:
    db.add(ExchangeRate(currency="DKK", rate_date=FRIDAY, rate=Decimal(0)))
    with pytest.raises(IntegrityError):
        await db.commit()


async def test_updates_go_on_after_a_failure(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    refresh = AsyncMock(side_effect=[httpx.ConnectError("not-for-logs"), 2])
    waits = []

    async def sleep(seconds: float) -> None:
        waits.append(seconds)
        if len(waits) == 2:
            raise asyncio.CancelledError

    monkeypatch.setattr(service, "refresh_rates", refresh)
    monkeypatch.setattr(service.asyncio, "sleep", sleep)

    with pytest.raises(asyncio.CancelledError):
        await run_rate_updates(TestSessionLocal)

    # Soon after a failure, and with the usual pace once it works.
    assert waits == [15 * 60, 6 * 60 * 60]
    assert "ConnectError" in caplog.text
    assert "not-for-logs" not in caplog.text


# ── Conversion ────────────────────────────────────────────────────────────────


async def test_conversion(db: AsyncSession) -> None:
    _add_rates(db)
    await db.flush()
    await _check_conversions(db)


async def test_conversion_in_postgresql() -> None:
    """SQLite, used in the other tests, has no decimal arithmetic."""
    url = os.getenv("WALLO_TEST_POSTGRES_URL")
    if not url:
        pytest.skip("Set WALLO_TEST_POSTGRES_URL to a migrated PostgreSQL test DB")
    engine = create_async_engine(url)
    try:
        # Never committed: closing the session discards the rates.
        async with AsyncSession(engine) as db:
            _add_rates(db)
            await db.flush()
            await _check_conversions(db)
    finally:
        await engine.dispose()


async def test_only_euros_need_no_query(db: AsyncSession) -> None:
    with record_queries(engine_test) as log:
        rates = await load_rates(db, ["EUR", "EUR"], [FRIDAY])

    assert log.statements == []
    assert rates.convert(Decimal("10.00"), "EUR", FRIDAY) == Decimal("10.00")


async def test_currencies_without_rate(db: AsyncSession) -> None:
    _add_rates(db)
    users = [
        User(email=f"{name}@example.com", name=name, hashed_password="-")  # noqa: S106
        for name in ("ana", "eva")
    ]
    db.add_all(users)
    await db.flush()

    async def connect(user: User, status: str, *currencies: str) -> None:
        connection = BankConnection(
            user_id=user.id, bank_name="Banco", bank_country="ES", status=status
        )
        db.add(connection)
        await db.flush()
        db.add_all(
            BankAccount(
                connection_id=connection.id,
                user_id=user.id,
                external_uid=str(uuid.uuid4()),
                currency=currency,
            )
            for currency in currencies
        )
        await db.flush()

    ana, eva = users
    await connect(ana, "active", "EUR", "DKK", "XOF", "XAF", "XAF")
    await connect(ana, "disconnected", "XPF")
    await connect(eva, "active", "EUR", "USD")

    assert await currencies_without_rate(db, ana.id) == ["XAF", "XOF"]
    assert await currencies_without_rate(db, eva.id) == []
