"""Tests for investments summary and net worth in the dashboard."""

from __future__ import annotations

import uuid
from collections.abc import AsyncGenerator
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

import pytest
from cryptography.fernet import Fernet
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.auth.models import User
from app.banking.models import BankAccount, BankConnection
from app.config import settings
from app.core.crypto import encrypt_secret
from app.dashboard.service import DashboardService
from app.database import Base
from app.exchange_rates.models import ExchangeRate
from app.investments import sync
from app.investments.demo import DemoFlexClient
from app.investments.models import (
    BrokerConnection,
    InvestmentAccount,
    InvestmentCashMovement,
    InvestmentNavSnapshot,
)
from tests.dashboard.test_dashboard_queries import FakeRedis, record_queries

TODAY = date(2026, 12, 25)
YESTERDAY = TODAY - timedelta(days=1)
NOW = datetime(2026, 12, 26, 12, tzinfo=timezone.utc)


@pytest.fixture
async def engine() -> AsyncGenerator[AsyncEngine, None]:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    yield engine
    await engine.dispose()


@pytest.fixture
async def session_factory(
    engine: AsyncEngine,
) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(engine, expire_on_commit=False)


@pytest.fixture
async def db(
    session_factory: async_sessionmaker[AsyncSession],
) -> AsyncGenerator[AsyncSession, None]:
    async with session_factory() as session:
        yield session


async def _add_user(db: AsyncSession, currency: str = "EUR") -> User:
    user = User(
        email=f"{uuid.uuid4().hex}@example.com",
        hashed_password="hashed",  # noqa: S106
        name="Investor",
        currency=currency,
    )
    db.add(user)
    await db.flush()
    return user


async def _add_bank(
    db: AsyncSession, user_id: uuid.UUID, balance: str, currency: str = "EUR"
) -> None:
    conn = BankConnection(
        user_id=user_id,
        bank_name="Banco Prueba",
        bank_country="ES",
        status="active",
    )
    db.add(conn)
    await db.flush()
    db.add(
        BankAccount(
            user_id=user_id,
            connection_id=conn.id,
            external_uid=uuid.uuid4().hex,
            currency=currency,
            balance_amount=Decimal(balance),
        )
    )
    await db.flush()


async def _add_investments(
    db: AsyncSession,
    user_id: uuid.UUID,
    values: list[tuple[date, str]],
    *,
    currency: str = "EUR",
    flows: list[tuple[date, str]] | None = None,
) -> None:
    conn = BrokerConnection(
        id=uuid.uuid4(),
        user_id=user_id,
        token_encrypted="x",  # noqa: S106
        query_id="1",
        last_report_date=max(day for day, _ in values),
    )
    db.add(conn)
    await db.flush()

    account = InvestmentAccount(
        id=uuid.uuid4(),
        connection_id=conn.id,
        user_id=user_id,
        external_account_id=f"U{uuid.uuid4().hex[:8]}",
        base_currency=currency,
    )
    db.add(account)
    await db.flush()

    zeros = {
        "cash": Decimal(0),
        "funds": Decimal(0),
        "bonds": Decimal(0),
        "options": Decimal(0),
        "crypto": Decimal(0),
        "accruals": Decimal(0),
        "other": Decimal(0),
    }
    for day, total in values:
        db.add(
            InvestmentNavSnapshot(
                account_id=account.id,
                user_id=user_id,
                report_date=day,
                total=Decimal(total),
                stocks=Decimal(total),
                **zeros,
            )
        )
    for day, amount in flows or []:
        db.add(
            InvestmentCashMovement(
                account_id=account.id,
                user_id=user_id,
                report_date=day,
                kind="deposit_withdrawal",
                amount=Decimal(amount),
                currency=currency,
                fx_rate_to_base=Decimal(1),
            )
        )
    await db.flush()


async def test_net_worth_adds_investments(db: AsyncSession) -> None:
    user = await _add_user(db)
    await _add_bank(db, user.id, "1000.00")
    await _add_investments(db, user.id, [(YESTERDAY, "400.00"), (TODAY, "500.00")])
    await db.commit()

    result = await DashboardService(db).get_dashboard(user.id, "EUR")

    assert result.total_balance == Decimal("1000.00")
    assert result.net_worth == Decimal("1500.00")
    assert result.investments is not None
    assert result.investments.value == Decimal("500.00")
    assert result.investments.currency == "EUR"
    assert result.investments.day_change == Decimal("100.00")
    assert result.investments.day_change_pct == pytest.approx(0.25)
    assert result.investments.report_date == TODAY


async def test_day_change_excludes_deposits(db: AsyncSession) -> None:
    user = await _add_user(db)
    await _add_investments(
        db,
        user.id,
        [(YESTERDAY, "1000.00"), (TODAY, "1120.00")],
        flows=[(TODAY, "100.00")],
    )
    await db.commit()

    result = await DashboardService(db).get_dashboard(user.id, "EUR")

    assert result.investments is not None
    assert result.investments.day_change == Decimal("20.00")
    assert result.investments.day_change_pct == pytest.approx(20 / 1100)


