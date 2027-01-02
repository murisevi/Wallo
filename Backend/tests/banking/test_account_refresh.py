"""How a sync downloads several accounts and stores them. The bank is simulated."""

from __future__ import annotations

import asyncio
import os
import uuid
from collections.abc import AsyncGenerator
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from typing import Any
from unittest.mock import AsyncMock, create_autospec, patch

import pytest
from sqlalchemy import delete, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.auth.models import User
from app.banking import service as banking
from app.banking.client import EnableBankingClient
from app.banking.exceptions import EnableBankingAPIError
from app.banking.models import BankAccount, BankConnection
from app.banking.service import AccountToAsk, BankingService, as_aware
from app.banking.sync import Trigger, sync_user
from app.recurring_charges import service as recurring
from app.transactions.models import Transaction
from tests.conftest import engine_test
from tests.dashboard.test_dashboard_queries import record_queries


@pytest.fixture
async def db() -> AsyncGenerator[AsyncSession, None]:
    # Without autoflush, as in production.
    maker = async_sessionmaker(engine_test, expire_on_commit=False, autoflush=False)
    async with maker() as session:
        yield session


@pytest.fixture
def bank() -> Any:
    client = create_autospec(EnableBankingClient, instance=True)
    client.get_account_balances.return_value = [
        {"balance_type": "ITAV", "amount": Decimal("10.00"), "currency": "EUR"}
    ]
    client.get_all_transactions.side_effect = lambda uid, **_: [movement(uid)]
    return client


def movement(ref: str, day: str = "2026-03-04") -> dict[str, Any]:
    return {
        "entry_reference": ref,
        "amount": Decimal("12.96"),
        "booking_date": day,
        "credit_debit_indicator": "DBIT",
        "status": "BOOK",
        "remittance_information": "Cafe",
    }


async def make_user(db: AsyncSession, accounts: int) -> tuple[uuid.UUID, list[str]]:
    user = User(email=f"{uuid.uuid4()}@example.com", name="T", hashed_password="x")  # noqa: S106
    db.add(user)
    await db.flush()
    connection = BankConnection(
        user_id=user.id, bank_name="B", bank_country="ES", status="active"
    )
    db.add(connection)
    await db.flush()
    uids = [f"{i}-{uuid.uuid4().hex}" for i in range(accounts)]
    db.add_all(
        BankAccount(
            user_id=user.id,
            connection_id=connection.id,
            external_uid=uid,
            currency="EUR",
        )
        for uid in uids
    )
    await db.commit()
    return user.id, uids


async def accounts_by_uid(db: AsyncSession) -> dict[str, BankAccount]:
    rows = await db.scalars(
        select(BankAccount).execution_options(populate_existing=True)
    )
    return {account.external_uid: account for account in rows}


async def stored_references(db: AsyncSession) -> set[str | None]:
    return set(await db.scalars(select(Transaction.entry_reference)))


async def test_downloads_overlap_without_holding_a_transaction(
    db: AsyncSession, bank: Any
) -> None:
    user_id, uids = await make_user(db, 7)
    active = peak = 0

    async def slow(uid: str, **_: Any) -> list[dict[str, Any]]:
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        assert not db.in_transaction()
        await asyncio.sleep(0.01)
        active -= 1
        return [movement(uid)]

    bank.get_all_transactions.side_effect = slow
    await BankingService(db, bank).sync_all(user_id)
    await db.commit()

    assert peak == banking.MAX_PARALLEL_DOWNLOADS
    assert await stored_references(db) == set(uids)


async def test_recurring_charges_are_detected_once_per_sync(
    db: AsyncSession, bank: Any
) -> None:
    user_id, _ = await make_user(db, 5)
    with patch.object(recurring, "detect_and_upsert", AsyncMock()) as detect:
        await BankingService(db, bank).sync_all(user_id)
    detect.assert_awaited_once_with(db, user_id)


