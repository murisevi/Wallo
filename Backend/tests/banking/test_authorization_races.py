"""T3.4 / T3.5 — Authorizations that cross with the cleanup and with a disconnection."""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any

import pytest
from fastapi import HTTPException
from sqlalchemy import func, select, text, update
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql import Delete

from app.banking.models import (
    BankAccount,
    BankConnection,
    BankOAuthState,
    BankSessionClosure,
)
from app.banking.service import BankingService, cleanup_abandoned_authorizations
from app.transactions.models import Transaction
from tests.banking.support import (
    JTI,
    Sessions,
    add_connection,
    add_user,
    bank_session,
    make_bank,
    movement,
)

FOUR_MOVEMENTS = [movement(f"r{i}") for i in range(4)]


def _now() -> datetime:
    return datetime.now(timezone.utc)


async def _start(
    sessions: Sessions,
    bank: Any,
    user_id: uuid.UUID,
    *,
    bank_name: str = "BBVA",
    renews: uuid.UUID | None = None,
) -> str:
    """Leave for the bank. Returns the state to come back with."""
    async with sessions() as db:
        started = await BankingService(db, bank).initiate_connection(
            user_id,
            bank_name,
            "ES",
            session_jti=JTI,
            operation="renew" if renews else "connect",
            source_connection_id=renews,
        )
        await db.commit()
        return started["state"]


async def _come_back(
    sessions: Sessions, bank: Any, user_id: uuid.UUID, state: str
) -> int:
    """Finish what ``_start`` began. Returns how many accounts were connected."""
    async with sessions() as db:
        accounts = await BankingService(db, bank).complete_connection(
            user_id, "code", state=state, session_jti=JTI
        )
        return len(accounts)


async def _disconnect(
    sessions: Sessions, bank: Any, user_id: uuid.UUID, connection_id: uuid.UUID
) -> None:
    async with sessions() as db:
        await BankingService(db, bank).disconnect_bank(user_id, connection_id)


async def _count(sessions: Sessions, model: type) -> int:
    async with sessions() as db:
        return await db.scalar(select(func.count()).select_from(model)) or 0


async def _statuses(sessions: Sessions) -> dict[uuid.UUID, str]:
    async with sessions() as db:
        rows = await db.execute(select(BankConnection.id, BankConnection.status))
        return {id_: status for id_, status in rows}


# ── The cleanup ──────────────────────────────────────────────────────────────


async def _add_abandoned(
    sessions: Sessions, *, state_status: str = "expired"
) -> tuple[uuid.UUID, uuid.UUID]:
    """A pending connection that nobody finished an hour ago."""
    async with sessions() as db:
        user_id = await add_user(db)
        connection_id = await add_connection(db, user_id, status="pending")
        db.add(
            BankOAuthState(
                state_hash=uuid.uuid4().hex,
                user_id=user_id,
                session_jti=JTI,
                connection_id=connection_id,
                bank_name="BBVA",
                bank_country="ES",
                redirect_url="https://localhost/banking/callback",
                status=state_status,
                expires_at=_now() - timedelta(hours=1),
            )
        )
        await db.commit()
    return user_id, connection_id


async def _activate_with_movements(
    db: AsyncSession, user_id: uuid.UUID, connection_id: uuid.UUID
) -> None:
    """What coming back from the bank stores. Does not commit."""
    await db.execute(
        update(BankConnection)
        .where(BankConnection.id == connection_id)
        .values(status="active", session_id=f"session-{connection_id}")
    )
    account = BankAccount(
        user_id=user_id,
        connection_id=connection_id,
        external_uid=f"uid-{connection_id}",
        currency="EUR",
    )
    db.add(account)
    await db.flush()
    db.add_all(
        Transaction(
            user_id=user_id,
            account_id=account.id,
            amount=Decimal("-1.00"),
            currency="EUR",
            date=_now().date(),
            credit_debit_indicator="DBIT",
            status="BOOK",
        )
        for _ in range(4)
    )
    await db.flush()


class InterruptedSession(AsyncSession):
    """Lets something else happen right before its first DELETE."""

    interruption: Callable[[], Awaitable[None]] | None = None

    async def execute(self, statement: Any, *args: Any, **kwargs: Any) -> Any:
        if isinstance(statement, Delete) and self.interruption is not None:
            interruption, self.interruption = self.interruption, None
            await interruption()
        return await super().execute(statement, *args, **kwargs)


def _interrupted(
    sessions: Sessions, interruption: Callable[[], Awaitable[None]]
) -> InterruptedSession:
    db = InterruptedSession(
        bind=sessions.kw["bind"], expire_on_commit=False, autoflush=False
    )
    db.interruption = interruption
    return db


