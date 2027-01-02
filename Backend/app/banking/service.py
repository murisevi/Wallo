"""Banking domain service — orchestrates Enable Banking client + DB."""

from __future__ import annotations

import asyncio
import csv
import hashlib
import io
import logging
import re
import secrets
import unicodedata
import uuid
from collections import OrderedDict
from collections.abc import Awaitable, Callable, Collection, Iterable, Sequence
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from typing import Any, cast
from urllib.parse import SplitResult, urlsplit, urlunsplit

from fastapi import HTTPException, status
from sqlalchemy import (
    ColumnElement,
    and_,
    delete,
    event,
    func,
    insert,
    or_,
    select,
    update,
)
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session, SessionTransaction, aliased

from app.banking.client import DEFAULT_CONSENT, EnableBankingClient
from app.banking.exceptions import (
    EnableBankingAPIError,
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
from app.banking.schemas import (
    BankAccountResponse,
    BankConnectionResponse,
    BankSessionClosureResponse,
    ConnectedAccountResponse,
    DisconnectBankResponse,
    ExternalClosureStatus,
    SyncError,
)
from app.categories import merchant_profiles
from app.config import settings
from app.core.csv_utils import sanitize_csv_cell
from app.core.logging_utils import opaque_ref, safe_error_code
from app.exchange_rates.service import converted_balance

logger = logging.getLogger(__name__)

# One bank can hold several accounts with the same name, one per currency.
ACCOUNT_ORDER = (
    BankConnection.bank_name,
    BankAccount.name,
    BankAccount.currency,
    BankAccount.id,
)

OnCommitted = Callable[[], Awaitable[None]]

# Balance type priority: best → worst
_BALANCE_PRIORITY = ["ITAV", "XPCD", "CLBD"]

# Banks that are not directly available in the Enable Banking SANDBOX are mapped
# to a sandbox ASPSP that can process the OAuth flow on their behalf.
# This map is ONLY applied when ENABLE_BANKING_ENVIRONMENT=sandbox.
# In production every bank name is sent as-is to Enable Banking.
# Key: (display_name_lower, country_upper)  →  (aspsp_name, aspsp_country)
_SANDBOX_ASPSP_MAP: dict[tuple[str, str], tuple[str, str]] = {
    ("banco santander", "ES"): ("Mock ASPSP", "ES"),
}

# Accounts downloaded from the banks at the same time.
MAX_PARALLEL_DOWNLOADS = 4

# How far back the attempts count for the limit of the day (sync.py). Slightly over a
# day: the requests go out a little after the sync starts.
LIMIT_WINDOW = timedelta(hours=24, minutes=10)

# A sync asks only for recent transactions if all of them were downloaded less than
# FULL_SYNC_EVERY ago. Recent means from SYNC_OVERLAP before that download, not before
# the last sync: whatever happened since then is always inside, even if some syncs in
# between failed. Older movements that the bank changes late arrive with the next full
# one.
FULL_SYNC_EVERY = timedelta(days=7)
SYNC_OVERLAP = timedelta(days=30)

# After two incomplete full answers, keep fetching recent movements while waiting
# a day to try the whole history again. This is only a per-worker throttle. Losing
# an entry (eviction or restart) costs a full download and never skips history.
_HISTORY_RETRY = timedelta(days=1)
_MAX_GAPS = 2048
_AccountKey = tuple[uuid.UUID, uuid.UUID, uuid.UUID]
_gaps: OrderedDict[_AccountKey, tuple[datetime, bool]] = OrderedDict()

# T3.4: Single-use bank OAuth state lifetime and allowed callback paths.
OAUTH_STATE_TTL = timedelta(minutes=15)
_ALLOWED_CALLBACK_PATHS = frozenset({"/banking/callback", "/settings/callback"})
# An exchange lasts seconds. After this long, the server stopped in the middle of it.
EXCHANGE_LOST_AFTER = timedelta(hours=24)

# T3.5: Durable bounded external session closure retry parameters.
SESSION_CLOSURE_TTL = timedelta(days=7)
SESSION_CLOSURE_MAX_ATTEMPTS = 5
# Longest that whoever disconnects a bank waits for the provider.
CLOSURE_TIMEOUT = timedelta(seconds=10)
# How long an attempt is reserved for one worker. Longer than any attempt can last.
CLOSURE_RESERVATION = timedelta(minutes=2)
BANK_CONSENT_NOTICE = (
    "La desconexión local y el cierre de sesión en el proveedor no revocan "
    "automáticamente el consentimiento PSD2 en tu banco. Revisa y revoca el "
    "permiso directamente en la banca online o app de tu entidad si deseas "
    "cortar el acceso por completo."
)


@dataclass
class _Download:
    """Answer of the bank for one account. ``None`` is what could not be fetched."""

    started_at: datetime
    is_full: bool
    deferred: bool = False
    balances: list[dict[str, Any]] | None = None
    transactions: list[dict[str, Any]] | None = None
    errors: list[Exception] = field(default_factory=list)


Consent = tuple[uuid.UUID, str, str | None]


@dataclass(frozen=True)
class AccountToAsk:
    """An account, and the consent that it is asked for with.

    That is its connection, its uid and the authorization that the user gave. Each
    renewal has another authorization, also when the bank gives the same session and
    the same uids again. An answer is only valid while none of them has changed.
    """

    account: BankAccount
    consent: Consent

    @classmethod
    def of(cls, account: BankAccount, authorization_id: str | None) -> AccountToAsk:
        return cls(
            account, (account.connection_id, account.external_uid, authorization_id)
        )


async def accounts_to_ask(
    db: AsyncSession,
    user_id: uuid.UUID,
    connection_ids: Collection[uuid.UUID] | None = None,
) -> list[AccountToAsk]:
    """The accounts of the active connections, or only of some of them.

    Whoever counts the requests needs them from before letting go of the connections:
    a renewal can add to one of them accounts that have already spent theirs.
    """
    query = (
        select(BankAccount, BankConnection.authorization_id)
        .join(BankConnection, BankAccount.connection_id == BankConnection.id)
        .where(
            BankAccount.user_id == user_id,
            BankConnection.user_id == user_id,
            BankConnection.status == "active",
        )
        .execution_options(populate_existing=True)
    )
    if connection_ids is not None:
        query = query.where(BankConnection.id.in_(connection_ids))
    return [AccountToAsk.of(*row) for row in await db.execute(query)]


def as_aware(value: datetime) -> datetime:
    """SQLite, used in tests, returns datetimes without their time zone."""
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def has_expired(connection: BankConnection, now: datetime) -> bool:
    """Whether the bank needs the user's consent again."""
    until = connection.session_valid_until
    return connection.status == "expired" or (
        connection.status == "active" and until is not None and as_aware(until) <= now
    )


def _hash_state(raw_state: str) -> str:
    return hashlib.sha256(raw_state.encode()).hexdigest()


def _validate_redirect_url(redirect_url: str | None) -> str:
    """T3.4 / T3.9: Allow only server-authorized callback URLs."""
    configured = settings.enable_banking_redirect_url.strip()
    if redirect_url is None:
        return configured

    base = urlsplit(configured)
    parsed: SplitResult | None
    try:
        parsed = urlsplit(redirect_url.strip())
    except ValueError:  # For example, an IPv6 address that does not end
        parsed = None
    if (
        parsed is None
        or parsed.query
        or parsed.fragment
        or parsed.scheme.lower() != base.scheme.lower()
        # With the user name and password, if there are any
        or parsed.netloc.lower() != base.netloc.lower()
        or parsed.path not in _ALLOWED_CALLBACK_PATHS | {base.path}
    ):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="La URL de retorno bancario no está autorizada por el servidor.",
        )
    # Only the path comes from the request: urlsplit ignores some characters.
    return urlunsplit((base.scheme, base.netloc, parsed.path, "", ""))


def _normalized_name(bank_name: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", bank_name).split()).casefold()


def _provider_aspsp(bank_name: str, bank_country: str) -> tuple[str, str]:
    """The bank to ask Enable Banking for. In the sandbox, some have a stand-in."""
    country = bank_country.upper()
    if settings.enable_banking_environment.lower() == "sandbox":
        return _SANDBOX_ASPSP_MAP.get(
            (_normalized_name(bank_name), country), (bank_name, country)
        )
    return bank_name, country


def _aspsp_key(bank_name: str, bank_country: str) -> tuple[str, str]:
    """Same for a bank and for its stand-in, however they are written."""
    name, country = _provider_aspsp(bank_name, bank_country)
    return _normalized_name(name), country


def _is_expected_aspsp(aspsp: object, bank_name: str, bank_country: str) -> bool:
    """Whether a session is from the bank that the user chose, or its stand-in."""
    if not isinstance(aspsp, dict):
        return False
    name, country = aspsp.get("name"), aspsp.get("country")
    if not isinstance(name, str) or not isinstance(country, str):
        return False
    return (_normalized_name(name), country.upper()) in (
        (_normalized_name(bank_name), bank_country.upper()),
        _aspsp_key(bank_name, bank_country),
    )


def _require_renewable(
    source: BankConnection | None, bank_name: str, bank_country: str
) -> None:
    """Check that a connection of the user can be renewed with this bank."""
    if source is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Bank connection not found",
        )
    if source.status not in ("active", "expired"):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Esta conexión ya no se puede renovar. Conecta el banco de nuevo.",
        )
    if _aspsp_key(source.bank_name, source.bank_country) != _aspsp_key(
        bank_name, bank_country
    ):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="El banco no corresponde a la conexión que se quiere renovar.",
        )