@pytest.mark.parametrize("payments", [1, 2])
async def test_concurrent_refresh_without_balance_or_references(
    bank: Any, payments: int
) -> None:
    """Run on a migrated PostgreSQL test DB. SQLite ignores SELECT FOR UPDATE."""
    url = os.getenv("WALLO_TEST_POSTGRES_URL")
    if not url:
        pytest.skip("Set WALLO_TEST_POSTGRES_URL to a migrated PostgreSQL test DB")
    engine = create_async_engine(url)
    sessions = async_sessionmaker(engine, expire_on_commit=False, autoflush=False)
    bank.get_account_balances.side_effect = TimeoutError
    bank.get_all_transactions.side_effect = None
    bank.get_all_transactions.return_value = [
        {**movement(""), "entry_reference": None} for _ in range(payments)
    ]
    user_id = None
    try:
        async with sessions() as first, engine.connect() as connection:
            user_id, _ = await make_user(first, 1)
            account = await first.scalar(
                select(BankAccount).where(BankAccount.user_id == user_id)
            )
            assert account is not None
            # The callback has stored the download but has not committed yet.
            await BankingService(first, bank)._refresh_accounts(
                user_id, [AccountToAsk.of(account, None)], full=True
            )
            async with sessions(bind=connection) as second:
                pid = await second.scalar(text("SELECT pg_backend_pid()"))
                refresh = asyncio.create_task(
                    BankingService(second, bank).sync_all(user_id)
                )
                try:
                    # Let the manual refresh actually reach the competing write.
                    # Without the account lock it reads stale fingerprints first.
                    async with asyncio.timeout(10):
                        while not await first.scalar(
                            text(
                                "SELECT pg_backend_pid() = ANY(pg_blocking_pids(:pid))"
                            ),
                            {"pid": pid},
                        ):
                            if refresh.done():
                                await refresh
                                pytest.fail("Second refresh did not wait for the first")
                            await asyncio.sleep(0.01)
                    await first.commit()
                    await refresh
                    await second.commit()
                finally:
                    if not refresh.done():
                        refresh.cancel()
                        await asyncio.gather(refresh, return_exceptions=True)

            amounts = await first.scalars(
                select(Transaction.amount).where(Transaction.account_id == account.id)
            )
            assert amounts.all() == [Decimal("-12.96")] * payments
    finally:
        if user_id is not None:
            async with sessions.begin() as cleanup:
                await cleanup.execute(delete(User).where(User.id == user_id))
        await engine.dispose()


async def test_a_failing_account_does_not_affect_the_others(
    db: AsyncSession, bank: Any
) -> None:
    user_id, [no_balance, no_movements, bad_movements, good] = await make_user(db, 4)
    balances = bank.get_account_balances.return_value

    async def get_balances(uid: str, **_: Any) -> Any:
        if uid == no_balance:
            raise EnableBankingAPIError(500, "down")
        return balances

    async def get_movements(uid: str, **_: Any) -> Any:
        if uid == no_movements:
            raise TimeoutError
        extra = [{**movement("x"), "amount": "not a number"}]
        return [movement(uid)] + (extra if uid == bad_movements else [])

    bank.get_account_balances.side_effect = get_balances
    bank.get_all_transactions.side_effect = get_movements
    failures = await BankingService(db, bank).sync_all(user_id)
    await db.commit()

    # An unreadable amount leaves a gap, but the other movement is usable.
    assert list(failures.values()) == ["failed"]
    assert await stored_references(db) == {no_balance, bad_movements, good}
    accounts = await accounts_by_uid(db)
    assert accounts[no_balance].balance_amount is None
    assert accounts[no_movements].balance_amount == Decimal("10.00")
    # Only those stored completely can be asked for recent movements next time.
    complete = {u for u, a in accounts.items() if a.history_synced_at}
    assert complete == {no_balance, good}


@pytest.mark.parametrize("recent_full", [False, True])
async def test_incomplete_full_history_retries_without_duplicating_valid_movements(
    db: AsyncSession, bank: Any, recent_full: bool
) -> None:
    user_id, [uid] = await make_user(db, 1)
    account = (await accounts_by_uid(db))[uid]
    if recent_full:
        # A connection callback forces a full download even with a recent marker.
        account.history_synced_at = datetime.now(timezone.utc) - timedelta(days=1)
        await db.commit()
    valid = movement("valid")
    old = movement("old", "2020-01-01")
    bank.get_all_transactions.side_effect = [
        [valid, {**old, "amount": None}],
        [valid, old],
    ]
    service = BankingService(db, bank)
    await service._refresh_accounts(
        user_id, [AccountToAsk.of(account, None)], full=True
    )
    await db.commit()
    assert await stored_references(db) == {"valid"}
    assert (await accounts_by_uid(db))[uid].history_synced_at is None

    await service.sync_all(user_id)
    await db.commit()
    assert bank.get_all_transactions.await_args.kwargs["date_from"] is None
    refs = await db.scalars(select(Transaction.entry_reference))
    assert sorted(refs) == ["old", "valid"]
    assert (await accounts_by_uid(db))[uid].history_synced_at is not None


