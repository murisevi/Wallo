"""A pending movement through a whole sync. The bank is simulated."""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Sequence
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
from sqlalchemy import select

from app.banking import service as service_module
from app.banking import sync
from app.banking.client import EnableBankingClient
from app.banking.exceptions import EnableBankingAPIError
from app.banking.models import BankAccount
from app.banking.service import SYNC_OVERLAP, BankingService
from app.banking.sync import Trigger, sync_user
from app.recurring_charges import service as recurring
from app.transactions import service as transactions
from app.transactions.models import Transaction
from app.transfers import service as transfers
from tests.banking.support import (
    JTI,
    Sessions,
    add_connection,
    add_user,
    bank_session,
    make_bank,
)
from tests.transactions.support import answer, booked, pending


async def sync_once(sessions: Sessions, bank: Any, user_id: uuid.UUID) -> None:
    async with sessions() as db:
        await BankingService(db, bank).sync_all(user_id)
        await db.commit()


async def stored(sessions: Sessions) -> list[Transaction]:
    async with sessions() as db:
        rows = await db.scalars(select(Transaction).order_by(Transaction.amount))
        return list(rows)


async def account_of(sessions: Sessions, uid: str = "uid") -> BankAccount:
    async with sessions() as db:
        [account] = await db.scalars(
            select(BankAccount).where(BankAccount.external_uid == uid)
        )
        return account


def facts(rows: Sequence[Transaction]) -> list[tuple[uuid.UUID, str, Decimal]]:
    return [(row.id, row.status, row.amount) for row in rows]


@pytest.fixture
async def user_id(committed: Sessions) -> uuid.UUID:
    async with committed() as db:
        user_id = await add_user(db)
        await add_connection(db, user_id, "uid")
        return user_id


@pytest.mark.parametrize("reverse", [False, True], ids=["in-order", "reversed"])
async def test_every_page_counts_before_deciding(
    committed: Sessions, user_id: uuid.UUID, reverse: bool
) -> None:
    """Also those after an empty one that says that there are more."""
    pages = [[pending()], [], [booked()]]
    if reverse:
        pages.reverse()
    bank = make_bank()
    client = object.__new__(EnableBankingClient)  # Only its pagination is used.

    async def page(_: str, *, continuation_key: str | None, **__: Any) -> Any:
        number = int(continuation_key or 0)
        following = number + 1
        return {
            "transactions": pages[number],
            "continuation_key": str(following) if following < len(pages) else None,
        }

    bank.get_all_transactions.side_effect = client.get_all_transactions
    with patch.object(client, "get_account_transactions", page, create=True):
        for _ in range(2):
            await sync_once(committed, bank, user_id)
            [row] = await stored(committed)
            assert (row.status, row.amount) == ("BOOK", Decimal("-18.00"))


async def test_a_change_without_new_movements_updates_everything_else(
    committed: Sessions, user_id: uuid.UUID
) -> None:
    bank = make_bank()
    bank.get_all_transactions.return_value = [pending()]
    await sync_once(committed, bank, user_id)
    [before] = await stored(committed)

    bank.get_all_transactions.return_value = [booked()]
    with (
        patch.object(transfers, "match_transfers", AsyncMock()) as match,
        patch.object(recurring, "detect_and_upsert", AsyncMock()) as detect,
        patch.object(
            sync,
            "commit_and_invalidate_dashboard",
            AsyncMock(side_effect=sync.commit_and_invalidate_dashboard),
        ) as invalidate,
    ):
        async with committed() as db:
            assert await sync_user(db, bank, user_id, Trigger.USER)

    match.assert_awaited_once()
    detect.assert_awaited_once()
    invalidate.assert_awaited_once()
    assert facts(await stored(committed)) == [(before.id, "BOOK", Decimal("-18.00"))]


async def test_only_missing_data_asks_for_everything_again(
    committed: Sessions, user_id: uuid.UUID
) -> None:
    """A contradiction would be the same the next time."""
    bank = make_bank()
    asked = bank.get_all_transactions
    asked.return_value = [booked(), booked(amount=None), booked("ref-2", day=None)]
    await sync_once(committed, bank, user_id)
    assert (await account_of(committed)).history_synced_at is None

    asked.return_value = [booked(amount="17.00"), booked("ref-2")]
    await sync_once(committed, bank, user_id)
    assert asked.await_args.kwargs["date_from"] is None
    marker = (await account_of(committed)).history_synced_at
    assert marker is not None

    asked.return_value = [booked(amount="17.00")]
    await sync_once(committed, bank, user_id)
    assert asked.await_args.kwargs["date_from"] is not None
    assert (await account_of(committed)).history_synced_at == marker
    assert [row.amount for row in await stored(committed)] == [Decimal("-18.00")] * 2


