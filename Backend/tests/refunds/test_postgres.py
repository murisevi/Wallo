"""Several at once, which only a real PostgreSQL shows."""

import asyncio
import os
import sys
import uuid
from collections.abc import AsyncGenerator, Awaitable, Callable
from dataclasses import dataclass

import pytest
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.auth.models import User
from app.banking.models import BankAccount
from app.categories.models import Category
from app.categories.service import correct_category
from app.refunds import service
from app.transactions.models import Transaction
from tests.refunds.factories import answer, links, movement, sync
from tests.transfers.factories import add_account, add_user

Step = Callable[[AsyncSession], Awaitable[None]]


@dataclass
class Shared:
    """A user whose data is committed, for several sessions to work with it."""

    sessions: async_sessionmaker[AsyncSession]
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
        yield Shared(sessions, one, other)
    finally:
        async with sessions.begin() as db:
            await db.execute(delete(User).where(User.id == user_id))
        await engine.dispose()


async def test_the_command_runs_on_its_own() -> None:
    """The other tests import the whole app, which hides a missing model."""
    url = os.getenv("WALLO_TEST_POSTGRES_URL")
    if not url:
        pytest.skip("Set WALLO_TEST_POSTGRES_URL to a migrated PostgreSQL test DB")
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-m",
        "app.refunds.backfill",
        env={**os.environ, "DATABASE_URL": url},
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    output, errors = await process.communicate()

    assert process.returncode == 0, errors.decode()
    assert "No se ha guardado nada" in output.decode()


async def test_two_syncs_link_everything_once(
    shared: Shared, caplog: pytest.LogCaptureFixture
) -> None:
    async with shared.sessions.begin() as db:
        for account in (shared.one, shared.other):
            for amount in range(1, 6):
                db.add(movement(account, f"-{amount}.00"))
                db.add(movement(account, f"{amount}.00", 1))

    async def run(account: BankAccount) -> None:
        async with shared.sessions() as db:
            await sync(db, account, answer("-50.00"), answer("50.00", 1))
            await db.commit()

    async with asyncio.timeout(20):
        await asyncio.gather(run(shared.one), run(shared.other))

    assert "failed" not in caplog.text
    async with shared.sessions() as db:
        found = await links(db, shared.one.user_id)
    assert len(found) == len({charge for _, charge, _ in found if charge}) == 12


async def test_two_matches_at_once_link_everything_once(shared: Shared) -> None:
    """Without the locks of a sync, which already make one wait for the other."""
    async with shared.sessions.begin() as db:
        for amount in range(1, 6):
            db.add(movement(shared.one, f"-{amount}.00"))
            db.add(movement(shared.one, f"{amount}.00", 1))
    ready = asyncio.Barrier(2)

    async def match() -> None:
        async with shared.sessions() as db:
            await ready.wait()
            await service.match_refunds(db, shared.one.user_id)
            await asyncio.sleep(0.1)  # The other one is already waiting
            await db.commit()

    async with asyncio.timeout(20):
        await asyncio.gather(match(), match())

    async with shared.sessions() as db:
        assert len(await links(db, shared.one.user_id)) == 5


async def one_after_the_other(shared: Shared, *steps: Step) -> None:
    """Do both at once. The second one has to wait until the first one commits."""

    async def second() -> None:
        async with shared.sessions() as db:
            await steps[1](db)
            await db.commit()

    async with shared.sessions() as db, asyncio.timeout(20):
        await steps[0](db)
        other = asyncio.create_task(second())
        done, _ = await asyncio.wait({other}, timeout=0.5)
        assert not done
        await db.commit()
        await other


