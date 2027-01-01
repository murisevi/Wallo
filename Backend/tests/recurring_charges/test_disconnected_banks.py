"""T3.5 — Which charges are shown when banks are disconnected and connected again."""

from __future__ import annotations

import logging
import uuid
from collections.abc import AsyncIterator
from datetime import timedelta
from decimal import Decimal
from typing import Any

import pytest
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.banking.models import BankAccount, BankConnection
from app.banking.service import BankingService
from app.recurring_charges import service as svc
from app.recurring_charges.models import RecurringCharge
from app.transactions.models import Transaction
from tests.banking.support import FIRST_DAY, add_connection, add_user
from tests.conftest import engine_test

GYM, SHARED, CINEMA = "GIMNASIO", "NETFLIX", "CINECLUB"


@pytest.fixture
async def db() -> AsyncIterator[AsyncSession]:
    # Without autoflush, as in production.
    maker = async_sessionmaker(engine_test, expire_on_commit=False, autoflush=False)
    async with maker() as session:
        yield session


class Banks:
    """Two banks: one pays the gym and the cinema, and both pay the shared charge."""

    user_id: uuid.UUID
    leaving: uuid.UUID
    staying: uuid.UUID


@pytest.fixture
async def banks(db: AsyncSession) -> Banks:
    value = Banks()
    value.user_id = await add_user(db)
    value.leaving = await add_connection(
        db, value.user_id, "a", bank_name="Leaving", payments=(GYM, SHARED, CINEMA)
    )
    value.staying = await add_connection(
        db, value.user_id, "b", bank_name="Staying", payments=(SHARED,)
    )
    await svc.detect_and_upsert(db, value.user_id)
    await db.commit()
    assert await shown(db, value.user_id) == {GYM, SHARED, CINEMA}
    return value


async def charges(db: AsyncSession) -> dict[str, RecurringCharge]:
    rows = await db.scalars(
        select(RecurringCharge).execution_options(populate_existing=True)
    )
    return {row.merchant_key: row for row in rows}


async def statuses(db: AsyncSession, merchant: str) -> list[str]:
    rows = await db.scalars(
        select(RecurringCharge.status).where(RecurringCharge.merchant_key == merchant)
    )
    return sorted(rows)


async def shown(db: AsyncSession, user_id: uuid.UUID) -> set[str]:
    upcoming = await svc.get_upcoming_feed(db, user_id, days=400)
    return {charge.display_name.upper() for charge in upcoming.items}


async def disconnect(db: AsyncSession, banks: Banks) -> None:
    answer = await BankingService(db).disconnect_bank(banks.user_id, banks.leaving)
    assert answer.local_disconnected


async def test_a_confirmed_charge_survives_losing_its_regularity(
    db: AsyncSession, banks: Banks
) -> None:
    before = (await charges(db))[GYM]
    await svc.confirm(db, banks.user_id, before.id)
    rows = await db.scalars(
        select(Transaction)
        .where(Transaction.creditor_name == GYM)
        .order_by(Transaction.date)
    )
    # Only two are left, too far apart to be a pattern.
    for row in rows.all()[1:-1]:
        await db.delete(row)
    await db.flush()
    await db.execute(
        update(Transaction)
        .where(Transaction.creditor_name == GYM, Transaction.date > FIRST_DAY)
        .values(date=FIRST_DAY + timedelta(days=200))
    )
    await db.commit()

    await svc.detect_and_upsert(db, banks.user_id)

    after = (await charges(db))[GYM]
    assert (after.id, after.status, after.user_confirmed) == (
        before.id,
        "active",
        True,
    )
    assert GYM in await shown(db, banks.user_id)


async def test_a_charge_without_movements_is_not_deleted(
    db: AsyncSession, banks: Banks
) -> None:
    """Nothing tells that it belongs to a disconnected bank."""
    db.add(
        RecurringCharge(
            user_id=banks.user_id,
            merchant_key="SEGURO",
            display_name="Seguro",
            amount=Decimal("30.00"),
            currency="EUR",
            periodicity="MONTHLY",
            status="active",
            user_confirmed=True,
            occurrence_count=4,
            next_predicted_date=FIRST_DAY + timedelta(days=110),
            last_seen_date=FIRST_DAY + timedelta(days=80),
        )
    )
    await db.commit()

    await disconnect(db, banks)

    assert await shown(db, banks.user_id) == {SHARED, "SEGURO"}


