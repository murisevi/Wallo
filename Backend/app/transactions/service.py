"""Transactions domain service — storage of synced data + paginated queries."""

from __future__ import annotations

import logging
import uuid
from collections import defaultdict
from collections.abc import Collection, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from itertools import batched
from typing import Any

from fastapi import HTTPException, status
from sqlalchemy import ColumnElement, and_, case, func, or_, select, tuple_, union_all
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.accounting import classify
from app.banking.models import BankAccount, BankConnection
from app.categories.models import Category, CategoryCorrection
from app.categories.service import (
    categorize_batch,
    find_category,
    lock_corrections,
    read_merchant,
    scope_of,
)
from app.categories.unconfirmed import MOVEMENT_ORDER, waiting_for_confirmation
from app.core.logging_utils import opaque_ref
from app.exchange_rates.service import converted
from app.recurring_charges.models import (
    RecurringCharge,
    RecurringExclusion,
    RecurringOccurrence,
)
from app.refunds.models import Refund
from app.refunds.service import Standing, load_standings, match_refunds
from app.transactions.models import Transaction
from app.transactions.reconciliation import (
    Answer,
    BankMovement,
    Fingerprint,
    Imports,
    Plan,
    Stored,
    is_by_hand,
    make_plan,
    prepare,
    read_movement,
)
from app.transactions.schemas import (
    CountsAs,
    TransactionCategoryUpdate,
    TransactionListResponse,
    TransactionResponse,
)
from app.transfers.models import Transfer
from app.transfers.schemas import TransferResponse
from app.transfers.service import is_transfer, load_transfers

logger = logging.getLogger(__name__)

SuggestedCategory = aliased(Category)

AMOUNT_EUR = converted(Transaction.amount, Transaction.currency, Transaction.date)

# Values per IN (...) lookup; keeps statements well below driver bind limits.
_LOOKUP_BATCH_SIZE = 500

# What the categories are decided from, besides whether the money comes in.
_CATEGORY_CLUES = frozenset(
    {
        "description",
        "creditor_name",
        "debtor_name",
        "bank_transaction_code",
        "merchant_category_code",
    }
)


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------


def _transaction_response(
    txn: Transaction,
    iban: str | None,
    amount_eur: Decimal | None,
    category: Category | None = None,
    suggested_category: Category | None = None,
    transfer: TransferResponse | None = None,
    recurring_link: Sequence[Any] | None = None,
    standing: Standing | None = None,
) -> TransactionResponse:
    """Build a response with confirmed and suggested category details."""
    resp = TransactionResponse.model_validate(txn)
    resp.transfer = transfer
    if standing is not None:
        resp.is_cancelled, resp.refund = standing
    if recurring_link is not None:
        (
            resp.recurring_charge_id,
            resp.recurring_display_name,
            resp.recurring_status,
        ) = recurring_link
    resp.account_iban = iban
    resp.amount_eur = amount_eur
    party = read_merchant(txn)
    resp.has_merchant = bool(party.key)
    is_active = transfer is not None and transfer.status == "active"
    resp.correction_scope = scope_of(party, in_transfer=is_active)
    resp.set_categories(category, suggested_category)
    return resp


# ---------------------------------------------------------------------------
# Sync
# ---------------------------------------------------------------------------


def _bank_rows(account: BankAccount) -> ColumnElement[bool]:
    """Only movements kept by sync can be evidence for reconciliation."""
    return and_(
        Transaction.account_id == account.id,
        Transaction.user_id == account.user_id,
        Transaction.original_account_id.is_(None),
    )


async def _find_by_reference(
    db: AsyncSession, account: BankAccount, references: set[str]
) -> dict[str, list[Transaction]]:
    """Return the rows of the account with each reference. There may be several.

    Nothing in the database prevents it, and earlier versions duplicated some.
    """
    found: dict[str, list[Transaction]] = {}
    for batch in batched(sorted(references), _LOOKUP_BATCH_SIZE):
        result = await db.execute(
            select(Transaction)
            .where(
                _bank_rows(account),
                Transaction.entry_reference.in_(batch),
            )
            .execution_options(populate_existing=True)
        )
        for txn in result.scalars():
            found.setdefault(txn.entry_reference or "", []).append(txn)
    return found