async def test_a_download_that_fails_leaves_the_pending_movement(
    committed: Sessions, user_id: uuid.UUID
) -> None:
    bank = make_bank()
    bank.get_all_transactions.return_value = [pending()]
    await sync_once(committed, bank, user_id)
    before = facts(await stored(committed))
    marker = (await account_of(committed)).history_synced_at

    bank.get_all_transactions.side_effect = TimeoutError
    await sync_once(committed, bank, user_id)

    assert facts(await stored(committed)) == before
    assert (await account_of(committed)).history_synced_at == marker


async def test_a_newer_pending_amount_replaces_the_old_one(
    committed: Sessions, user_id: uuid.UUID
) -> None:
    bank = make_bank()
    bank.get_all_transactions.return_value = [pending()]
    await sync_once(committed, bank, user_id)
    # SQLite only keeps the seconds, so let it be clear which one is the last.
    async with committed() as db:
        [row] = await db.scalars(select(Transaction))
        row.updated_at = datetime.now(timezone.utc) - timedelta(minutes=1)
        await db.commit()

    bank.get_all_transactions.return_value = [pending(amount="21.00")]
    await sync_once(committed, bank, user_id)

    assert facts(await stored(committed)) == [(row.id, "PDNG", Decimal("-21.00"))]


async def test_a_failure_undoes_the_changes_of_that_account_only(
    committed: Sessions,
) -> None:
    async with committed() as db:
        user_id = await add_user(db)
        await add_connection(db, user_id, "bad", "good")
    bank = make_bank()
    bank.get_all_transactions.return_value = [pending()]
    await sync_once(committed, bank, user_id)
    bad = await account_of(committed, "bad")
    categorize = transactions.categorize_batch

    async def of_the_bad_one() -> list[tuple[uuid.UUID, str, Decimal]]:
        rows = await stored(committed)
        return facts([row for row in rows if row.account_id == bad.id])

    before = await of_the_bad_one()

    async def fail(db: Any, rows: list[Transaction], owner: uuid.UUID) -> Any:
        if any(row.account_id == bad.id for row in rows):
            await db.flush()  # The change has reached the database.
            raise RuntimeError("synthetic failure")
        return await categorize(db, rows, owner)

    bank.get_all_transactions.return_value = [booked(), booked("ref-2")]
    with patch.object(transactions, "categorize_batch", fail):
        await sync_once(committed, bank, user_id)

    assert await of_the_bad_one() == before
    assert [state for _, state, _ in before] == ["PDNG"]
    assert len([row for row in await stored(committed) if row.status == "BOOK"]) == 2

    await sync_once(committed, bank, user_id)
    after = await of_the_bad_one()
    assert [state for _, state, _ in after] == ["BOOK", "BOOK"]
    assert before[0][0] in {id_ for id_, *_ in after}


# ── At the same time ─────────────────────────────────────────────────────────


@pytest.fixture
async def shared_user(postgres: Sessions) -> uuid.UUID:
    async with postgres() as db:
        user_id = await add_user(db)
        await add_connection(db, user_id, "uid", session_id="old-session")
        return user_id


async def test_two_syncs_at_once_change_it_once(
    postgres: Sessions, shared_user: uuid.UUID
) -> None:
    bank = make_bank()
    bank.get_all_transactions.return_value = [pending()]
    await sync_once(postgres, bank, shared_user)
    [before] = await stored(postgres)
    both_have_downloaded = asyncio.Barrier(2)
    # One of them got its answer before the bank confirmed the payment.
    answers = iter(([booked(), booked("ref-2")], [pending(), booked("ref-2")]))

    async def fetch(*_: Any, **__: Any) -> list[dict[str, Any]]:
        lot = next(answers)
        await both_have_downloaded.wait()
        return lot

    bank.get_all_transactions.side_effect = fetch
    async with asyncio.timeout(20):
        await asyncio.gather(*(sync_once(postgres, bank, shared_user) for _ in "ab"))

    rows = await stored(postgres)
    assert len(rows) == 2
    assert {(row.status, row.amount) for row in rows} == {("BOOK", Decimal("-18.00"))}
    assert before.id in {row.id for row in rows}


