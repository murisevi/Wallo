"""When the banks are asked for new data, and how often. The bank is simulated."""

from __future__ import annotations

import asyncio
import os
import uuid
from collections.abc import AsyncGenerator, Callable
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any
from unittest.mock import AsyncMock, create_autospec, patch

import pytest
import uvicorn
from httpx import AsyncClient
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.auth.models import User
from app.auth.service import create_user_session
from app.banking import sync
from app.banking.client import EnableBankingClient
from app.banking.exceptions import (
    EnableBankingRateLimitError,
    EnableBankingSessionError,
)
from app.banking.models import BankAccount, BankConnection, BankSyncAttempt
from app.banking.router import get_eb_client
from app.banking.sync import Trigger, is_due, sync_every_user, sync_user
from app.config import settings
from app.dependencies import get_db
from app.main import app
from tests.banking.support import Sessions
from tests.conftest import TestSessionLocal

NOON = datetime(2026, 5, 10, 12, tzinfo=timezone.utc)
PSU = {"psu_ip": "203.0.113.7", "psu_user_agent": "browser"}


@pytest.fixture
async def db() -> AsyncGenerator[AsyncSession, None]:
    async with TestSessionLocal() as session:
        yield session


@pytest.fixture
def bank() -> Any:
    client = create_autospec(EnableBankingClient, instance=True)
    client.get_account_balances.return_value = [
        {"balance_type": "ITAV", "amount": Decimal("10.00"), "currency": "EUR"}
    ]
    client.get_all_transactions.return_value = []
    return client


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> Any:
    class Clock:
        now = NOON

        def advance(self, **delta: float) -> None:
            self.now += timedelta(**delta)

    value = Clock()
    monkeypatch.setattr(sync, "_now", lambda: value.now)
    return value


async def make_connection(db: AsyncSession, user_id: uuid.UUID | None = None) -> Any:
    if user_id is None:
        user = User(email=f"{uuid.uuid4()}@x.com", name="T", hashed_password="x")  # noqa: S106
        db.add(user)
        await db.flush()
        user_id = user.id
    connection = BankConnection(
        user_id=user_id, bank_name="B", bank_country="ES", status="active"
    )
    db.add(connection)
    await db.flush()
    db.add(
        BankAccount(
            user_id=user_id,
            connection_id=connection.id,
            external_uid=uuid.uuid4().hex,
            currency="EUR",
        )
    )
    await db.commit()
    return connection


def attempt(at: datetime, attended: bool = False, error: str | None = None) -> Any:
    """One that took no time."""
    return BankSyncAttempt(
        is_attended=attended, started_at=at, finished_at=at, error=error
    )


def ago(**delta: float) -> datetime:
    return NOON - timedelta(**delta)


USER, LOGIN, RELOAD, VISIT = Trigger.USER, Trigger.LOGIN, Trigger.RELOAD, Trigger.VISIT


