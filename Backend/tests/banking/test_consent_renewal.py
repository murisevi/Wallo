"""Renewing a consent must keep the same accounts. The bank is simulated."""

from __future__ import annotations

import uuid
from collections.abc import AsyncGenerator
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any
from unittest.mock import create_autospec

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.auth.models import User
from app.banking.client import DEFAULT_CONSENT, EnableBankingClient
from app.banking.exceptions import (
    EnableBankingAPIError,
    EnableBankingRateLimitError,
    EnableBankingSessionError,
)
from app.banking.models import BankAccount, BankConnection, BankSyncAttempt
from app.banking.service import BankingService
from app.dashboard.service import DashboardService
from app.transactions.models import Transaction
from tests.conftest import engine_test

IBAN = "ES9121000418450200051332"


@pytest.fixture
async def db() -> AsyncGenerator[AsyncSession, None]:
    maker = async_sessionmaker(engine_test, expire_on_commit=False, autoflush=False)
    async with maker() as session:
        yield session


@pytest.fixture
async def user_id(db: AsyncSession) -> uuid.UUID:
    user = User(email="a@example.com", name="T", hashed_password="x")  # noqa: S106
    db.add(user)
    await db.commit()
    return user.id


@pytest.fixture
def bank() -> Any:
    client = create_autospec(EnableBankingClient, instance=True)
    client.get_account_balances.return_value = [
        {"balance_type": "ITAV", "amount": Decimal("100.00"), "currency": "EUR"}
    ]
    client.get_all_transactions.return_value = [
        {
            "entry_reference": "r1",
            "amount": Decimal("5.00"),
            "booking_date": "2026-03-04",
            "credit_debit_indicator": "DBIT",
            "status": "BOOK",
            "remittance_information": "Cafe",
        }
    ]
    client.start_authorization.return_value = {"url": "u", "authorization_id": "a"}
    return client


def account(uid: str, **values: Any) -> dict[str, Any]:
    return {
        "uid": uid,
        "identification_hash": "hash",
        "iban": IBAN,
        "currency": "EUR",
        "name": None,
        **values,
    }


async def connect(
    db: AsyncSession, bank: Any, user_id: uuid.UUID, *accounts: dict[str, Any]
) -> None:
    """Go through the bank. Each time, it gives a session and account ids of its own."""
    bank.create_session.return_value = {
        "session_id": uuid.uuid4().hex,
        "accounts": list(accounts),
        "aspsp": {"name": "B", "country": "ES"},
        "access": {},
    }
    service = BankingService(db, bank)
    init = await service.initiate_connection(
        user_id, "B", "ES", session_jti="test-session-jti"
    )
    await service.complete_connection(
        user_id, "code", state=init["state"], session_jti="test-session-jti"
    )
    await db.commit()


async def last_success(db: AsyncSession, user_id: uuid.UUID) -> datetime:
    (connection,) = await BankingService(db).get_connections(user_id)
    assert connection.last_success_at is not None
    return connection.last_success_at


async def stored(db: AsyncSession) -> dict[str, BankAccount]:
    rows = await db.scalars(
        select(BankAccount).execution_options(populate_existing=True)
    )
    return {row.external_uid: row for row in rows}


async def test_renewing_neither_duplicates_the_money_nor_the_movements(
    db: AsyncSession, bank: Any, user_id: uuid.UUID
) -> None:
    await connect(db, bank, user_id, account("old"))
    before = (await stored(db))["old"].id
    updates = [await last_success(db, user_id)]

    await connect(db, bank, user_id, account("new"))
    updates.append(await last_success(db, user_id))

    accounts = await stored(db)
    assert {uid: row.id for uid, row in accounts.items()} == {"new": before}
    assert updates[0] < updates[1]
    assert len((await db.scalars(select(Transaction))).all()) == 1
    dashboard = await DashboardService(db).get_dashboard(user_id, "EUR")
    assert dashboard.total_balance == Decimal("100.00")
    # Only the new connection is listed. The one it replaces has nothing left.
    (connection,) = await BankingService(db, bank).get_connections(user_id)
    assert (connection.status, connection.accounts_count) == ("active", 1)


