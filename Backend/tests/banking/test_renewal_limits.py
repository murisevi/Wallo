"""What a bank has served still counts after renewing its consent. It is simulated."""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

import pytest
from sqlalchemy import select

from app.banking import sync
from app.banking.exceptions import EnableBankingAPIError, EnableBankingRateLimitError
from app.banking.models import BankAccount, BankConnection, BankSyncAttempt
from app.banking.service import BankingService, as_aware
from app.banking.sync import Trigger, sync_user
from tests.banking.support import (
    JTI,
    Sessions,
    add_connection,
    add_user,
    bank_session,
    make_bank,
)

PSU = {"psu_ip": "203.0.113.7", "psu_user_agent": "browser"}


class Wallo:
    """A user, their simulated bank and a clock that the test moves."""

    def __init__(self, sessions: Sessions, user_id: uuid.UUID) -> None:
        self.sessions = sessions
        self.user_id = user_id
        self.bank = make_bank()
        self.renewed_at = datetime.now(timezone.utc)  # What the service looks at
        self.now = self.renewed_at

    async def ask(self, trigger: Trigger, hours: float) -> bool:
        """``hours`` are since the renewal, or until it if they are negative."""
        self.now = self.renewed_at + timedelta(hours=hours)
        async with self.sessions() as db:
            return await sync_user(db, self.bank, self.user_id, trigger, **PSU)

    async def renew(
        self, *uids: str, accounts: str = "BBVA", session_id: str | None = None
    ) -> None:
        """The bank gives a session, new by default, with these accounts in order."""
        name = session_id or uuid.uuid4().hex
        await self.renew_with(bank_session(name, *uids, same_accounts_as=accounts))

    async def renew_with(self, session: dict[str, Any]) -> None:
        self.bank.create_session.return_value = session
        async with self.sessions() as db:
            service = BankingService(db, self.bank)
            started = await service.initiate_connection(
                self.user_id, "BBVA", "ES", session_jti=JTI
            )
            await service.complete_connection(
                self.user_id, "code", state=started["state"], session_jti=JTI, **PSU
            )

    def asked_as_automatic(self) -> list[str]:
        """The accounts asked for without saying that the user is there."""
        calls = self.bank.get_account_balances.await_args_list
        return [call.args[0] for call in calls if not call.kwargs["psu_ip"]]

    async def connections(self) -> dict[uuid.UUID, Any]:
        async with self.sessions() as db:
            listed = await BankingService(db).get_connections(self.user_id)
        return {connection.id: connection for connection in listed}


@pytest.fixture
async def wallo(committed: Sessions, monkeypatch: pytest.MonkeyPatch) -> Wallo:
    async with committed() as db:
        value = Wallo(committed, await add_user(db))
    monkeypatch.setattr(sync, "_now", lambda: value.now)
    return value


async def test_renewing_does_not_give_another_four(wallo: Wallo) -> None:
    async with wallo.sessions() as db:
        await add_connection(db, wallo.user_id, "old", session_id="old")
    visits = [await wallo.ask(Trigger.VISIT, hours) for hours in (-10, -8, -6, -4, -2)]
    assert visits == [True, True, True, True, False]

    await wallo.renew("new")

    assert not await wallo.ask(Trigger.VISIT, 3)
    assert wallo.asked_as_automatic() == ["old"] * 4
    # A request of the user is not limited.
    assert await wallo.ask(Trigger.RELOAD, 3)
    # Until the first one is more than a day old, and only one each time.
    assert not await wallo.ask(Trigger.VISIT, 14.1)
    assert await wallo.ask(Trigger.VISIT, 14.2)
    assert not await wallo.ask(Trigger.VISIT, 16.1)
    assert await wallo.ask(Trigger.VISIT, 16.2)