async def test_a_connection_cannot_be_activated_while_it_is_being_deleted(
    postgres: Sessions,
) -> None:
    """The row that was chosen used to be free until its DELETE.

    Activated in between, it was deleted with the four movements it had just received.
    """
    user_id, connection_id = await _add_abandoned(postgres)
    outcome: list[str] = []

    async def activate() -> None:
        async with postgres() as db:
            await db.execute(text("SET LOCAL lock_timeout = '300ms'"))
            try:
                await _activate_with_movements(db, user_id, connection_id)
                await db.commit()
            except DBAPIError:
                await db.rollback()
                outcome.append("excluded")
            else:
                outcome.append("activated")

    async with _interrupted(postgres, activate) as db:
        cleaned = await cleanup_abandoned_authorizations(db)
        await db.commit()

    movements = await _count(postgres, Transaction)
    assert movements == (4 if outcome == ["activated"] else 0), "Movements were lost"
    assert (outcome, cleaned) == (["excluded"], 1)
    assert await _statuses(postgres) == {}


async def test_the_cleanup_skips_a_connection_that_is_being_activated(
    postgres: Sessions,
) -> None:
    user_id, connection_id = await _add_abandoned(postgres)
    await _add_abandoned(postgres)

    async with postgres() as activation:
        await _activate_with_movements(activation, user_id, connection_id)
        async with postgres() as db:
            # Without waiting for the activation, which has not finished.
            async with asyncio.timeout(5):
                assert await cleanup_abandoned_authorizations(db) == 1
            await db.commit()
        await activation.commit()

    assert await _statuses(postgres) == {connection_id: "active"}
    assert await _count(postgres, Transaction) == 4


async def test_the_delete_checks_again_that_nobody_is_exchanging_the_code(
    postgres: Sessions,
) -> None:
    _, connection_id = await _add_abandoned(postgres)

    async def exchange() -> None:
        async with postgres.begin() as db:
            await db.execute(update(BankOAuthState).values(status="consumed"))

    async with _interrupted(postgres, exchange) as db:
        assert await cleanup_abandoned_authorizations(db) == 0
        await db.commit()

    assert await _statuses(postgres) == {connection_id: "pending"}


async def test_a_code_that_is_claimed_at_the_last_moment_is_respected(
    postgres: Sessions,
) -> None:
    """The claim is not committed yet, and by now its state has expired."""
    _, connection_id = await _add_abandoned(postgres, state_status="pending")

    async with postgres() as claim:
        await claim.execute(update(BankOAuthState).values(status="consumed"))
        async with postgres() as db:
            async with asyncio.timeout(5):
                assert await cleanup_abandoned_authorizations(db) == 0
            await db.commit()
        await claim.commit()

    assert await _statuses(postgres) == {connection_id: "pending"}


async def test_a_slow_exchange_survives_the_cleanup(committed: Sessions) -> None:
    async with committed() as db:
        user_id = await add_user(db)
    bank = make_bank()
    bank.get_all_transactions.return_value = FOUR_MOVEMENTS
    state = await _start(committed, bank, user_id)

    async def slow(_: str) -> dict[str, Any]:
        async with committed() as db:
            later = _now() + timedelta(hours=2)
            assert await cleanup_abandoned_authorizations(db, now=later) == 0
            await db.commit()
        return bank_session("new", "uid")

    bank.create_session.side_effect = slow

    assert await _come_back(committed, bank, user_id, state) == 1

    assert set((await _statuses(committed)).values()) == {"active"}
    assert await _count(committed, Transaction) == 4


async def test_the_cleanup_deletes_only_what_was_abandoned(committed: Sessions) -> None:
    async with committed() as db:
        user_id = await add_user(db)
        kept = {
            await add_connection(db, user_id, "a", session_id="s1"),
            await add_connection(db, user_id, "b", status="expired", session_id="s2"),
            await add_connection(db, user_id, "c", status="disconnected"),
            # Pending, but with an account that was adopted.
            await add_connection(db, user_id, "d", status="pending"),
        }
    bank = make_bank()
    await _start(committed, bank, user_id, bank_name="Abandoned")
    async with committed() as db:
        assert await cleanup_abandoned_authorizations(db) == 0  # There is still time
        later = _now() + timedelta(hours=1)
        assert await cleanup_abandoned_authorizations(db, now=later) == 1
        await db.commit()

    assert set(await _statuses(committed)) == kept
    assert await _count(committed, BankAccount) == 4
    assert await _count(committed, BankOAuthState) == 0