def _parse_valid_until(access: object) -> datetime | None:
    raw = access.get("valid_until") if isinstance(access, dict) else None
    if not isinstance(raw, str) or not raw:
        return None
    try:
        return as_aware(datetime.fromisoformat(raw.replace("Z", "+00:00")))
    except ValueError:
        logger.warning("Could not parse session valid_until format")
        return None


def _ascii_slug(text: str) -> str:
    """Only what any browser and file system accept, and HTTP headers allow."""
    ascii_text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", "-", ascii_text.lower())[:40].strip("-") or "banco"


def _find_institution(
    bank_name: str, country: str, institutions: Sequence[dict[str, Any]]
) -> dict[str, Any] | None:
    """Find the matching Enable Banking catalogue entry for a bank + country."""
    country_upper = country.upper()
    for bank in institutions:
        if (
            bank.get("name") == bank_name
            and str(bank.get("country", "")).upper() == country_upper
        ):
            return bank
    return None


def _consent_validity(
    bank_name: str, country: str, institutions: Sequence[dict[str, Any]]
) -> timedelta:
    """Longest consent the bank accepts: the user has to renew it by hand."""
    bank = _find_institution(bank_name, country, institutions)
    seconds = bank.get("maximum_consent_validity") if bank else None
    return timedelta(seconds=seconds) if seconds else DEFAULT_CONSENT


# Ways to recognise an account, from the most to the least reliable. Neither the hash
# nor the IBAN is enough alone: an account in several currencies has only one of each.
_SAME_ACCOUNT: tuple[Callable[[BankAccount], object], ...] = (
    lambda account: account.external_uid,
    lambda account: (
        account.identification_hash and (account.identification_hash, account.currency)
    ),
    # Accounts stored before Wallo kept the hash.
    lambda account: account.iban and (account.iban, account.currency),
)


def _match_accounts(
    incoming: Sequence[BankAccount], stored: Sequence[BankAccount]
) -> dict[str, BankAccount]:
    """Pair the accounts of a new session with those already stored, by their new uid.

    ``stored`` goes from the most to the least preferred.
    """
    matches: dict[str, BankAccount] = {}
    for key_of in _SAME_ACCOUNT:
        for account in incoming:
            key = key_of(account)
            if not key or account.external_uid in matches:
                continue
            # Mixing up two accounts would mix their movements. If the bank gives
            # several with the same key, the name must agree too.
            is_unique = sum(key_of(other) == key for other in incoming) == 1
            for candidate in stored:
                if (
                    key_of(candidate) == key
                    and (is_unique or candidate.name == account.name)
                    and candidate not in matches.values()
                ):
                    matches[account.external_uid] = candidate
                    break
    return matches


def _worst_error(errors: Sequence[Exception]) -> SyncError | None:
    if not errors:
        return None
    if any(isinstance(error, EnableBankingSessionError) for error in errors):
        return "session_expired"
    if any(isinstance(error, EnableBankingRateLimitError) for error in errors):
        return "rate_limited"
    return "failed"


def limit_reached(attempts: Iterable[BankSyncAttempt]) -> BankSyncAttempt | None:
    """The last time that the bank said that it accepts no more requests.

    Or None if something has worked since then. Another failure does not mean that it
    accepts them again. Nor does an answer to what was asked before reaching the limit,
    however late it arrives.
    """
    ended = sorted(
        (attempt for attempt in attempts if attempt.finished_at),
        key=lambda attempt: as_aware(attempt.started_at),
    )
    limited = None
    for attempt in ended:
        if attempt.error == "rate_limited":
            limited = attempt
        elif attempt.error is None:
            limited = None
    return limited


async def _carry_attempts(
    db: AsyncSession, previous: Collection[uuid.UUID], connection_id: uuid.UUID
) -> None:
    """Make the new connection of some accounts remember what they have already spent.

    The bank counts by account, whatever consent is used. ``previous`` are the
    connections that they come from, which may keep other accounts and their own
    attempts. The copies never say that something was downloaded: that was of other
    accounts too, or not of all of these.
    """
    by_connection: dict[uuid.UUID, list[BankSyncAttempt]] = {}
    for attempt in await db.scalars(
        select(BankSyncAttempt)
        .where(
            BankSyncAttempt.connection_id.in_({*previous, connection_id}),
            BankSyncAttempt.started_at > datetime.now(timezone.utc) - LIMIT_WINDOW,
        )
        .order_by(BankSyncAttempt.started_at.desc())
        .execution_options(populate_existing=True)
    ):
        by_connection.setdefault(attempt.connection_id, []).append(attempt)
    own = by_connection.pop(connection_id, [])
    # What was known here was of the accounts that it had before, not of these: that one
    # of them worked does not end the break of another. Only its own break goes on.
    own_break = limit_reached(own)
    await db.execute(
        update(BankSyncAttempt)
        .where(
            BankSyncAttempt.connection_id == connection_id,
            BankSyncAttempt.id.not_in([own_break.id] if own_break else []),
        )
        .values(finished_at=None)
        .execution_options(synchronize_session=False)
    )
    copies: list[BankSyncAttempt] = []

    # The break that the bank asked for goes on too.
    breaks = [each for each in map(limit_reached, by_connection.values()) if each]
    if breaks:
        last = max(breaks, key=lambda each: as_aware(each.started_at))
        copies.append(
            BankSyncAttempt(
                is_attended=last.is_attended,
                started_at=last.started_at,
                finished_at=last.finished_at,
                error=last.error,
            )
        )

    # An account has spent what its connection had. Together they have not spent the
    # sum, but the most that any of them had at each moment: two syncs at the same
    # time, or a copy of the same one, count once.
    spent = [as_aware(each.started_at) for each in own + copies if not each.is_attended]
    moments = sorted(
        (
            (as_aware(attempt.started_at), position)
            for attempts in by_connection.values()
            for position, attempt in enumerate(
                (each for each in attempts if not each.is_attended), start=1
            )
        ),
        reverse=True,
    )
    for started_at, position in moments:
        if sum(other >= started_at for other in spent) < position:
            spent.append(started_at)
            copies.append(BankSyncAttempt(is_attended=False, started_at=started_at))
    for copy in copies:
        copy.connection_id = connection_id
    db.add_all(copies)


def _account_key(account: BankAccount) -> _AccountKey:
    return account.user_id, account.connection_id, account.id


def _settle_history(
    account: BankAccount, data: _Download, *, is_complete: bool, changed_at: datetime
) -> bool:
    """Note how far the history is known. Returns whether this answer found a gap in it.

    Syncs can end in another order than they started. ``changed_at`` is when the account
    was last written before this one, whose lock is held. Most writes note
    it with the clock of the database: if it is ahead of the one of ``started_at``, this
    answer is not trusted, which only costs another full download. A gap is noted here,
    with the same clock as ``started_at``.
    """
    known = account.history_synced_at
    if is_complete:
        # If somebody else has written since this download started, that one may have
        # found a gap that this answer is too old to show. Not knowing it only costs
        # another full download.
        if data.is_full and changed_at <= data.started_at:
            account.history_synced_at = data.started_at
        return False
    if known is not None and as_aware(known) > data.started_at:
        return False  # A later answer had everything.
    if data.is_full:
        # Also if it was not necessary to ask for everything: what is missing can be
        # older than the overlap.
        account.history_synced_at = None
    # Even if nothing else changes, for those that started before to see it.
    account.updated_at = datetime.now(timezone.utc)
    return True


# In the info of a session: its transaction, and the gaps that it found.
_FOUND_GAPS = "bank_history_gaps"


def _remember_gaps(db: AsyncSession, gaps: dict[_AccountKey, datetime]) -> None:
    """Only throttle a batch whose valid movements actually committed."""
    session = db.sync_session
    transaction = session.get_transaction()
    if not gaps or transaction is None:
        return
    found = session.info.get(_FOUND_GAPS)
    if found and found[0] is transaction:
        gaps = {**found[1], **gaps}
    session.info[_FOUND_GAPS] = transaction, gaps