async def _find_fingerprint_candidates(
    db: AsyncSession, account: BankAccount, fingerprints: set[Fingerprint]
) -> list[Transaction]:
    """Return stored transactions that may match any of ``fingerprints``.

    SQL narrows by date and amount only, so callers must still compare the full
    fingerprint.
    """
    candidates: dict[uuid.UUID, Transaction] = {}
    pending = sorted({(day, amount) for day, amount, *_ in fingerprints})
    for batch in batched(pending, _LOOKUP_BATCH_SIZE):
        result = await db.execute(
            select(Transaction)
            .where(
                _bank_rows(account),
                tuple_(Transaction.date, Transaction.amount).in_(batch),
            )
            .execution_options(populate_existing=True)
        )
        candidates.update((txn.id, txn) for txn in result.scalars())
    return list(candidates.values())


async def _find_linked(db: AsyncSession, ids: Collection[uuid.UUID]) -> set[uuid.UUID]:
    """Those that a transfer or a recurring charge points to, also to rule them out.

    Of the refunds, only what the user rejected: the others are linked again on their
    own.
    """
    linked: set[uuid.UUID] = set()
    columns = (
        Transfer.outflow_id,
        Transfer.inflow_id,
        RecurringOccurrence.transaction_id,
        RecurringExclusion.transaction_id,
    )
    for batch in batched(sorted(ids), _LOOKUP_BATCH_SIZE):
        links = [select(column).where(column.in_(batch)) for column in columns]
        rejected = select(Refund.refund_id).where(
            Refund.refund_id.in_(batch), Refund.status == "rejected"
        )
        linked.update(await db.scalars(union_all(*links, rejected)))
    return linked


async def find_stored(
    db: AsyncSession, account: BankAccount, incoming: Answer
) -> Stored:
    """What ``make_plan`` needs: the rows by reference and by fingerprint."""
    by_reference = await _find_by_reference(db, account, set(incoming.references))
    fingerprints = {fingerprint for _, fingerprint in incoming.loose if fingerprint}
    rivals: set[Fingerprint] = set()
    for reference, versions in incoming.references.items():
        is_known = reference in by_reference
        (rivals if is_known else fingerprints).update(versions.fingerprints)
    alike = await _find_fingerprint_candidates(db, account, fingerprints)
    orphans = {row.id for row in alike if row.entry_reference is None}
    if not orphans or len(by_reference) == len(incoming.references):
        return Stored(by_reference, alike)

    # Some may get a reference. The payments that already have a row could also be them,
    # or others that nobody else in the answer could be.
    alike += await _find_fingerprint_candidates(db, account, rivals - fingerprints)
    rows = {row.id: row for row in alike}
    orphans = {row.id for row in rows.values() if row.entry_reference is None}
    of_account = _bank_rows(account)
    latest = await db.execute(
        select(Transaction.id, Transaction.updated_at)
        .where(of_account)
        .order_by(Transaction.updated_at.desc())
        .limit(2)
    )
    count = select(func.count()).select_from(Transaction).where(of_account)
    return Stored(
        by_reference,
        list(rows.values()),
        await _find_linked(db, orphans),
        [(id_, changed_at) for id_, changed_at in latest],
        await db.scalar(count.where(Transaction.entry_reference.is_(None))) or 0,
    )


async def _lock_rows(
    db: AsyncSession, account: BankAccount, ids: Collection[uuid.UUID]
) -> None:
    """Lock these rows until the caller commits. Read them again after it.

    The user may be deciding their category right now. Weaker than FOR UPDATE, as a
    plain UPDATE is: whatever links to them does not have to wait.
    """
    for batch in batched(sorted(ids), _LOOKUP_BATCH_SIZE):
        locked = await db.scalars(
            select(Transaction.id)
            .where(
                Transaction.id.in_(batch),
                Transaction.user_id == account.user_id,
                Transaction.account_id == account.id,
            )
            .order_by(Transaction.id)
            .with_for_update(key_share=True)
        )
        if len(locked.all()) != len(batch):
            raise RuntimeError("Transaction ownership changed during refresh")


def new_transaction(account: BankAccount, movement: BankMovement) -> Transaction:
    return Transaction(
        account_id=account.id,
        user_id=account.user_id,
        entry_reference=movement.entry_reference,
        amount=movement.amount,
        currency=movement.currency or account.currency,
        date=movement.date,
        value_date=movement.value_date,
        description=movement.description,
        debtor_name=movement.debtor_name,
        creditor_name=movement.creditor_name,
        credit_debit_indicator=movement.credit_debit_indicator,
        bank_transaction_code=movement.bank_transaction_code,
        merchant_category_code=movement.merchant_category_code,
        status=movement.status,
    )


def _needs_category(row: Transaction, changes: dict[str, Any]) -> bool:
    if is_by_hand(row):
        return False
    was_income = row.amount > 0
    return (
        bool(changes.keys() & _CATEGORY_CLUES)
        or (changes.get("amount", row.amount) > 0) != was_income
    )


