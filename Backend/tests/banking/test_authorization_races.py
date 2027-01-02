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

from app.banking import sync
from app.banking.exceptions import (
    EnableBankingRateLimitError,
    EnableBankingSessionError,
)
from app.banking.models import (
    BankAccount,
    BankConnection,
    BankOAuthState,
    BankSessionClosure,
    BankSyncAttempt,
)
from app.banking.schemas import BankConnectionResponse
from app.banking.service import (
    BankingService,
    _lock_connections,
    cleanup_abandoned_authorizations,
)
from app.banking.sync import Trigger, sync_user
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


async def test_whoever_waits_for_the_connections_sees_the_new_ones(
    postgres: Sessions,
) -> None:
    """A renewal that did not see one could wait for a sync that waited for it."""
    async with postgres() as db:
        user_id = await add_user(db)
        old_id = await add_connection(db, user_id, "old")

    async def lock() -> set[uuid.UUID]:
        async with postgres() as db:
            return set(await _lock_connections(db, user_id))

    async with postgres() as db, asyncio.timeout(10):
        await _lock_connections(db, user_id)
        waiting = asyncio.create_task(lock())
        is_waited_for = text(
            "SELECT count(*) FROM pg_locks "
            "WHERE NOT granted AND pg_backend_pid() = ANY(pg_blocking_pids(pid))"
        )
        while True:
            if await db.scalar(is_waited_for):
                break
            await asyncio.sleep(0.01)
        new_id = await add_connection(db, user_id, "new")  # Commits
        assert await waiting == {old_id, new_id}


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


class LateAnswer:
    """A reload whose answer arrives when the consent has already been renewed."""

    def __init__(self, sessions: Sessions, user_id: uuid.UUID) -> None:
        self.sessions = sessions
        self.user_id = user_id
        self.bank = make_bank()
        # What the bank answers for each account, to the reload and to the renewal.
        self.late: dict[str, Exception] = {}
        self.renewed: dict[str, Exception] = {}
        self._asked = asyncio.Event()
        self._answer = asyncio.Event()
        self.bank.get_account_balances.side_effect = self._balances

    async def _balances(self, uid: str, **psu: Any) -> list[dict[str, Any]]:
        is_reload = psu["psu_ip"] is not None
        if is_reload:
            self._asked.set()
            await self._answer.wait()
        if failure := (self.late if is_reload else self.renewed).get(uid):
            raise failure
        return [{"balance_type": "ITAV", "amount": Decimal("5.00"), "currency": "EUR"}]

    async def reload(self) -> bool:
        async with self.sessions() as db:
            return await sync_user(
                db, self.bank, self.user_id, Trigger.RELOAD, psu_ip="203.0.113.7"
            )

    async def arrives_after(self, change: Callable[[], Awaitable[Any]]) -> None:
        reload = asyncio.create_task(self.reload())
        async with asyncio.timeout(10):
            await self._asked.wait()
            await change()
            self._answer.set()
            await reload

    async def renew(self, session_id: str, *uids: str) -> None:
        self.bank.create_session.return_value = bank_session(
            session_id, *uids, same_accounts_as="BBVA"
        )
        state = await _start(self.sessions, self.bank, self.user_id)
        assert await _come_back(self.sessions, self.bank, self.user_id, state) == len(
            uids
        )

    async def banks(self) -> dict[uuid.UUID, BankConnectionResponse]:
        async with self.sessions() as db:
            listed = await BankingService(db).get_connections(self.user_id)
        return {connection.id: connection for connection in listed}


@pytest.mark.parametrize(
    "uids",
    [
        pytest.param(("new",), id="another uid"),
        pytest.param(("new", "two"), id="only one has another uid"),
        pytest.param(("old",), id="the same uid"),
    ],
)
async def test_a_late_answer_does_not_hide_that_the_bank_asked_for_a_break(
    committed: Sessions, monkeypatch: pytest.MonkeyPatch, uids: tuple[str, ...]
) -> None:
    """The bank gives a session that is known, so the connection is the same."""
    async with committed() as db:
        user_id = await add_user(db)
        connection_id = await add_connection(
            db, user_id, *("old", "two")[: len(uids)], session_id="known"
        )
    scene = LateAnswer(committed, user_id)
    scene.renewed = {uid: EnableBankingRateLimitError() for uid in uids}

    await scene.arrives_after(lambda: scene.renew("known", *uids))

    (bank,) = (await scene.banks()).values()
    assert (bank.id, bank.status) == (connection_id, "active")
    assert bank.sync_error == "rate_limited"
    assert bank.last_success_at is None
    asked = scene.bank.get_account_balances.await_count
    for minutes, due in ((16, False), (5 * 60 + 59, False), (6 * 60 + 1, True)):
        now = _now() + timedelta(minutes=minutes)
        monkeypatch.setattr(sync, "_now", lambda now=now: now)
        assert await scene.reload() == due
    assert scene.bank.get_account_balances.await_count == asked + len(uids)


@pytest.mark.parametrize("uid", ["new", "old"])
async def test_a_late_rejection_does_not_end_the_renewed_consent(
    committed: Sessions, uid: str
) -> None:
    async with committed() as db:
        user_id = await add_user(db)
        await add_connection(db, user_id, "old", "two", session_id="known")
    scene = LateAnswer(committed, user_id)
    scene.late = {"two": EnableBankingSessionError("EXPIRED_SESSION")}

    await scene.arrives_after(lambda: scene.renew("known", uid, "two"))

    (bank,) = (await scene.banks()).values()
    assert (bank.status, bank.sync_error) == ("active", None)
    assert bank.last_success_at is not None


def _answer(amount: str) -> list[dict[str, Any]]:
    return [{"balance_type": "ITAV", "amount": Decimal(amount), "currency": "EUR"}]