async def test_failed_detection_keeps_the_movements(
    db: AsyncSession, bank: Any
) -> None:
    user_id, uids = await make_user(db, 1)
    with patch.object(recurring, "detect_and_upsert", side_effect=RuntimeError):
        await BankingService(db, bank).sync_all(user_id)
    await db.commit()
    assert await stored_references(db) == set(uids)


@pytest.mark.parametrize(
    ("last_full", "asks_from"),
    [
        (None, None),
        (timedelta(days=8), None),
        # 30 days before the last full download, not before today.
        (timedelta(days=6), timedelta(days=36)),
    ],
)
async def test_only_recent_movements_are_asked_for_after_a_full_download(
    db: AsyncSession,
    bank: Any,
    last_full: timedelta | None,
    asks_from: timedelta | None,
) -> None:
    now = datetime.now(timezone.utc)
    user_id, [uid] = await make_user(db, 1)
    account = (await accounts_by_uid(db))[uid]
    account.history_synced_at = now - last_full if last_full else None
    await db.commit()

    await BankingService(db, bank).sync_all(user_id)
    await db.commit()

    asked = bank.get_all_transactions.await_args.kwargs["date_from"]
    assert asked == ((now - asks_from).date() if asks_from else None)
    stored = (await accounts_by_uid(db))[uid].history_synced_at
    assert stored is not None
    # A partial download must not count as a full one, or the window would slide.
    is_new = stored.replace(tzinfo=timezone.utc) >= now
    assert is_new == (asks_from is None)


async def test_bank_that_rejects_the_date_gets_a_full_request(
    db: AsyncSession, bank: Any
) -> None:
    user_id, [uid] = await make_user(db, 1)
    before = datetime.now(timezone.utc) - timedelta(days=1)
    (await accounts_by_uid(db))[uid].history_synced_at = before
    await db.commit()

    async def picky(_: str, *, date_from: date | None, **__: Any) -> Any:
        if date_from is not None:
            raise EnableBankingAPIError(422, "WRONG_TRANSACTIONS_PERIOD")
        return [movement("old", "2020-01-01")]

    bank.get_all_transactions.side_effect = picky
    await BankingService(db, bank).sync_all(user_id)
    await db.commit()

    assert await stored_references(db) == {"old"}
    stored = (await accounts_by_uid(db))[uid].history_synced_at
    assert stored is not None
    assert stored.replace(tzinfo=timezone.utc) > before


async def test_the_session_survives_a_bank_that_fails_after_connecting(
    db: AsyncSession, bank: Any
) -> None:
    """The authorization code cannot be used twice."""
    user_id, _ = await make_user(db, 0)
    bank.start_authorization.return_value = {"url": "u", "authorization_id": "a"}
    bank.create_session.return_value = {
        "session_id": "new",
        "accounts": [{"uid": "a"}, {"uid": "b"}, {"uid": "a"}],
        "aspsp": {"name": "Mock", "country": "ES"},
    }
    bank.get_account_balances.side_effect = asyncio.CancelledError

    svc = BankingService(db, bank)
    init = await svc.initiate_connection(
        user_id, "Mock", "ES", session_jti="sess-cancel"
    )
    with pytest.raises(asyncio.CancelledError):
        await svc.complete_connection(
            user_id, "code", state=init["state"], session_jti="sess-cancel"
        )
    await db.rollback()

    assert set(await accounts_by_uid(db)) == {"a", "b"}