@pytest.mark.parametrize(
    ("attempts", "due"),
    [
        ([], set(Trigger)),
        # Somebody has just signed in, or the button has just been pressed.
        ([attempt(ago(minutes=2, seconds=59), attended=True)], {USER}),
        ([attempt(ago(minutes=3), attended=True)], {USER, LOGIN}),
        # Fresh data, wherever it came from: a reload would bring nothing.
        ([attempt(ago(minutes=14, seconds=59))], {USER, LOGIN}),
        ([attempt(ago(minutes=15))], {USER, LOGIN}),
        ([attempt(ago(minutes=15, seconds=1))], {USER, LOGIN, RELOAD}),
        # A failure does not make old data fresh, nor waits as long as a success.
        ([attempt(ago(minutes=2, seconds=59), error="failed")], {USER}),
        ([attempt(ago(minutes=3), error="failed")], {USER, LOGIN, RELOAD}),
        (
            [attempt(ago(minutes=25)), attempt(ago(minutes=5), error="failed")],
            {USER, LOGIN, RELOAD},
        ),
        # But it does not make fresh data old either.
        (
            [attempt(ago(minutes=10)), attempt(ago(minutes=5), error="failed")],
            {USER, LOGIN},
        ),
        # Recent enough for someone who only opens the app.
        (
            [attempt(ago(hours=1, minutes=59, seconds=59), attended=True)],
            {USER, LOGIN, RELOAD},
        ),
        ([attempt(ago(hours=2), attended=True)], {USER, LOGIN, RELOAD, VISIT}),
        # The bank asked for a break.
        (
            [attempt(ago(hours=5, minutes=59, seconds=59), error="rate_limited")],
            {USER},
        ),
        (
            [attempt(ago(hours=6), error="rate_limited")],
            {USER, LOGIN, RELOAD, VISIT},
        ),
        # Another failure since then does not end the break. A success does.
        (
            [
                attempt(ago(hours=5), error="rate_limited"),
                attempt(ago(hours=3), attended=True, error="failed"),
            ],
            {USER},
        ),
        (
            [
                attempt(ago(hours=5), error="rate_limited"),
                attempt(ago(hours=3), attended=True),
            ],
            {USER, LOGIN, RELOAD, VISIT},
        ),
        (
            [
                attempt(ago(hours=5), attended=True),
                attempt(ago(hours=3), error="rate_limited"),
            ],
            {USER},
        ),
        # The four of the day are spent.
        ([attempt(ago(hours=h)) for h in (23, 18, 14, 9)], {USER, LOGIN, RELOAD}),
        # Those that the user asked for do not count.
        (
            [attempt(ago(hours=h), attended=True) for h in (23, 18, 14, 9)],
            {USER, LOGIN, RELOAD, VISIT},
        ),
        # The daily one waits for a whole day without any, of anybody.
        (
            [attempt(ago(hours=24, minutes=9), attended=True)],
            {USER, LOGIN, RELOAD, VISIT},
        ),
    ],
)
def test_when_a_sync_is_due(attempts: list[Any], due: set[Trigger]) -> None:
    assert {trigger for trigger in Trigger if is_due(trigger, attempts, NOON)} == due


def test_a_sync_counts_from_when_it_ended() -> None:
    """For what the data tells. The cooldown counts from when it started."""
    slow = attempt(ago(minutes=17))
    slow.finished_at = ago(minutes=14)
    assert not is_due(RELOAD, [slow], NOON)
    slow.error = "failed"
    assert is_due(RELOAD, [slow], NOON)
    limited = attempt(ago(hours=6, minutes=3), error="rate_limited")
    limited.finished_at = ago(hours=5, minutes=59)
    assert not is_due(RELOAD, [limited], NOON)


def test_a_server_that_stopped_halfway_only_delays_a_reload() -> None:
    unfinished = BankSyncAttempt(is_attended=True, started_at=ago(minutes=3))
    assert is_due(RELOAD, [attempt(ago(hours=1)), unfinished], NOON)
    unfinished.started_at = ago(minutes=2)
    assert not is_due(RELOAD, [attempt(ago(hours=1)), unfinished], NOON)


@pytest.mark.parametrize(("minutes", "due"), [(9, False), (10, True), (11, True)])
async def test_the_daily_sync_waits_for_a_day_without_any(
    db: AsyncSession, bank: Any, clock: Any, minutes: int, due: bool
) -> None:
    connection = await make_connection(db)
    await sync_user(db, bank, connection.user_id, Trigger.USER)
    clock.advance(hours=24, minutes=minutes)
    assert await sync_user(db, bank, connection.user_id, Trigger.DAILY) == due


async def test_no_day_has_more_than_four_automatic_syncs(
    db: AsyncSession, bank: Any, clock: Any
) -> None:
    """Someone who opens the app all the time, for three days."""
    connection = await make_connection(db)
    asked: list[datetime] = []
    bank.get_account_balances.side_effect = lambda *_, **__: asked.append(clock.now)
    for _ in range(3 * 24 * 4):
        await sync_user(db, bank, connection.user_id, Trigger.DAILY)
        await sync_user(db, bank, connection.user_id, Trigger.VISIT)
        clock.advance(minutes=15)

    busiest = max(
        sum(start <= at < start + timedelta(hours=24) for at in asked)
        for start in asked
    )
    assert busiest == 4
    assert len(asked) == 12


async def test_without_visits_there_is_about_one_sync_a_day(
    db: AsyncSession, bank: Any, clock: Any
) -> None:
    await make_connection(db)
    done: list[str] = []
    bank.get_account_balances.side_effect = lambda *_, **__: done.append(
        f"{clock.now:%d %H:%M}"
    )
    for _ in range(5 * 24 * 4):
        # Twice, as if the server had started again in between: it remembers nothing.
        await sync_every_user(TestSessionLocal, bank)
        await sync_every_user(TestSessionLocal, bank)
        clock.advance(minutes=15)

    assert done == ["10 12:00", "11 12:15", "12 12:30", "13 12:45", "14 13:00"]