@pytest.mark.parametrize("change", ["disconnect", "renew"])
async def test_what_arrives_after_the_connection_changed_is_discarded(
    postgres: Sessions, shared_user: uuid.UUID, change: str
) -> None:
    bank = make_bank()
    bank.get_all_transactions.return_value = [pending()]
    await sync_once(postgres, bank, shared_user)
    before = facts(await stored(postgres))
    is_asking, may_answer = asyncio.Event(), asyncio.Event()

    async def fetch(uid: str, **_: Any) -> list[dict[str, Any]]:
        if uid == "new-uid":
            return [pending()]
        is_asking.set()
        await may_answer.wait()
        return [booked(), answer("ref-2")]

    bank.get_all_transactions.side_effect = fetch
    async with asyncio.timeout(20):
        late = asyncio.create_task(sync_once(postgres, bank, shared_user))
        await is_asking.wait()
        async with postgres() as db:
            service = BankingService(db, bank)
            account = await account_of(postgres)
            if change == "disconnect":
                await service.disconnect_bank(shared_user, account.connection_id)
            else:
                bank.create_session.return_value = bank_session(
                    "new-session", "new-uid", same_accounts_as="BBVA"
                )
                started = await service.initiate_connection(
                    shared_user, "BBVA", "ES", session_jti=JTI
                )
                await service.complete_connection(
                    shared_user, "code", state=started["state"], session_jti=JTI
                )
            await db.commit()
        may_answer.set()
        await late

    assert facts(await stored(postgres)) == before


async def test_repeated_gaps_bound_full_retries_without_certifying_history(
    committed: Sessions, user_id: uuid.UUID, caplog: pytest.LogCaptureFixture
) -> None:
    account = await account_of(committed)
    bank = make_bank()
    asked = bank.get_all_transactions
    valid = booked("valid")
    missing = [
        answer("private-ref", status=None, text="Private narrative"),
        booked("missing-sign", indicator=None),
        booked("missing-date", day=None),
    ]
    asked.side_effect = [[valid, *missing], [valid, *missing], [booked("recent")]]
    now = datetime.now(timezone.utc)
    errors = []
    for _ in range(3):
        async with committed() as db:
            errors.append(
                (await BankingService(db, bank).sync_all(user_id))[
                    account.connection_id
                ]
            )
            await db.commit()
        assert (await account_of(committed)).history_synced_at is None

    assert [call.kwargs["date_from"] for call in asked.await_args_list] == [
        None,
        None,
        (now - SYNC_OVERLAP).date(),
    ]
    assert errors == ["failed"] * 3
    assert {row.entry_reference for row in await stored(committed)} == {
        "valid",
        "recent",
    }
    assert "banking_incomplete_history" in caplog.text
    for private in ("private-ref", "Private narrative", str(account.id), str(user_id)):
        assert private not in caplog.text

    asked.side_effect = None
    asked.return_value = [valid, booked("recent"), booked("old", day="2020-01-01")]
    with patch("app.banking.service.datetime", wraps=datetime) as clock:
        clock.now.return_value = now + timedelta(hours=25)
        await sync_once(committed, bank, user_id)
    assert asked.await_args.kwargs["date_from"] is None
    assert (await account_of(committed)).history_synced_at is not None
    assert {row.entry_reference for row in await stored(committed)} == {
        "old",
        "valid",
        "recent",
    }


async def test_an_incomplete_recent_answer_does_not_postpone_the_whole_history(
    committed: Sessions, user_id: uuid.UUID
) -> None:
    """While it waits, the window neither moves nor grants another day."""
    account = await account_of(committed)
    bank = make_bank()
    asked = bank.get_all_transactions
    gap = booked("private", day=None)
    asked.return_value = [booked("first"), gap]
    start = datetime.now(timezone.utc)
    asked_from = []
    for hours in (0, 1, 2, 12, 24, 26):
        asked.return_value = [booked("first"), booked(f"at-{hours}"), gap]
        with patch("app.banking.service.datetime", wraps=datetime) as clock:
            clock.now.return_value = start + timedelta(hours=hours)
            async with committed() as db:
                errors = await BankingService(db, bank).sync_all(user_id)
                await db.commit()
        assert errors == {account.connection_id: "failed"}
        assert (await account_of(committed)).history_synced_at is None
        asked_from.append(asked.await_args.kwargs["date_from"])

    # The last whole one was an hour after the start: a day later, it is due again.
    recent = (start + timedelta(hours=1) - SYNC_OVERLAP).date()
    assert asked_from == [None, None, recent, recent, recent, None]
    assert len(await stored(committed)) == 7