async def test_an_exchange_lost_with_the_server_is_cleaned_a_day_later(
    committed: Sessions,
) -> None:
    async with committed() as db:
        user_id = await add_user(db)
    bank = make_bank()
    await _start(committed, bank, user_id)
    async with committed() as db:
        await db.execute(
            update(BankOAuthState).values(status="consumed", consumed_at=_now())
        )
        await db.commit()
        for hours, expected in ((23, 0), (25, 1)):
            later = _now() + timedelta(hours=hours)
            assert await cleanup_abandoned_authorizations(db, now=later) == expected
            await db.commit()


# ── The disconnection ────────────────────────────────────────────────────────


@pytest.mark.parametrize("operation", ["renew", "connect"])
async def test_what_was_started_before_disconnecting_cannot_bring_the_bank_back(
    committed: Sessions, operation: str
) -> None:
    async with committed() as db:
        user_id = await add_user(db)
        connection_id = await add_connection(db, user_id, "old", session_id="old")
    bank = make_bank()
    state = await _start(
        committed,
        bank,
        user_id,
        renews=connection_id if operation == "renew" else None,
    )
    other = await _start(committed, bank, user_id, bank_name="CaixaBank")

    await _disconnect(committed, bank, user_id, connection_id)

    with pytest.raises(HTTPException) as rejected:
        await _come_back(committed, bank, user_id, state)
    assert rejected.value.status_code == 400
    bank.create_session.assert_not_awaited()
    assert "active" not in (await _statuses(committed)).values()
    # Nothing to do with the authorization of another bank.
    bank.create_session.return_value = bank_session("o", "o", bank_name="CaixaBank")
    assert await _come_back(committed, bank, user_id, other) == 1


async def test_disconnecting_during_the_exchange_wins_and_closes_the_new_session(
    committed: Sessions,
) -> None:
    async with committed() as db:
        user_id = await add_user(db)
        connection_id = await add_connection(db, user_id, "old", session_id="old")
    bank = make_bank()
    state = await _start(committed, bank, user_id, renews=connection_id)

    async def exchange(_: str) -> dict[str, Any]:
        await _disconnect(committed, bank, user_id, connection_id)
        return bank_session("new", "new", same_accounts_as="BBVA")

    bank.create_session.side_effect = exchange

    with pytest.raises(HTTPException) as rejected:
        await _come_back(committed, bank, user_id, state)

    assert rejected.value.status_code == 409
    assert set((await _statuses(committed)).values()) == {"disconnected"}
    async with committed() as db:
        account = (await db.scalars(select(BankAccount))).one()
        assert (account.connection_id, account.external_uid) == (connection_id, "old")
    closed = [call.args[0] for call in bank.delete_session.await_args_list]
    assert closed == ["old", "new"]
    bank.get_account_balances.assert_not_awaited()


async def test_connecting_again_after_disconnecting_recovers_the_history(
    committed: Sessions,
) -> None:
    async with committed() as db:
        user_id = await add_user(db)
        connection_id = await add_connection(
            db, user_id, "old", session_id="old", payments=("GIMNASIO",)
        )
        account_id = await db.scalar(select(BankAccount.id))
    bank = make_bank()
    await _disconnect(committed, bank, user_id, connection_id)

    state = await _start(committed, bank, user_id)
    bank.create_session.return_value = bank_session("n", "n", same_accounts_as="BBVA")
    assert await _come_back(committed, bank, user_id, state) == 1

    async with committed() as db:
        account = (await db.scalars(select(BankAccount))).one()
        assert (account.id, account.external_uid) == (account_id, "n")
        assert account.connection_id != connection_id
    assert await _count(committed, Transaction) == 4
    assert (await _statuses(committed))[connection_id] == "disconnected"


async def test_a_bank_disconnected_while_the_provider_answers_is_not_renewed(
    committed: Sessions,
) -> None:
    async with committed() as db:
        user_id = await add_user(db)
        connection_id = await add_connection(db, user_id, "old", session_id="old")
    bank = make_bank()

    async def slow(**_: Any) -> dict[str, str]:
        await _disconnect(committed, bank, user_id, connection_id)
        return {"url": "https://bank.example", "authorization_id": "a"}

    bank.start_authorization.side_effect = slow

    with pytest.raises(HTTPException) as rejected:
        await _start(committed, bank, user_id, renews=connection_id)

    assert rejected.value.status_code == 409
    assert await _count(committed, BankOAuthState) == 0
    assert await _statuses(committed) == {connection_id: "disconnected"}


# ── Downloads that arrive late ───────────────────────────────────────────────