async def test_disconnecting_first_does_not_either(wallo: Wallo) -> None:
    async with wallo.sessions() as db:
        connection_id = await add_connection(db, wallo.user_id, "old")
    for hours in (-10, -8, -6, -4):
        assert await wallo.ask(Trigger.VISIT, hours)
    async with wallo.sessions() as db:
        await BankingService(db).disconnect_bank(wallo.user_id, connection_id)
    await wallo.renew("new")
    assert not await wallo.ask(Trigger.VISIT, 3)


async def test_renewing_by_parts_counts_each_one_once(wallo: Wallo) -> None:
    async with wallo.sessions() as db:
        await add_connection(db, wallo.user_id, "one", "two", session_id="old")
    for hours in (-9, -7, -5):
        assert await wallo.ask(Trigger.VISIT, hours)

    await wallo.renew("one again")
    async with wallo.sessions() as db:
        accounts = await db.scalars(select(BankAccount))
        assert len({account.connection_id for account in accounts}) == 2
    # The fourth of both, at the same time and each with its own consent.
    assert await wallo.ask(Trigger.VISIT, 3)
    assert not await wallo.ask(Trigger.VISIT, 6)
    assert sorted(wallo.asked_as_automatic()[-2:]) == ["one again", "two"]

    # Together again: each account has spent four, not eight.
    await wallo.renew("one more", "two more")
    assert not await wallo.ask(Trigger.VISIT, 9)
    assert not await wallo.ask(Trigger.VISIT, 15.1)
    assert await wallo.ask(Trigger.VISIT, 15.2)
    assert len(wallo.asked_as_automatic()) == 10


async def attempts_at(
    wallo: Wallo, connection_id: uuid.UUID, *hours: float, **values: Any
) -> None:
    """Attempts of before the renewal, which took no time."""
    async with wallo.sessions.begin() as db:
        for each in hours:
            at = wallo.renewed_at - timedelta(hours=each)
            db.add(
                BankSyncAttempt(
                    connection_id=connection_id,
                    started_at=at,
                    **{"is_attended": False, "finished_at": at, **values},
                )
            )


async def two_consents(wallo: Wallo) -> tuple[uuid.UUID, uuid.UUID]:
    """Of the same bank, which will know both accounts in the next session."""
    async with wallo.sessions() as db:
        first = await add_connection(db, wallo.user_id, "one", session_id="first")
        second = await add_connection(
            db, wallo.user_id, "two", session_id="second", bank_name="Other"
        )
    async with wallo.sessions.begin() as db:
        account = await db.scalar(
            select(BankAccount).where(BankAccount.external_uid == "two")
        )
        assert account is not None
        account.identification_hash = "hash-BBVA-1"
    return first, second


async def test_two_consents_that_become_one_do_not_add_up(wallo: Wallo) -> None:
    """Each account has spent two, at different times. So has the new connection."""
    first, second = await two_consents(wallo)
    await attempts_at(wallo, first, 9, 5)
    await attempts_at(wallo, second, 7, 3)

    await wallo.renew("one again", "two again")

    async with wallo.sessions() as db:
        active = await db.scalar(
            select(BankConnection.id).where(BankConnection.status == "active")
        )
    assert active not in (first, second)
    assert [await wallo.ask(Trigger.VISIT, hours) for hours in (3, 6, 9)] == [
        True,
        True,
        False,
    ]


async def test_the_break_that_the_bank_asked_for_goes_on(wallo: Wallo) -> None:
    async with wallo.sessions() as db:
        old = await add_connection(db, wallo.user_id, "old")
    await attempts_at(wallo, old, 4)
    await attempts_at(wallo, old, 1, is_attended=True, error="rate_limited")
    wallo.bank.get_account_balances.side_effect = EnableBankingAPIError(500, "down")

    await wallo.renew("new")

    # What was downloaded for the previous one is not a success of this one.
    (connection,) = (await wallo.connections()).values()
    assert (connection.sync_error, connection.last_success_at) == ("failed", None)
    for trigger in (Trigger.RELOAD, Trigger.LOGIN, Trigger.VISIT):
        assert not await wallo.ask(trigger, 4.9)
    wallo.bank.get_account_balances.side_effect = None
    assert await wallo.ask(Trigger.RELOAD, 5)


