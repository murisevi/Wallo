"""What only a real PostgreSQL shows. ``alembic check`` does not compare it."""

import asyncio
import os
import sys
import uuid
from collections.abc import AsyncGenerator
from dataclasses import dataclass
from decimal import Decimal
from typing import Any
from unittest.mock import create_autospec, patch

import pytest
from fastapi import HTTPException
from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.auth.models import User
from app.banking.client import EnableBankingClient
from app.banking.models import BankAccount
from app.banking.service import AccountToAsk, BankingService
from app.transactions.models import Transaction
from app.transfers import savings, service
from app.transfers.models import SavingsBalance, Transfer
from tests.transfers.factories import DAY, add_account, add_user, movement
from tests.transfers.factories import savings as savings_movement


@pytest.fixture
async def db() -> AsyncGenerator[AsyncSession, None]:
    """A migrated PostgreSQL test database. Nothing is committed."""
    url = os.getenv("WALLO_TEST_POSTGRES_URL")
    if not url:
        pytest.skip("Set WALLO_TEST_POSTGRES_URL to a migrated PostgreSQL test DB")
    engine = create_async_engine(url)
    try:
        async with AsyncSession(engine) as session:
            yield session
    finally:
        await engine.dispose()


async def add_halves(db: AsyncSession) -> tuple[uuid.UUID, uuid.UUID, uuid.UUID]:
    """The user, what they sent and what they received."""
    user_id = await add_user(db)
    sent = movement(await add_account(db, user_id, "Uno"), "-500.00")
    received = movement(await add_account(db, user_id, "Dos"), "500.00")
    db.add_all([sent, received])
    await db.flush()
    return user_id, sent.id, received.id


async def is_rejected(db: AsyncSession, constraint: str, **values: Any) -> bool:
    try:
        async with db.begin_nested():
            db.add(Transfer(reason="manual", **values))
    except IntegrityError as error:
        assert constraint in str(error.orig)
        return True
    return False


async def test_a_half_belongs_to_one_transfer_at_most(db: AsyncSession) -> None:
    user_id, sent, received = await add_halves(db)

    async def fails(constraint: str, **values: Any) -> bool:
        return await is_rejected(db, constraint, user_id=user_id, **values)

    # What was rejected does not take the movement, however many times it happened.
    for _ in range(2):
        assert not await fails(
            "", outflow_id=sent, inflow_id=received, status="rejected"
        )
    assert not await fails("", outflow_id=sent, inflow_id=received)
    assert await fails("uq_transfers_outflow_id", outflow_id=sent)
    assert await fails("uq_transfers_inflow_id", inflow_id=received)
    # Several can lack the same half.
    others = [await add_halves(db) for _ in range(2)]
    for other_user, other_sent, _ in others:
        assert not await is_rejected(db, "", user_id=other_user, outflow_id=other_sent)


async def test_a_transfer_has_a_half_and_a_known_status(db: AsyncSession) -> None:
    user_id, sent, _ = await add_halves(db)

    assert await is_rejected(db, "ck_transfers_has_a_half", user_id=user_id)
    assert await is_rejected(
        db, "ck_transfers_status", user_id=user_id, outflow_id=sent, status="pending"
    )


@pytest.mark.parametrize("half", [0, 1])
async def test_a_transfer_goes_with_its_movements(db: AsyncSession, half: int) -> None:
    user_id, *halves = await add_halves(db)
    db.add(
        Transfer(
            user_id=user_id,
            outflow_id=halves[0],
            inflow_id=halves[1],
            reason="own_name",
        )
    )
    await db.flush()

    await db.execute(delete(Transaction).where(Transaction.id == halves[half]))

    count = select(func.count()).where(Transfer.user_id == user_id)
    assert await db.scalar(count) == 0


