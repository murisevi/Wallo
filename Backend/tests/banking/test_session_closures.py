"""T3.5 — The queue of sessions to close at the provider, and its maintenance."""

from __future__ import annotations

import asyncio
import logging
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

import pytest
from sqlalchemy import func, select, update

from app.banking import service as banking
from app.banking import sync
from app.banking.exceptions import EnableBankingAPIError, EnableBankingSessionError
from app.banking.models import BankConnection, BankOAuthState, BankSessionClosure
from app.banking.service import (
    CLOSURE_RESERVATION,
    SESSION_CLOSURE_MAX_ATTEMPTS,
    SESSION_CLOSURE_TTL,
    BankingService,
    attempt_session_closure,
    enqueue_session_closure,
    process_pending_session_closures,
)
from tests.banking.support import (
    JTI,
    Sessions,
    add_connection,
    add_user,
    make_bank,
)
from tests.conftest import TestSessionLocal


def _now() -> datetime:
    return datetime.now(timezone.utc)


async def _queue(sessions: Sessions, *session_ids: str) -> uuid.UUID:
    """Queue some closures without attempting them. Returns their user."""
    async with sessions() as db:
        user_id = await add_user(db)
        for session_id in session_ids:
            await enqueue_session_closure(db, user_id, None, session_id)
        await db.commit()
    return user_id


async def _stored(sessions: Sessions) -> BankSessionClosure:
    async with sessions() as db:
        return (await db.scalars(select(BankSessionClosure))).one()


async def _process(sessions: Sessions, bank: Any, **later: float) -> int:
    async with sessions() as db:
        return await process_pending_session_closures(
            db, bank, now=_now() + timedelta(**later)
        )


async def test_two_workers_send_each_closure_once(postgres: Sessions) -> None:
    await _queue(postgres, "s1", "s2", "s3")
    bank = make_bank()

    async def slow(_: str) -> None:
        await asyncio.sleep(0.05)

    bank.delete_session.side_effect = slow

    await asyncio.gather(*(_process(postgres, bank) for _ in range(3)))

    closed = sorted(call.args[0] for call in bank.delete_session.await_args_list)
    assert closed == ["s1", "s2", "s3"]


async def test_the_same_session_is_queued_once_even_at_the_same_time(
    postgres: Sessions,
) -> None:
    user_id = await _queue(postgres)

    async def enqueue() -> uuid.UUID | None:
        async with postgres() as db:
            closure_id, status = await enqueue_session_closure(
                db, user_id, None, "repeated"
            )
            await db.commit()
            assert status == "pending"
            return closure_id

    found = await asyncio.gather(*(enqueue() for _ in range(5)))

    assert set(found) == {(await _stored(postgres)).id}


async def test_the_same_session_is_not_queued_again(committed: Sessions) -> None:
    user_id = await _queue(committed, "repeated")

    async with committed() as db:
        again, status = await enqueue_session_closure(db, user_id, None, "repeated")
        await db.commit()

    assert (again, status) == ((await _stored(committed)).id, "pending")


async def test_a_session_that_another_connection_uses_is_not_closed(
    committed: Sessions,
) -> None:
    """Also if it starts to be used while its closure is waiting."""
    user_id = await _queue(committed, "waiting")
    async with committed() as db:
        await add_connection(db, user_id, "a", session_id="waiting")
        await add_connection(db, user_id, "b", session_id="shared")
        assert await enqueue_session_closure(db, user_id, None, "shared") == (
            None,
            "skipped_shared",
        )
    bank = make_bank()

    await _process(committed, bank)

    bank.delete_session.assert_not_awaited()
    closure = await _stored(committed)
    assert (closure.status, closure.session_id_ref) == ("closed", None)


async def test_a_worker_that_dies_frees_its_closure_after_a_while(
    committed: Sessions,
) -> None:
    await _queue(committed, "s")
    bank = make_bank()
    bank.delete_session.side_effect = asyncio.CancelledError
    with pytest.raises(asyncio.CancelledError):
        await _process(committed, bank)
    bank.delete_session.side_effect = None

    await _process(committed, bank)
    assert bank.delete_session.await_count == 1  # Still reserved

    await _process(committed, bank, seconds=CLOSURE_RESERVATION.total_seconds() + 1)
    assert bank.delete_session.await_count == 2
    assert (await _stored(committed)).status == "closed"


@pytest.mark.parametrize(
    "answer",
    [
        None,
        EnableBankingSessionError("CLOSED_SESSION"),
        EnableBankingAPIError(404, "NOT_FOUND"),
    ],
)
async def test_a_session_that_no_longer_exists_counts_as_closed(
    committed: Sessions, answer: Exception | None
) -> None:
    await _queue(committed, "s")
    bank = make_bank()
    bank.delete_session.side_effect = answer

    await _process(committed, bank)

    closure = await _stored(committed)
    assert (closure.status, closure.session_id_ref) == ("closed", None)
    assert closure.last_error_code is None


