"""Two requests at once. Only a real PostgreSQL shows what happens."""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import date
from decimal import Decimal
from typing import Any

import pytest
from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.auth.models import User
from app.banking.models import BankAccount, BankConnection
from app.recurring_charges import service as svc
from app.recurring_charges.models import (
    RecurringCharge,
    RecurringExclusion,
    RecurringOccurrence,
)
from app.recurring_charges.schemas import RecurringCreateRequest
from app.transactions.models import Transaction
from tests.servers import isolated_postgres

Sessions = async_sessionmaker[AsyncSession]
DUE = date(2026, 7, 5)


class Data:
    user_id: uuid.UUID
    payment_id: uuid.UUID
    series: list[uuid.UUID]


@pytest.fixture
async def sessions() -> AsyncIterator[Sessions]:
    async with isolated_postgres() as maker:
        yield maker


@pytest.fixture
async def data(sessions: Sessions) -> Data:
    value = Data()
    async with sessions() as db:
        user = User(
            email=f"{uuid.uuid4()}@example.com",
            name="Persona Inventada",
            hashed_password="hashed",  # noqa: S106
        )
        db.add(user)
        await db.flush()
        bank = BankConnection(
            user_id=user.id,
            bank_name="Banco Inventado",
            bank_country="ES",
            session_id=str(uuid.uuid4()),
            status="active",
        )
        db.add(bank)
        await db.flush()
        account = BankAccount(
            connection_id=bank.id,
            user_id=user.id,
            external_uid=str(uuid.uuid4()),
            name="Cuenta",
            currency="EUR",
        )
        db.add(account)
        await db.flush()
        payment = Transaction(
            account_id=account.id,
            user_id=user.id,
            amount=Decimal("-9.99"),
            currency="EUR",
            date=date(2026, 6, 5),
            credit_debit_indicator="DBIT",
            description="CINE FICTICIO",
            status="BOOK",
        )
        db.add(payment)
        await db.flush()
        value.user_id, value.payment_id, value.series = user.id, payment.id, []
        for name in ("Una", "Otra"):
            created = await svc.create_manual(db, user.id, _request(name))
            value.series.append(created.id)
        await db.commit()
    return value


def _request(name: str, seed: uuid.UUID | None = None) -> RecurringCreateRequest:
    return RecurringCreateRequest(
        display_name=name,
        amount=Decimal("9.99"),
        next_predicted_date=DUE,
        seed_transaction_id=seed,
    )


async def _together(
    sessions: Sessions,
    monkeypatch: pytest.MonkeyPatch,
    step: str,
    calls: list[Callable[[AsyncSession], Awaitable[Any]]],
) -> list[int]:
    """Run the calls at once: none goes past ``step`` until all of them get there."""
    barrier = asyncio.Barrier(len(calls))
    original = getattr(svc, step)

    async def wait(*args: Any, **kwargs: Any) -> Any:
        await barrier.wait()
        return await original(*args, **kwargs)

    async def request(call: Callable[[AsyncSession], Awaitable[Any]]) -> int:
        async with sessions() as db:
            try:
                await call(db)
                await db.commit()
            except HTTPException as error:
                await db.rollback()
                return error.status_code
            return 200

    with monkeypatch.context() as patch:
        patch.setattr(svc, step, wait)
        async with asyncio.timeout(20):
            return sorted(await asyncio.gather(*(request(call) for call in calls)))


async def _count(sessions: Sessions, model: type) -> int:
    async with sessions() as db:
        return await db.scalar(select(func.count()).select_from(model)) or 0


async def test_linking_a_movement_to_two_series(
    sessions: Sessions, data: Data, monkeypatch: pytest.MonkeyPatch
) -> None:
    answers = await _together(
        sessions,
        monkeypatch,
        "_linked_dates",
        [
            lambda db, sid=sid: svc.link_transaction(
                db, data.user_id, sid, data.payment_id
            )
            for sid in data.series
        ],
    )
    assert answers == [200, 409]
    assert await _count(sessions, RecurringOccurrence) == 1


async def test_creating_twice_from_the_same_movement(
    sessions: Sessions, data: Data, monkeypatch: pytest.MonkeyPatch
) -> None:
    def create(db: AsyncSession) -> Awaitable[Any]:
        return svc.create_manual(db, data.user_id, _request("Cine", data.payment_id))

    answers = await _together(sessions, monkeypatch, "_linked_dates", [create, create])
    assert answers == [200, 409]
    assert await _count(sessions, RecurringCharge) == 3


async def test_unlinking_twice(
    sessions: Sessions, data: Data, monkeypatch: pytest.MonkeyPatch
) -> None:
    [series, _other] = data.series
    async with sessions() as db:
        await svc.link_transaction(db, data.user_id, series, data.payment_id)
        await db.commit()

    async def unlink(db: AsyncSession) -> None:
        await svc.unlink_transaction(db, data.user_id, series, data.payment_id)

    answers = await _together(sessions, monkeypatch, "get_by_id", [unlink, unlink])
    assert answers == [200, 200]
    assert await _count(sessions, RecurringOccurrence) == 0
    assert await _count(sessions, RecurringExclusion) == 1


async def test_ignoring_a_hint_twice(sessions: Sessions, data: Data) -> None:
    async def ignore() -> None:
        async with sessions() as db:
            await svc.dismiss_cold_start_hint(db, data.user_id, data.payment_id)
            await db.commit()

    await asyncio.gather(*(ignore() for _ in range(5)))
    assert await _count(sessions, RecurringExclusion) == 1


async def test_reactivating_two_series_with_the_same_key(
    sessions: Sessions, data: Data, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with sessions() as db:
        for series in data.series:
            rc = await db.get(RecurringCharge, series)
            assert rc is not None
            rc.status, rc.series_key = "rejected", "DBIT|CINE|MONTHLY|main"
        await db.commit()

    answers = await _together(
        sessions,
        monkeypatch,
        "_linked_dates",
        [lambda db, sid=sid: svc.resume(db, data.user_id, sid) for sid in data.series],
    )
    assert answers == [200, 409]