async def test_the_command_runs_on_its_own(db: AsyncSession) -> None:
    """The other tests import the whole app, which hides a missing model."""
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-m",
        "app.transfers.backfill",
        env={**os.environ, "DATABASE_URL": os.environ["WALLO_TEST_POSTGRES_URL"]},
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    output, errors = await process.communicate()

    assert process.returncode == 0, errors.decode()
    assert "No se ha guardado nada" in output.decode()


# ── At the same time ──────────────────────────────────────────────────────────


@dataclass
class Shared:
    """A user whose data is committed, for several sessions to work with it."""

    sessions: async_sessionmaker[AsyncSession]
    user_id: uuid.UUID
    one: BankAccount
    other: BankAccount


@pytest.fixture
async def shared() -> AsyncGenerator[Shared, None]:
    url = os.getenv("WALLO_TEST_POSTGRES_URL")
    if not url:
        pytest.skip("Set WALLO_TEST_POSTGRES_URL to a migrated PostgreSQL test DB")
    engine = create_async_engine(url)
    sessions = async_sessionmaker(engine, expire_on_commit=False, autoflush=False)
    async with sessions.begin() as db:
        user_id = await add_user(db)
        one, other = [await add_account(db, user_id, bank) for bank in ("Uno", "Dos")]
    try:
        yield Shared(sessions, user_id, one, other)
    finally:
        async with sessions.begin() as db:
            await db.execute(delete(User).where(User.id == user_id))
        await engine.dispose()


async def test_two_syncs_that_overlap_link_everything_once(
    shared: Shared, caplog: pytest.LogCaptureFixture
) -> None:
    """Two concurrent bank syncs race into the write phase and link everything once.

    With T3.5, ``_lock_connections`` serializes the post-download write phase per user,
    so the second sync waits until the first commits and then links the crossing pair.
    """
    async with shared.sessions.begin() as db:
        for amount in range(1, 6):
            db.add(movement(shared.one, f"-{amount}.00"))
            db.add(movement(shared.other, f"{amount}.00"))
    both_have_downloaded = asyncio.Barrier(2)

    async def sync(account: BankAccount, indicator: str, name: str) -> None:
        bank = create_autospec(EnableBankingClient, instance=True)
        bank.get_account_balances.return_value = []

        async def fetch_transactions(*_args: Any, **_kwargs: Any) -> list[Any]:
            await both_have_downloaded.wait()
            return [
                {
                    "entry_reference": uuid.uuid4().hex,
                    "amount": Decimal("500.00"),
                    "booking_date": DAY.isoformat(),
                    "credit_debit_indicator": indicator,
                    "status": "BOOK",
                    name: account.name,
                }
            ]

        bank.get_all_transactions.side_effect = fetch_transactions
        async with shared.sessions() as db:
            stored = await db.get_one(BankAccount, account.id)
            await BankingService(db, bank)._refresh_accounts(
                shared.user_id, [AccountToAsk.of(stored, None)]
            )
            await db.commit()

    async with asyncio.timeout(20):
        await asyncio.gather(
            sync(shared.one, "DBIT", "creditor_name"),
            sync(shared.other, "CRDT", "debtor_name"),
        )

    async with shared.sessions() as db:
        mine = Transfer.user_id == shared.user_id
        pairs = (
            await db.execute(
                select(Transfer.outflow_id, Transfer.inflow_id).where(mine)
            )
        ).all()
        stored = await db.scalar(
            select(func.count()).where(Transaction.user_id == shared.user_id)
        )
    # A deadlock would only show here: PostgreSQL cancels one of them.
    assert "banking_transfer_matching_failed" not in caplog.text
    assert stored == 12
    assert len({half for pair in pairs for half in pair}) == 12
    assert len(pairs) == 6


