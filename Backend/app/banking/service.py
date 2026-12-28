"""Banking domain service — orchestrates Enable Banking client + DB."""

from __future__ import annotations

import asyncio
import logging
import uuid
from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from typing import Any

from fastapi import HTTPException, status
from sqlalchemy import func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.banking.client import DEFAULT_CONSENT, EnableBankingClient
from app.banking.exceptions import (
    EnableBankingAPIError,
    EnableBankingRateLimitError,
    EnableBankingSessionError,
)
from app.banking.models import BankAccount, BankConnection, BankSyncAttempt
from app.banking.schemas import (
    BankAccountResponse,
    BankConnectionResponse,
    ConnectedAccountResponse,
    SyncError,
)
from app.config import settings
from app.exchange_rates.service import converted_balance

logger = logging.getLogger(__name__)

# One bank can hold several accounts with the same name, one per currency.
ACCOUNT_ORDER = (
    BankConnection.bank_name,
    BankAccount.name,
    BankAccount.currency,
    BankAccount.id,
)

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

# A sync asks only for recent transactions if all of them were downloaded less than
# FULL_SYNC_EVERY ago. Recent means from SYNC_OVERLAP before that download, not before
# the last sync: whatever happened since then is always inside, even if some syncs in
# between failed. Older movements that the bank changes late arrive with the next full
# one.
FULL_SYNC_EVERY = timedelta(days=7)
SYNC_OVERLAP = timedelta(days=30)


@dataclass
class _Download:
    """Answer of the bank for one account. ``None`` is what could not be fetched."""

    started_at: datetime
    is_full: bool
    balances: list[dict[str, Any]] | None = None
    transactions: list[dict[str, Any]] | None = None
    errors: list[Exception] = field(default_factory=list)


def as_aware(value: datetime) -> datetime:
    """SQLite, used in tests, returns datetimes without their time zone."""
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def has_expired(connection: BankConnection, now: datetime) -> bool:
    """Whether the bank needs the user's consent again."""
    until = connection.session_valid_until
    return connection.status == "expired" or (
        connection.status == "active" and until is not None and as_aware(until) <= now
    )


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