# Of all the sessions, and only once: listeners added in each sync would pile up in a
# session that is used again.
@event.listens_for(Session, "after_commit")
def _keep_gaps(session: Session) -> None:
    """Also called when a savepoint is released, which does not commit anything yet."""
    transaction, gaps = session.info.get(_FOUND_GAPS, (None, {}))
    if session.in_nested_transaction() or session.get_transaction() is not transaction:
        return
    for key, started in gaps.items():
        previous = _gaps.get(key)
        if previous and started <= previous[0]:
            continue
        _gaps[key] = (started, previous is not None)
        _gaps.move_to_end(key)
        if len(_gaps) > _MAX_GAPS:
            _gaps.popitem(last=False)


@event.listens_for(Session, "after_transaction_end")
def _forget_found_gaps(session: Session, ended: SessionTransaction) -> None:
    """Whether it was committed or not. The next transaction is another sync."""
    if session.info.get(_FOUND_GAPS, (None,))[0] is ended:
        del session.info[_FOUND_GAPS]


def _incremental_start(account: BankAccount, now: datetime) -> date | None:
    """First day to ask for, or None to download everything."""
    if account.history_synced_at is None:
        return None
    last_full = as_aware(account.history_synced_at)
    if now - last_full >= FULL_SYNC_EVERY:
        return None
    return (last_full - SYNC_OVERLAP).date()


def _pick_balance(
    balances: list[dict],
) -> tuple[Decimal | None, str | None]:
    """Return (amount, balance_type) using ITAV > XPCD > CLBD priority."""
    by_type = {b["balance_type"]: b for b in balances if b.get("balance_type")}
    for bt in _BALANCE_PRIORITY:
        if bt in by_type:
            bal = by_type[bt]
            return bal.get("amount"), bt
    # Fallback: first available
    if balances:
        bal = balances[0]
        return bal.get("amount"), bal.get("balance_type")
    return None, None


# ── T3.4 / T3.5 Locking, maintenance and closures ─────────────────────────────


