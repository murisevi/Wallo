"""What the table of the refunds accepts, and how it is created and removed."""

import uuid
from collections.abc import AsyncGenerator
from typing import Any

import pytest
import sqlalchemy as sa
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import delete, func, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import Base
from app.refunds.models import Refund
from app.transactions.models import Transaction
from tests.conftest import TestSessionLocal
from tests.recurring_charges.test_migration_and_schema import _migrate
from tests.servers import empty_postgres, isolated_postgres
from tests.transfers.factories import add_account, add_user, movement

BEFORE, REVISION = "e6f7a8b9c0d1", "a7c4e1b9d2f6"


@pytest.fixture(params=["sqlite", "postgres"])
async def db(request: pytest.FixtureRequest) -> AsyncGenerator[AsyncSession, None]:
    if request.param == "sqlite":
        async with TestSessionLocal() as session:
            # Off by default. The application only runs on PostgreSQL.
            await session.execute(text("PRAGMA foreign_keys = ON"))
            yield session
    else:
        async with isolated_postgres() as sessions, sessions() as session:
            yield session


async def add_movements(db: AsyncSession) -> tuple[uuid.UUID, uuid.UUID, uuid.UUID]:
    """The user, a charge and the money that comes back."""
    user_id = await add_user(db)
    account = await add_account(db, user_id, "Uno")
    charge = movement(account, "-20.00", other="Tienda")
    refund = movement(account, "20.00", other="Tienda")
    db.add_all([charge, refund])
    await db.flush()
    return user_id, charge.id, refund.id


async def is_accepted(db: AsyncSession, **values: Any) -> bool:
    try:
        async with db.begin_nested():
            db.add(Refund(**values))
    except IntegrityError:
        return False
    return True


async def count(db: AsyncSession) -> int | None:
    return await db.scalar(select(func.count()).select_from(Refund))


@pytest.mark.parametrize(
    ("status", "without_charge", "with_charge"),
    [
        ("returned", False, True),
        ("refund", True, True),
        ("rejected", True, False),
        ("pending", False, False),
    ],
)
async def test_each_status_has_a_charge_or_not(
    db: AsyncSession, status: str, without_charge: bool, with_charge: bool
) -> None:
    user_id, charge, refund = await add_movements(db)
    row = {"user_id": user_id, "refund_id": refund, "status": status}

    assert await is_accepted(db, **row) is without_charge
    await db.execute(delete(Refund))
    assert await is_accepted(db, **row, charge_id=charge) is with_charge


async def test_a_movement_is_in_one_refund_at_most(db: AsyncSession) -> None:
    user_id, charge, refund = await add_movements(db)
    _, other_charge, other_refund = await add_movements(db)
    _, _, unknown = await add_movements(db)
    _, _, also_unknown = await add_movements(db)

    async def accepts(refund_id: uuid.UUID, charge_id: uuid.UUID | None) -> bool:
        return await is_accepted(
            db,
            user_id=user_id,
            refund_id=refund_id,
            charge_id=charge_id,
            status="refund",
        )

    assert await accepts(refund, charge)
    assert not await accepts(refund, other_charge)
    assert not await accepts(other_refund, charge)
    # Those without a known charge do not get in the way of each other.
    assert await accepts(unknown, None)
    assert await accepts(also_unknown, None)


@pytest.mark.parametrize("which", ["charge", "refund"])
async def test_a_refund_goes_with_its_movements(db: AsyncSession, which: str) -> None:
    user_id, charge, refund = await add_movements(db)
    assert await is_accepted(
        db, user_id=user_id, refund_id=refund, charge_id=charge, status="refund"
    )

    deleted = charge if which == "charge" else refund
    await db.execute(delete(Transaction).where(Transaction.id == deleted))

    assert await count(db) == 0


async def test_the_migration_only_adds_and_removes_its_table() -> None:
    def run(connection: sa.Connection) -> None:
        def tables() -> set[str]:
            return set(sa.inspect(connection).get_table_names())

        _migrate(connection, BEFORE)
        before = tables()
        _migrate(connection, REVISION)
        assert tables() - before == {"refunds"}
        context = MigrationContext.configure(connection, opts={"compare_type": True})
        assert not [
            difference
            for difference in compare_metadata(context, Base.metadata)
            if "refunds" in str(difference)
        ]
        checks = sa.inspect(connection).get_check_constraints("refunds")
        assert {check["name"] for check in checks} == {
            "ck_refunds_status",
            "ck_refunds_returned_has_charge",
            "ck_refunds_rejected_has_no_charge",
        }

        _migrate(connection, BEFORE)
        assert tables() == before
        _migrate(connection, REVISION)
        assert "refunds" in tables()

    async with empty_postgres() as engine, engine.connect() as connection:
        await connection.run_sync(run)
        await connection.rollback()
