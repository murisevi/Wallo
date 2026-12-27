"""Banking domain service — orchestrates Enable Banking client + DB."""

from __future__ import annotations

import asyncio
import logging
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from typing import Any

from fastapi import HTTPException, status
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.banking.client import EnableBankingClient
from app.banking.exceptions import EnableBankingAPIError
from app.banking.models import BankAccount, BankConnection
from app.banking.schemas import BankAccountResponse, BankConnectionResponse
from app.config import settings

logger = logging.getLogger(__name__)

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


def _incremental_start(account: BankAccount, now: datetime) -> date | None:
    """First day to ask for, or None to download everything."""
    last_full = account.history_synced_at
    if last_full is None:
        return None
    if last_full.tzinfo is None:  # SQLite, used in tests, drops the time zone
        last_full = last_full.replace(tzinfo=timezone.utc)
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

    async def list_aspsps(self, country: str = "es") -> list[dict]:
        """List available banks from Enable Banking for a country."""
        return await self._eb.list_aspsps(country.upper())

    # ── Connection lifecycle ──────────────────────────────────────────────────

    async def get_connections(self, user_id: uuid.UUID) -> list[BankConnectionResponse]:
        """Return non-disconnected bank connections for a user, with account stats."""
        rows = await self._db.execute(
            select(
                BankConnection,
                func.count(BankAccount.id),
                func.max(BankAccount.last_synced_at),
            )
            .outerjoin(BankAccount, BankAccount.connection_id == BankConnection.id)
            .where(
                BankConnection.user_id == user_id,
                BankConnection.status != "disconnected",
            )
            .group_by(BankConnection.id)
            .order_by(BankConnection.created_at)
        )
        return [
            BankConnectionResponse(
                id=conn.id,
                bank_name=conn.bank_name,
                bank_country=conn.bank_country,
                bank_logo=conn.bank_logo,
                status=conn.status,
                accounts_count=accounts_count,
                last_synced_at=last_synced_at,
                created_at=conn.created_at,
            )
            for conn, accounts_count, last_synced_at in rows
        ]

    async def initiate_connection(
        self,
        user_id: uuid.UUID,
        bank_name: str,
        bank_country: str,
        redirect_url: str | None = None,
    ) -> dict[str, str]:
        """Start PSD2 authorization. Persists a pending BankConnection.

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
            state=str(user_id),
        )
        connection = BankConnection(
            user_id=user_id,
            bank_name=bank_name,  # store display name, not proxy name
            bank_country=country_upper,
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
    ) -> list[BankAccountResponse]:
        """Exchange OAuth code for a session; create accounts + fetch balances.

        Matches the most recent pending BankConnection for this user.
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

        # Activate the connection
        connection.session_id = session_id
        connection.status = "active"
        connection.session_valid_until = session_valid_until
        if aspsp.get("name"):
            connection.bank_name = aspsp["name"]
        if aspsp.get("country"):
            connection.bank_country = aspsp["country"]
        await self._db.flush()

        # Create the accounts that a previous connection did not leave already
        uids = [acc_data["uid"] for acc_data in accounts_data]
        existing = {
            account.external_uid: account
            for account in (
                await self._db.execute(
                    select(BankAccount).where(BankAccount.external_uid.in_(uids))
                )
            ).scalars()
        }
        accounts: list[BankAccount] = []
        for acc_data in accounts_data:
            account = existing.get(acc_data["uid"])
            if account is None:
                account = BankAccount(
                    connection_id=connection.id,
                    user_id=user_id,
                    external_uid=acc_data["uid"],
                    iban=acc_data.get("iban"),
                    name=acc_data.get("name"),
                    account_type=acc_data.get("cash_account_type"),
                    currency=acc_data.get("currency") or "EUR",
                )
                self._db.add(account)
                existing[account.external_uid] = account
            accounts.append(account)
        await self._db.flush()

        # The code works only once: keep the session even if what follows fails.
        await self._refresh_accounts(user_id, accounts, full=True)
        logger.info(
            "Completed connection for user %s — session %s, %d accounts",
            user_id,
            session_id,
            len(accounts),
        )
        return [BankAccountResponse.model_validate(a) for a in accounts]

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
    ) -> None:
        """Refresh balances AND transactions for all active accounts.

        Pass ``psu_ip`` and ``psu_user_agent`` when the sync is triggered
        explicitly by the user — Enable Banking lifts the 4/day background
        fetch rate limit when PSU headers are present.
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

        await self._refresh_accounts(
            user_id, accounts, psu_ip=psu_ip, psu_user_agent=psu_user_agent
        )
        logger.info(
            "Full sync (balances + transactions) for user %s (%d accounts)",
            user_id,
            len(accounts),
        )

    async def _refresh_accounts(
        self,
        user_id: uuid.UUID,
        accounts: Sequence[BankAccount],
        *,
        full: bool = False,
        psu_ip: str | None = None,
        psu_user_agent: str | None = None,
    ) -> None:
        """Download the accounts from the bank and store what is new.

        The downloads run at the same time. What is slow is the bank, so no database
        transaction is left open meanwhile: anything pending is committed first. The
        session is then used by one account at a time. An account that fails does not
        affect the others.
        """
        from app.recurring_charges.service import detect_and_upsert
        from app.transactions.service import store_transactions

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
                .with_for_update()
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
            except Exception:
                logger.warning(
                    "Failed to store transactions for account %s — skipping",
                    account.external_uid,
                    exc_info=True,
                )

        # Once per sync, not per account: it reads all the transactions of the user.
        # Also without new ones, since those stored may not have been processed yet.
        try:
            async with self._db.begin_nested():
                await detect_and_upsert(self._db, user_id)
        except Exception:
            logger.warning("Failed to detect recurring charges", exc_info=True)
        await self._db.flush()

    async def _download(
        self,
        account: BankAccount,
        *,
        full: bool,
        psu_ip: str | None,
        psu_user_agent: str | None,
    ) -> _Download:
        """Fetch balances and transactions of one account. Never uses the session.

        Whatever fails is logged and left out.
        """
        started_at = datetime.now(timezone.utc)
        since = None if full else _incremental_start(account, started_at)
        data = _Download(started_at=started_at, is_full=since is None)
        try:
            data.balances = await self._eb.get_account_balances(
                account.external_uid, psu_ip=psu_ip, psu_user_agent=psu_user_agent
            )
        except Exception:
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
        except Exception:
            logger.warning(
                "Failed to fetch transactions for account %s — skipping",
                account.external_uid,
                exc_info=True,
            )
        return data

    @staticmethod
    def _store_balance(account: BankAccount, balances: list[dict[str, Any]]) -> None:
        amount, bal_type = _pick_balance(balances)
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

    async def get_user_accounts(self, user_id: uuid.UUID) -> list[BankAccountResponse]:
        """Return all BankAccounts belonging to a user on active connections."""
        result = await self._db.execute(
            select(BankAccount)
            .join(BankConnection, BankAccount.connection_id == BankConnection.id)
            .where(
                BankAccount.user_id == user_id,
                BankConnection.status != "disconnected",
            )
        )
        accounts = result.scalars().all()
        return [BankAccountResponse.model_validate(a) for a in accounts]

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