class BankingService:
    def __init__(self, db: AsyncSession, eb_client: EnableBankingClient) -> None:
        self._db = db
        self._eb = eb_client

    # ── ASPSP listing ─────────────────────────────────────────────────────────

    async def list_aspsps(self, country: str | None = "ES") -> list[dict[str, Any]]:
        """List available banks from Enable Banking (one country or all)."""
        return await self._eb.list_aspsps(country.upper() if country else None)

    # ── Connection lifecycle ──────────────────────────────────────────────────

    async def get_connections(self, user_id: uuid.UUID) -> list[BankConnectionResponse]:
        """Return the user's banks, with account stats.

        Without the pending ones: they are authorisations that nobody finished.
        """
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
        rows = await self._db.execute(
            select(
                BankConnection,
                func.count(BankAccount.id),
                func.max(BankAccount.last_synced_at),
                BankSyncAttempt.error,
            )
            .outerjoin(BankAccount, BankAccount.connection_id == BankConnection.id)
            .outerjoin(BankSyncAttempt, BankSyncAttempt.id == last_attempt_id)
            .where(
                BankConnection.user_id == user_id,
                BankConnection.status.in_(("active", "expired")),
            )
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
                last_synced_at=last_synced_at,
                session_valid_until=conn.session_valid_until,
                sync_error=sync_error,
                created_at=conn.created_at,
            )
            for conn, accounts_count, last_synced_at, sync_error in rows
        ]

    async def initiate_connection(
        self,
        user_id: uuid.UUID,
        bank_name: str,
        bank_country: str,
        redirect_url: str | None = None,
        institutions: Sequence[dict[str, Any]] = (),
    ) -> dict[str, str]:
        """Start PSD2 authorization. Persists a pending BankConnection.

        ``institutions`` is the answer of ``list_aspsps``, which tells how long a
        consent each bank accepts.

        Returns:
            {"url": "...", "authorization_id": "..."}
        """
        effective_redirect_url = redirect_url or settings.enable_banking_redirect_url
        country_upper = bank_country.upper()

        # Resolve sandbox proxy: some banks are not in the sandbox catalogue but
        # can be tested via Mock ASPSP.  We keep the user-facing name in the DB
        # and only use the proxy name for the Enable Banking API call.
        is_sandbox = settings.enable_banking_environment.lower() == "sandbox"
        aspsp_key = (bank_name.lower(), country_upper)
        if is_sandbox and aspsp_key in _SANDBOX_ASPSP_MAP:
            eb_name, eb_country = _SANDBOX_ASPSP_MAP[aspsp_key]
            logger.info(
                "Sandbox proxy: routing '%s' → '%s' for Enable Banking API call",
                bank_name,
                eb_name,
            )
        else:
            eb_name, eb_country = bank_name, country_upper

        result = await self._eb.start_authorization(
            bank_name=eb_name,
            bank_country=eb_country,
            redirect_url=effective_redirect_url,
            valid_for=_consent_validity(eb_name, eb_country, institutions),
            state=str(user_id),
        )
        matched = _find_institution(bank_name, country_upper, institutions)
        bank_logo = matched.get("logo") if matched else None
        connection = BankConnection(
            user_id=user_id,
            bank_name=bank_name,  # store display name, not proxy name
            bank_country=country_upper,
            bank_logo=bank_logo if isinstance(bank_logo, str) else None,
            authorization_id=result["authorization_id"],
            status="pending",
        )
        self._db.add(connection)
        await self._db.flush()
        logger.info(
            "Initiated bank connection for user %s → %s %s (auth_id=%s)",
            user_id,
            bank_name,
            bank_country,
            result["authorization_id"],
        )
        return {
            "url": result["url"],
            "authorization_id": result["authorization_id"],
        }

    async def complete_connection(
        self,
        user_id: uuid.UUID,
        code: str,
        psu_ip: str | None = None,
        psu_user_agent: str | None = None,
    ) -> list[BankAccountResponse]:
        """Exchange OAuth code for a session; create accounts + fetch balances.

        Matches the most recent pending BankConnection for this user. Accounts the
        user had already connected are kept, with their movements: this is also how
        an expired consent is renewed.
        """
        session_data = await self._eb.create_session(code)
        session_id: str = session_data["session_id"]
        accounts_data: list[dict] = session_data.get("accounts", [])
        aspsp: dict = session_data.get("aspsp") or {}
        access: dict = session_data.get("access") or {}

        # Parse session validity
        session_valid_until: datetime | None = None
        valid_until_str = access.get("valid_until")
        if valid_until_str:
            try:
                session_valid_until = datetime.fromisoformat(
                    valid_until_str.replace("Z", "+00:00")
                )
            except ValueError:
                logger.warning(
                    "Could not parse session valid_until: %s",
                    valid_until_str,
                )

        # Find the most recent pending connection for this user
        result = await self._db.execute(
            select(BankConnection)
            .where(
                BankConnection.user_id == user_id,
                BankConnection.status == "pending",
            )
            .order_by(BankConnection.created_at.desc())
            .limit(1)
        )
        connection = result.scalar_one_or_none()

        if connection is None:
            # No pending connection found — create one from session metadata
            connection = BankConnection(
                user_id=user_id,
                bank_name=aspsp.get("name", "Unknown"),
                bank_country=aspsp.get("country", ""),
                status="pending",
            )
            self._db.add(connection)
            await self._db.flush()

        existing_session_result = await self._db.execute(
            select(BankConnection).where(
                BankConnection.user_id == user_id,
                BankConnection.session_id == session_id,
            )
        )
        existing_session = existing_session_result.scalar_one_or_none()
        if existing_session is not None and existing_session.id != connection.id:
            connection.status = "disconnected"
            connection = existing_session

        if not accounts_data:
            # In Enable Banking Restricted Mode, accounts that have not been
            # pre-linked in the Control Panel produce an empty list. Do not
            # leave behind a ghost active connection with 0 accounts.
            if existing_session is None or existing_session.id != connection.id:
                connection.status = "disconnected"
                if aspsp.get("name"):
                    connection.bank_name = aspsp["name"]
                if aspsp.get("country"):
                    connection.bank_country = aspsp["country"]
            await self._db.flush()
            logger.warning(
                "Completed connection for user %s with 0 accounts (bank=%s %s)",
                user_id,
                connection.bank_name,
                connection.bank_country,
            )
            return []

        # Activate the connection
        connection.session_id = session_id
        connection.status = "active"
        connection.session_valid_until = session_valid_until
        if aspsp.get("name"):
            connection.bank_name = aspsp["name"]
        if aspsp.get("country"):
            connection.bank_country = aspsp["country"]
        await self._db.flush()

        accounts = await self._adopt_accounts(user_id, connection, accounts_data)

        # The code works only once: keep the session even if what follows fails.
        started_at = datetime.now(timezone.utc)
        errors = await self._refresh_accounts(
            user_id, accounts, full=True, psu_ip=psu_ip, psu_user_agent=psu_user_agent
        )
        if accounts:
            self._db.add(
                BankSyncAttempt(
                    connection_id=connection.id,
                    is_attended=True,
                    started_at=started_at,
                    finished_at=datetime.now(timezone.utc),
                    error=errors[connection.id],
                )
            )
        logger.info(
            "Completed connection for user %s — session %s, %d accounts",
            user_id,
            session_id,
            len(accounts),
        )
        return [BankAccountResponse.model_validate(a) for a in accounts]

    async def _adopt_accounts(
        self,
        user_id: uuid.UUID,
        connection: BankConnection,
        accounts_data: Sequence[dict[str, Any]],
    ) -> list[BankAccount]:
        """Move the known accounts of a new session to its connection, or add them.

        A previous connection left without accounts has been replaced: showing both
        would count the same money twice.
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

        previous.discard(connection.id)
        if previous:
            await self._db.execute(
                update(BankConnection)
                .where(
                    BankConnection.id.in_(previous),
                    ~select(BankAccount.id)
                    .where(BankAccount.connection_id == BankConnection.id)
                    .exists(),
                )
                .values(status="disconnected")
            )
        return accounts

    # ── Balance sync ──────────────────────────────────────────────────────────

    async def sync_balances(self, user_id: uuid.UUID) -> None:
        """Re-fetch and store latest balances for all active accounts.

        Kept for backwards compatibility — prefer ``sync_all`` which also
        refreshes transactions.
        """
        result = await self._db.execute(
            select(BankAccount)
            .join(BankConnection, BankAccount.connection_id == BankConnection.id)
            .where(
                BankAccount.user_id == user_id,
                BankConnection.status != "disconnected",
            )
        )
        accounts = result.scalars().all()
        for account in accounts:
            await self._fetch_and_store_balance(account)
        await self._db.flush()
        logger.info("Synced balances for user %s (%d accounts)", user_id, len(accounts))

    async def sync_all(
        self,
        user_id: uuid.UUID,
        psu_ip: str | None = None,
        psu_user_agent: str | None = None,
        connection_ids: Collection[uuid.UUID] | None = None,
    ) -> dict[uuid.UUID, SyncError | None]:
        """Refresh balances AND transactions for all active accounts.

        ``connection_ids`` limits it to some of the connections. Returns what went
        wrong with each one, or None if nothing did.

        Pass ``psu_ip`` and ``psu_user_agent`` when the sync is triggered
        explicitly by the user — Enable Banking lifts the 4/day background
        fetch rate limit when PSU headers are present.
        """
        query = (
            select(BankAccount)
            .join(BankConnection, BankAccount.connection_id == BankConnection.id)
            .where(BankAccount.user_id == user_id, BankConnection.status == "active")
        )
        if connection_ids is not None:
            query = query.where(BankConnection.id.in_(connection_ids))
        accounts = (await self._db.execute(query)).scalars().all()

        errors = await self._refresh_accounts(
            user_id, accounts, psu_ip=psu_ip, psu_user_agent=psu_user_agent
        )
        logger.info(
            "Full sync (balances + transactions) for user %s (%d accounts)",
            user_id,
            len(accounts),
        )
        return errors

    async def _refresh_accounts(
        self,
        user_id: uuid.UUID,
        accounts: Sequence[BankAccount],
        *,
        full: bool = False,
        psu_ip: str | None = None,
        psu_user_agent: str | None = None,
    ) -> dict[uuid.UUID, SyncError | None]:
        """Download the accounts from the bank and store what is new.

        The downloads run at the same time. What is slow is the bank, so no database
        transaction is left open meanwhile: anything pending is committed first. The
        session is then used by one account at a time. An account that fails does not
        affect the others. Returns the worst error of each connection.
        """
        from app.recurring_charges.service import detect_and_upsert
        from app.transactions.service import store_transactions
        from app.transfers.service import match_transfers

        await self._db.commit()
        limit = asyncio.Semaphore(MAX_PARALLEL_DOWNLOADS)

        async def download(account: BankAccount) -> _Download:
            async with limit:
                return await self._download(
                    account, full=full, psu_ip=psu_ip, psu_user_agent=psu_user_agent
                )

        downloads = await asyncio.gather(*(download(account) for account in accounts))

        # A callback and a manual sync may finish downloading the same account
        # together. Lock before reading fingerprints, even if no balance arrived.
        # Acquire all locks in one order and keep them through the caller's commit.
        if accounts:
            ids = {account.id for account in accounts}
            locked = await self._db.execute(
                select(BankAccount.id)
                .where(
                    BankAccount.user_id == user_id,
                    BankAccount.id.in_(ids),
                )
                .order_by(BankAccount.id)
                .with_for_update(key_share=True)
            )
            if set(locked.scalars()) != ids:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="Las cuentas han cambiado. Vuelve a sincronizar.",
                )

        for account, data in zip(accounts, downloads, strict=True):
            if data.balances is not None:
                self._store_balance(account, data.balances)
            if data.transactions is None:
                continue
            try:
                async with self._db.begin_nested():
                    result = await store_transactions(
                        self._db, account, data.transactions
                    )
                    if data.is_full:
                        # Even a forced full download can uncover a gap older than
                        # the overlap. Retry it in full on the next sync.
                        account.history_synced_at = (
                            data.started_at if result.complete else None
                        )
            except Exception as exc:
                data.errors.append(exc)
                logger.warning(
                    "Failed to store transactions for account %s — skipping",
                    account.external_uid,
                    exc_info=True,
                )

        # Every movement without a transfer, because the other half may come days later.
        try:
            async with self._db.begin_nested():
                await match_transfers(self._db, user_id)
        except Exception:
            logger.warning("Failed to match transfers", exc_info=True)

        # Once per sync, not per account: it reads all the transactions of the user.
        # Also without new ones, since those stored may not have been processed yet.
        try:
            async with self._db.begin_nested():
                await detect_and_upsert(self._db, user_id)
        except Exception:
            logger.warning("Failed to detect recurring charges", exc_info=True)

        found: dict[uuid.UUID, list[Exception]] = {}
        for account, data in zip(accounts, downloads, strict=True):
            found.setdefault(account.connection_id, []).extend(data.errors)
        errors = {id_: _worst_error(list_) for id_, list_ in found.items()}
        ended = [id_ for id_, error in errors.items() if error == "session_expired"]
        if ended:
            await self._db.execute(
                update(BankConnection)
                # The user may have disconnected or renewed it meanwhile.
                .where(BankConnection.id.in_(ended), BankConnection.status == "active")
                .values(status="expired")
            )
        await self._db.flush()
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
        data = _Download(started_at=started_at, is_full=since is None)
        try:
            data.balances = await self._eb.get_account_balances(
                account.external_uid, psu_ip=psu_ip, psu_user_agent=psu_user_agent
            )
        except Exception as exc:
            data.errors.append(exc)
            logger.warning(
                "Failed to fetch balances for account %s — skipping",
                account.external_uid,
                exc_info=True,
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
        except Exception as exc:
            data.errors.append(exc)
            logger.warning(
                "Failed to fetch transactions for account %s — skipping",
                account.external_uid,
                exc_info=True,
            )
        return data

    @staticmethod
    def _store_balance(account: BankAccount, balances: list[dict[str, Any]]) -> None:
        amount, bal_type = _pick_balance(balances)
        if amount is None:
            return  # Better the last one known, with its date, than none
        account.balance_amount = amount
        account.balance_type = bal_type
        account.last_synced_at = datetime.now(timezone.utc)

    async def _fetch_and_store_balance(self, account: BankAccount) -> None:
        """Fetch balances from Enable Banking and update the account row."""
        try:
            balances = await self._eb.get_account_balances(account.external_uid)
            self._store_balance(account, balances)
        except Exception:
            logger.warning(
                "Failed to fetch balances for account %s — skipping",
                account.external_uid,
                exc_info=True,
            )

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

    # ── Disconnection ─────────────────────────────────────────────────────────

    async def disconnect_bank(
        self, user_id: uuid.UUID, connection_id: uuid.UUID
    ) -> None:
        """Soft-delete a connection while preserving its transaction history."""
        result = await self._db.execute(
            select(BankConnection).where(
                BankConnection.id == connection_id,
                BankConnection.user_id == user_id,
            )
        )
        connection = result.scalar_one_or_none()
        if connection is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Bank connection not found",
            )
        connection.status = "disconnected"
        await self._db.flush()
        logger.info(
            "Soft-disconnected bank connection %s for user %s", connection_id, user_id
        )
