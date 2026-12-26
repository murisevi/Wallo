"""Transactions domain service — sync from Enable Banking + paginated queries."""

from __future__ import annotations

import logging
import uuid
from collections import Counter
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from fastapi import HTTPException, status
from sqlalchemy import func, or_, select, tuple_
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.banking.client import EnableBankingClient
from app.banking.models import BankAccount, BankConnection
from app.categories.models import Category
from app.categories.schemas import CategoryResponse
from app.categories.service import categorize_batch
from app.transactions.models import Transaction
from app.transactions.schemas import (
    TransactionCategoryUpdate,
    TransactionListResponse,
    TransactionResponse,
)

logger = logging.getLogger(__name__)

SuggestedCategory = aliased(Category)

# Values per IN (...) lookup; keeps statements well below driver bind limits.
_LOOKUP_BATCH_SIZE = 500

# (date, signed amount, credit/debit indicator, description)
Fingerprint = tuple[date, Decimal, str, str | None]


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------


def _parse_date(value: str | None) -> date | None:
    """Parse ISO date string to date, return None on failure."""
    if not value:
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        return None


def _parse_description(remittance: object) -> str | None:
    """Normalize remittance_information (list or str) to a single string."""
    if remittance is None:
        return None
    if isinstance(remittance, list):
        parts = [str(p) for p in remittance if p]
        return " ".join(parts) or None
    return str(remittance) or None


def _signed_amount(raw: Decimal | None, indicator: str | None) -> Decimal | None:
    """Return amount as positive (CRDT) or negative (DBIT).

    Returns None when the raw amount is missing.
    """
    if raw is None:
        return None
    if indicator == "DBIT":
        return -abs(raw)
    return abs(raw)


def _transaction_response(
    txn: Transaction,
    iban: str | None = None,
    category: Category | None = None,
    suggested_category: Category | None = None,
) -> TransactionResponse:
    """Build a response with confirmed and suggested category details."""
    resp = TransactionResponse.model_validate(txn)
    resp.account_iban = iban
    if category is not None:
        resp.category_name = category.name
        resp.category_icon = category.icon
        resp.category = CategoryResponse.model_validate(category)
    if suggested_category is not None:
        resp.suggested_category_name = suggested_category.name
        resp.suggested_category_icon = suggested_category.icon
        resp.suggested_category = CategoryResponse.model_validate(suggested_category)
    return resp


# ---------------------------------------------------------------------------
# Sync
# ---------------------------------------------------------------------------


async def _find_known_references(
    db: AsyncSession, account_id: uuid.UUID, references: set[str]
) -> set[str]:
    """Return which of ``references`` are already stored for the account."""
    known: set[str] = set()
    pending = list(references)
    for start in range(0, len(pending), _LOOKUP_BATCH_SIZE):
        result = await db.execute(
            select(Transaction.entry_reference).where(
                Transaction.account_id == account_id,
                Transaction.entry_reference.in_(
                    pending[start : start + _LOOKUP_BATCH_SIZE]
                ),
            )
        )
        known.update(ref for ref in result.scalars() if ref is not None)
    return known


async def _find_fingerprint_candidates(
    db: AsyncSession, account_id: uuid.UUID, fingerprints: set[Fingerprint]
) -> list[Transaction]:
    """Return stored transactions that may match any of ``fingerprints``.

    SQL narrows by date and amount only, so callers must still compare the full
    fingerprint.
    """
    candidates: dict[uuid.UUID, Transaction] = {}
    pending = sorted({(day, amount) for day, amount, _, _ in fingerprints})
    for start in range(0, len(pending), _LOOKUP_BATCH_SIZE):
        batch = pending[start : start + _LOOKUP_BATCH_SIZE]
        result = await db.execute(
            select(Transaction).where(
                Transaction.account_id == account_id,
                tuple_(Transaction.date, Transaction.amount).in_(batch),
            )
        )
        candidates.update((txn.id, txn) for txn in result.scalars())
    return list(candidates.values())


