"""What only a real PostgreSQL shows. ``alembic check`` does not compare it."""

import asyncio
import os
import sys
import uuid
from collections.abc import AsyncGenerator
from typing import Any

import pytest
from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from app.transactions.models import Transaction
from app.transfers.models import Transfer
from tests.transfers.factories import add_account, add_user, movement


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