# In both orders: otherwise, pairing them by position could be right by chance.
@pytest.mark.parametrize("step", [1, -1])
async def test_currencies_that_share_iban_and_hash_are_not_mixed_up(
    db: AsyncSession, bank: Any, user_id: uuid.UUID, step: int
) -> None:
    """Revolut gives one IBAN to all the currencies, and the hash comes from it."""
    currencies = ["EUR", "USD", "DKK"]
    await connect(db, bank, user_id, *(account(c, currency=c) for c in currencies))
    ids = {row.currency: row.id for row in (await stored(db)).values()}

    renewed = [account(f"new-{c}", currency=c) for c in currencies[::step]]
    await connect(db, bank, user_id, *renewed)

    renewed_ids = {uid: row.id for uid, row in (await stored(db)).items()}
    assert renewed_ids == {f"new-{c}": ids[c] for c in currencies}


async def test_accounts_stored_without_a_hash_are_recognised_by_their_iban(
    db: AsyncSession, bank: Any, user_id: uuid.UUID
) -> None:
    await connect(db, bank, user_id, account("old", identification_hash=None))
    before = (await stored(db))["old"].id

    await connect(db, bank, user_id, account("new"))

    renewed = (await stored(db))["new"]
    assert (renewed.id, renewed.identification_hash) == (before, "hash")


async def test_accounts_that_look_alike_need_the_same_name(
    db: AsyncSession, bank: Any, user_id: uuid.UUID
) -> None:
    await connect(db, bank, user_id, account("old", name="Main"))
    before = (await stored(db))["old"].id

    await connect(
        db, bank, user_id, account("savings", name="Savings"), account("m", name="Main")
    )

    accounts = await stored(db)
    assert set(accounts) == {"savings", "m"}
    assert accounts["m"].id == before


async def test_an_account_left_out_of_the_renewal_keeps_its_connection(
    db: AsyncSession, bank: Any, user_id: uuid.UUID
) -> None:
    other = account("other", identification_hash="other", iban="ES00")
    await connect(db, bank, user_id, account("old"), other)

    await connect(db, bank, user_id, account("new"))

    assert set(await stored(db)) == {"new", "other"}
    connections = await BankingService(db, bank).get_connections(user_id)
    assert [c.accounts_count for c in connections] == [1, 1]


async def test_a_disconnected_bank_comes_back_with_its_history(
    db: AsyncSession, bank: Any, user_id: uuid.UUID
) -> None:
    await connect(db, bank, user_id, account("old"))
    service = BankingService(db, bank)
    (connection,) = await service.get_connections(user_id)
    await service.disconnect_bank(user_id, connection.id)
    before = (await stored(db))["old"].id

    await connect(db, bank, user_id, account("new"))

    assert {row.id for row in (await stored(db)).values()} == {before}


async def test_the_account_on_screen_is_preferred_to_an_old_copy(
    db: AsyncSession, bank: Any, user_id: uuid.UUID
) -> None:
    """Before this, each renewal stored the account again."""
    rows = {}
    for uid, status in (("active", "active"), ("gone", "disconnected")):
        connection = BankConnection(
            user_id=user_id, bank_name="B", bank_country="ES", status=status
        )
        db.add(connection)
        await db.flush()
        rows[uid] = BankAccount(
            user_id=user_id,
            connection_id=connection.id,
            external_uid=uid,
            iban=IBAN,
            currency="EUR",
            last_synced_at=datetime.now(timezone.utc),
        )
        db.add(rows[uid])
        await db.flush()
    await db.commit()

    await connect(db, bank, user_id, account("new"))

    accounts = await stored(db)
    assert set(accounts) == {"new", "gone"}
    assert accounts["new"].id == rows["active"].id


async def test_another_user_with_the_same_account_keeps_theirs(
    db: AsyncSession, bank: Any, user_id: uuid.UUID
) -> None:
    other = User(email="b@example.com", name="T", hashed_password="x")  # noqa: S106
    db.add(other)
    await db.commit()
    await connect(db, bank, other.id, account("theirs"))

    await connect(db, bank, user_id, account("mine"))

    owners = {uid: row.user_id for uid, row in (await stored(db)).items()}
    assert owners == {"theirs": other.id, "mine": user_id}