@pytest.mark.parametrize("change", ["renewed", "disconnected", "new uid"])
async def test_what_was_asked_with_the_previous_consent_is_discarded(
    committed: Sessions, change: str
) -> None:
    """The account keeps its primary key, so that is not enough to tell."""
    async with committed() as db:
        user_id = await add_user(db)
        connection_id = await add_connection(db, user_id, "old", session_id="old")
        account_id = await db.scalar(select(BankAccount.id))
    bank = make_bank()
    bank.create_session.return_value = bank_session(
        "new", "new", same_accounts_as="BBVA"
    )
    asked, answer = asyncio.Event(), asyncio.Event()

    async def balances(uid: str, **_: Any) -> list[dict[str, Any]]:
        if uid == "old":
            asked.set()
            await answer.wait()
        amount = Decimal("666.00") if uid == "old" else Decimal("250.00")
        return [{"balance_type": "ITAV", "amount": amount, "currency": "EUR"}]

    bank.get_account_balances.side_effect = balances
    bank.get_all_transactions.side_effect = lambda uid, **_: [movement(uid)]

    async def sync() -> None:
        async with committed() as db:
            await BankingService(db, bank).sync_all(user_id)
            await db.commit()

    late = asyncio.create_task(sync())
    async with asyncio.timeout(10):
        await asked.wait()
        if change == "renewed":
            state = await _start(committed, bank, user_id, renews=connection_id)
            assert await _come_back(committed, bank, user_id, state) == 1
        elif change == "disconnected":
            await _disconnect(committed, bank, user_id, connection_id)
        else:
            async with committed.begin() as db:
                await db.execute(update(BankAccount).values(external_uid="new"))
        answer.set()
        await late

    async with committed() as db:
        account = (await db.scalars(select(BankAccount))).one()
        references = set(await db.scalars(select(Transaction.entry_reference)))
    assert account.id == account_id
    renewed = change == "renewed"
    assert account.balance_amount == Decimal("250.00" if renewed else "100.00")
    assert references == ({"new"} if renewed else set())


# ── Callbacks that do not end well ───────────────────────────────────────────


@pytest.mark.parametrize("reason", ["another bank", "no bank", "no accounts", "error"])
async def test_a_session_that_is_not_used_is_closed(
    committed: Sessions, monkeypatch: pytest.MonkeyPatch, reason: str
) -> None:
    async with committed() as db:
        user_id = await add_user(db)
    bank = make_bank()
    state = await _start(committed, bank, user_id)
    session = bank_session("unused", *(() if reason == "no accounts" else ("uid",)))
    expected: type[Exception] | None = HTTPException
    if reason == "another bank":
        session["aspsp"] = {"name": "CaixaBank", "country": "ES"}
    elif reason == "no bank":
        del session["aspsp"]
    elif reason == "no accounts":
        expected = None
    else:
        expected = RuntimeError

        async def fail(*_: Any) -> None:
            raise RuntimeError("the database went away")

        monkeypatch.setattr(BankingService, "_adopt_accounts", fail)
    bank.create_session.return_value = session

    if expected is None:
        assert await _come_back(committed, bank, user_id, state) == 0
    else:
        with pytest.raises(expected) as failure:
            await _come_back(committed, bank, user_id, state)
        if isinstance(failure.value, HTTPException):
            assert failure.value.status_code == 409

    bank.delete_session.assert_awaited_once_with("unused")
    bank.get_account_balances.assert_not_awaited()
    assert set((await _statuses(committed)).values()) == {"disconnected"}
    assert await _count(committed, BankAccount) == 0
    async with committed() as db:
        closure = (await db.scalars(select(BankSessionClosure))).one()
        assert (closure.status, closure.session_id_ref) == ("closed", None)
    # The code is spent: coming back with it again does not ask the bank for anything.
    with pytest.raises(HTTPException) as repeated:
        await _come_back(committed, bank, user_id, state)
    assert repeated.value.status_code == 400
    assert bank.create_session.await_count == 1


async def test_a_failed_exchange_is_neither_repeated_nor_left_pending(
    committed: Sessions,
) -> None:
    async with committed() as db:
        user_id = await add_user(db)
    bank = make_bank()
    state = await _start(committed, bank, user_id)
    bank.create_session.side_effect = TimeoutError

    with pytest.raises(TimeoutError):
        await _come_back(committed, bank, user_id, state)

    assert set((await _statuses(committed)).values()) == {"disconnected"}
    async with committed() as db:
        assert await db.scalar(select(BankOAuthState.status)) == "failed"
    # Nobody knows whether the provider opened one, nor its id.
    bank.delete_session.assert_not_awaited()
