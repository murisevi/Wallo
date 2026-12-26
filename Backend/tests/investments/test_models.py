"""Tests for what the investment tables guarantee on their own."""

import uuid
from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import delete, func, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.models import User
from app.investments.models import (
    BrokerConnection,
    InvestmentAccount,
    InvestmentCashMovement,
    InvestmentDividendAccrual,
    InvestmentFxRate,
    InvestmentNavSnapshot,
    InvestmentPosition,
    InvestmentTrade,
)
from tests.conftest import TestSessionLocal
from tests.investments.factories import add_connection, add_user

DAY = date(2026, 12, 24)
DEPENDENT_TABLES = (
    InvestmentAccount,
    InvestmentNavSnapshot,
    InvestmentPosition,
    InvestmentTrade,
    InvestmentCashMovement,
    InvestmentDividendAccrual,
    InvestmentFxRate,
)


async def _add_account_with_data(db: AsyncSession, user: User) -> BrokerConnection:
    """One row in every table that depends on the connection."""
    connection = await add_connection(db, user)
    account = InvestmentAccount(
        id=uuid.uuid4(),
        connection_id=connection.id,
        user_id=user.id,
        external_account_id="U0000001",
        base_currency="EUR",
    )
    db.add(account)
    await db.flush()
    owner = {"account_id": account.id, "user_id": user.id}
    security = {"conid": "265598", "symbol": "AAPL", "description": "APPLE INC"}
    amounts = {"currency": "USD", "fx_rate_to_base": Decimal("0.92")}
    db.add_all(
        [
            InvestmentNavSnapshot(
                **owner,
                report_date=DAY,
                **dict.fromkeys(
                    (
                        "total",
                        "cash",
                        "stocks",
                        "funds",
                        "bonds",
                        "options",
                        "crypto",
                        "accruals",
                        "other",
                    ),
                    Decimal(1),
                ),
            ),
            InvestmentPosition(
                **owner,
                **security,
                **amounts,
                report_date=DAY,
                asset_class="STK",
                quantity=Decimal(1),
                multiplier=Decimal(1),
                mark_price=Decimal(300),
                position_value=Decimal(300),
                cost_basis=Decimal(290),
                unrealized_pnl=Decimal(10),
            ),
            InvestmentTrade(
                **owner,
                **security,
                **amounts,
                report_date=DAY,
                asset_class="STK",
                side="BUY",
                quantity=Decimal(1),
                price=Decimal("299.1"),
                proceeds=Decimal("-299.1"),
                commission=Decimal("-0.00680792"),
                commission_currency="USD",
                taxes=Decimal(0),
                realized_pnl=Decimal(0),
            ),
            InvestmentCashMovement(
                **owner, **amounts, report_date=DAY, kind="fee", amount=Decimal(-1)
            ),
            InvestmentDividendAccrual(
                **owner,
                **security,
                **amounts,
                quantity=Decimal(1),
                gross_amount=Decimal("0.68"),
                tax=Decimal("0.1"),
                net_amount=Decimal("0.58"),
            ),
            InvestmentFxRate(
                **owner,
                rate_date=DAY,
                currency="USD",
                base_currency="EUR",
                rate=Decimal("0.92"),
            ),
        ]
    )
    await db.commit()
    return connection


async def test_small_commission_keeps_its_precision() -> None:
    async with TestSessionLocal() as db:
        await _add_account_with_data(db, await add_user(db))

    async with TestSessionLocal() as db:
        commission = await db.scalar(select(InvestmentTrade.commission))
    assert commission == Decimal("-0.006808")


async def test_deleting_connection_removes_all_data() -> None:
    async with TestSessionLocal() as db:
        # SQLite ignores ON DELETE CASCADE unless it is asked to enforce it.
        await db.execute(text("PRAGMA foreign_keys=ON"))
        connection = await _add_account_with_data(db, await add_user(db))

        async def rows() -> list[int | None]:
            return [
                await db.scalar(select(func.count()).select_from(table))
                for table in DEPENDENT_TABLES
            ]

        assert await rows() == [1] * 7
        await db.execute(
            delete(BrokerConnection).where(BrokerConnection.id == connection.id)
        )
        await db.commit()
        assert await rows() == [0] * 7


async def test_one_connection_per_user_and_broker() -> None:
    async with TestSessionLocal() as db:
        user = await add_user(db)
        await add_connection(db, user)
        await db.commit()

        with pytest.raises(IntegrityError):
            await add_connection(db, user)