@pytest.mark.parametrize(
    ("institutions", "expected"),
    [
        (
            [
                {"name": "B", "country": "PT", "maximum_consent_validity": 1},
                {"name": "B", "country": "ES", "maximum_consent_validity": 15_552_000},
            ],
            timedelta(days=180),
        ),
        ([{"name": "B", "country": "ES"}], DEFAULT_CONSENT),
        ([], DEFAULT_CONSENT),
    ],
)
async def test_the_consent_lasts_as_long_as_the_bank_allows(
    db: AsyncSession,
    bank: Any,
    user_id: uuid.UUID,
    institutions: list[dict[str, Any]],
    expected: timedelta,
) -> None:
    await BankingService(db, bank).initiate_connection(
        user_id, "B", "es", institutions=institutions, session_jti="test-session-jti"
    )
    assert bank.start_authorization.await_args.kwargs["valid_for"] == expected


@pytest.mark.parametrize(
    ("failure", "error", "status"),
    [
        (EnableBankingSessionError("EXPIRED_SESSION"), "session_expired", "expired"),
        (EnableBankingRateLimitError(), "rate_limited", "active"),
        (EnableBankingAPIError(500, "down"), "failed", "active"),
        (None, None, "active"),
    ],
)
async def test_what_went_wrong_is_reported_and_the_balance_kept(
    db: AsyncSession,
    bank: Any,
    user_id: uuid.UUID,
    failure: Exception | None,
    error: str | None,
    status: str,
) -> None:
    await connect(db, bank, user_id, account("a"))
    service = BankingService(db, bank)
    bank.get_account_balances.side_effect = failure
    bank.get_all_transactions.side_effect = failure

    errors = await service.sync_all(user_id)
    await db.commit()

    assert list(errors.values()) == [error]
    (connection,) = await service.get_connections(user_id)
    assert connection.status == status
    assert (await stored(db))["a"].balance_amount == Decimal("100.00")
    if status == "expired":
        bank.get_account_balances.reset_mock()
        assert await service.sync_all(user_id) == {}
        bank.get_account_balances.assert_not_called()


async def test_a_consent_past_its_date_is_shown_as_expired(
    db: AsyncSession, bank: Any, user_id: uuid.UUID
) -> None:
    await connect(db, bank, user_id, account("a"))
    row = await db.scalar(select(BankConnection))
    assert row is not None
    row.session_valid_until = datetime.now(timezone.utc) - timedelta(minutes=1)
    await db.commit()

    (connection,) = await BankingService(db, bank).get_connections(user_id)

    assert connection.status == "expired"


async def test_a_renewal_that_is_abandoned_leaves_no_trace(
    db: AsyncSession, bank: Any, user_id: uuid.UUID
) -> None:
    await connect(db, bank, user_id, account("a"))
    service = BankingService(db, bank)

    await service.initiate_connection(
        user_id, "B", "ES", session_jti="test-session-jti"
    )
    await db.commit()

    (connection,) = await service.get_connections(user_id)
    assert (connection.status, connection.accounts_count) == ("active", 1)
    assert list((await service.sync_all(user_id)).values()) == [None]


async def test_an_answer_without_balances_keeps_the_last_one(
    db: AsyncSession, bank: Any, user_id: uuid.UUID
) -> None:
    await connect(db, bank, user_id, account("a"))
    synced_at = (await stored(db))["a"].last_synced_at
    bank.get_account_balances.return_value = []

    await BankingService(db, bank).sync_all(user_id)
    await db.commit()

    row = (await stored(db))["a"]
    assert (row.balance_amount, row.last_synced_at) == (Decimal("100.00"), synced_at)


async def test_connecting_counts_as_a_sync_asked_for_by_the_user(
    db: AsyncSession, bank: Any, user_id: uuid.UUID
) -> None:
    bank.get_all_transactions.side_effect = TimeoutError
    await connect(db, bank, user_id, account("a"))

    (attempt,) = (await db.scalars(select(BankSyncAttempt))).all()
    assert attempt.is_attended
    assert attempt.finished_at is not None
    (connection,) = await BankingService(db, bank).get_connections(user_id)
    assert connection.sync_error == "failed"
