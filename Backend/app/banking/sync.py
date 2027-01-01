"""When to ask the banks for new data, within what they allow.

Without the user asking for it, a bank serves each account 4 times a day at most
(article 36(5) of the EU Regulation 2018/389). Opening the app does not count as asking,
according to the European Banking Authority, but pressing "Actualizar" does. Wallo also
counts reloading the page, which is a gesture of the user too, and signing in, when they
have just typed their password. The other syncs share those 4: they happen when the user
opens the app and the data is no longer recent, and when a bank has not been asked for a
whole day.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from collections.abc import Sequence
from datetime import datetime, timedelta, timezone
from enum import Enum, auto
from functools import partial
from typing import Any
from weakref import WeakValueDictionary

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.banking.client import EnableBankingClient
from app.banking.models import BankConnection, BankSyncAttempt
from app.banking.schemas import SyncError
from app.banking.service import (
    LIMIT_WINDOW,
    AccountToAsk,
    BankingService,
    accounts_to_ask,
    as_aware,
    cleanup_abandoned_authorizations,
    has_expired,
    limit_reached,
    process_pending_session_closures,
)
from app.categories import merchant_profiles
from app.core.cache import commit_and_invalidate_dashboard
from app.core.logging_utils import opaque_ref

logger = logging.getLogger(__name__)

MAX_UNATTENDED_SYNCS = 4
# Data newer than this is recent enough for someone who opens the app.
RECENT = timedelta(hours=2)
# And than this, for someone who reloads the page to have the latest.
FRESH = timedelta(minutes=15)
# Signing in twice in a row, or in two browsers, asks the banks once. A bank that always
# fails is never fresh: this also keeps each reload from asking it.
COOLDOWN = timedelta(minutes=3)
# What Enable Banking recommends waiting after a bank reaches its limit. It only says so
# for the unattended requests: applying it to the others is a precaution.
AFTER_LIMIT_REACHED = timedelta(hours=6)
CHECK_EVERY = timedelta(minutes=15)


class Trigger(Enum):
    USER = auto()  # Pressed the button
    LOGIN = auto()  # Signed in
    RELOAD = auto()  # Reloaded the page, for sure
    VISIT = auto()  # Opened the app, or came back to it
    DAILY = auto()  # Nobody did anything in a whole day


def _is_attended(trigger: Trigger) -> bool:
    """Whether the user is there asking for it: the daily limit does not apply."""
    return trigger in (Trigger.USER, Trigger.LOGIN, Trigger.RELOAD)


# One sync at a time for each user. An entry disappears when nobody holds its lock.
_locks: WeakValueDictionary[uuid.UUID, asyncio.Lock] = WeakValueDictionary()


# Whose banks are being asked now. In memory: there is only one server.
_downloading: set[uuid.UUID] = set()


def is_syncing(user_id: uuid.UUID) -> bool:
    """Whether new data is on its way. Not while it only looks at whether it is time to.

    The lock would say yes then too, and whoever opens the app does both at once.
    """
    return user_id in _downloading


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _last_success(attempts: Sequence[BankSyncAttempt]) -> datetime | None:
    """When everything was last downloaded and stored."""
    return max(
        (
            as_aware(attempt.finished_at)
            for attempt in attempts
            if attempt.finished_at and not attempt.error
        ),
        default=None,
    )


def _is_paused(attempts: Sequence[BankSyncAttempt], now: datetime) -> bool:
    """Whether the bank said not long ago that it accepts no more requests."""
    limited = limit_reached(attempts)
    return (
        limited is not None
        and limited.finished_at is not None
        and now - as_aware(limited.finished_at) < AFTER_LIMIT_REACHED
    )


def is_due(
    trigger: Trigger, attempts: Sequence[BankSyncAttempt], now: datetime
) -> bool:
    """Whether to sync a connection now.

    ``attempts`` are those within LIMIT_WINDOW, oldest first.
    """
    if trigger is Trigger.USER:
        return True
    if trigger is Trigger.DAILY:
        return not attempts
    unattended = sum(not attempt.is_attended for attempt in attempts)
    if trigger is Trigger.VISIT and unattended >= MAX_UNATTENDED_SYNCS:
        return False
    if not attempts:
        return True
    if _is_paused(attempts, now):
        return False
    if trigger is Trigger.RELOAD:
        success = _last_success(attempts)
        if success and now - success <= FRESH:
            return False
    wait = RECENT if trigger is Trigger.VISIT else COOLDOWN
    return now - as_aware(attempts[-1].started_at) >= wait


async def _claim(
    db: AsyncSession, user_id: uuid.UUID, trigger: Trigger, requested_at: datetime
) -> tuple[dict[uuid.UUID, uuid.UUID], list[AccountToAsk], bool]:
    """Log an attempt for each connection to sync, before sending any request.

    Returns the attempt of each connection, the accounts that it is for, and whether
    another sync has finished since this one was requested. Only those accounts can be
    asked for: whatever a renewal adds afterwards has not been counted here.
    """
    now = _now()
    # Locked, so that two servers cannot both take the last attempt of the day.
    connections = await db.scalars(
        select(BankConnection)
        .where(BankConnection.user_id == user_id, BankConnection.status == "active")
        .order_by(BankConnection.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    usable = [conn.id for conn in connections if not has_expired(conn, now)]
    attempts: dict[uuid.UUID, list[BankSyncAttempt]] = {id_: [] for id_ in usable}
    for attempt in await db.scalars(
        select(BankSyncAttempt)
        .where(
            BankSyncAttempt.connection_id.in_(usable),
            BankSyncAttempt.started_at > now - LIMIT_WINDOW,
        )
        .order_by(BankSyncAttempt.started_at)
        .execution_options(populate_existing=True)
    ):
        attempts[attempt.connection_id].append(attempt)

    claimed = {}
    already_updated = False
    for connection_id, previous in attempts.items():
        if any(
            attempt.finished_at and as_aware(attempt.finished_at) >= requested_at
            for attempt in previous
        ):
            already_updated = True
        elif is_due(trigger, previous, now):
            claimed[connection_id] = uuid.uuid4()
    db.add_all(
        BankSyncAttempt(
            id=attempt_id,
            connection_id=connection_id,
            is_attended=_is_attended(trigger),
            started_at=now,
        )
        for connection_id, attempt_id in claimed.items()
    )
    accounts = await accounts_to_ask(db, user_id, claimed) if claimed else []
    await db.commit()
    return claimed, accounts, already_updated


async def _finish(
    db: AsyncSession,
    claimed: dict[uuid.UUID, uuid.UUID],
    errors: dict[uuid.UUID, SyncError | None],
) -> None:
    """Note how each attempt ended.

    Those without a result stay unfinished. They count as requests, but say neither that
    the data is recent nor that the bank works: the user has renewed or disconnected it
    meanwhile, or it has no accounts.
    """
    for connection_id, error in errors.items():
        await db.execute(
            update(BankSyncAttempt)
            .where(BankSyncAttempt.id == claimed[connection_id])
            .values(finished_at=_now(), error=error)
            .execution_options(synchronize_session=False)
        )


async def sync_user(
    db: AsyncSession,
    eb_client: EnableBankingClient,
    user_id: uuid.UUID,
    trigger: Trigger,
    *,
    redis: Any | None = None,
    psu_ip: str | None = None,
    psu_user_agent: str | None = None,
) -> bool:
    """Bring the user's banks up to date, if it is time to. Commits.

    Returns whether there may be new data since the call. The PSU headers tell the bank
    that the user is asking, so only the attended triggers may send them.
    """
    if not _is_attended(trigger):
        psu_ip = psu_user_agent = None
    requested_at = _now()
    await db.commit()  # No transaction stays open while it waits for its turn
    async with _locks.setdefault(user_id, asyncio.Lock()):
        claimed, accounts, already_updated = await _claim(
            db, user_id, trigger, requested_at
        )
        if not claimed:
            return already_updated
        _downloading.add(user_id)
        try:
            try:
                errors = await BankingService(db, eb_client).sync_all(
                    user_id,
                    psu_ip=psu_ip,
                    psu_user_agent=psu_user_agent,
                    accounts=accounts,
                )
            except Exception:
                await db.rollback()
                await _finish(db, claimed, dict.fromkeys(claimed, "failed"))
                await db.commit()
                raise
            await _finish(db, claimed, errors)
            await commit_and_invalidate_dashboard(db, redis, user_id)
        finally:
            _downloading.discard(user_id)
        merchant_profiles.wake()
        return True


async def sync_every_user(
    session_factory: async_sessionmaker[AsyncSession],
    eb_client: EnableBankingClient,
    redis: Any | None = None,
) -> None:
    """Sync the banks that nobody has asked for in a whole day."""
    async with session_factory() as db:
        user_ids = await db.scalars(
            select(BankConnection.user_id)
            .where(BankConnection.status == "active")
            .distinct()
        )
        pending = user_ids.all()
    for user_id in pending:
        try:
            async with session_factory() as db:
                await sync_user(db, eb_client, user_id, Trigger.DAILY, redis=redis)
        except Exception as exc:
            # Without the trace: it can include what the bank answered.
            logger.error(
                "banking_daily_sync_failed user=%s code=%s",
                opaque_ref(user_id),
                type(exc).__name__,
            )


async def maintain_banking(
    session_factory: async_sessionmaker[AsyncSession],
    eb_client: EnableBankingClient | None,
) -> None:
    """Clean abandoned authorizations, then expire and retry the pending closures."""
    # Each one by itself: a failure in the first must not keep references forever.
    for name, step in (
        ("authorizations", cleanup_abandoned_authorizations),
        ("closures", partial(process_pending_session_closures, eb_client=eb_client)),
    ):
        try:
            async with session_factory() as db:
                await step(db)
                await db.commit()
        except Exception as exc:
            logger.error(
                "banking_maintenance_failed step=%s code=%s", name, type(exc).__name__
            )


async def run_banking_maintenance(
    session_factory: async_sessionmaker[AsyncSession],
    eb_client: EnableBankingClient | None,
) -> None:
    """Runs as long as the server does, also without a provider to ask.

    ``eb_client`` may be None: the old references are forgotten all the same, and the
    closures that are still valid wait in the queue without spending attempts.
    """
    while True:
        await maintain_banking(session_factory, eb_client)
        await asyncio.sleep(CHECK_EVERY.total_seconds())


async def run_daily_syncs(
    session_factory: async_sessionmaker[AsyncSession],
    eb_client: EnableBankingClient,
    redis: Any | None = None,
) -> None:
    """Runs as long as the server does.

    The attempts are in the database: starting the server again does not repeat a sync.
    """
    while True:
        try:
            await sync_every_user(session_factory, eb_client, redis)
        except Exception as exc:
            logger.error("banking_daily_check_failed code=%s", type(exc).__name__)
        await asyncio.sleep(CHECK_EVERY.total_seconds())