async def sync_transactions(
    db: AsyncSession,
    eb_client: EnableBankingClient,
    account: BankAccount,
    psu_ip: str | None = None,
    psu_user_agent: str | None = None,
) -> int:
    """Fetch all transactions for an account and upsert into the DB.

    Transactions that already have a matching (account_id, entry_reference)
    are skipped, also when the bank repeats a reference within one response.
    Transactions without an entry_reference are matched one to one with stored
    rows by content fingerprint, so identical payments are all kept and only the
    copies that are not stored yet are inserted.

    Pass ``psu_ip`` and ``psu_user_agent`` when the sync is triggered by an
    active user to bypass the Enable Banking 4/day background fetch rate limit.

    Returns the number of newly inserted transactions.
    """
    raw_txns = await eb_client.get_all_transactions(
        account.external_uid,
        psu_ip=psu_ip,
        psu_user_agent=psu_user_agent,
    )
    parsed: list[tuple[dict[str, Any], str | None, Fingerprint]] = []

    for raw in raw_txns:
        indicator: str = raw.get("credit_debit_indicator") or "CRDT"
        signed = _signed_amount(raw.get("amount"), indicator)
        # Must have a monetary amount to be useful
        if signed is None:
            continue
        # Round like the Numeric(12, 2) column so it compares equal once stored.
        signed = signed.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

        # Resolve booking date — fall back through transaction_date → value_date → today
        booking_date = (
            _parse_date(raw.get("booking_date"))
            or _parse_date(raw.get("transaction_date"))
            or _parse_date(raw.get("value_date"))
            or date.today()
        )
        description = _parse_description(raw.get("remittance_information"))
        raw_ref = raw.get("entry_reference")
        entry_ref: str | None = (
            raw_ref.strip() or None if isinstance(raw_ref, str) else raw_ref
        )
        parsed.append(
            (
                raw,
                entry_ref,
                (booking_date, signed, indicator, description),
            )
        )

    # ── Deduplication state ──────────────────────────────────────────────────
    # Looked up in batches before the loop, then kept current in memory.
    response_refs = {ref for _, ref, _ in parsed if ref is not None}
    known_refs = await _find_known_references(db, account.id, response_refs)
    candidates = await _find_fingerprint_candidates(
        db,
        account.id,
        {fingerprint for _, ref, fingerprint in parsed if ref not in known_refs},
    )
    # Stored rows not yet matched to a transaction of this response.
    unmatched: Counter[Fingerprint] = Counter()
    # The unmatched rows without a reference, available for backfilling.
    orphans: dict[Fingerprint, list[Transaction]] = {}
    for txn in candidates:
        if txn.entry_reference in response_refs:
            continue  # Already matched by its own reference.
        stored: Fingerprint = (
            txn.date,
            txn.amount,
            txn.credit_debit_indicator,
            txn.description,
        )
        unmatched[stored] += 1
        if txn.entry_reference is None:
            orphans.setdefault(stored, []).append(txn)

    # Wrap writes, categorisation and recurring detection in a savepoint so any
    # mid-sync error rolls back only this account's changes without aborting the
    # caller's transaction or committing half-processed rows.
    from app.recurring_charges.service import detect_and_upsert

    async with db.begin_nested():
        new_txns: list[Transaction] = []

        # References go first: they are exact, and they must claim their orphans
        # before transactions without a reference are matched against whatever is left.
        for raw, entry_ref, fingerprint in sorted(
            parsed, key=lambda item: item[1] is None
        ):
            booking_date, signed, indicator, description = fingerprint

            if entry_ref is not None:
                # Bank provides a stable unique reference → use it directly.
                if entry_ref in known_refs:
                    continue
                known_refs.add(entry_ref)

                # The bank may have added an entry_reference to a transaction that
                # was previously stored without one (NULL).  Backfill the reference
                # rather than inserting another copy.  Each orphan is used once.
                if orphans.get(fingerprint):
                    orphan = orphans[fingerprint].pop()
                    orphan.entry_reference = entry_ref
                    unmatched[fingerprint] -= 1
                    logger.debug(
                        "Backfilled entry_reference %s on existing transaction %s",
                        entry_ref,
                        orphan.id,
                    )
                    continue
            elif unmatched[fingerprint] > 0:
                # No entry_reference (common in sandbox + some production banks).
                # Each stored row accounts for one transaction with the same date,
                # signed amount, direction and description; any further ones are new.
                unmatched[fingerprint] -= 1
                continue

            txn = Transaction(
                account_id=account.id,
                user_id=account.user_id,
                entry_reference=entry_ref,
                amount=signed,
                currency=raw.get("currency") or account.currency,
                date=booking_date,
                value_date=_parse_date(raw.get("value_date")),
                description=description,
                debtor_name=raw.get("debtor_name"),
                creditor_name=raw.get("creditor_name"),
                credit_debit_indicator=indicator,
                bank_transaction_code=raw.get("bank_transaction_code"),
                merchant_category_code=raw.get("merchant_category_code"),
                status=raw.get("status") or "BOOK",
            )
            db.add(txn)
            new_txns.append(txn)

        inserted = len(new_txns)

        # Flush first so new transactions have DB-assigned ids before categorisation.
        await db.flush()

        # Auto-categorise all newly inserted transactions in one batch.
        if new_txns:
            await categorize_batch(db, new_txns, account.user_id)

        # Re-detect recurring charges on every sync, even when no new transactions
        # arrived — existing data may not have been processed yet, and confirmed /
        # dismissed state could have changed since last detection.
        await detect_and_upsert(db, account.user_id)

    logger.info(
        "Synced transactions for account %s: %d new, %d total fetched",
        account.external_uid,
        inserted,
        len(raw_txns),
    )
    return inserted


# ---------------------------------------------------------------------------
# Queries
# ---------------------------------------------------------------------------