async def test_a_renewal_that_works_ends_the_break(wallo: Wallo) -> None:
    async with wallo.sessions() as db:
        old = await add_connection(db, wallo.user_id, "old")
    await attempts_at(wallo, old, 1, error="rate_limited")
    await wallo.renew("new")
    assert await wallo.ask(Trigger.RELOAD, 1)


async def test_a_visit_only_asks_for_the_accounts_that_it_claimed(
    wallo: Wallo, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The renewal ends between the claim and the download, and adds an account."""
    first, _ = await two_consents(wallo)
    await attempts_at(wallo, first, 10, 8, 6, 4)
    claim = sync._claim

    async def claim_and_renew(*args: Any) -> Any:
        claimed = await claim(*args)
        monkeypatch.setattr(sync, "_claim", claim)
        await wallo.renew("one again", "two again", session_id="second")
        return claimed

    monkeypatch.setattr(sync, "_claim", claim_and_renew)
    await wallo.ask(Trigger.VISIT, -2)

    assert wallo.asked_as_automatic() == ["two"]
    assert not await wallo.ask(Trigger.VISIT, 3)


async def test_the_success_of_an_account_does_not_end_the_break_of_another(
    wallo: Wallo,
) -> None:
    """The bank gives a session that is known, and its connection was up to date."""
    first, second = await two_consents(wallo)
    await attempts_at(wallo, second, 1, error="rate_limited")
    await attempts_at(wallo, first, 0.5, is_attended=True)
    wallo.bank.get_account_balances.side_effect = EnableBankingAPIError(500, "down")

    await wallo.renew("one again", "two again", session_id="first")

    (connection,) = (await wallo.connections()).values()
    # Nor has everything been downloaded: only the account that it had before.
    assert (connection.sync_error, connection.last_success_at) == ("failed", None)
    for trigger in (Trigger.RELOAD, Trigger.LOGIN, Trigger.VISIT):
        assert not await wallo.ask(trigger, 4.9)
    assert await wallo.ask(Trigger.RELOAD, 5)


async def test_a_break_that_had_ended_does_not_come_back(wallo: Wallo) -> None:
    first, second = await two_consents(wallo)
    await attempts_at(wallo, first, 2, error="rate_limited")
    await attempts_at(wallo, first, 1, is_attended=True)
    await attempts_at(wallo, second, 1)
    wallo.bank.get_account_balances.side_effect = EnableBankingAPIError(500, "down")

    await wallo.renew("one again", "two again", session_id="first")

    assert await wallo.ask(Trigger.RELOAD, 1)


async def test_the_break_of_the_connection_that_stays_goes_on(wallo: Wallo) -> None:
    first, second = await two_consents(wallo)
    await attempts_at(wallo, first, 2, error="rate_limited")
    await attempts_at(wallo, second, 1, is_attended=True)
    wallo.bank.get_account_balances.side_effect = EnableBankingAPIError(500, "down")

    await wallo.renew("one again", "two again", session_id="first")

    assert not await wallo.ask(Trigger.RELOAD, 3.9)
    assert await wallo.ask(Trigger.RELOAD, 4)


@pytest.mark.parametrize("trigger", [Trigger.RELOAD, Trigger.VISIT, Trigger.DAILY])
async def test_what_a_renewal_is_downloading_is_not_asked_for_again(
    wallo: Wallo, trigger: Trigger
) -> None:
    async with wallo.sessions() as db:
        await add_connection(db, wallo.user_id, "old", session_id="old")
    answer = wallo.bank.get_account_balances.return_value
    asked = []

    async def slow(*_: Any, **__: Any) -> Any:
        if not asked:
            asked.append(False)  # Only the first time: the other one would wait too
            asked[0] = await wallo.ask(trigger, 0.01)
        return answer

    wallo.bank.get_account_balances.side_effect = slow
    await wallo.renew("new")

    assert asked == [False]
    assert wallo.bank.get_account_balances.await_count == 1


async def test_an_account_that_always_fails_keeps_the_limits(wallo: Wallo) -> None:
    """The others are still stored, and the bank is not asked more often."""
    async with wallo.sessions() as db:
        await add_connection(db, wallo.user_id, "fine", "broken", session_id="old")
    answer = wallo.bank.get_account_balances.return_value

    async def balances(uid: str, **_: Any) -> Any:
        if uid == "broken":
            raise EnableBankingAPIError(404, "ACCOUNT_DOES_NOT_EXIST")
        return answer

    wallo.bank.get_account_balances.side_effect = balances
    hours = (0, 2, 4, 6, 8, 10)
    visits = [await wallo.ask(Trigger.VISIT, each) for each in hours]
    assert visits == [True] * 4 + [False] * 2
    assert sorted(wallo.asked_as_automatic()) == ["broken"] * 4 + ["fine"] * 4
    assert await wallo.ask(Trigger.RELOAD, 10)
    assert not await wallo.ask(Trigger.RELOAD, 10.04)
    (connection,) = (await wallo.connections()).values()
    assert (connection.status, connection.sync_error) == ("active", "failed")
    assert connection.last_success_at is None


async def test_an_account_that_the_bank_no_longer_gives_keeps_the_limits(
    wallo: Wallo,
) -> None:
    """In a new session, or in the same one: then it stays in its connection."""
    async with wallo.sessions() as db:
        await add_connection(db, wallo.user_id, "one", "two", session_id="known")
    for hours in (-9, -7, -5):
        assert await wallo.ask(Trigger.VISIT, hours)

    await wallo.renew("one again", session_id="known")

    (connection,) = (await wallo.connections()).values()
    assert connection.accounts_count == 2
    # What is known is from the last time that it had both.
    assert as_aware(connection.last_success_at) == wallo.renewed_at - timedelta(hours=5)
    assert await wallo.ask(Trigger.VISIT, 3)
    assert not await wallo.ask(Trigger.VISIT, 6)
    for uids in (("one", "one again"), ("two",)):
        asked = [uid for uid in wallo.asked_as_automatic() if uid in uids]
        assert len(asked) == 4


async def test_currencies_with_one_identification_are_told_apart(wallo: Wallo) -> None:
    """Each one keeps its balance, and the bank serves each one four times."""
    async with wallo.sessions() as db:
        await add_connection(db, wallo.user_id, "eur", "dkk", session_id="old")
    async with wallo.sessions.begin() as db:
        for account in await db.scalars(select(BankAccount)):
            account.identification_hash = "shared"
            account.currency = account.external_uid.upper()
    for hours in (-9, -7, -5):
        assert await wallo.ask(Trigger.VISIT, hours)
    async with wallo.sessions() as db:
        before = {a.currency: a.id for a in await db.scalars(select(BankAccount))}
    session = bank_session("new", "new dkk", "new eur")
    for account in session["accounts"]:
        account["identification_hash"] = "shared"
        account["currency"] = account["uid"][-3:].upper()
    wallo.bank.get_account_balances.side_effect = [
        EnableBankingRateLimitError(),
        wallo.bank.get_account_balances.return_value,
    ]

    await wallo.renew_with(session)

    async with wallo.sessions() as db:
        accounts = {a.currency: a for a in await db.scalars(select(BankAccount))}
    assert {currency: a.id for currency, a in accounts.items()} == before
    assert {a.external_uid for a in accounts.values()} == {"new dkk", "new eur"}
    wallo.bank.get_account_balances.side_effect = None
    # The limit of one of them stops both.
    assert not await wallo.ask(Trigger.VISIT, 5.9)
    assert await wallo.ask(Trigger.VISIT, 6.1)
    assert not await wallo.ask(Trigger.VISIT, 8.2)