async def test_concurrent_match_transfers_links_everything_once(
    shared: Shared,
) -> None:
    """Two direct ``match_transfers`` calls (e.g. backfill) serialize cleanly."""
    async with shared.sessions.begin() as db:
        for amount in range(1, 6):
            db.add(movement(shared.one, f"-{amount}.00"))
            db.add(movement(shared.other, f"{amount}.00"))
    ready = asyncio.Barrier(2)

    async def run_match() -> None:
        async with shared.sessions() as db:
            await ready.wait()
            await service.match_transfers(db, shared.user_id)
            await db.commit()

    async with asyncio.timeout(20):
        await asyncio.gather(run_match(), run_match())

    async with shared.sessions() as db:
        pairs = (
            await db.execute(
                select(Transfer.outflow_id, Transfer.inflow_id).where(
                    Transfer.user_id == shared.user_id
                )
            )
        ).all()
    assert len(pairs) == 5
    assert len({half for pair in pairs for half in pair}) == 10


async def test_two_links_of_the_same_movement(shared: Shared) -> None:
    sent = movement(shared.one, "-500.00")
    options = [movement(shared.other, "500.00") for _ in range(2)]
    async with shared.sessions.begin() as db:
        db.add_all([sent, *options])

    async def link(other: Transaction) -> int:
        async with shared.sessions() as db:
            try:
                await service.link_transfer(db, shared.user_id, sent.id, other.id)
            except HTTPException as error:
                return error.status_code
            await asyncio.sleep(0.1)  # The other one is already waiting
            await db.commit()
            return 201

    async with asyncio.timeout(20):
        assert sorted(await asyncio.gather(*map(link, options))) == [201, 409]


async def test_sync_and_correct_savings_do_not_deadlock(
    shared: Shared, caplog: pytest.LogCaptureFixture
) -> None:
    """Sync locks bank_accounts then users; correcting savings locks users then FK."""
    async with shared.sessions.begin() as db:
        revolut = await add_account(db, shared.user_id, "Revolut")
        moved = savings_movement(revolut, "-600.00")
        db.add(moved)
        await db.flush()
        db.add(Transfer(user_id=shared.user_id, outflow_id=moved.id, reason="product"))

    both_hold_first_lock = asyncio.Barrier(2)
    match = service.match_transfers
    lock = service.lock_transfers

    async def sync_match(db: AsyncSession, user_id: uuid.UUID) -> Any:
        await both_hold_first_lock.wait()
        return await match(db, user_id)

    async def savings_lock(db: AsyncSession, user_id: uuid.UUID) -> None:
        await lock(db, user_id)
        await both_hold_first_lock.wait()

    async def run_sync() -> None:
        bank = create_autospec(EnableBankingClient, instance=True)
        bank.get_account_balances.return_value = []
        bank.get_all_transactions.return_value = []
        async with shared.sessions() as db:
            stored = await db.get_one(BankAccount, revolut.id)
            await BankingService(db, bank)._refresh_accounts(
                shared.user_id, [AccountToAsk.of(stored, None)]
            )
            await db.commit()

    async def run_correct() -> None:
        async with shared.sessions() as db:
            await savings.correct_savings(
                db, shared.user_id, revolut.id, "savings_account", Decimal("605.00")
            )
            await db.commit()

    with (
        patch.object(service, "match_transfers", sync_match),
        patch.object(savings, "lock_transfers", savings_lock),
    ):
        async with asyncio.timeout(20):
            await asyncio.gather(run_sync(), run_correct())

    assert "banking_transfer_matching_failed" not in caplog.text
    async with shared.sessions() as db:
        stored = await db.scalar(
            select(SavingsBalance).where(SavingsBalance.account_id == revolut.id)
        )
        assert stored is not None
        assert stored.amount == Decimal("605.00")


async def test_savings_balance_goes_with_its_account(db: AsyncSession) -> None:
    user_id = await add_user(db)
    revolut = await add_account(db, user_id, "Revolut")
    db.add(
        SavingsBalance(
            account_id=revolut.id,
            product="savings_account",
            user_id=user_id,
            amount=Decimal("200.00"),
            as_of=DAY,
        )
    )
    await db.flush()

    await db.execute(delete(BankAccount).where(BankAccount.id == revolut.id))

    count = select(func.count()).where(SavingsBalance.user_id == user_id)
    assert await db.scalar(count) == 0
