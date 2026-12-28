"""Balances in several currencies, in the dashboard and in the goals."""

import uuid
from collections.abc import AsyncGenerator
from datetime import date
from decimal import Decimal
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from app.banking.models import BankAccount, BankConnection
from app.banking.service import BankingService
from app.dashboard.schemas import DashboardResponse
from app.dashboard.service import DashboardService
from app.exchange_rates.models import ExchangeRate
from app.goals.schemas import ContributionCreate, GoalCreate
from app.goals.service import add_contribution, create_goal, list_goals
from tests.conftest import TestSessionLocal, engine_test
from tests.dashboard.test_dashboard_queries import record_queries, seed_user


@pytest.fixture
async def db() -> AsyncGenerator[AsyncSession, None]:
    async with TestSessionLocal() as session:
        yield session


Account = tuple[str, str | None]  # Currency and balance


async def _add_accounts(
    db: AsyncSession, user_id: uuid.UUID, *accounts: Account, status: str = "active"
) -> None:
    connection = BankConnection(
        user_id=user_id, bank_name="Synthetic", bank_country="DK", status=status
    )
    db.add(connection)
    await db.flush()
    db.add_all(
        BankAccount(
            user_id=user_id,
            connection_id=connection.id,
            external_uid=uuid.uuid4().hex,
            currency=currency,
            balance_amount=None if balance is None else Decimal(balance),
        )
        for currency, balance in accounts
    )
    await db.commit()


async def _seed(
    db: AsyncSession, *accounts: Account, status: str = "active"
) -> uuid.UUID:
    """A user with the given accounts, besides one with 1000.10 €."""
    user_id = await seed_user(db)
    await _add_accounts(db, user_id, *accounts, status=status)
    db.add_all(
        ExchangeRate(currency=currency, rate_date=day, rate=Decimal(rate))
        for currency, day, rate in (
            ("DKK", date(2026, 1, 2), "7.0000"),
            ("DKK", date(2026, 1, 5), "7.4748"),  # The latest one
            ("USD", date(2026, 1, 5), "1.0695"),
        )
    )
    await db.commit()
    return user_id


async def test_the_accounts_are_the_cards_of_the_dashboard(db: AsyncSession) -> None:
    accounts = (("USD", "0.53"), ("SEK", "10.00"), ("DKK", "160.40"), ("EUR", None))
    user_id = await _seed(db, *accounts)
    await _add_accounts(db, user_id, ("DKK", "99.00"), status="disconnected")

    listed = await BankingService(db, AsyncMock()).get_user_accounts(user_id, "EUR")
    cards = (await DashboardService(db).get_dashboard(user_id, "EUR")).accounts

    # The same ones and in the same order, which does not depend on the insertion.
    assert [(a.id, a.bank_name, a.converted_balance) for a in listed] == [
        (c.id, c.bank_name, c.converted_balance) for c in cards
    ]
    one_bank = [a for a in listed if a.bank_name == "Synthetic"]
    assert [(a.currency, a.converted_balance) for a in one_bank] == [
        ("DKK", Decimal("21.46")),
        ("EUR", None),  # Without a balance
        ("SEK", None),  # Without an exchange rate
        ("USD", Decimal("0.50")),
    ]


async def test_every_account_adds_up_in_the_currency_of_the_user(
    db: AsyncSession,
) -> None:
    accounts = (("DKK", "160.40"), ("DKK", "-10.00"), ("USD", "0.53"))
    user_id = await _seed(db, *accounts)

    euros = await DashboardService(db).get_dashboard(user_id, "EUR")
    dollars = await DashboardService(db).get_dashboard(user_id, "USD")

    def cards(result: DashboardResponse) -> dict[tuple[str, str], str]:
        return {
            (account.currency, str(account.balance)): str(account.converted_balance)
            for account in result.accounts
        }

    assert cards(euros) == {
        ("EUR", "1000.10"): "1000.10",
        ("DKK", "160.40"): "21.46",
        ("DKK", "-10.00"): "-1.34",
        ("USD", "0.53"): "0.50",
    }
    assert cards(dollars) == {
        ("EUR", "1000.10"): "1069.61",
        ("DKK", "160.40"): "22.95",
        ("DKK", "-10.00"): "-1.43",
        ("USD", "0.53"): "0.53",
    }
    for result in (euros, dollars):
        # The total is what the user gets by adding up the cards.
        values = [account.converted_balance for account in result.accounts]
        assert result.total_balance == sum(v for v in values if v is not None)
        assert result.net_worth == result.total_balance
        assert result.unconverted_currencies == []


async def test_what_cannot_be_converted_is_listed_and_left_out(
    db: AsyncSession,
) -> None:
    accounts = (("XAF", "5000.00"), ("XAF", "1.00"), ("DKK", None))
    user_id = await _seed(db, *accounts)

    result = await DashboardService(db).get_dashboard(user_id, "EUR")

    assert result.total_balance == Decimal("1000.10")
    assert len(result.accounts) == 4
    # The krone account has no balance yet: nothing is missing because of its rate.
    assert result.unconverted_currencies == ["XAF"]


async def test_goals_and_dashboard_have_the_same_balance(db: AsyncSession) -> None:
    user_id = await _seed(db, ("DKK", "747.48"), ("USD", "0.53"), ("XAF", "9.00"))

    dashboard = await DashboardService(db).get_dashboard(user_id, "EUR")
    goals = await list_goals(db, user_id, "EUR")

    assert dashboard.total_balance == goals.total_balance == Decimal("1100.60")


async def test_kroner_can_be_reserved_for_a_goal(db: AsyncSession) -> None:
    user_id = await _seed(db, ("DKK", "747.48"))  # 100.00 €
    goal = await create_goal(
        db, user_id, GoalCreate(name="Viaje", target_amount=Decimal("5000"))
    )

    deposit = ContributionCreate(amount=Decimal("1100.10"))
    saved = await add_contribution(db, goal.id, user_id, deposit, "EUR")
    assert saved.current_amount == Decimal("1100.10")

    with pytest.raises(HTTPException) as error:
        cent = ContributionCreate(amount=Decimal("0.01"))
        await add_contribution(db, goal.id, user_id, cent, "EUR")
    assert error.value.status_code == 400


async def test_disconnected_accounts_do_not_count(db: AsyncSession) -> None:
    user_id = await _seed(db, ("DKK", "747.48"), ("XAF", "9.00"), status="disconnected")

    result = await DashboardService(db).get_dashboard(user_id, "EUR")

    assert result.total_balance == Decimal("1000.10")
    assert result.unconverted_currencies == []


async def test_converting_the_balances_adds_no_query(db: AsyncSession) -> None:
    user_id = await _seed(db)
    with record_queries(engine_test) as before:
        await DashboardService(db).get_dashboard(user_id, "EUR")

    await _add_accounts(db, user_id, ("DKK", "747.48"))
    with record_queries(engine_test) as after:
        result = await DashboardService(db).get_dashboard(user_id, "EUR")

    assert result.total_balance == Decimal("1100.10")
    assert len(after.statements) == len(before.statements)