async def test_imported_payments_do_not_resume_a_suspended_series(
    db: AsyncSession,
) -> None:
    user = await add_user(db)
    await add_connection(
        db, user, "old", bank_name="Santander", status="disconnected", payments=(GYM,)
    )
    await add_connection(db, user, "new", bank_name="Santander")
    accounts = dict(
        (await db.execute(select(BankAccount.external_uid, BankAccount.id))).all()
    )
    series = RecurringCharge(
        user_id=user,
        account_id=accounts["old"],
        merchant_key=GYM,
        display_name=GYM,
        amount=Decimal("9.99"),
        periodicity="MONTHLY",
        status="suspended",
        user_confirmed=True,
        occurrence_count=4,
        last_seen_date=FIRST_DAY + timedelta(days=90),
        next_predicted_date=FIRST_DAY + timedelta(days=120),
    )
    db.add(series)
    await db.flush()
    await db.execute(
        update(Transaction).values(
            account_id=accounts["new"],
            original_account_id=accounts["old"],
            original_status="BOOK",
        )
    )
    await db.commit()

    assert await svc._paid_merchants(db, user, disconnected=False) == set()
    await svc.detect_and_upsert(db, user)
    await db.commit()
    assert await statuses(db, GYM) == ["suspended"]
    assert (await charges(db))[GYM].id == series.id
    assert await shown(db, user) == set()


async def test_the_charges_of_a_bank_leave_and_come_back_with_it(
    db: AsyncSession, banks: Banks
) -> None:
    before = await charges(db)
    await svc.confirm(db, banks.user_id, before[GYM].id)
    await svc.dismiss(db, banks.user_id, before[CINEMA].id)
    await db.commit()

    await disconnect(db, banks)

    assert await shown(db, banks.user_id) == {SHARED}
    stored = await charges(db)
    assert (stored[GYM].id, stored[GYM].status) == (before[GYM].id, "suspended")
    assert (stored[CINEMA].id, stored[CINEMA].status) == (
        before[CINEMA].id,
        "rejected",
    )
    # Each bank paid its own, so only one of them leaves.
    assert await statuses(db, SHARED) == ["active", "suspended"]
    # Pressing the button on a page that was already open does not bring it back.
    await svc.confirm(db, banks.user_id, before[GYM].id)
    assert await shown(db, banks.user_id) == {SHARED}

    await db.execute(
        update(BankConnection)
        .where(BankConnection.id == banks.leaving)
        .values(status="active")
    )
    await svc.detect_and_upsert(db, banks.user_id)
    await db.commit()

    assert await shown(db, banks.user_id) == {GYM, SHARED}
    stored = await charges(db)
    assert stored[GYM].id == before[GYM].id
    assert stored[GYM].user_confirmed
    assert await statuses(db, SHARED) == ["active", "active"]
    assert stored[CINEMA].status == "rejected"


@pytest.mark.parametrize("broken", ["detection", "everything"])
async def test_a_failure_does_not_leave_the_charges_of_the_bank_on_screen(
    db: AsyncSession,
    banks: Banks,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    broken: str,
) -> None:
    def fail(*_: Any, **__: Any) -> None:
        raise RuntimeError(f"PRIVATE {GYM}")

    with monkeypatch.context() as patch, caplog.at_level(logging.DEBUG, logger="app"):
        patch.setattr(svc, "detect_option_c", fail)
        if broken == "everything":
            patch.setattr(svc, "_suspend_without_detecting", fail)
        await disconnect(db, banks)

    status = await db.scalar(
        select(BankConnection.status).where(BankConnection.id == banks.leaving)
    )
    assert status == "disconnected"
    # Without knowing whose they are, better to hide them all for a while.
    expected = set() if broken == "everything" else {SHARED}
    assert await shown(db, banks.user_id) == expected
    assert "code=RuntimeError" in caplog.text
    assert "PRIVATE" not in caplog.text

    await svc.detect_and_upsert(db, banks.user_id)
    assert await shown(db, banks.user_id) == {SHARED}


async def test_other_users_keep_their_charges(db: AsyncSession, banks: Banks) -> None:
    other = await add_user(db)
    await add_connection(db, other, "c", bank_name="Other", payments=(GYM,))
    await svc.detect_and_upsert(db, other)
    await db.commit()

    await disconnect(db, banks)

    assert await shown(db, other) == {GYM}