async def _lock_connections(
    db: AsyncSession, user_id: uuid.UUID
) -> dict[uuid.UUID, BankConnection]:
    """Lock the user's connections until the transaction ends, and read them again.

    Whatever connects, renews, disconnects or stores a download takes this lock first,
    so each of them sees what the previous one left. It is always all of them: taking
    only some could end in a deadlock. Each one first waits for its turn, because a
    query does not see the connections that are added while it waits for the others.
    Nobody has it while a bank answers.
    """
    if db.get_bind().dialect.name == "postgresql":
        turn = func.hashtextextended(f"banks {user_id}", 0)
        await db.execute(select(func.pg_advisory_xact_lock(turn)))
    rows = await db.scalars(
        select(BankConnection)
        .where(BankConnection.user_id == user_id)
        .order_by(BankConnection.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    return {connection.id: connection for connection in rows}


async def cleanup_abandoned_authorizations(
    db: AsyncSession, *, now: datetime | None = None
) -> int:
    """T3.4: Expire stale OAuth states and delete abandoned pending connections.

    Deleting a connection takes its accounts and movements with it, so a connection
    that somebody is activating must never be deleted. The candidates are locked, which
    also stops accounts from being added to them, and everything is checked again as
    part of the DELETE. Those that somebody else has locked are left for another time.
    """
    current = now or datetime.now(timezone.utc)

    # 1. End the authorizations that cannot be completed any more.
    for old_status, new_status, reason in (
        ("pending", "expired", BankOAuthState.expires_at <= current),
        # The server stopped during these exchanges. They are never repeated.
        (
            "consumed",
            "failed",
            and_(
                BankOAuthState.consumed_at <= current - EXCHANGE_LOST_AFTER,
                BankOAuthState.connection_id.in_(
                    select(BankConnection.id).where(BankConnection.status == "pending")
                ),
            ),
        ),
    ):
        is_stale = and_(BankOAuthState.status == old_status, reason)
        # Without waiting for whoever is using them: they may need another of these.
        free = (
            select(BankOAuthState.id)
            .where(is_stale)
            .with_for_update(skip_locked=True)
            .correlate(None)
        )
        await db.execute(
            update(BankOAuthState)
            .where(BankOAuthState.id.in_(free), is_stale)
            .values(status=new_status)
            .execution_options(synchronize_session=False)
        )

    # 2. Delete the pending connections that nobody can complete any more.
    has_accounts = (
        select(BankAccount.id)
        .where(BankAccount.connection_id == BankConnection.id)
        .exists()
    )
    is_in_progress = (
        select(BankOAuthState.id)
        .where(
            BankOAuthState.connection_id == BankConnection.id,
            # Those that are still pending have time left, or somebody is using them
            # right now. The consumed ones are being exchanged.
            BankOAuthState.status.in_(("pending", "consumed")),
        )
        .exists()
    )
    has_ended = (
        select(BankOAuthState.id)
        .where(
            BankOAuthState.connection_id == BankConnection.id,
            BankOAuthState.status.in_(("expired", "failed", "cancelled")),
        )
        .exists()
    )
    is_abandoned = and_(
        BankConnection.status == "pending",
        BankConnection.session_id.is_(None),
        ~has_accounts,
        ~is_in_progress,
        or_(has_ended, BankConnection.created_at <= current - OAUTH_STATE_TTL),
    )
    candidates = (
        await db.scalars(
            select(BankConnection.id)
            .where(is_abandoned)
            .with_for_update(skip_locked=True, of=BankConnection)
        )
    ).all()
    if not candidates:
        return 0
    # The conditions again: the previous query locked the latest version of each row,
    # but it read the other tables as they were when it started.
    deleted = (
        await db.scalars(
            delete(BankConnection)
            .where(BankConnection.id.in_(candidates), is_abandoned)
            .returning(BankConnection.id)
            .execution_options(synchronize_session=False)
        )
    ).all()
    if deleted:
        await db.execute(
            delete(BankOAuthState)
            .where(BankOAuthState.connection_id.in_(deleted))
            .execution_options(synchronize_session=False)
        )
        logger.info("banking_cleaned_abandoned_pending count=%d", len(deleted))
    return len(deleted)


async def _session_still_used(
    db: AsyncSession,
    session_id: str,
    *,
    exclude_connection_id: uuid.UUID | None = None,
) -> bool:
    """Return True if another non-disconnected connection still uses session_id."""
    stmt = select(BankConnection.id).where(
        BankConnection.session_id == session_id,
        BankConnection.status != "disconnected",
    )
    if exclude_connection_id is not None:
        stmt = stmt.where(BankConnection.id != exclude_connection_id)
    return (await db.execute(stmt.limit(1))).scalar_one_or_none() is not None


async def enqueue_session_closure(
    db: AsyncSession,
    user_id: uuid.UUID,
    connection_id: uuid.UUID | None,
    session_id: str | None,
    *,
    now: datetime | None = None,
) -> tuple[uuid.UUID | None, ExternalClosureStatus]:
    """Queue the closure of ``session_id``, or find the one already queued.

    Returns its id, or None if there is nothing to close. Commit before attempting it.
    """
    if not session_id:
        return None, "not_applicable"
    if await _session_still_used(db, session_id, exclude_connection_id=connection_id):
        logger.info("banking_closure_skipped_shared session=%s", opaque_ref(session_id))
        return None, "skipped_shared"

    queued = select(BankSessionClosure.id).where(
        BankSessionClosure.session_id_ref == session_id
    )
    existing = await db.scalar(queued)
    if existing is not None:
        return existing, "pending"

    current = now or datetime.now(timezone.utc)
    closure_id = uuid.uuid4()
    try:
        async with db.begin_nested():
            await db.execute(
                insert(BankSessionClosure).values(
                    id=closure_id,
                    user_id=user_id,
                    connection_id=connection_id,
                    session_id_ref=session_id,
                    status="pending",
                    attempts=0,
                    max_attempts=SESSION_CLOSURE_MAX_ATTEMPTS,
                    next_retry_at=current,
                    expires_at=current + SESSION_CLOSURE_TTL,
                )
            )
    except IntegrityError:
        # Somebody else has just queued it.
        existing = await db.scalar(queued)
        if existing is None:
            raise
        return existing, "pending"
    return closure_id, "pending"


def _is_due(current: datetime) -> ColumnElement[bool]:
    return or_(
        BankSessionClosure.next_retry_at.is_(None),
        BankSessionClosure.next_retry_at <= current,
    )


async def _close_at_provider(
    eb_client: EnableBankingClient, session_ref: str
) -> str | None:
    """Close a session. Returns why it could not be closed, or None if it was."""
    try:
        async with asyncio.timeout(CLOSURE_TIMEOUT.total_seconds()):
            await eb_client.delete_session(session_ref)
    except EnableBankingSessionError:
        return None  # It was already closed, expired or revoked.
    except EnableBankingAPIError as exc:
        if exc.status_code == 404:
            return None
        return safe_error_code(f"HTTP_{exc.status_code}")
    except Exception as exc:
        return safe_error_code(type(exc).__name__)
    return None


async def attempt_session_closure(
    db: AsyncSession,
    eb_client: EnableBankingClient,
    closure_id: uuid.UUID,
    *,
    now: datetime | None = None,
) -> ExternalClosureStatus:
    """Try once to close a queued session. Commits before and after the request.

    The attempt is reserved with one UPDATE, so two workers never send it at the same
    time. If the server stops halfway, the reservation ends by itself. ``attempts``
    tells whether it is still ours when the provider answers.
    """
    current = now or datetime.now(timezone.utc)
    reserved = (
        await db.execute(
            update(BankSessionClosure)
            .where(
                BankSessionClosure.id == closure_id,
                BankSessionClosure.status == "pending",
                BankSessionClosure.session_id_ref.is_not(None),
                BankSessionClosure.expires_at > current,
                BankSessionClosure.attempts < BankSessionClosure.max_attempts,
                _is_due(current),
            )
            .values(
                attempts=BankSessionClosure.attempts + 1,
                next_retry_at=current + CLOSURE_RESERVATION,
            )
            .returning(
                BankSessionClosure.session_id_ref,
                BankSessionClosure.connection_id,
                BankSessionClosure.attempts,
                BankSessionClosure.max_attempts,
            )
            .execution_options(synchronize_session=False)
        )
    ).first()
    if reserved is None:
        await db.commit()
        stored = await db.scalar(
            select(BankSessionClosure.status).where(BankSessionClosure.id == closure_id)
        )
        return cast(ExternalClosureStatus, stored or "not_applicable")

    session_ref, connection_id, attempt, max_attempts = reserved
    result: ExternalClosureStatus
    if await _session_still_used(db, session_ref, exclude_connection_id=connection_id):
        result, error_code = "skipped_shared", "SKIPPED_SHARED"
    else:
        await db.commit()
        error_code = await _close_at_provider(eb_client, session_ref)
        if error_code is None:
            result = "closed"
        else:
            result = "failed" if attempt >= max_attempts else "pending"

    values: dict[str, Any] = {"last_error_code": error_code}
    if result == "pending":
        backoff_s = min(3600, 60 * (2 ** (attempt - 1)))
        values["next_retry_at"] = current + timedelta(seconds=backoff_s)
    else:
        values["status"] = "closed" if result == "skipped_shared" else result
        values["session_id_ref"] = None
        values["next_retry_at"] = None
    await db.execute(
        update(BankSessionClosure)
        .where(
            BankSessionClosure.id == closure_id,
            BankSessionClosure.status == "pending",
            BankSessionClosure.attempts == attempt,
        )
        .values(**values)
        .execution_options(synchronize_session=False)
    )
    await db.commit()
    if result in ("pending", "failed"):
        logger.warning(
            "banking_closure_not_done ref=%s status=%s attempts=%d/%d code=%s",
            opaque_ref(closure_id),
            result,
            attempt,
            max_attempts,
            error_code,
        )
    return result


async def expire_session_closures(
    db: AsyncSession, *, now: datetime | None = None
) -> int:
    """Forget the sessions that will not be attempted again. Needs no provider."""
    current = now or datetime.now(timezone.utc)
    ended = 0
    for new_status, reason in (
        ("expired", BankSessionClosure.expires_at <= current),
        # The server stopped during the last attempt.
        (
            "failed",
            and_(
                BankSessionClosure.attempts >= BankSessionClosure.max_attempts,
                _is_due(current),
            ),
        ),
    ):
        rows = await db.scalars(
            update(BankSessionClosure)
            .where(BankSessionClosure.status == "pending", reason)
            .values(status=new_status, session_id_ref=None, next_retry_at=None)
            .returning(BankSessionClosure.id)
            .execution_options(synchronize_session=False)
        )
        ended += len(rows.all())
    return ended


async def process_pending_session_closures(
    db: AsyncSession,
    eb_client: EnableBankingClient | None,
    *,
    now: datetime | None = None,
) -> int:
    """Expire the old closures and attempt those that are due. Commits.

    Without a client the references still expire, but no attempt is spent.
    """
    ended = await expire_session_closures(db, now=now)
    due: Sequence[uuid.UUID] = ()
    if eb_client is not None:
        current = now or datetime.now(timezone.utc)
        due = (
            await db.scalars(
                select(BankSessionClosure.id)
                .where(BankSessionClosure.status == "pending", _is_due(current))
                .order_by(BankSessionClosure.created_at)
                .limit(50)
            )
        ).all()
    await db.commit()
    if eb_client is not None:
        for closure_id in due:
            await attempt_session_closure(db, eb_client, closure_id, now=now)
    return ended + len(due)


class BankingService:
    """``eb_client`` is only needed to ask the provider for something."""

    def __init__(
        self, db: AsyncSession, eb_client: EnableBankingClient | None = None
    ) -> None:
        self._db = db
        self._eb = eb_client

    @property
    def _provider(self) -> EnableBankingClient:
        if self._eb is None:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="El servicio bancario no está disponible en este servidor.",
            )
        return self._eb

    # ── ASPSP listing ─────────────────────────────────────────────────────────

    async def list_aspsps(self, country: str | None = "ES") -> list[dict[str, Any]]:
        """List available banks from Enable Banking (one country or all)."""
        return await self._provider.list_aspsps(country.upper() if country else None)

    # ── Connection lifecycle ──────────────────────────────────────────────────

    async def get_connections(
        self, user_id: uuid.UUID, *, include_disconnected: bool = False
    ) -> list[BankConnectionResponse]:
        """Return the user's banks, with account stats.

        Without the pending ones: they are authorisations that nobody finished.
        ``include_disconnected`` adds the disconnected ones that still have movements.
        """
        from app.transactions.models import Transaction

        now = datetime.now(timezone.utc)
        attempt = aliased(BankSyncAttempt)
        last_attempt_id = (
            select(attempt.id)
            .where(
                attempt.connection_id == BankConnection.id,
                attempt.finished_at.is_not(None),
            )
            .order_by(attempt.started_at.desc())
            .limit(1)
            .scalar_subquery()
        )
        success = aliased(BankSyncAttempt)
        last_success_at = (
            select(func.max(success.finished_at))
            .where(success.connection_id == BankConnection.id, success.error.is_(None))
            .scalar_subquery()
        )
        is_listed: ColumnElement[bool] = BankConnection.status.in_(
            ("active", "expired")
        )
        if include_disconnected:
            owner = aliased(BankAccount)
            has_history = (
                select(Transaction.id)
                .join(owner, Transaction.account_id == owner.id)
                .where(owner.connection_id == BankConnection.id)
                .correlate(BankConnection)
                .exists()
            )
            is_listed = or_(
                is_listed, and_(BankConnection.status == "disconnected", has_history)
            )
        rows = await self._db.execute(
            select(
                BankConnection,
                func.count(BankAccount.id),
                func.max(BankAccount.last_synced_at),
                last_success_at,
                BankSyncAttempt.error,
            )
            .outerjoin(BankAccount, BankAccount.connection_id == BankConnection.id)
            .outerjoin(BankSyncAttempt, BankSyncAttempt.id == last_attempt_id)
            .where(BankConnection.user_id == user_id, is_listed)
            .group_by(BankConnection.id, BankSyncAttempt.id)
            .order_by(BankConnection.created_at)
        )
        return [
            BankConnectionResponse(
                id=conn.id,
                bank_name=conn.bank_name,
                bank_country=conn.bank_country,
                bank_logo=conn.bank_logo,
                status="expired" if has_expired(conn, now) else conn.status,
                accounts_count=accounts_count,
                last_synced_at=synced_at,
                last_success_at=success_at,
                session_valid_until=conn.session_valid_until,
                # A disconnected bank has nothing left to fix.
                sync_error=None if conn.status == "disconnected" else sync_error,
                created_at=conn.created_at,
            )
            for conn, accounts_count, synced_at, success_at, sync_error in rows
        ]

    async def check_connect_request(
        self,
        user_id: uuid.UUID,
        bank_name: str,
        bank_country: str,
        redirect_url: str | None = None,
        *,
        operation: str = "connect",
        source_connection_id: uuid.UUID | None = None,
    ) -> str:
        """Reject what cannot go ahead before the provider is asked for anything.

        Returns the callback URL to use. Commits, so that no transaction stays open
        while the provider answers.
        """
        callback_url = _validate_redirect_url(redirect_url)
        if (operation == "renew") != (source_connection_id is not None):
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="Una renovación, y solo ella, indica la conexión de origen.",
            )
        if source_connection_id is not None:
            source = await self._db.scalar(
                select(BankConnection)
                .where(
                    BankConnection.id == source_connection_id,
                    BankConnection.user_id == user_id,
                )
                .execution_options(populate_existing=True)
            )
            _require_renewable(source, bank_name, bank_country)
        await self._db.commit()
        return callback_url

    async def initiate_connection(
        self,
        user_id: uuid.UUID,
        bank_name: str,
        bank_country: str,
        redirect_url: str | None = None,
        institutions: Sequence[dict[str, Any]] = (),
        *,
        session_jti: str,
        operation: str = "connect",
        source_connection_id: uuid.UUID | None = None,
    ) -> dict[str, str]:
        """Start PSD2 authorization with a single-use expiring OAuth state (T3.4).

        ``institutions`` is the answer of ``list_aspsps``, which tells how long a
        consent each bank accepts. ``source_connection_id`` is the connection that a
        renewal replaces.

        Returns:
            {"url": "...", "authorization_id": "...", "state": "..."}
        """
        if not session_jti:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Sesión activa requerida para iniciar autorización bancaria.",
            )

        callback_url = await self.check_connect_request(
            user_id,
            bank_name,
            bank_country,
            redirect_url,
            operation=operation,
            source_connection_id=source_connection_id,
        )
        country_upper = bank_country.upper()
        raw_state = secrets.token_urlsafe(32)

        # We keep the user-facing name in the DB and only use the name of the stand-in
        # for the Enable Banking API call.
        eb_name, eb_country = _provider_aspsp(bank_name, country_upper)
        result = await self._provider.start_authorization(
            bank_name=eb_name,
            bank_country=eb_country,
            redirect_url=callback_url,
            valid_for=_consent_validity(eb_name, eb_country, institutions),
            state=raw_state,
        )

        # Whoever disconnects this bank from now on sees the new state and cancels it.
        connections = await _lock_connections(self._db, user_id)
        if source_connection_id is not None:
            # It may have been disconnected while the provider answered.
            _require_renewable(
                connections.get(source_connection_id), bank_name, bank_country
            )

        matched = _find_institution(bank_name, country_upper, institutions)
        bank_logo = matched.get("logo") if matched else None
        connection = BankConnection(
            id=uuid.uuid4(),
            user_id=user_id,
            bank_name=bank_name,  # store display name, not proxy name
            bank_country=country_upper,
            bank_logo=bank_logo if isinstance(bank_logo, str) else None,
            authorization_id=result["authorization_id"],
            status="pending",
        )
        self._db.add(connection)
        await self._db.flush()

        oauth_state = BankOAuthState(
            id=uuid.uuid4(),
            state_hash=_hash_state(raw_state),
            user_id=user_id,
            session_jti=session_jti,
            connection_id=connection.id,
            bank_name=bank_name,
            bank_country=country_upper,
            redirect_url=callback_url,
            operation=operation,
            source_connection_id=source_connection_id,
            status="pending",
            expires_at=datetime.now(timezone.utc) + OAUTH_STATE_TTL,
        )
        self._db.add(oauth_state)
        await self._db.flush()

        logger.info(
            "banking_connect_initiated user=%s country=%s op=%s ref=%s",
            opaque_ref(user_id),
            country_upper,
            operation,
            opaque_ref(result["authorization_id"]),
        )
        return {
            "url": result["url"],
            "authorization_id": result["authorization_id"],
            "state": raw_state,
        }

    async def complete_connection(
        self,
        user_id: uuid.UUID,
        code: str,
        *,
        state: str,
        session_jti: str,
        psu_ip: str | None = None,
        psu_user_agent: str | None = None,
        on_committed: OnCommitted | None = None,
    ) -> list[BankAccountResponse]:
        """Atomically consume OAuth state, exchange code, and adopt accounts. Commits.

        T3.4: Atomically claims the matching pending BankOAuthState bound to
        (state, user_id, session_jti) and commits BEFORE calling ``create_session``.
        Never falls back to the latest pending connection or creates an unexpected
        connection on unmatched callbacks. If the result cannot be stored, the session
        that the provider opened is queued to be closed.

        ``on_committed`` is awaited once everything is stored, before the replaced
        sessions are closed at the provider.
        """
        if not state or not session_jti:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Falta el estado de autorización bancaria.",
            )
        provider = self._provider
        now = datetime.now(timezone.utc)
        claimed = (
            await self._db.execute(
                update(BankOAuthState)
                .where(
                    BankOAuthState.state_hash == _hash_state(state),
                    BankOAuthState.user_id == user_id,
                    BankOAuthState.session_jti == session_jti,
                    BankOAuthState.status == "pending",
                    BankOAuthState.expires_at > now,
                )
                .values(status="consumed", consumed_at=now)
                .returning(BankOAuthState.id, BankOAuthState.connection_id)
                .execution_options(synchronize_session=False)
            )
        ).first()
        if claimed is None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=(
                    "La operación bancaria ha caducado, ya fue utilizada o no "
                    "corresponde a esta sesión. Inicia la conexión de nuevo."
                ),
            )
        state_id, connection_id = claimed

        # Persist state consumption BEFORE calling the external provider so
        # concurrent callbacks allow at most ONE code exchange.
        await self._db.commit()

        try:
            session = await provider.create_session(code)
        except BaseException:
            await self._undo_authorization(user_id, state_id, connection_id, None)
            raise
        session_id: str = session["session_id"]
        try:
            # Not always the one that was pending: the session may be a known one.
            active_id, accounts, closures = await self._activate(
                user_id, state_id, connection_id, session
            )
            # Noted before asking, as in sync.py: whoever opens or reloads the app
            # meanwhile sees that the bank is already being asked.
            attempt = BankSyncAttempt(
                connection_id=active_id,
                is_attended=True,
                started_at=datetime.now(timezone.utc),
            )
            if accounts:
                self._db.add(attempt)
            # The code works only once: keep the activated session and adopted accounts
            # even if the initial balance/transaction sync fails afterwards.
            await self._db.commit()
        except BaseException:
            await self._undo_authorization(user_id, state_id, connection_id, session_id)
            raise

        if accounts:
            errors = await self._refresh_accounts(
                user_id,
                accounts,
                full=True,
                psu_ip=psu_ip,
                psu_user_agent=psu_user_agent,
            )
            if active_id in errors:  # Not if it changed again meanwhile
                attempt.finished_at = datetime.now(timezone.utc)
                attempt.error = errors[active_id]
            await self._db.commit()
            merchant_profiles.wake()
        response = [BankAccountResponse.model_validate(a.account) for a in accounts]
        if on_committed is not None:
            await on_committed()

        for closure_id in closures:
            await self._try_closure(closure_id)
        logger.info(
            "banking_connect_completed user=%s session=%s accounts=%d",
            opaque_ref(user_id),
            opaque_ref(session_id),
            len(response),
        )
        return response

    async def _undo_authorization(
        self,
        user_id: uuid.UUID,
        state_id: uuid.UUID,
        connection_id: uuid.UUID,
        session_id: str | None,
    ) -> None:
        """Give up a callback that failed halfway. Never raises, and commits.

        The code cannot be exchanged again, so neither can the user retry with it. If
        the provider opened a session, nobody will use it: it has to be closed.
        """
        closure_id = None
        try:
            await self._db.rollback()
            connections = await _lock_connections(self._db, user_id)
            await self._db.execute(
                update(BankOAuthState)
                .where(
                    BankOAuthState.id == state_id,
                    BankOAuthState.status == "consumed",
                )
                .values(status="failed")
                .execution_options(synchronize_session=False)
            )
            pending = connections.get(connection_id)
            if pending is not None and pending.status == "pending":
                pending.status = "disconnected"
                await self._db.flush()
            if session_id is not None:
                closure_id, _ = await enqueue_session_closure(
                    self._db,
                    user_id,
                    connection_id if pending is not None else None,
                    session_id,
                )
            await self._db.commit()
        except Exception as exc:
            logger.error(
                "banking_undo_failed user=%s code=%s",
                opaque_ref(user_id),
                type(exc).__name__,
            )
            with suppress(Exception):
                await self._db.rollback()
            return
        if closure_id is not None:
            await self._try_closure(closure_id)

    async def _try_closure(self, closure_id: uuid.UUID) -> ExternalClosureStatus:
        """Attempt a closure whose change is already stored: failing is not serious."""
        if self._eb is None:
            return "pending"
        try:
            return await attempt_session_closure(self._db, self._eb, closure_id)
        except Exception as exc:
            logger.warning(
                "banking_closure_attempt_failed ref=%s code=%s",
                opaque_ref(closure_id),
                type(exc).__name__,
            )
            with suppress(Exception):
                await self._db.rollback()
            return "pending"

    async def _activate(
        self,
        user_id: uuid.UUID,
        state_id: uuid.UUID,
        connection_id: uuid.UUID,
        session: dict[str, Any],
    ) -> tuple[uuid.UUID, list[AccountToAsk], list[uuid.UUID]]:
        """Store a new session, if the user has not changed their mind meanwhile.

        Returns the active connection, its accounts and the closures that were queued.
        It does not wait for the downloads that are running: what they bring is from
        the previous consent, and ``_lock_unchanged`` discards it.
        """
        connections = await _lock_connections(self._db, user_id)
        pending = connections.get(connection_id)
        oauth_state = await self._db.scalar(
            select(BankOAuthState)
            .where(BankOAuthState.id == state_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if (
            pending is None
            or pending.status != "pending"
            or oauth_state is None
            or oauth_state.status != "consumed"
        ):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=(
                    "El banco se desvinculó antes de terminar la autorización. "
                    "Inicia la conexión de nuevo si quieres recuperarlo."
                ),
            )
        aspsp = session.get("aspsp")
        if not _is_expected_aspsp(
            aspsp, oauth_state.bank_name, oauth_state.bank_country
        ):
            logger.warning(
                "banking_connect_aspsp_mismatch user=%s", opaque_ref(user_id)
            )
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=(
                    "El banco autorizado no es el que se había elegido. "
                    "Inicia la conexión de nuevo."
                ),
            )

        session_id: str = session["session_id"]
        connection = pending
        owner = await self._db.scalar(
            select(BankConnection).where(BankConnection.session_id == session_id)
        )
        if owner is not None and owner.id != pending.id:
            if owner.user_id != user_id:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="No se pudo completar la autorización con el banco.",
                )
            pending.status = "disconnected"
            connection = owner

        accounts_data: list[dict[str, Any]] = session.get("accounts") or []
        if not accounts_data:
            # In Enable Banking Restricted Mode, accounts that have not been
            # pre-linked in the Control Panel produce an empty list. Do not
            # leave behind a ghost active connection with 0 accounts, nor its session.
            pending.status = "disconnected"
            await self._db.flush()
            closure_id, _ = await enqueue_session_closure(
                self._db, user_id, pending.id, session_id
            )
            logger.warning(
                "banking_connect_zero_accounts user=%s country=%s",
                opaque_ref(user_id),
                pending.bank_country,
            )
            return pending.id, [], [closure_id] if closure_id else []

        # Activate the connection — distinct authorization_id vs session_id.
        connection.session_id = session_id
        connection.authorization_id = pending.authorization_id
        connection.status = "active"
        connection.session_valid_until = _parse_valid_until(session.get("access"))
        await self._db.flush()

        accounts, closures = await self._adopt_accounts(
            user_id, connection, accounts_data
        )
        to_ask = [
            AccountToAsk.of(each, connection.authorization_id) for each in accounts
        ]
        return connection.id, to_ask, closures

    async def _adopt_accounts(
        self,
        user_id: uuid.UUID,
        connection: BankConnection,
        accounts_data: Sequence[dict[str, Any]],
    ) -> tuple[list[BankAccount], list[uuid.UUID]]:
        """Move the known accounts of a new session to its connection, or add them.

        A previous connection left without accounts has been replaced: showing both
        would count the same money twice, and its superseded external session is
        queued for closure if no other active connection still needs it.
        """
        incoming = {
            data["uid"]: BankAccount(
                external_uid=data["uid"],
                identification_hash=data.get("identification_hash"),
                iban=data.get("iban"),
                name=data.get("name"),
                account_type=data.get("cash_account_type"),
                currency=data.get("currency") or "EUR",
            )
            for data in accounts_data
        }
        hashes = {a.identification_hash for a in incoming.values()} - {None}
        ibans = {a.iban for a in incoming.values()} - {None}
        rows = await self._db.execute(
            select(BankAccount)
            .join(BankConnection, BankAccount.connection_id == BankConnection.id)
            .where(
                BankAccount.user_id == user_id,
                or_(
                    BankAccount.external_uid.in_(list(incoming)),
                    BankAccount.identification_hash.in_(hashes),
                    BankAccount.iban.in_(ibans),
                ),
            )
            # An account may be stored more than once, from when renewing a consent
            # duplicated it. Prefer the one on screen, then the most recent.
            .order_by(
                BankConnection.status == "disconnected",
                BankAccount.last_synced_at.is_(None),
                BankAccount.last_synced_at.desc(),
                BankAccount.created_at.desc(),
            )
            .execution_options(populate_existing=True)
        )
        known = _match_accounts(list(incoming.values()), list(rows.scalars()))

        accounts = []
        previous = {account.connection_id for account in known.values()}
        for uid, new in incoming.items():
            account = known.get(uid, new)
            if account is new:
                account.user_id = user_id
                self._db.add(account)
            else:
                account.external_uid = uid
                account.identification_hash = (
                    new.identification_hash or account.identification_hash
                )
            account.connection_id = connection.id
            accounts.append(account)
        await self._db.flush()

        closures: list[uuid.UUID] = []
        previous.discard(connection.id)
        if previous:
            await _carry_attempts(self._db, previous, connection.id)
            superseded = list(
                (
                    await self._db.scalars(
                        select(BankConnection).where(
                            BankConnection.id.in_(previous),
                            ~select(BankAccount.id)
                            .where(BankAccount.connection_id == BankConnection.id)
                            .exists(),
                        )
                    )
                ).all()
            )
            for old_conn in superseded:
                old_session = old_conn.session_id
                old_conn.status = "disconnected"
                old_conn.session_id = None
                await self._db.flush()
                if old_session and old_session != connection.session_id:
                    closure_id, _ = await enqueue_session_closure(
                        self._db, user_id, old_conn.id, old_session
                    )
                    if closure_id is not None:
                        closures.append(closure_id)

        return accounts, closures

    # ── Balance sync ──────────────────────────────────────────────────────────

    async def _lock_unchanged(
        self, user_id: uuid.UUID, asked_for: dict[uuid.UUID, Consent]
    ) -> set[uuid.UUID]:
        """Lock the accounts to write what was downloaded, and say which still apply.

        ``asked_for`` has the consent of each account when it was decided to ask for it.
        Meanwhile the user may have disconnected the bank, or renewed the consent, which
        keeps the account: what was downloaded with the previous one must be discarded,
        whether it is data or a failure (T3.5).
        """
        connections = await _lock_connections(self._db, user_id)
        if not asked_for:
            return set()
        # FOR NO KEY UPDATE serializes renewals and sync writes while letting
        # concurrent savings_balances inserts acquire FOR KEY SHARE without deadlock.
        rows = await self._db.scalars(
            select(BankAccount)
            .where(BankAccount.user_id == user_id, BankAccount.id.in_(list(asked_for)))
            .order_by(BankAccount.id)
            .with_for_update(key_share=True)
            .execution_options(populate_existing=True)
        )
        unchanged = set()
        for account in rows:
            connection = connections.get(account.connection_id)
            if (
                connection is not None
                and connection.status == "active"
                and asked_for[account.id]
                == AccountToAsk.of(account, connection.authorization_id).consent
            ):
                unchanged.add(account.id)
        for account_id in asked_for.keys() - unchanged:
            logger.info(
                "banking_discarded_late_write user=%s account=%s",
                opaque_ref(user_id),
                opaque_ref(account_id),
            )
        return unchanged

    async def sync_balances(self, user_id: uuid.UUID) -> None:
        """Re-fetch and store latest balances for all active accounts.

        Kept for backwards compatibility — prefer ``sync_all`` which also
        refreshes transactions.
        """
        to_ask = await accounts_to_ask(self._db, user_id)
        accounts = [each.account for each in to_ask]
        asked_for = {each.account.id: each.consent for each in to_ask}
        await self._db.commit()

        downloaded: list[tuple[BankAccount, list[dict[str, Any]], datetime]] = []
        for account in accounts:
            asked_at = datetime.now(timezone.utc)
            try:
                balances = await self._provider.get_account_balances(
                    account.external_uid
                )
            except Exception as exc:
                logger.warning(
                    "banking_fetch_balance_failed account=%s code=%s",
                    opaque_ref(account.id),
                    type(exc).__name__,
                )
            else:
                downloaded.append((account, balances, asked_at))

        unchanged = await self._lock_unchanged(user_id, asked_for)
        for account, balances, asked_at in downloaded:
            if account.id in unchanged:
                self._store_balance(account, balances, asked_at)
        await self._db.flush()
        logger.info(
            "banking_balances_synced user=%s accounts=%d",
            opaque_ref(user_id),
            len(accounts),
        )

    async def sync_all(
        self,
        user_id: uuid.UUID,
        psu_ip: str | None = None,
        psu_user_agent: str | None = None,
        accounts: Sequence[AccountToAsk] | None = None,
    ) -> dict[uuid.UUID, SyncError | None]:
        """Refresh balances AND transactions for all active accounts.

        ``accounts`` are those of ``accounts_to_ask``, to ask only for some of them or
        to have chosen them before. Returns what went wrong with each connection, or
        None if everything was downloaded and stored. The ones whose answer was
        discarded are not there: nothing is known about them.

        Pass ``psu_ip`` and ``psu_user_agent`` when the sync is triggered
        explicitly by the user — Enable Banking lifts the 4/day background
        fetch rate limit when PSU headers are present.
        """
        if accounts is None:
            accounts = await accounts_to_ask(self._db, user_id)
        errors = await self._refresh_accounts(
            user_id, accounts, psu_ip=psu_ip, psu_user_agent=psu_user_agent
        )
        logger.info(
            "banking_sync_completed user=%s accounts=%d",
            opaque_ref(user_id),
            len(accounts),
        )
        return errors

    async def _refresh_accounts(
        self,
        user_id: uuid.UUID,
        to_ask: Sequence[AccountToAsk],
        *,
        full: bool = False,
        psu_ip: str | None = None,
        psu_user_agent: str | None = None,
    ) -> dict[uuid.UUID, SyncError | None]:
        """Download the accounts from the bank and store what is new.

        The downloads run at the same time. What is slow is the bank, so no database
        transaction is left open meanwhile: anything pending is committed first.
        Before writing, ``_lock_unchanged`` checks that each account is still the one
        that was asked for, so what arrives late is discarded (T3.5). See ``sync_all``
        for what it returns.
        """
        from app.recurring_charges.service import detect_and_upsert
        from app.refunds.service import match_refunds
        from app.transactions.service import store_transactions
        from app.transfers.service import match_transfers

        accounts = [each.account for each in to_ask]
        asked_for = {each.account.id: each.consent for each in to_ask}
        await self._db.commit()
        limit = asyncio.Semaphore(MAX_PARALLEL_DOWNLOADS)

        async def download(account: BankAccount) -> _Download:
            async with limit:
                return await self._download(
                    account, full=full, psu_ip=psu_ip, psu_user_agent=psu_user_agent
                )

        downloads = await asyncio.gather(*(download(account) for account in accounts))

        unchanged = await self._lock_unchanged(user_id, asked_for)
        gaps: dict[_AccountKey, datetime] = {}
        for account, data in zip(accounts, downloads, strict=True):
            if account.id not in unchanged:
                continue
            changed_at = as_aware(account.updated_at)  # Before writing anything
            if data.balances is not None:
                had_balance = account.balance_amount is not None
                if (
                    not self._store_balance(account, data.balances, data.started_at)
                    and had_balance
                ):
                    # The old one stays on screen, so the sync is not a success. Some
                    # banks never give one: those would have a warning for ever.
                    data.errors.append(ValueError("Unusable balance"))
                    logger.warning(
                        "banking_unusable_balance account=%s", opaque_ref(account.id)
                    )
            if data.transactions is None:
                continue
            try:
                async with self._db.begin_nested():
                    result = await store_transactions(
                        self._db,
                        account,
                        data.transactions,
                        downloaded_at=data.started_at,
                    )
                    has_gap = _settle_history(
                        account,
                        data,
                        is_complete=result.complete,
                        changed_at=changed_at,
                    )
                if has_gap and data.is_full:
                    gaps[_account_key(account)] = data.started_at
                if has_gap or (data.deferred and account.history_synced_at is None):
                    # Keep valid rows. Surface the gap through the existing attempt
                    # status even when a recent-only answer happened to be complete.
                    data.errors.append(ValueError("Incomplete transaction history"))
                    logger.warning(
                        "banking_incomplete_history account=%s full=%s deferred=%s "
                        "incomplete=%d",
                        opaque_ref(account.id),
                        data.is_full,
                        data.deferred,
                        result.incomplete,
                    )
                if result.conflicts:
                    logger.warning(
                        "banking_transaction_conflicts account=%s count=%d",
                        opaque_ref(account.id),
                        result.conflicts,
                    )
            except Exception as exc:
                data.errors.append(exc)
                logger.warning(
                    "banking_store_txns_failed account=%s code=%s",
                    opaque_ref(account.id),
                    type(exc).__name__,
                )

        # Every movement without a transfer, because the other half may come days later.
        try:
            async with self._db.begin_nested():
                await match_transfers(self._db, user_id)
        except Exception as exc:
            # Without the trace: it can include the movements.
            logger.warning(
                "banking_transfer_matching_failed user=%s code=%s",
                opaque_ref(user_id),
                type(exc).__name__,
            )

        # After the transfers, which are not refunds. The charge may also come later.
        try:
            async with self._db.begin_nested():
                await match_refunds(self._db, user_id)
        except Exception as exc:
            # Without the trace: it can include the movements.
            logger.warning(
                "banking_refund_matching_failed user=%s code=%s",
                opaque_ref(user_id),
                type(exc).__name__,
            )

        # Once per sync, not per account: it reads all active transactions of the user.
        # Also without new ones, since those stored may not have been processed yet.
        try:
            async with self._db.begin_nested():
                await detect_and_upsert(self._db, user_id)
        except Exception as exc:
            # Without the trace: it can include the movements.
            logger.warning(
                "banking_recurring_detection_failed user=%s code=%s",
                opaque_ref(user_id),
                type(exc).__name__,
            )

        found: dict[uuid.UUID, list[Exception]] = {}
        for account, data in zip(accounts, downloads, strict=True):
            if account.id not in unchanged:
                continue
            found.setdefault(account.connection_id, []).extend(data.errors)
        # Its connection may have another account that the bank did not give when the
        # consent was renewed. Without it, this answer does not say that all is well.
        incomplete = set(
            await self._db.scalars(
                select(BankAccount.connection_id).where(
                    BankAccount.connection_id.in_(list(found)),
                    BankAccount.id.not_in(list(unchanged)),
                )
            )
        )
        errors = {
            id_: _worst_error(list_)
            for id_, list_ in found.items()
            if list_ or id_ not in incomplete
        }
        ended = [id_ for id_, error in errors.items() if error == "session_expired"]
        if ended:
            # Still locked since ``_lock_unchanged``: it is the consent that failed.
            await self._db.execute(
                update(BankConnection)
                .where(BankConnection.id.in_(ended))
                .values(status="expired")
            )
        await self._db.flush()
        _remember_gaps(self._db, gaps)
        return errors

    async def _download(
        self,
        account: BankAccount,
        *,
        full: bool,
        psu_ip: str | None,
        psu_user_agent: str | None,
    ) -> _Download:
        """Fetch balances and transactions of one account. Never uses the session.

        Whatever fails is logged, noted in ``errors`` and left out.
        """
        started_at = datetime.now(timezone.utc)
        since = None if full else _incremental_start(account, started_at)
        key = _account_key(account)
        deferred = False
        if account.history_synced_at is not None:
            _gaps.pop(key, None)
        elif not full and (gap := _gaps.get(key)):
            last, repeated = gap
            if repeated and started_at - last < _HISTORY_RETRY:
                # A fixed window during the delay. The durable cursor stays unset.
                since = (last - SYNC_OVERLAP).date()
                deferred = True
        data = _Download(
            started_at=started_at, is_full=since is None, deferred=deferred
        )
        try:
            data.balances = await self._eb.get_account_balances(
                account.external_uid, psu_ip=psu_ip, psu_user_agent=psu_user_agent
            )
        except Exception as exc:
            data.errors.append(exc)
            logger.warning(
                "banking_fetch_balances_failed account=%s code=%s",
                opaque_ref(account.id),
                type(exc).__name__,
            )

        async def fetch(date_from: date | None) -> list[dict[str, Any]]:
            return await self._eb.get_all_transactions(
                account.external_uid,
                date_from=date_from,
                psu_ip=psu_ip,
                psu_user_agent=psu_user_agent,
            )

        try:
            try:
                data.transactions = await fetch(since)
            except EnableBankingAPIError as exc:
                # Some banks reject the date. Without it they give all they have.
                if since is None or exc.status_code >= 500:
                    raise
                data.transactions = await fetch(None)
                data.is_full = True
                data.deferred = False
        except Exception as exc:
            data.errors.append(exc)
            logger.warning(
                "banking_fetch_txns_failed account=%s code=%s",
                opaque_ref(account.id),
                type(exc).__name__,
            )
        return data

    @staticmethod
    def _store_balance(
        account: BankAccount, balances: list[dict[str, Any]], asked_at: datetime
    ) -> bool:
        """Return whether the bank gave a balance that can be stored.

        The button does not wait for a renewal that is still downloading, so the answer
        to what was asked first can arrive last. The one on screen is then more recent.
        """
        amount, bal_type = _pick_balance(balances)
        if amount is None:
            return False  # Better the last one known, with its date, than none
        if account.last_synced_at and as_aware(account.last_synced_at) > asked_at:
            return True
        account.balance_amount = amount
        account.balance_type = bal_type
        account.last_synced_at = asked_at
        return True

    # ── Account queries ───────────────────────────────────────────────────────

    async def get_user_accounts(
        self, user_id: uuid.UUID, user_currency: str
    ) -> list[ConnectedAccountResponse]:
        """Return the user's accounts that are not disconnected, as the dashboard does.

        In the same order, too.
        """
        result = await self._db.execute(
            select(
                BankAccount, BankConnection.bank_name, converted_balance(user_currency)
            )
            .join(BankConnection, BankAccount.connection_id == BankConnection.id)
            .where(
                BankAccount.user_id == user_id,
                BankConnection.status != "disconnected",
            )
            .order_by(*ACCOUNT_ORDER)
        )
        return [
            ConnectedAccountResponse(
                **BankAccountResponse.model_validate(account).model_dump(),
                bank_name=bank_name,
                converted_balance=converted,
            )
            for account, bank_name, converted in result
        ]

    # ── T3.5 Disconnection, closures, and private history export ─────────────

    async def disconnect_bank(
        self,
        user_id: uuid.UUID,
        connection_id: uuid.UUID,
        *,
        delete_history: bool = False,
        on_committed: OnCommitted | None = None,
    ) -> DisconnectBankResponse:
        """T3.5: Disconnect locally, request external session closure, keep history.

        Commits the disconnection and the queued closure before asking the provider for
        anything, and works without it: the closure waits in the queue.
        ``on_committed`` is awaited in between.

        Destructive history deletion (``delete_history=True``) is explicitly
        deferred until T3.3 resolves cascade dependencies into
        ``category_corrections`` and categorization learning. When requested,
        this method refuses with HTTP 409 without deleting or mutating any data.
        """
        if delete_history:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=(
                    "El borrado permanente del historial bancario está aplazado "
                    "por dependencias en cascada con los datos de categorización "
                    "(T3.3). No se ha borrado ni modificado ningún dato. Puedes "
                    "desvincular la conexión conservando el historial y "
                    "descargarlo en CSV de forma privada."
                ),
            )

        from app.recurring_charges.service import reconcile_after_disconnect

        connections = await _lock_connections(self._db, user_id)
        connection = connections.get(connection_id)
        if connection is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Bank connection not found",
            )

        old_session_id = connection.session_id
        closure_id: uuid.UUID | None = None
        closure_status: ExternalClosureStatus
        if connection.status != "disconnected":
            await self._cancel_authorizations(user_id, connection)
            connection.status = "disconnected"
            connection.session_id = None
            await self._db.flush()
            # In the same transaction, so that the charges paid only from this bank
            # disappear with it, while shared and dismissed charges stay.
            await reconcile_after_disconnect(self._db, user_id)
        if old_session_id:
            closure_id, closure_status = await enqueue_session_closure(
                self._db, user_id, connection_id, old_session_id
            )
        else:
            previous = await self._db.scalar(
                select(BankSessionClosure.status)
                .where(
                    BankSessionClosure.user_id == user_id,
                    BankSessionClosure.connection_id == connection_id,
                )
                .order_by(BankSessionClosure.created_at.desc())
                .limit(1)
            )
            closure_status = cast(ExternalClosureStatus, previous or "not_applicable")

        await self._db.commit()
        if on_committed is not None:
            await on_committed()
        if closure_id is not None:
            closure_status = await self._try_closure(closure_id)

        logger.info(
            "banking_disconnected user=%s conn=%s external=%s",
            opaque_ref(user_id),
            opaque_ref(connection_id),
            closure_status,
        )
        return DisconnectBankResponse(
            connection_id=connection_id,
            local_disconnected=True,
            external_closure_status=closure_status,
            history_preserved=True,
            history_deletion_available=False,
            bank_consent_notice=BANK_CONSENT_NOTICE,
        )

    async def _cancel_authorizations(
        self, user_id: uuid.UUID, connection: BankConnection
    ) -> None:
        """Cancel what the user started for this bank before disconnecting it.

        Otherwise, coming back from the bank later would bring the accounts back. That
        includes the new connections to the same bank, because only the bank knows which
        accounts they are for. Connecting it again afterwards works as always.
        """
        unfinished = await self._db.scalars(
            select(BankOAuthState)
            .where(
                BankOAuthState.user_id == user_id,
                or_(
                    BankOAuthState.status == "pending",
                    and_(
                        BankOAuthState.status == "consumed",
                        BankOAuthState.connection_id.in_(
                            select(BankConnection.id).where(
                                BankConnection.user_id == user_id,
                                BankConnection.status == "pending",
                            )
                        ),
                    ),
                ),
            )
            .order_by(BankOAuthState.id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        bank = _aspsp_key(connection.bank_name, connection.bank_country)
        cancelled = 0
        for oauth_state in unfinished:
            if (
                connection.id
                in (oauth_state.connection_id, oauth_state.source_connection_id)
                or _aspsp_key(oauth_state.bank_name, oauth_state.bank_country) == bank
            ):
                oauth_state.status = "cancelled"
                cancelled += 1
        if cancelled:
            logger.info(
                "banking_authorizations_cancelled user=%s count=%d",
                opaque_ref(user_id),
                cancelled,
            )

    async def list_session_closures(
        self, user_id: uuid.UUID
    ) -> list[BankSessionClosureResponse]:
        """List recent external session closure records for the user."""
        now = datetime.now(timezone.utc)
        rows = (
            await self._db.scalars(
                select(BankSessionClosure)
                .where(BankSessionClosure.user_id == user_id)
                .order_by(BankSessionClosure.created_at.desc())
                .limit(20)
            )
        ).all()
        closures = [BankSessionClosureResponse.model_validate(row) for row in rows]
        for closure in closures:
            if closure.status == "pending" and as_aware(closure.expires_at) <= now:
                # Maintenance has not recorded it yet, but nobody will attempt it.
                closure.status = "expired"
                closure.next_retry_at = None
        return closures

    async def export_connection_csv(
        self, user_id: uuid.UUID, connection_id: uuid.UUID
    ) -> tuple[str, io.StringIO]:
        """T3.5: Private CSV export of a connection's preserved transaction history."""
        from app.categories.models import Category
        from app.transactions.models import Transaction

        conn = (
            await self._db.execute(
                select(BankConnection).where(
                    BankConnection.id == connection_id,
                    BankConnection.user_id == user_id,
                )
            )
        ).scalar_one_or_none()
        if conn is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Bank connection not found",
            )

        stmt = (
            select(
                Transaction.date,
                Transaction.description,
                Transaction.creditor_name,
                Transaction.debtor_name,
                Category,
                BankAccount.iban,
                Transaction.amount,
                Transaction.currency,
            )
            .select_from(Transaction)
            .join(BankAccount, Transaction.account_id == BankAccount.id)
            .outerjoin(Category, Transaction.category_id == Category.id)
            .where(
                Transaction.user_id == user_id,
                BankAccount.connection_id == connection_id,
            )
            .order_by(Transaction.date.asc(), Transaction.id.asc())
        )
        rows = (await self._db.execute(stmt)).all()

        output = io.StringIO()
        writer = csv.writer(output)
        writer.writerow(
            [
                "Fecha",
                "Banco",
                "Concepto",
                "Categoría",
                "Cuenta (IBAN)",
                "Importe",
                "Moneda",
            ]
        )
        for (
            day,
            description,
            creditor,
            debtor,
            category,
            iban,
            amount,
            currency,
        ) in rows:
            writer.writerow(
                [
                    day.isoformat(),
                    sanitize_csv_cell(conn.bank_name),
                    sanitize_csv_cell(description or creditor or debtor or "—"),
                    sanitize_csv_cell(
                        category.display_name if category else "Sin categoría"
                    ),
                    sanitize_csv_cell(iban or "—"),
                    str(amount),
                    sanitize_csv_cell(currency),
                ]
            )
        output.seek(0)
        slug = _ascii_slug(conn.bank_name)
        filename = f"wallo-{slug}-{str(conn.id)[:8]}.csv"
        return filename, output