@pytest.mark.parametrize("asked_first", ["reload", "renewal"])
async def test_the_balance_that_was_asked_for_last_stays(
    committed: Sessions, asked_first: str
) -> None:
    """The bank gives the same session and uid, so nothing else tells them apart."""
    async with committed() as db:
        user_id = await add_user(db)
        await add_connection(db, user_id, "same", session_id="known")
    bank = make_bank()
    bank.create_session.return_value = bank_session(
        "known", "same", same_accounts_as="BBVA"
    )
    state = await _start(committed, bank, user_id)
    asked, answer = asyncio.Event(), asyncio.Event()

    async def balances(*_: Any, **__: Any) -> list[dict[str, Any]]:
        if asked.is_set():
            return _answer("200.00")
        asked.set()
        await answer.wait()
        return _answer("1.00")

    bank.get_account_balances.side_effect = balances

    async def press_the_button() -> None:
        async with committed() as db:
            assert await sync_user(db, bank, user_id, Trigger.USER)

    async def renew() -> None:
        await _come_back(committed, bank, user_id, state)

    first, second = press_the_button, renew
    if asked_first == "renewal":
        first, second = second, first
    async with asyncio.timeout(10):
        late = asyncio.create_task(first())
        await asked.wait()
        await second()
        answer.set()
        await late

    async with committed() as db:
        account = (await db.scalars(select(BankAccount))).one()
        attempts = (
            await db.scalars(
                select(BankSyncAttempt).order_by(BankSyncAttempt.started_at)
            )
        ).all()
    assert account.balance_amount == Decimal("200.00")
    # What was asked for with the previous consent says nothing about this one.
    assert [attempt.finished_at is not None for attempt in attempts] == [
        asked_first == "renewal",
        True,
    ]


async def test_the_second_of_two_renewals_stays(committed: Sessions) -> None:
    """The first one is still downloading, with the same session and uid."""
    async with committed() as db:
        user_id = await add_user(db)
        await add_connection(db, user_id, "same", session_id="known")
    bank = make_bank()
    bank.create_session.return_value = bank_session(
        "known", "same", same_accounts_as="BBVA"
    )
    states = [await _start(committed, bank, user_id) for _ in range(2)]
    calls = 0

    async def balances(*_: Any, **__: Any) -> list[dict[str, Any]]:
        nonlocal calls
        calls += 1
        if calls > 1:
            return _answer("200.00")
        await _come_back(committed, bank, user_id, states[1])
        raise EnableBankingSessionError("EXPIRED_SESSION")

    bank.get_account_balances.side_effect = balances
    await _come_back(committed, bank, user_id, states[0])

    async with committed() as db:
        account = (await db.scalars(select(BankAccount))).one()
        (connection,) = await BankingService(db).get_connections(user_id)
    assert account.balance_amount == Decimal("200.00")
    assert (connection.status, connection.sync_error) == ("active", None)
    assert connection.last_success_at is not None


@pytest.mark.parametrize("is_cleaned", [False, True])
async def test_a_renewal_that_is_never_finished_changes_nothing(
    committed: Sessions, is_cleaned: bool
) -> None:
    """The user leaves before going to the bank, while a reload is downloading."""
    async with committed() as db:
        user_id = await add_user(db)
        connection_id = await add_connection(db, user_id, "same", session_id="known")
    scene = LateAnswer(committed, user_id)

    await scene.arrives_after(
        lambda: _start(committed, scene.bank, user_id, renews=connection_id)
    )

    # The previous consent is still the good one: its answer was stored.
    (bank,) = (await scene.banks()).values()
    assert (bank.id, bank.status, bank.sync_error) == (connection_id, "active", None)
    assert bank.last_success_at is not None
    async with committed() as db:
        account = (await db.scalars(select(BankAccount))).one()
        assert account.balance_amount == Decimal("5.00")
        if is_cleaned:
            later = _now() + timedelta(hours=1)
            assert await cleanup_abandoned_authorizations(db, now=later) == 1
            await db.commit()
        # And it is asked as always, with the other one unfinished or forgotten.
        assert await sync_user(db, scene.bank, user_id, Trigger.USER)
    (bank,) = (await scene.banks()).values()
    assert (bank.id, bank.sync_error) == (connection_id, None)

    await scene.renew("another", "new")

    (renewed,) = (await scene.banks()).values()
    assert renewed.id != connection_id
    assert (renewed.status, renewed.sync_error) == ("active", None)
    assert renewed.last_success_at is not None


async def test_the_accounts_that_stay_are_up_to_date(committed: Sessions) -> None:
    """Only one of the two is renewed, and its new consent does not work."""
    async with committed() as db:
        user_id = await add_user(db)
        old_id = await add_connection(db, user_id, "old", "two", session_id="old")
    scene = LateAnswer(committed, user_id)
    scene.renewed = {"new": EnableBankingRateLimitError()}

    await scene.arrives_after(lambda: scene.renew("another", "new"))

    banks = await scene.banks()
    old = banks.pop(old_id)
    (new,) = banks.values()
    assert (old.sync_error, new.sync_error) == (None, "rate_limited")
    assert old.last_success_at is not None
    assert new.last_success_at is None


async def test_nothing_is_known_of_a_bank_disconnected_meanwhile(
    committed: Sessions,
) -> None:
    async with committed() as db:
        user_id = await add_user(db)
        connection_id = await add_connection(db, user_id, "old", session_id="old")
    scene = LateAnswer(committed, user_id)

    await scene.arrives_after(
        lambda: _disconnect(committed, scene.bank, user_id, connection_id)
    )

    async with committed() as db:
        attempt = (await db.scalars(select(BankSyncAttempt))).one()
    assert (attempt.finished_at, attempt.error) == (None, None)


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