@pytest.mark.parametrize("first", ["user", "bank"])
async def test_a_rejection_during_a_sync_stays(
    shared: Shared, first: str, caplog: pytest.LogCaptureFixture
) -> None:
    user_id = shared.one.user_id
    refund = movement(shared.one, "20.00", 2)
    async with shared.sessions.begin() as db:
        db.add_all([movement(shared.one, "-20.00"), refund])
    async with shared.sessions.begin() as db:
        await service.match_refunds(db, user_id)

    async def reject(db: AsyncSession) -> None:
        await service.reject_refund(db, user_id, refund.id)

    async def download(db: AsyncSession) -> None:
        await sync(db, shared.one, answer("-7.00", 3))

    steps = (reject, download) if first == "user" else (download, reject)
    await one_after_the_other(shared, *steps)

    assert "failed" not in caplog.text
    async with shared.sessions() as db:
        assert await links(db, user_id) == {(refund.id, None, "rejected")}


@pytest.mark.parametrize("refund_is", ["new", "confirmed"])
@pytest.mark.parametrize("first", ["user", "bank"])
async def test_correcting_a_category_during_a_sync(
    shared: Shared, first: str, refund_is: str, caplog: pytest.LogCaptureFixture
) -> None:
    """The user corrects a charge, and so another payment that the bank also changes.

    The sync links the charge with its refund. If each one waited for the other,
    PostgreSQL would cancel one of them, and it could be the one of the user.
    """
    account = shared.one
    charge = movement(account, "-20.00", entry_reference="charge")
    category = Category(
        name="Inventada",
        type="expense",
        icon="x",
        is_custom=True,
        user_id=account.user_id,
    )
    refund = answer("20.00", 2, "refund")
    payment = answer("-9.00", 1, "payment")
    changes = [refund] if refund_is == "new" else [refund, payment]
    async with shared.sessions() as db:
        db.add_all([charge, category])
        await db.flush()
        if refund_is == "confirmed":
            await sync(db, account, *({**each, "status": "PDNG"} for each in changes))
        else:
            await sync(db, account, payment)
        await db.commit()

    async def correct(db: AsyncSession) -> None:
        await correct_category(db, account.user_id, charge.id, category.id)

    async def download(db: AsyncSession) -> None:
        await sync(db, account, *changes)

    steps = (correct, download) if first == "user" else (download, correct)
    await one_after_the_other(shared, *steps)

    assert "failed" not in caplog.text
    async with shared.sessions() as db:
        [(_, linked, status)] = await links(db, account.user_id)
        assert (linked, status) == (charge.id, "refund")
        corrected = select(func.count()).where(Transaction.category_id == category.id)
        assert await db.scalar(corrected) == 2


async def test_a_correction_and_a_sync_never_wait_for_each_other(
    shared: Shared, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """The sync links the charge that the user is correcting, and goes first.

    The correction has already locked it, and needs what the sync locks to link too.
    """
    account = shared.one
    charge = movement(account, "-20.00")
    async with shared.sessions.begin() as db:
        category = Category(
            name="Inventada",
            type="expense",
            icon="x",
            is_custom=True,
            user_id=account.user_id,
        )
        db.add_all([charge, category])
    is_locked, may_link = asyncio.Event(), asyncio.Event()

    async def match(db: AsyncSession, user_id: uuid.UUID) -> object:
        is_locked.set()
        await may_link.wait()
        return await service.match_refunds(db, user_id)

    monkeypatch.setattr("app.categories.service.match_refunds", match)

    async def correct() -> None:
        async with shared.sessions.begin() as db:
            await correct_category(db, account.user_id, charge.id, category.id)

    async with asyncio.timeout(10), asyncio.TaskGroup() as tasks:
        tasks.create_task(correct())
        await is_locked.wait()
        async with shared.sessions() as db:
            await sync(db, account, answer("20.00", 2, "refund"))
            may_link.set()
            await db.commit()

    assert "failed" not in caplog.text
    async with shared.sessions() as db:
        [(_, linked, status)] = await links(db, account.user_id)
        assert (linked, status) == (charge.id, "refund")
        assert (await db.get_one(Transaction, charge.id)).category_id == category.id