async def test_the_retries_are_spaced_out_and_have_an_end(committed: Sessions) -> None:
    await _queue(committed, "s")
    bank = make_bank()
    bank.delete_session.side_effect = EnableBankingAPIError(503, "down")

    await _process(committed, bank)
    await _process(committed, bank, seconds=30)
    assert bank.delete_session.await_count == 1

    for hours in range(1, 2 * SESSION_CLOSURE_MAX_ATTEMPTS):
        await _process(committed, bank, hours=2 * hours)

    assert bank.delete_session.await_count == SESSION_CLOSURE_MAX_ATTEMPTS
    closure = await _stored(committed)
    assert (closure.status, closure.session_id_ref) == ("failed", None)
    assert closure.last_error_code == "HTTP_503"


async def test_a_provider_that_does_not_answer_is_not_waited_for(
    committed: Sessions, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _queue(committed, "s")
    monkeypatch.setattr(banking, "CLOSURE_TIMEOUT", timedelta(milliseconds=20))
    bank = make_bank()

    async def hang(_: str) -> None:
        await asyncio.Event().wait()

    bank.delete_session.side_effect = hang

    async with asyncio.timeout(5):
        await _process(committed, bank)

    closure = await _stored(committed)
    assert (closure.status, closure.last_error_code) == ("pending", "TimeoutError")


async def test_an_answer_that_arrives_after_expiring_changes_nothing(
    committed: Sessions,
) -> None:
    await _queue(committed, "s")
    bank = make_bank()

    async def slow(_: str) -> None:
        later = SESSION_CLOSURE_TTL + timedelta(hours=1)
        await _process(committed, None, seconds=later.total_seconds())
        raise EnableBankingAPIError(503, "down")

    bank.delete_session.side_effect = slow
    closure_id = (await _stored(committed)).id
    async with committed() as db:
        await attempt_session_closure(db, bank, closure_id)

    closure = await _stored(committed)
    assert (closure.status, closure.session_id_ref) == ("expired", None)


# ── Maintenance ──────────────────────────────────────────────────────────────


async def test_without_a_provider_the_references_still_expire(
    committed: Sessions,
) -> None:
    user_id = await _queue(committed, "old", "recent")
    async with committed() as db:
        await db.execute(
            update(BankSessionClosure)
            .where(BankSessionClosure.session_id_ref == "old")
            .values(expires_at=_now() - timedelta(minutes=1))
        )
        await BankingService(db, make_bank()).initiate_connection(
            user_id, "BBVA", "ES", session_jti=JTI
        )
        await db.execute(
            update(BankOAuthState).values(expires_at=_now() - timedelta(minutes=1))
        )
        await db.commit()

    await sync.maintain_banking(committed, None)

    async with committed() as db:
        closures = (await db.scalars(select(BankSessionClosure))).all()
        assert {(c.status, c.session_id_ref, c.attempts) for c in closures} == {
            ("expired", None, 0),
            # It waits for a provider without using up its attempts.
            ("pending", "recent", 0),
        }
        assert await db.scalar(select(func.count(BankConnection.id))) == 0

    # As soon as there is one, it goes on.
    bank = make_bank()
    await sync.maintain_banking(committed, bank)
    bank.delete_session.assert_awaited_once_with("recent")


async def test_the_maintenance_goes_on_after_a_failure_that_it_logs_without_details(
    committed: Sessions,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    await _queue(committed, "s")
    bank = make_bank()

    async def fail(_: Any) -> None:
        raise RuntimeError("PRIVATE-DETAIL")

    monkeypatch.setattr(sync, "cleanup_abandoned_authorizations", fail)

    await sync.maintain_banking(committed, bank)

    bank.delete_session.assert_awaited_once_with("s")
    assert "step=authorizations code=RuntimeError" in caplog.text
    assert "PRIVATE-DETAIL" not in caplog.text


async def test_the_maintenance_repeats_also_without_a_provider(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[Any] = []

    async def maintain(_: Sessions, eb_client: Any) -> None:
        seen.append(eb_client)

    async def sleep(seconds: float) -> None:
        assert seconds == sync.CHECK_EVERY.total_seconds()
        if len(seen) == 3:
            raise asyncio.CancelledError

    monkeypatch.setattr(sync, "maintain_banking", maintain)
    monkeypatch.setattr(sync.asyncio, "sleep", sleep)

    with pytest.raises(asyncio.CancelledError):
        await sync.run_banking_maintenance(TestSessionLocal, None)
    assert seen == [None] * 3


async def test_the_logs_of_a_closure_do_not_identify_the_session(
    committed: Sessions, caplog: pytest.LogCaptureFixture
) -> None:
    session_id = "PRIVATE-SESSION-ID"
    user_id = await _queue(committed, session_id)
    bank = make_bank()
    bank.delete_session.side_effect = EnableBankingAPIError(500, session_id)

    with caplog.at_level(logging.DEBUG, logger="app"):
        await _process(committed, bank)

    assert "code=HTTP_500" in caplog.text
    assert session_id not in caplog.text
    assert str(user_id) not in caplog.text