async def get_transactions(
    db: AsyncSession,
    user_id: object,  # uuid.UUID — avoid re-import at module level
    page: int = 1,
    page_size: int = 20,
    account_id: object | None = None,  # uuid.UUID | None
    search: str | None = None,
    date_from: date | None = None,
    date_to: date | None = None,
    category_id: str | None = None,  # UUID string or "uncategorized"
) -> TransactionListResponse:
    """Return a paginated, filtered list of transactions for a user."""
    uid = uuid.UUID(str(user_id)) if not isinstance(user_id, uuid.UUID) else user_id
    aid = (
        uuid.UUID(str(account_id))
        if account_id is not None and not isinstance(account_id, uuid.UUID)
        else account_id
    )

    # Build base filter predicate
    filters = [Transaction.user_id == uid]
    if aid is not None:
        filters.append(Transaction.account_id == aid)
    if date_from is not None:
        filters.append(Transaction.date >= date_from)
    if date_to is not None:
        filters.append(Transaction.date <= date_to)
    if search:
        term = f"%{search}%"
        filters.append(
            or_(
                Transaction.description.ilike(term),
                Transaction.debtor_name.ilike(term),
                Transaction.creditor_name.ilike(term),
            )
        )
    if category_id is not None:
        if category_id == "uncategorized":
            filters.append(Transaction.category_id.is_(None))
        else:
            filters.append(Transaction.category_id == uuid.UUID(category_id))

    # Exclude transactions from disconnected bank connections
    disconnected_filter = BankConnection.status != "disconnected"

    # Count query — join through to BankConnection to apply status filter
    count_stmt = (
        select(func.count())
        .select_from(Transaction)
        .join(BankAccount, Transaction.account_id == BankAccount.id)
        .join(BankConnection, BankAccount.connection_id == BankConnection.id)
        .where(*filters, disconnected_filter)
    )
    total: int = (await db.execute(count_stmt)).scalar_one()
    total_pages = max(1, -(-total // page_size))  # ceiling division

    # Data query — join BankAccount + BankConnection + Category (full object)
    offset = (page - 1) * page_size
    stmt = (
        select(Transaction, BankAccount.iban, Category, SuggestedCategory)
        .join(BankAccount, Transaction.account_id == BankAccount.id)
        .join(BankConnection, BankAccount.connection_id == BankConnection.id)
        .outerjoin(Category, Transaction.category_id == Category.id)
        .outerjoin(
            SuggestedCategory,
            Transaction.suggested_category_id == SuggestedCategory.id,
        )
        .where(*filters, disconnected_filter)
        .order_by(Transaction.date.desc(), Transaction.created_at.desc())
        .offset(offset)
        .limit(page_size)
    )
    rows = (await db.execute(stmt)).all()

    items: list[TransactionResponse] = []
    for txn, iban, category_obj, suggested_category_obj in rows:
        items.append(
            _transaction_response(
                txn,
                iban=iban,
                category=category_obj,
                suggested_category=suggested_category_obj,
            )
        )

    return TransactionListResponse(
        transactions=items,
        total=total,
        page=page,
        page_size=page_size,
        total_pages=total_pages,
    )


# ---------------------------------------------------------------------------
# Mutation
# ---------------------------------------------------------------------------


async def update_transaction_category(
    db: AsyncSession,
    user_id: uuid.UUID,
    transaction_id: uuid.UUID,
    data: TransactionCategoryUpdate,
) -> TransactionResponse:
    """Assign or clear the category for a single transaction.

    Validates that the requested category exists and belongs to the user or
    is a system category (user_id IS NULL).
    """
    # Fetch the transaction owned by this user
    txn_stmt = select(Transaction).where(
        Transaction.id == transaction_id,
        Transaction.user_id == user_id,
    )
    txn = (await db.execute(txn_stmt)).scalar_one_or_none()
    if txn is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Transaction not found",
        )

    if data.category_id is not None:
        # Validate category exists and is accessible by this user
        cat_stmt = select(Category).where(
            Category.id == data.category_id,
            or_(Category.user_id.is_(None), Category.user_id == user_id),
        )
        category = (await db.execute(cat_stmt)).scalar_one_or_none()
        if category is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Category not found",
            )
        txn.category_id = data.category_id
        txn.confidence_score = 1.0
        txn.categorization_method = "manual"
    else:
        txn.category_id = None
        txn.confidence_score = 0.0
        txn.categorization_method = None
        category = None
    txn.suggested_category_id = None
    txn.suggested_confidence_score = None
    txn.suggested_categorization_method = None

    await db.flush()

    # Build the response with IBAN from BankAccount
    iban_stmt = select(BankAccount.iban).where(BankAccount.id == txn.account_id)
    iban: str | None = (await db.execute(iban_stmt)).scalar_one_or_none()

    return _transaction_response(txn, iban=iban, category=category)
