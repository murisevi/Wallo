"""Rows that several investment tests need."""

import uuid
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

from cryptography.fernet import Fernet
from sqlalchemy import select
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

TEST_TOKEN = "123456789012345678901234"  # noqa: S105
TEST_KEY = Fernet.generate_key().decode()


async def add_user(db: AsyncSession, email: str = "ana@example.com") -> User:
    user = User(
        id=uuid.uuid4(),
        email=email,
        name="Ana",
        hashed_password="x",  # noqa: S106
    )
    db.add(user)
    await db.flush()
    return user


async def add_connection(
    db: AsyncSession, user: User, **values: Any
) -> BrokerConnection:
    connection = BrokerConnection(
        id=uuid.uuid4(),
        user_id=user.id,
        **{"token_encrypted": "x", "query_id": "1", **values},
    )
    db.add(connection)
    await db.flush()
    return connection


Number = Decimal | int | str


class PortfolioBuilder:
    """Writes the rows of a small account, one call per row."""

    def __init__(self, account: InvestmentAccount) -> None:
        self._account = account
        assert account.reported_twr_to is not None
        self._today = account.reported_twr_to

    @classmethod
    async def create(
        cls, db: AsyncSession, email: str, today: date
    ) -> "PortfolioBuilder":
        """Connect a broker, with one empty account, to an existing user."""
        user = (await db.scalars(select(User).where(User.email == email))).one()
        connection = await add_connection(db, user, last_report_date=today)
        return cls(await _add_account(db, connection.id, user.id, today))

    async def another_account(self) -> "PortfolioBuilder":
        async with TestSessionLocal() as db:
            return PortfolioBuilder(
                await _add_account(
                    db, self._account.connection_id, self._account.user_id, self._today
                )
            )

    async def _add(self, model: type[Any], **values: Any) -> None:
        async with TestSessionLocal() as db:
            db.add(
                model(
                    account_id=self._account.id, user_id=self._account.user_id, **values
                )
            )
            await db.commit()

    async def nav(self, day: date, total: Number, cash: Number = 0) -> None:
        zeros = ("funds", "bonds", "options", "crypto", "accruals", "other")
        await self._add(
            InvestmentNavSnapshot,
            report_date=day,
            total=Decimal(total),
            cash=Decimal(cash),
            stocks=Decimal(total) - Decimal(cash),
            **dict.fromkeys(zeros, Decimal(0)),
        )

    async def cash(
        self,
        day: date,
        kind: str,
        amount: Number,
        *,
        symbol: str | None = None,
        currency: str = "EUR",
        fx: Number = 1,
        country: str | None = None,
    ) -> None:
        await self._add(
            InvestmentCashMovement,
            report_date=day,
            kind=kind,
            amount=Decimal(amount),
            currency=currency,
            fx_rate_to_base=Decimal(fx),
            conid=symbol,
            symbol=symbol,
            issuer_country=country,
        )

    async def position(
        self,
        symbol: str,
        *,
        value: Number,
        cost: Number = 0,
        pnl: Number = 0,
        quantity: Number = 1,
        day: date | None = None,
        currency: str = "EUR",
        fx: Number = 1,
        asset_class: str = "STK",
        sub_category: str = "COMMON",
        country: str | None = "US",
    ) -> None:
        await self._add(
            InvestmentPosition,
            report_date=day or self._today,
            conid=symbol,
            symbol=symbol,
            description=symbol,
            asset_class=asset_class,
            sub_category=sub_category,
            currency=currency,
            issuer_country=country,
            quantity=Decimal(quantity),
            multiplier=Decimal(1),
            mark_price=Decimal(value) / Decimal(quantity),
            position_value=Decimal(value),
            cost_basis=Decimal(cost),
            unrealized_pnl=Decimal(pnl),
            fx_rate_to_base=Decimal(fx),
        )

    async def trade(
        self,
        day: date,
        symbol: str,
        *,
        realized: Number = 0,
        commission: Number = 0,
        commission_currency: str | None = None,
        taxes: Number = 0,
        currency: str = "EUR",
        fx: Number = 1,
    ) -> None:
        await self._add(
            InvestmentTrade,
            report_date=day,
            conid=symbol,
            symbol=symbol,
            description=symbol,
            asset_class="STK",
            side="SELL",
            quantity=Decimal(-1),
            price=Decimal(100),
            currency=currency,
            proceeds=Decimal(100),
            commission=Decimal(commission),
            commission_currency=commission_currency or currency,
            taxes=Decimal(taxes),
            realized_pnl=Decimal(realized),
            fx_rate_to_base=Decimal(fx),
        )

    async def accrual(
        self,
        symbol: str,
        pay_date: date | None,
        *,
        gross: Number,
        tax: Number = 0,
        currency: str = "EUR",
        fx: Number = 1,
    ) -> None:
        await self._add(
            InvestmentDividendAccrual,
            conid=symbol,
            symbol=symbol,
            description=symbol,
            pay_date=pay_date,
            quantity=Decimal(1),
            gross_amount=Decimal(gross),
            tax=Decimal(tax),
            net_amount=Decimal(gross) - Decimal(tax),
            currency=currency,
            fx_rate_to_base=Decimal(fx),
        )

    async def fx(self, day: date, currency: str, rate: Number) -> None:
        await self._add(
            InvestmentFxRate,
            rate_date=day,
            currency=currency,
            base_currency="EUR",
            rate=Decimal(rate),
        )

    async def report_twr(self, percentage: Number, start: date, end: date) -> None:
        async with TestSessionLocal() as db:
            account = await db.get_one(InvestmentAccount, self._account.id)
            account.reported_twr = Decimal(percentage)
            account.reported_twr_from = start
            account.reported_twr_to = end
            await db.commit()


async def _add_account(
    db: AsyncSession, connection_id: uuid.UUID, user_id: uuid.UUID, today: date
) -> InvestmentAccount:
    account = InvestmentAccount(
        id=uuid.uuid4(),
        connection_id=connection_id,
        user_id=user_id,
        external_account_id=f"U{uuid.uuid4().hex[:8]}",
        base_currency="EUR",
        reported_twr_from=today - timedelta(days=364),
        reported_twr_to=today,
    )
    db.add(account)
    await db.commit()
    return account