async def test_a_bank_without_dates_can_complete_a_postponed_history(
    committed: Sessions, user_id: uuid.UUID
) -> None:
    """It rejects the window and gives everything, so there is nothing to wait for."""
    bank = make_bank()
    asked = bank.get_all_transactions
    asked.return_value = [booked("other", day=None)]
    for _ in range(2):
        await sync_once(committed, bank, user_id)
    assert (await account_of(committed)).history_synced_at is None

    async def fetch(*_: Any, date_from: Any, **__: Any) -> list[dict[str, Any]]:
        if date_from is not None:
            raise EnableBankingAPIError(422, "WRONG_DATE")
        return [booked("other")]

    asked.side_effect = fetch
    async with committed() as db:
        errors = await BankingService(db, bank).sync_all(user_id)
        await db.commit()
    assert list(errors.values()) == [None]
    assert (await account_of(committed)).history_synced_at is not None


async def test_a_savepoint_before_the_commit_does_not_forget_the_gap(
    committed: Sessions, user_id: uuid.UUID
) -> None:
    bank = make_bank()
    asked = bank.get_all_transactions
    asked.return_value = [booked(), booked("other", day=None)]
    for _ in range(3):
        async with committed() as db:
            await BankingService(db, bank).sync_all(user_id)
            async with db.begin_nested():
                pass
            await db.commit()

    first, second, third = (call.kwargs["date_from"] for call in asked.await_args_list)
    assert first is second is None
    assert third is not None


@pytest.mark.parametrize("with_balance", [True, False])
@pytest.mark.parametrize("had_history", [True, False])
async def test_a_late_whole_history_cannot_hide_a_newer_gap(
    postgres: Sessions, shared_user: uuid.UUID, with_balance: bool, had_history: bool
) -> None:
    """The one that started first ends last, and does not know what is missing."""
    async with postgres() as db:
        account = await db.get_one(BankAccount, (await account_of(postgres)).id)
        if had_history:
            account.history_synced_at = datetime.now(timezone.utc) - timedelta(days=8)
        await db.commit()
    started, resume = asyncio.Event(), asyncio.Event()
    slow, fast = make_bank(), make_bank()

    async def fetch(*_: Any, **__: Any) -> list[dict[str, Any]]:
        started.set()
        await resume.wait()
        return [booked()]

    slow.get_all_transactions.side_effect = fetch
    fast.get_all_transactions.return_value = [booked(), booked("other", day=None)]
    if not with_balance:
        fast.get_account_balances.side_effect = TimeoutError
    async with asyncio.timeout(20):
        task = asyncio.create_task(sync_once(postgres, slow, shared_user))
        await started.wait()
        await sync_once(postgres, fast, shared_user)
        resume.set()
        await task

    assert (await account_of(postgres)).history_synced_at is None
    [row] = await stored(postgres)
    assert row.entry_reference == "ref-1"
    # The next one, alone, can say that nothing is missing.
    await sync_once(postgres, slow, shared_user)
    assert slow.get_all_transactions.await_args.kwargs["date_from"] is None
    assert (await account_of(postgres)).history_synced_at is not None


async def test_a_late_partial_history_cannot_erase_a_newer_success(
    postgres: Sessions,
    shared_user: uuid.UUID,
) -> None:
    started, resume = asyncio.Event(), asyncio.Event()
    slow, fast = make_bank(), make_bank()

    async def fetch(*_: Any, **__: Any) -> list[dict[str, Any]]:
        started.set()
        await resume.wait()
        return [booked("other", day=None)]

    slow.get_all_transactions.side_effect = fetch
    fast.get_all_transactions.return_value = [booked()]
    async with asyncio.timeout(20):
        task = asyncio.create_task(sync_once(postgres, slow, shared_user))
        await started.wait()
        await sync_once(postgres, fast, shared_user)
        marker = (await account_of(postgres)).history_synced_at
        assert marker is not None
        resume.set()
        await task
    assert (await account_of(postgres)).history_synced_at == marker
    # Nothing is missing, so the user has nothing to know.
    async with postgres() as db:
        failures = await BankingService(db, fast).sync_all(shared_user)
    assert list(failures.values()) == [None]