async def _write_batch(
    db: AsyncSession,
    account: BankAccount,
    updates: list[tuple[Transaction, dict[str, Any]]],
    inserts: list[Transaction],
) -> None:
    """Classify once, then flush together the rows changing the same columns.

    SQLAlchemy orders persistent objects by primary key at flush. Sorting the input
    alone would still split alternating sets of columns into single-row updates.
    """
    revisions = []
    for row, changes in updates:
        if _needs_category(row, changes):
            # Stage the new inputs in memory. Keep the locked row clean until we
            # know the complete set of bank and category columns that will change.
            values = {
                name: changes.get(name, getattr(row, name))
                for name in (*_CATEGORY_CLUES, "amount", "id", "account_id", "user_id")
            }
            revisions.append((row, changes, Transaction(**values)))

    await categorize_batch(
        db, [*inserts, *(revision for _, _, revision in revisions)], account.user_id
    )
    for row, changes, revision in revisions:
        for name in (
            "merchant_key",
            "category_id",
            "categorization_method",
            "confidence_score",
            "suggested_category_id",
            "suggested_categorization_method",
            "suggested_confidence_score",
        ):
            value = getattr(revision, name)
            if value != getattr(row, name):
                changes[name] = value

    groups: dict[frozenset[str], list[tuple[Transaction, dict[str, Any]]]] = (
        defaultdict(list)
    )
    for row, changes in updates:
        groups[frozenset(changes)].append((row, changes))
    for group in groups.values():
        for row, changes in group:
            for name, value in changes.items():
                setattr(row, name, value)
        await db.flush()
    db.add_all(inserts)


@dataclass(frozen=True)
class StorageResult:
    """What came of an answer. Each of its movements is counted once."""

    inserted: int
    # Whether Wallo has everything that the bank sent. A conflict does not change it,
    # because downloading the same again would not solve it. Except next to an imported
    # statement, until somebody decides whether it is a payment that is missing.
    complete: bool
    updated: int = 0
    unchanged: int = 0
    incomplete: int = 0
    conflicts: int = 0


def is_held(account_id: uuid.UUID) -> ColumnElement[bool]:
    """Payments of this account that wait, hidden in another, for somebody to decide.

    Nobody knows whether they are an imported one. They have an original_status once
    it is decided that they are.
    """
    return and_(
        Transaction.original_account_id == account_id,
        Transaction.account_id != account_id,
    )


async def separate_imports(
    db: AsyncSession, account: BankAccount, incoming: Answer
) -> tuple[Answer, Imports]:
    """Set aside the statement period once, before either reconciliation pass.

    Returns the rest of the answer, for ``find_stored`` and ``make_plan``, and the
    imports, whose ``hold_back`` has to look at the plan before it is written.
    """
    is_import = and_(
        Transaction.account_id == account.id,
        Transaction.original_account_id.is_not(None),
    )
    rows = (
        await db.scalars(
            select(Transaction)
            .where(
                Transaction.user_id == account.user_id,
                or_(is_import, is_held(account.id)),
            )
            .order_by(Transaction.id)
            .execution_options(populate_existing=True)
        )
    ).all()
    imported = [row for row in rows if row.account_id == account.id]
    held = [row for row in rows if row.account_id != account.id]
    added: Sequence[Transaction] = ()
    known: list[Transaction] = []
    if imported:
        same = await _find_by_reference(db, account, set(incoming.references))
        known = [row for each in same.values() for row in each]
        days = [row.date for row in imported]
        found = await db.scalars(
            select(Transaction)
            .where(
                _bank_rows(account),
                Transaction.status == "BOOK",
                Transaction.date.between(min(days), max(days)),
            )
            .order_by(Transaction.id)
        )
        added = found.all()
    imports = Imports(imported, held, added, known)
    return imports.set_aside(incoming), imports


def _hold(account: BankAccount, imports: Imports) -> list[Transaction]:
    """Write down what nobody knows if it is an import, where it does not count."""
    for row, changes in imports.updates:
        for name, value in changes.items():
            setattr(row, name, value)
    origin_id = imports.origin_id
    if origin_id is None:
        return []  # Without imports there is nothing to hold.
    found = [new_transaction(account, new) for new in imports.to_hold]
    for row in found:
        row.account_id, row.original_account_id = origin_id, account.id
    return found