@pytest.mark.parametrize("trigger", list(Trigger))
async def test_only_what_the_user_asks_for_says_so_to_the_bank(
    db: AsyncSession, bank: Any, trigger: Trigger
) -> None:
    connection = await make_connection(db)

    assert await sync_user(db, bank, connection.user_id, trigger, **PSU)

    is_user = trigger in (USER, LOGIN, RELOAD)
    expected = PSU if is_user else dict.fromkeys(PSU)
    assert bank.get_account_balances.await_args.kwargs == expected
    sent = bank.get_all_transactions.await_args.kwargs
    assert {name: sent[name] for name in PSU} == expected
    (logged,) = (await db.scalars(select(BankSyncAttempt))).all()
    assert (logged.is_attended, logged.error) == (is_user, None)
    assert logged.finished_at is not None


@pytest.mark.parametrize(("trigger", "wait"), [(LOGIN, 3), (RELOAD, 16)])
async def test_what_the_user_asks_for_does_not_spend_the_limit_of_the_day(
    db: AsyncSession, bank: Any, clock: Any, trigger: Trigger, wait: int
) -> None:
    connection = await make_connection(db)
    user_id = connection.user_id
    for _ in range(6):
        assert await sync_user(db, bank, user_id, trigger, **PSU)
        clock.advance(minutes=2)
        assert not await sync_user(db, bank, user_id, trigger, **PSU)
        clock.advance(minutes=wait - 2)

    assert bank.get_account_balances.await_count == 6
    clock.advance(hours=2)
    assert await sync_user(db, bank, user_id, VISIT)


async def test_a_reload_only_asks_the_banks_that_are_not_fresh(
    db: AsyncSession, bank: Any
) -> None:
    old = await make_connection(db)
    fresh = await make_connection(db, old.user_id)
    now = datetime.now(timezone.utc)
    for connection, minutes in ((old, 20), (fresh, 10)):
        logged = attempt(now - timedelta(minutes=minutes))
        logged.connection_id = connection.id
        db.add(logged)
    await db.commit()

    assert await sync_user(db, bank, old.user_id, RELOAD, **PSU)

    attended = select(BankSyncAttempt.connection_id).where(BankSyncAttempt.is_attended)
    assert (await db.scalars(attended)).all() == [old.id]


@pytest.mark.parametrize(
    "triggers", [(VISIT, VISIT), (VISIT, RELOAD), (RELOAD, RELOAD), (USER, RELOAD)]
)
async def test_simultaneous_syncs_share_one_download(
    bank: Any, triggers: tuple[Trigger, Trigger]
) -> None:
    """Two tabs, or a reload before the first answer."""
    async with TestSessionLocal() as db:
        connection = await make_connection(db)

    async def ask(trigger: Trigger) -> bool:
        async with TestSessionLocal() as db:
            return await sync_user(db, bank, connection.user_id, trigger)

    # Both have to look at the new data.
    assert await asyncio.gather(*map(ask, triggers)) == [True, True]
    bank.get_account_balances.assert_awaited_once()
    assert not await ask(triggers[1])


async def until(condition: Callable[[], bool]) -> None:
    """For what the server does not announce."""
    while not condition():  # noqa: ASYNC110
        await asyncio.sleep(0.01)