async def test_connections_are_listed_in_one_query(db: AsyncSession, bank: Any) -> None:
    user_id, uids = await make_user(db, 2)
    other = BankConnection(
        user_id=user_id, bank_name="Empty", bank_country="ES", status="active"
    )
    gone = BankConnection(
        user_id=user_id, bank_name="Gone", bank_country="ES", status="disconnected"
    )
    db.add_all([other, gone])
    synced = datetime(2026, 1, 2, tzinfo=timezone.utc)
    (await accounts_by_uid(db))[uids[1]].last_synced_at = synced
    await db.commit()

    with record_queries(engine_test) as log:
        connections = await BankingService(db, bank).get_connections(user_id)

    assert len(log.statements) == 1
    by_name = {c.bank_name: c for c in connections}
    assert {name: c.accounts_count for name, c in by_name.items()} == {
        "B": 2,
        "Empty": 0,
    }
    last_synced = by_name["B"].last_synced_at
    assert last_synced is not None
    assert last_synced.replace(tzinfo=timezone.utc) == synced
    assert by_name["Empty"].last_synced_at is None


async def last_success(db: AsyncSession, user_id: uuid.UUID) -> datetime | None:
    (connection,) = await BankingService(db).get_connections(user_id)
    return connection.last_success_at and as_aware(connection.last_success_at)


async def test_a_new_balance_with_old_movements_is_not_a_full_update(
    db: AsyncSession, bank: Any
) -> None:
    user_id, [uid] = await make_user(db, 1)
    assert await last_success(db, user_id) is None
    await sync_user(db, bank, user_id, Trigger.USER)
    before = await last_success(db, user_id)
    synced = (await accounts_by_uid(db))[uid].last_synced_at
    assert before is not None and synced is not None

    bank.get_all_transactions.side_effect = TimeoutError
    await sync_user(db, bank, user_id, Trigger.USER)

    again = (await accounts_by_uid(db))[uid].last_synced_at
    assert again is not None and again > synced
    # The one of the last time that worked is kept.
    assert await last_success(db, user_id) == before


async def test_a_bank_without_new_movements_is_up_to_date(
    db: AsyncSession, bank: Any
) -> None:
    user_id, _ = await make_user(db, 1)
    bank.get_all_transactions.side_effect = None
    bank.get_all_transactions.return_value = []
    await sync_user(db, bank, user_id, Trigger.USER)
    assert await last_success(db, user_id) is not None


@pytest.mark.parametrize("balances", [[], [{"balance_type": "ITAV", "amount": None}]])
@pytest.mark.parametrize("had_balance", [True, False])
async def test_an_unusable_balance_only_matters_if_there_was_one(
    db: AsyncSession, bank: Any, balances: list[Any], had_balance: bool
) -> None:
    user_id, [uid] = await make_user(db, 1)
    if had_balance:
        # A balance of zero is a balance too.
        (await accounts_by_uid(db))[uid].balance_amount = Decimal("0.00")
        await db.commit()
    bank.get_account_balances.return_value = balances

    await sync_user(db, bank, user_id, Trigger.USER)

    (connection,) = await BankingService(db).get_connections(user_id)
    assert connection.sync_error == ("failed" if had_balance else None)
    assert (connection.last_success_at is None) == had_balance
    assert await stored_references(db) == {uid}  # The movements are kept
    stored = (await accounts_by_uid(db))[uid]
    assert stored.balance_amount == (Decimal("0.00") if had_balance else None)
    assert stored.last_synced_at is None


async def test_one_failing_account_keeps_its_bank_from_being_up_to_date(
    db: AsyncSession, bank: Any
) -> None:
    user_id, [_, broken] = await make_user(db, 2)
    other = BankConnection(
        user_id=user_id, bank_name="Other", bank_country="ES", status="active"
    )
    db.add(other)
    await db.flush()
    db.add(
        BankAccount(
            user_id=user_id, connection_id=other.id, external_uid="z", currency="EUR"
        )
    )
    await db.commit()

    async def get_movements(uid: str, **_: Any) -> Any:
        if uid == broken:
            raise TimeoutError
        return [movement(uid)]

    bank.get_all_transactions.side_effect = get_movements
    await sync_user(db, bank, user_id, Trigger.USER)

    connections = await BankingService(db).get_connections(user_id)
    updated = {c.bank_name: c.last_success_at is not None for c in connections}
    assert updated == {"B": False, "Other": True}