def count_result(plan: Plan, imports: Imports) -> StorageResult:
    """The counts of a plan, and of what ``separate_imports`` set aside before it."""
    return StorageResult(
        inserted=len(plan.inserts),
        complete=plan.complete and imports.complete,
        updated=len(plan.updates),
        unchanged=plan.unchanged + imports.unchanged,
        incomplete=plan.incomplete + imports.incomplete,
        conflicts=plan.conflicts + imports.conflicts,
    )


async def store_transactions(
    db: AsyncSession,
    account: BankAccount,
    raw_txns: list[dict[str, Any]],
    *,
    downloaded_at: datetime | None = None,
) -> StorageResult:
    """Store what is new in an answer of the bank, and correct what it changed.

    ``raw_txns`` is the whole answer of the bank for a range of dates, as returned by
    ``EnableBankingClient.get_all_transactions``. ``downloaded_at`` is when it was asked
    for: without it, a provisional movement only changes when the bank settles it.

    A movement with an entry_reference corrects the row of the account that has it. The
    others are matched one to one with stored rows by content fingerprint, so identical
    payments are all kept and only the copies that are not stored yet are inserted. If
    it is not clear which row a payment is, it counts as a conflict and none changes.
    Storing the same answer again writes nothing.
    See ``app.transactions.reconciliation`` for the decisions.

    The caller holds the lock of the account: no index prevents two simultaneous syncs
    from storing the same movement twice.
    """
    incoming = prepare(map(read_movement, raw_txns), account.currency)

    # Wrap writes and categorisation in a savepoint so any mid-sync error rolls back
    # only this account's changes without aborting the caller's transaction or
    # committing half-processed rows.
    async with db.begin_nested():
        incoming, imports = await separate_imports(db, account, incoming)
        stored = await find_stored(db, account, incoming)
        plan = make_plan(incoming, stored, downloaded_at)
        if plan.updates:
            # A correction locks a movement and then others. Taking turns with them, no
            # one waits for the other forever.
            await lock_corrections(db, account.user_id)
            # Also those that were not chosen: which one it is depends on all of them.
            rows = [*plan.considered, *(row for row, _ in plan.updates)]
            await _lock_rows(db, account, {row.id for row in rows})
            stored = await find_stored(db, account, incoming)
            plan = make_plan(incoming, stored, downloaded_at)
        imports.hold_back(plan, downloaded_at)

        new_txns = [new_transaction(account, each) for each in plan.inserts]
        await _write_batch(db, account, plan.updates, new_txns)
        db.add_all(_hold(account, imports))

    result = count_result(plan, imports)
    logger.info(
        "Synced transactions account=%s new=%d updated=%d incomplete=%d conflicts=%d "
        "total=%d",
        opaque_ref(account.id),
        result.inserted,
        result.updated,
        result.incomplete,
        result.conflicts,
        len(raw_txns),
    )
    return result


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
    category_id: str | None = None,  # UUID string, "uncategorized" or "transfers"
    counts_as: CountsAs | None = None,
    merchant_of: uuid.UUID | None = None,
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
    if merchant_of is not None:
        # Without a merchant, or if it is of another user, there is nothing to show.
        named = aliased(Transaction)
        filters.append(
            Transaction.merchant_key
            == select(named.merchant_key)
            .where(named.id == merchant_of, named.user_id == uid)
            .scalar_subquery()
        )
    if category_id == "transfers":
        filters.append(is_transfer())
    elif category_id == "uncategorized" and merchant_of is not None:
        filters.extend(waiting_for_confirmation())

    classify_category = (
        category_id is not None
        and category_id != "transfers"
        and not (category_id == "uncategorized" and merchant_of is not None)
    )
    if classify_category or counts_as is not None:
        # As in the reports, which link here: what does not count is in no category,
        # a refund is in the one of its charge, and counts_as keeps only what adds
        # up in the figure that was clicked.
        counted = classify(uid, *filters)
        effective = counted.c.category_id
        classified: list[ColumnElement[bool]] = []
        if classify_category:
            classified.append(
                counted.c.kind.not_in(("transfer", "returned", "cancelled"))
            )
            classified.append(
                and_(effective.is_(None), ~counted.c.is_unassigned)
                if category_id == "uncategorized"
                else effective == uuid.UUID(str(category_id))
            )
        if counts_as == "expense":
            classified.append(counted.c.kind.in_(("expense", "refund")))
        elif counts_as == "income":
            classified.append(counted.c.kind == "income")
        elif counts_as == "unassigned_refund":
            classified.append(and_(counted.c.kind == "refund", counted.c.is_unassigned))
        filters.append(Transaction.id.in_(select(counted.c.id).where(*classified)))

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

    # Data query — join BankAccount + BankConnection + Category + optional Recurring
    offset = (page - 1) * page_size
    stmt = (
        select(
            Transaction,
            BankAccount.iban,
            AMOUNT_EUR,
            Category,
            SuggestedCategory,
            RecurringCharge.id,
            RecurringCharge.display_name,
            RecurringCharge.status,
        )
        .join(BankAccount, Transaction.account_id == BankAccount.id)
        .join(BankConnection, BankAccount.connection_id == BankConnection.id)
        .outerjoin(Category, Transaction.category_id == Category.id)
        .outerjoin(
            SuggestedCategory,
            Transaction.suggested_category_id == SuggestedCategory.id,
        )
        .outerjoin(
            RecurringOccurrence,
            and_(
                RecurringOccurrence.transaction_id == Transaction.id,
                RecurringOccurrence.user_id == Transaction.user_id,
            ),
        )
        .outerjoin(
            RecurringCharge,
            and_(
                RecurringOccurrence.charge_id == RecurringCharge.id,
                RecurringCharge.status != "rejected",
            ),
        )
        .where(*filters, disconnected_filter)
        .order_by(
            # Put the announced movement on page 1; ties follow the shared list order
            # so that no movement shows on two pages or on none.
            *(
                (case((Transaction.id == merchant_of, 0), else_=1), *MOVEMENT_ORDER)
                if merchant_of is not None
                else MOVEMENT_ORDER
            ),
        )
        .offset(offset)
        .limit(page_size)
    )
    rows = (await db.execute(stmt)).all()
    ids = [txn.id for txn, *_ in rows]
    transfers = await load_transfers(db, uid, ids)
    standings = await load_standings(db, uid, ids)

    items: list[TransactionResponse] = []
    for (
        txn,
        iban,
        amount_eur,
        category_obj,
        suggested_category_obj,
        *recurring_link,
    ) in rows:
        items.append(
            _transaction_response(
                txn,
                iban=iban,
                amount_eur=amount_eur,
                category=category_obj,
                suggested_category=suggested_category_obj,
                transfer=transfers.get(txn.id),
                recurring_link=recurring_link,
                standing=standings.get(txn.id),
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
    """Assign or clear the category for a single transaction, and no other.

    Unlike a correction, it teaches nothing about the merchant. Validates that the
    requested category exists and belongs to the user or is a system category
    (user_id IS NULL).
    """
    # Fetch the transaction owned by this user
    txn_stmt = (
        select(Transaction)
        .where(Transaction.id == transaction_id, Transaction.user_id == user_id)
        # The background task must not write at the same time
        .with_for_update(key_share=True)
    )
    txn = (await db.execute(txn_stmt)).scalar_one_or_none()
    if txn is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Transaction not found",
        )

    correction = CategoryCorrection(
        user_id=user_id,
        transaction_id=txn.id,
        original_description=txn.description or "",
        merchant_key=read_merchant(txn).key or None,
        amount=txn.amount,
        predicted_category_id=txn.category_id or txn.suggested_category_id,
        previous_method=txn.categorization_method,
        corrected_category_id=data.category_id,
        is_one_off=True,
    )
    if data.category_id is not None:
        category = await find_category(
            db, user_id, data.category_id, current_id=txn.category_id
        )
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
    # Clearing it is also a decision, which nothing automatic can change.
    txn.is_manually_corrected = True
    db.add(correction)
    txn.suggested_category_id = None
    txn.suggested_confidence_score = None
    txn.suggested_categorization_method = None

    await match_refunds(db, user_id)

    extra_stmt = (
        select(
            BankAccount.iban,
            AMOUNT_EUR,
            RecurringCharge.id,
            RecurringCharge.display_name,
            RecurringCharge.status,
        )
        .join(Transaction, Transaction.account_id == BankAccount.id)
        .outerjoin(
            RecurringOccurrence,
            and_(
                RecurringOccurrence.transaction_id == Transaction.id,
                RecurringOccurrence.user_id == Transaction.user_id,
            ),
        )
        .outerjoin(
            RecurringCharge,
            and_(
                RecurringOccurrence.charge_id == RecurringCharge.id,
                RecurringCharge.status != "rejected",
            ),
        )
        .where(Transaction.id == txn.id)
    )
    iban, amount_eur, *recurring_link = (await db.execute(extra_stmt)).one()

    transfers = await load_transfers(db, user_id, [txn.id])
    standings = await load_standings(db, user_id, [txn.id])

    return _transaction_response(
        txn,
        iban,
        amount_eur,
        category,
        transfer=transfers.get(txn.id),
        recurring_link=recurring_link,
        standing=standings.get(txn.id),
    )