async def test_available_balance_ignores_investments(db: AsyncSession) -> None:
    user = await _add_user(db)
    await _add_bank(db, user.id, "1000.00")
    await _add_investments(db, user.id, [(TODAY, "500.00")])
    await db.commit()

    result = await DashboardService(db).get_dashboard(user.id, "EUR")

    assert result.available_balance == Decimal("1000.00")
    assert result.net_worth == Decimal("1500.00")
    assert result.investments is not None
    assert result.investments.day_change is None
    assert result.investments.day_change_pct is None


@pytest.mark.parametrize(
    ("rate", "net_worth", "unconverted"),
    [("1.2500", "1400.00", []), (None, "1000.00", ["USD"])],
)
async def test_net_worth_converts_the_investments(
    db: AsyncSession, rate: str | None, net_worth: str, unconverted: list[str]
) -> None:
    user = await _add_user(db, currency="EUR")
    await _add_bank(db, user.id, "1000.00", currency="EUR")
    await _add_investments(db, user.id, [(TODAY, "500.00")], currency="USD")
    if rate:
        day = date(2026, 1, 2)
        db.add(ExchangeRate(currency="USD", rate_date=day, rate=Decimal(rate)))
    await db.commit()

    result = await DashboardService(db).get_dashboard(user.id, "EUR")

    assert result.investments is not None
    assert result.investments.value == Decimal("500.00")
    assert result.investments.currency == "USD"
    assert result.net_worth == Decimal(net_worth)
    assert result.unconverted_currencies == unconverted


async def test_without_connection_net_worth_is_the_bank_total(
    db: AsyncSession,
) -> None:
    user = await _add_user(db)
    await _add_bank(db, user.id, "1000.00")
    await db.commit()

    result = await DashboardService(db).get_dashboard(user.id, "EUR")

    assert result.investments is None
    assert result.net_worth == Decimal("1000.00")


async def test_investments_without_bank_accounts(db: AsyncSession) -> None:
    user = await _add_user(db)
    await _add_investments(db, user.id, [(TODAY, "500.00")])
    await db.commit()

    result = await DashboardService(db).get_dashboard(user.id, "EUR")

    assert result.accounts == []
    assert result.total_balance == Decimal("0")
    assert result.available_balance == Decimal("0")
    assert result.investments is not None
    assert result.investments.value == Decimal("500.00")
    assert result.net_worth == Decimal("500.00")


async def test_failure_reading_investments_keeps_the_dashboard(
    engine: AsyncEngine, db: AsyncSession
) -> None:
    user = await _add_user(db)
    await _add_bank(db, user.id, "1000.00")
    await _add_investments(db, user.id, [(TODAY, "500.00")])
    await db.commit()

    redis = FakeRedis()
    with record_queries(engine, fail_on="investment_nav_snapshots"):
        result = await DashboardService(db, redis).get_dashboard(user.id, "EUR")

    assert result.investments is None
    assert result.total_balance == Decimal("1000.00")
    assert result.net_worth == Decimal("1000.00")
    # Degraded fallback must never be cached in Redis.
    assert redis.store == {}
    # Session stays usable after savepoint rollback.
    await db.commit()


async def test_sync_invalidates_the_cached_dashboard(
    session_factory: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        settings, "investments_encryption_key", Fernet.generate_key().decode()
    )
    monkeypatch.setattr(settings, "ibkr_backfill_max_years", 1)
    monkeypatch.setattr(sync, "_now", lambda: NOW)

    redis = FakeRedis()
    async with session_factory() as db:
        user = await _add_user(db)
        await _add_bank(db, user.id, "1000.00")
        claim_id = uuid.uuid4()
        conn = BrokerConnection(
            id=uuid.uuid4(),
            user_id=user.id,
            token_encrypted=encrypt_secret("123456789012345678901234"),
            query_id="42",
            sync_status="running",
            sync_claim_id=claim_id,
            sync_started_at=NOW,
        )
        db.add(conn)
        await db.commit()
        user_id, connection_id = user.id, conn.id

        before = await DashboardService(db, redis).get_dashboard(user_id, "EUR")
        assert before.investments is None
        assert f"dashboard:{user_id}" in redis.store

    await sync.run_sync(
        session_factory, DemoFlexClient(), connection_id, claim_id=claim_id, redis=redis
    )

    assert f"dashboard:{user_id}" in redis.deleted
    assert f"dashboard:{user_id}" not in redis.store

    async with session_factory() as db:
        after = await DashboardService(db, redis).get_dashboard(user_id, "EUR")
        assert after.investments is not None
        assert after.investments.value > 0
        assert after.net_worth == Decimal("1000.00") + after.investments.value