async def test_the_download_ends_although_nobody_waits_for_it(
    committed: Sessions, bank: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The phone loses the network, or the tab is closed. With a real server."""
    async with committed() as db:
        connection = await make_connection(db)
        token, _ = await create_user_session(db, connection.user_id, label="test")
        await db.commit()
    asked, answer = asyncio.Event(), asyncio.Event()

    async def slow(*_: Any, **__: Any) -> list[Any]:
        asked.set()
        await answer.wait()
        return [{"balance_type": "ITAV", "amount": Decimal("77.00")}]

    async def sessions() -> AsyncGenerator[AsyncSession, None]:
        async with committed() as db:
            yield db

    bank.get_account_balances.side_effect = slow
    monkeypatch.setitem(app.dependency_overrides, get_eb_client, lambda: bank)
    monkeypatch.setitem(app.dependency_overrides, get_db, sessions)
    monkeypatch.setattr(settings, "banking_auto_sync", True)
    server = uvicorn.Server(
        uvicorn.Config(app, port=0, lifespan="off", log_config=None)
    )
    running = asyncio.create_task(server.serve())
    try:
        async with asyncio.timeout(20):
            await until(lambda: server.started)
            port = server.servers[0].sockets[0].getsockname()[1]
            async with AsyncClient(base_url=f"http://127.0.0.1:{port}") as browser:
                request = asyncio.create_task(
                    browser.post(
                        "/api/v1/banking/sync/reload",
                        headers={"Authorization": f"Bearer {token}"},
                    )
                )
                await asked.wait()
                request.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await request
            await until(lambda: not server.server_state.connections)
            assert sync.is_syncing(connection.user_id)
            answer.set()
            await until(lambda: not sync.is_syncing(connection.user_id))
    finally:
        server.should_exit = True
        await running

    async with committed() as db:
        (account,) = (await db.scalars(select(BankAccount))).all()
        (logged,) = (await db.scalars(select(BankSyncAttempt))).all()
    assert account.balance_amount == Decimal("77.00")
    assert (logged.is_attended, logged.error) == (True, None)
    assert logged.finished_at is not None


@pytest.mark.parametrize("trigger", [USER, RELOAD])
async def test_expired_consents_are_not_asked_for(
    db: AsyncSession, bank: Any, trigger: Trigger
) -> None:
    connection = await make_connection(db)
    connection.session_valid_until = datetime.now(timezone.utc) - timedelta(days=1)
    await db.commit()

    assert not await sync_user(db, bank, connection.user_id, trigger)
    bank.get_account_balances.assert_not_called()


async def test_each_bank_keeps_its_own_error(db: AsyncSession, bank: Any) -> None:
    first = await make_connection(db)
    limited, ended = [await make_connection(db, first.user_id) for _ in range(2)]
    failures = {
        limited.id: EnableBankingRateLimitError(),
        ended.id: EnableBankingSessionError("REVOKED_SESSION"),
    }
    owner = {
        a.external_uid: a.connection_id for a in await db.scalars(select(BankAccount))
    }

    async def balances(uid: str, **_: Any) -> list[Any]:
        if failure := failures.get(owner[uid]):
            raise failure
        return []

    bank.get_account_balances.side_effect = balances
    await sync_user(db, bank, first.user_id, Trigger.VISIT)

    rows = await db.scalars(select(BankSyncAttempt))
    assert {row.connection_id: row.error for row in rows} == {
        first.id: None,
        limited.id: "rate_limited",
        ended.id: "session_expired",
    }


async def test_an_unexpected_failure_is_logged_and_spends_the_attempt(
    db: AsyncSession, bank: Any
) -> None:
    connection = await make_connection(db)
    user_id = connection.user_id
    with (
        patch.object(
            sync.BankingService, "sync_all", AsyncMock(side_effect=RuntimeError)
        ),
        pytest.raises(RuntimeError),
    ):
        await sync_user(db, bank, user_id, Trigger.VISIT)

    (logged,) = (await db.scalars(select(BankSyncAttempt))).all()
    assert logged.error == "failed"
    assert not await sync_user(db, bank, user_id, Trigger.VISIT)


async def test_one_failing_user_does_not_stop_the_others(
    db: AsyncSession, bank: Any
) -> None:
    users = {(await make_connection(db)).user_id for _ in range(3)}
    seen = set()

    async def fail_first(
        _: Any, __: Any, user_id: uuid.UUID, *___: Any, **____: Any
    ) -> None:
        seen.add(user_id)
        if len(seen) == 1:
            raise RuntimeError

    with patch.object(sync, "sync_user", fail_first):
        await sync_every_user(TestSessionLocal, bank)
    assert seen == users


@pytest.mark.parametrize("enabled", [True, False])
@pytest.mark.parametrize("path", ["automatic", "login", "reload"])
async def test_automatic_endpoints(
    client: AsyncClient,
    db: AsyncSession,
    bank: Any,
    monkeypatch: pytest.MonkeyPatch,
    enabled: bool,
    path: str,
) -> None:
    monkeypatch.setitem(app.dependency_overrides, get_eb_client, lambda: bank)
    monkeypatch.setattr(settings, "banking_auto_sync", enabled)
    connection = await make_connection(db)
    token, _ = await create_user_session(db, connection.user_id, label="test")
    await db.commit()
    url = f"/api/v1/banking/sync/{path}"
    headers = {"Authorization": f"Bearer {token}", "User-Agent": "browser"}

    answers = [(await client.post(url, headers=headers)).json() for _ in range(2)]

    assert answers == [{"updated": enabled}, {"updated": False}]
    assert bank.get_account_balances.await_count == enabled
    if enabled:
        sent = bank.get_account_balances.await_args.kwargs
        is_user = path != "automatic"
        assert sent["psu_user_agent"] == ("browser" if is_user else None)
        assert bool(sent["psu_ip"]) == is_user
    assert (await client.post(url)).status_code == 401


async def test_a_reload_needs_a_provider(client: AsyncClient, db: AsyncSession) -> None:
    connection = await make_connection(db)
    token, _ = await create_user_session(db, connection.user_id, label="test")
    await db.commit()
    headers = {"Authorization": f"Bearer {token}"}
    answer = await client.post("/api/v1/banking/sync/reload", headers=headers)
    assert answer.status_code == 503


@pytest.mark.parametrize("fails", [False, True])
async def test_the_list_of_banks_says_that_a_sync_is_running(
    client: AsyncClient, db: AsyncSession, bank: Any, fails: bool
) -> None:
    connection = await make_connection(db)
    other = await make_connection(db)
    headers = {}
    for user_id in (connection.user_id, other.user_id):
        token, _ = await create_user_session(db, user_id, label="test")
        headers[user_id] = {"Authorization": f"Bearer {token}"}
    await db.commit()

    async def is_syncing(user_id: uuid.UUID) -> bool:
        url = "/api/v1/banking/connections"
        (row,) = (await client.get(url, headers=headers[user_id])).json()
        return row["is_syncing"]

    seen = []

    async def look(*_: Any, **__: Any) -> Any:
        seen.append(await is_syncing(connection.user_id))
        seen.append(await is_syncing(other.user_id))
        raise RuntimeError

    assert not await is_syncing(connection.user_id)
    if fails:  # Not only the bank: the whole sync
        with (
            patch.object(sync.BankingService, "sync_all", look),
            pytest.raises(RuntimeError),
        ):
            await sync_user(db, bank, connection.user_id, Trigger.USER)
    else:
        bank.get_all_transactions.side_effect = look
        await sync_user(db, bank, connection.user_id, Trigger.USER)
    assert seen == [True, False]
    assert not await is_syncing(connection.user_id)


async def test_looking_at_whether_it_is_time_to_is_not_a_sync(
    db: AsyncSession, bank: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    connection = await make_connection(db)
    await sync_user(db, bank, connection.user_id, USER)
    claim, seen = sync._claim, []

    async def look(*args: Any) -> Any:
        seen.append(sync.is_syncing(connection.user_id))
        return await claim(*args)

    monkeypatch.setattr(sync, "_claim", look)
    assert not await sync_user(db, bank, connection.user_id, VISIT)
    assert seen == [False]


async def test_two_servers_do_not_exceed_the_limit(bank: Any) -> None:
    """Run on a migrated PostgreSQL test DB. SQLite ignores SELECT FOR UPDATE."""
    url = os.getenv("WALLO_TEST_POSTGRES_URL")
    if not url:
        pytest.skip("Set WALLO_TEST_POSTGRES_URL to a migrated PostgreSQL test DB")
    engine = create_async_engine(url)
    sessions = async_sessionmaker(engine, expire_on_commit=False, autoflush=False)
    async with sessions() as db:
        connection = await make_connection(db)
    now = datetime.now(timezone.utc)

    async def claim() -> list[uuid.UUID]:
        async with sessions() as db:
            claimed, _ = await sync._claim(db, connection.user_id, Trigger.VISIT, now)
            return claimed

    try:
        claims = await asyncio.gather(*(claim() for _ in range(5)))
        assert sorted(map(len, claims)) == [0, 0, 0, 0, 1]
    finally:
        async with sessions.begin() as db:
            await db.execute(delete(User).where(User.id == connection.user_id))
        await engine.dispose()