@pytest.mark.parametrize(
    "broken",
    [{}, {"transactions": "wrong"}, {"transactions": [], "continuation_key": 123}],
)
async def test_a_broken_page_is_not_an_empty_history(
    committed: Sessions, user_id: uuid.UUID, broken: dict[str, Any]
) -> None:
    client = object.__new__(EnableBankingClient)
    bank = make_bank()
    bank.get_all_transactions.side_effect = client.get_all_transactions
    # Finite sequence, even if a broken continuation key were followed.
    pages = AsyncMock(side_effect=[broken, {"transactions": []}])
    with patch.object(client, "_request", pages):
        await sync_once(committed, bank, user_id)
    assert (await account_of(committed)).history_synced_at is None
    assert pages.await_count == 1


async def test_a_cyclic_page_key_cannot_duplicate_rows_or_advance_history(
    committed: Sessions,
    user_id: uuid.UUID,
) -> None:
    client = object.__new__(EnableBankingClient)
    bank = make_bank()
    bank.get_all_transactions.side_effect = client.get_all_transactions
    pages = AsyncMock(
        side_effect=[
            {"transactions": [booked(None)], "continuation_key": key}
            for key in ("a", "b", "a", None)
        ]
    )
    with patch.object(client, "get_account_transactions", pages):
        await sync_once(committed, bank, user_id)

    assert pages.await_count == 3
    assert not await stored(committed)
    assert (await account_of(committed)).history_synced_at is None


async def test_bad_provider_data_is_local_to_its_item_and_leaves_a_gap(
    committed: Sessions,
    user_id: uuid.UUID,
) -> None:
    client = object.__new__(EnableBankingClient)
    bank = make_bank()
    bank.get_all_transactions.side_effect = client.get_all_transactions
    page = {
        "transactions": [
            {"transaction_amount": {"amount": "bad"}},
            {"transaction_amount": []},
            None,
            {
                **booked("valid"),
                "transaction_amount": {"amount": "18.00"},
                "creditor": 7,
            },
        ]
    }
    with patch.object(client, "_request", AsyncMock(return_value=page)):
        async with committed() as db:
            result = await BankingService(db, bank).sync_all(user_id)
            await db.commit()
    assert list(result.values()) == ["failed"]
    assert (await account_of(committed)).history_synced_at is None
    [row] = await stored(committed)
    assert (row.entry_reference, row.amount) == ("valid", Decimal("-18.00"))


async def test_rolled_back_gaps_do_not_throttle_the_next_download(
    postgres: Sessions,
    shared_user: uuid.UUID,
) -> None:
    bank = make_bank()
    asked = bank.get_all_transactions
    asked.return_value = [booked(), booked("other", day=None)]
    async with postgres() as db:
        for _ in range(2):
            await BankingService(db, bank).sync_all(shared_user)
            await db.rollback()
    assert not await stored(postgres)
    await sync_once(postgres, bank, shared_user)
    await sync_once(postgres, bank, shared_user)
    assert all(call.kwargs["date_from"] is None for call in asked.await_args_list)


async def test_a_session_that_is_used_again_does_not_pile_up_listeners(
    committed: Sessions,
    user_id: uuid.UUID,
) -> None:
    bank = make_bank()
    bank.get_all_transactions.return_value = [booked(), booked("other", day=None)]
    async with committed() as db:
        events = db.sync_session.dispatch
        before = len(events.after_commit), len(events.after_transaction_end)
        known = len(service_module._gaps)
        for end in (db.rollback, db.rollback, db.commit, db.commit):
            await BankingService(db, bank).sync_all(user_id)
            async with db.begin_nested():
                pass  # It is not the end yet.
            assert len(service_module._gaps) == known
            await end()
            assert not db.sync_session.info
            known = len(service_module._gaps)
        assert before == (len(events.after_commit), len(events.after_transaction_end))
    account = await account_of(committed)
    _, is_repeated = service_module._gaps[service_module._account_key(account)]
    assert is_repeated  # The two that were committed count.


async def test_mismatched_connection_is_never_queried(
    committed: Sessions,
    user_id: uuid.UUID,
) -> None:
    account = await account_of(committed)
    async with committed() as db:
        other = await add_user(db)
        foreign = await add_connection(db, other, "other")
        row = await db.get_one(BankAccount, account.id)
        row.connection_id = foreign
        await db.commit()

    bank = make_bank()
    async with committed() as db:
        service = BankingService(db, bank)
        assert await service.sync_all(user_id) == {}
        await service.sync_balances(user_id)
    bank.get_all_transactions.assert_not_awaited()
    bank.get_account_balances.assert_not_awaited()
