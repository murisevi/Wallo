"""Recurring charges service — detection orchestration + CRUD operations."""

from __future__ import annotations

import asyncio
import logging
import uuid
from collections.abc import Collection, Sequence
from datetime import date
from decimal import Decimal

from fastapi import HTTPException, status
from sqlalchemy import func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.banking.models import BankAccount, BankConnection
from app.categories.models import Category
from app.categories.text_cleaner import clean_bank_description, extract_merchant_key
from app.core.logging_utils import opaque_ref
from app.recurring_charges.detector import DetectedCharge, detect_recurring
from app.recurring_charges.models import RecurringCharge
from app.recurring_charges.schemas import RecurringChargeResponse
from app.transactions.models import Transaction
from app.transfers.service import is_transfer

logger = logging.getLogger(__name__)

# Paid only from banks that the user disconnected. It is not shown, but it keeps what
# the user decided about it, and comes back with the bank.
SUSPENDED = "suspended"

# What tells who was paid
_MOVEMENT_TEXT = func.coalesce(
    func.nullif(Transaction.creditor_name, ""), Transaction.description
)

# ---------------------------------------------------------------------------
# Detection
# ---------------------------------------------------------------------------


def _compute_status(
    occurrence_count: int,
    is_subscription: bool,
    user_confirmed: bool,
) -> str:
    """Derive status from occurrence data. Never downgrades a user-confirmed charge."""
    if user_confirmed:
        return "active"
    if occurrence_count >= 4:
        return "active"
    if occurrence_count >= 2 and is_subscription:
        return "active"
    return "suggested"


def _detect(
    rows: list[tuple[str | None, Decimal, str, date, uuid.UUID | None]],
    sub_category_id: uuid.UUID | None,
) -> tuple[list[DetectedCharge], set[str]]:
    """Run the detector on (text, amount, currency, date, category) rows.

    Also returns the merchants of all the rows, regular or not. CPU-bound: call it
    from a worker thread. Descriptions repeat a lot, so each distinct one is cleaned
    once.
    """
    names: dict[str, tuple[str, str]] = {}
    movements = []
    for text, amount, currency, day, category_id in rows:
        raw_text = text or ""
        if raw_text not in names:
            cleaned = clean_bank_description(raw_text)
            names[raw_text] = (extract_merchant_key(cleaned), cleaned.title())
        merchant_key, display_name = names[raw_text]
        if not merchant_key:
            continue
        is_sub = sub_category_id is not None and category_id == sub_category_id
        movements.append(
            (merchant_key, display_name, abs(amount), currency, day, is_sub)
        )
    return detect_recurring(movements), {key for key, _ in names.values() if key}


def _merchant_keys(texts: Sequence[str | None]) -> set[str]:
    """CPU-bound: call it from a worker thread."""
    keys = (extract_merchant_key(clean_bank_description(t or "")) for t in texts)
    return {key for key in keys if key}


async def _paid_merchants(
    db: AsyncSession, user_id: uuid.UUID, *, disconnected: bool
) -> set[str]:
    """Merchants paid from the disconnected banks, or from the others."""
    texts = await db.scalars(
        select(_MOVEMENT_TEXT)
        .select_from(Transaction)
        .join(BankAccount, Transaction.account_id == BankAccount.id)
        .join(BankConnection, BankAccount.connection_id == BankConnection.id)
        .where(
            Transaction.user_id == user_id,
            Transaction.credit_debit_indicator == "DBIT",
            Transaction.status == "BOOK",
            Transaction.amount != 0,
            ~is_transfer(),
            BankConnection.status == "disconnected"
            if disconnected
            else BankConnection.status != "disconnected",
        )
        .distinct()
    )
    return await asyncio.to_thread(_merchant_keys, texts.all())


async def _load_charges(db: AsyncSession, user_id: uuid.UUID) -> list[RecurringCharge]:
    """All the charges of the user, also dismissed and suspended."""
    rows = await db.scalars(
        select(RecurringCharge).where(RecurringCharge.user_id == user_id)
    )
    return list(rows.all())


async def _suspend_exclusive(
    db: AsyncSession,
    user_id: uuid.UUID,
    charges: Collection[RecurringCharge],
    active_merchants: set[str],
) -> None:
    """Suspend the charges paid only from disconnected banks, and resume the others.

    A charge that is no longer regular is still paid from an active bank, so it stays,
    and so does one without movements that explain it: that is no proof of anything.
    """
    kept = [charge for charge in charges if charge.status != "rejected"]
    disconnected_merchants: set[str] = set()
    if any(charge.merchant_key not in active_merchants for charge in kept):
        disconnected_merchants = await _paid_merchants(db, user_id, disconnected=True)
    for charge in kept:
        if charge.merchant_key in disconnected_merchants - active_merchants:
            charge.status = SUSPENDED
        elif charge.status == SUSPENDED:
            charge.status = _compute_status(
                charge.occurrence_count,
                is_subscription=False,
                user_confirmed=charge.user_confirmed,
            )


async def detect_and_upsert(db: AsyncSession, user_id: uuid.UUID) -> None:
    """Run detection on all user DBIT transactions and upsert recurring_charges.

    Called once at the end of each banking sync. Skips charges with status=dismissed.
    It never deletes a charge because its pattern is gone.
    """
    # Resolve subscription category id for boost signal
    sub_stmt = select(Category.id).where(
        Category.name == "Suscripciones",
        Category.user_id.is_(None),
        Category.is_custom.is_(False),
    )
    sub_category_id: uuid.UUID | None = (
        await db.execute(sub_stmt)
    ).scalar_one_or_none()

    # All user debit transactions on non-disconnected connections (T3.5)
    rows = (
        await db.execute(
            select(
                _MOVEMENT_TEXT,
                Transaction.amount,
                Transaction.currency,
                Transaction.date,
                Transaction.category_id,
            )
            .join(BankAccount, Transaction.account_id == BankAccount.id)
            .join(BankConnection, BankAccount.connection_id == BankConnection.id)
            .where(
                Transaction.user_id == user_id,
                Transaction.credit_debit_indicator == "DBIT",
                Transaction.status == "BOOK",
                Transaction.amount != 0,
                ~is_transfer(),
                BankConnection.status != "disconnected",
                or_(
                    Transaction.description.isnot(None),
                    Transaction.creditor_name.isnot(None),
                ),
            )
        )
    ).all()
    detected, active_merchants = await asyncio.to_thread(
        _detect, [tuple(row) for row in rows], sub_category_id
    )

    # Deduplicate by merchant_key while UniqueConstraint(user_id, merchant_key) exists
    best_by_merchant: dict[str, DetectedCharge] = {}
    for charge in detected:
        prev = best_by_merchant.get(charge.merchant_key)
        if prev is None or (charge.last_seen_date, charge.occurrence_count) > (
            prev.last_seen_date,
            prev.occurrence_count,
        ):
            best_by_merchant[charge.merchant_key] = charge

    existing = {rc.merchant_key: rc for rc in await _load_charges(db, user_id)}
    await _suspend_exclusive(db, user_id, existing.values(), active_merchants)

    for charge in best_by_merchant.values():
        rc = existing.get(charge.merchant_key)

        if rc is not None and rc.status == "rejected":
            continue  # User rejected this — never touch it again

        new_status = _compute_status(
            occurrence_count=charge.occurrence_count,
            is_subscription=charge.is_subscription,
            user_confirmed=rc.user_confirmed if rc else False,
        )

        if rc is None:
            rc = RecurringCharge(
                user_id=user_id,
                series_key=f"DBIT|{charge.merchant_key}|{charge.periodicity}|legacy",
                merchant_key=charge.merchant_key,
                display_name=charge.display_name,
                amount=charge.amount,
                amount_min=charge.amount,
                amount_max=charge.amount,
                currency=charge.currency,
                periodicity=charge.periodicity,
                anchor_value=charge.last_seen_date.day,
                status=new_status,
                occurrence_count=charge.occurrence_count,
                first_seen_date=charge.last_seen_date,
                next_predicted_date=charge.next_predicted_date,
                last_seen_date=charge.last_seen_date,
            )
            db.add(rc)
        else:
            rc.occurrence_count = charge.occurrence_count
            rc.next_predicted_date = charge.next_predicted_date
            rc.last_seen_date = charge.last_seen_date
            rc.amount = charge.amount
            rc.currency = charge.currency
            rc.display_name = charge.display_name
            rc.periodicity = charge.periodicity

            if not rc.user_confirmed:
                rc.status = new_status

            # Installment progress: sync paid count from total occurrences seen
            if rc.is_installment and rc.installment_total is not None:
                rc.installment_paid = charge.occurrence_count
                if rc.installment_paid >= rc.installment_total:
                    await db.delete(rc)
                    continue

    await db.flush()


async def _suspend_without_detecting(db: AsyncSession, user_id: uuid.UUID) -> None:
    active_merchants = await _paid_merchants(db, user_id, disconnected=False)
    charges = await _load_charges(db, user_id)
    await _suspend_exclusive(db, user_id, charges, active_merchants)
    await db.flush()


async def _suspend_all(db: AsyncSession, user_id: uuid.UUID) -> None:
    await db.execute(
        update(RecurringCharge)
        .where(
            RecurringCharge.user_id == user_id,
            RecurringCharge.status.in_(("suggested", "active", "overdue")),
        )
        .values(status=SUSPENDED)
    )


async def reconcile_after_disconnect(db: AsyncSession, user_id: uuid.UUID) -> None:
    """Stop showing the charges of a bank that was just disconnected. Never raises.

    A failure must neither prevent the disconnection nor leave those charges on
    screen, so there are simpler ways to fall back on. The last one also hides the
    charges of the other banks, until the next detection resumes them.
    """
    for step in (detect_and_upsert, _suspend_without_detecting, _suspend_all):
        try:
            async with db.begin_nested():
                await step(db, user_id)
            return
        except Exception as exc:
            logger.warning(
                "recurring_reconcile_failed user=%s step=%s code=%s",
                opaque_ref(user_id),
                getattr(step, "__name__", "detect"),
                type(exc).__name__,
            )


# ---------------------------------------------------------------------------
# Queries
# ---------------------------------------------------------------------------


def _max_overdue_days(periodicity: str, charge_status: str) -> int:
    """Maximum days past next_predicted_date before a charge is treated as expired."""
    if periodicity == "WEEKLY":
        return 12
    if periodicity == "ANNUAL":
        return 45
    return 18 if charge_status == "suggested" else 35


async def get_upcoming(
    db: AsyncSession, user_id: uuid.UUID, *, as_of: date | None = None
) -> list[RecurringChargeResponse]:
    """Return active (suggested, active, overdue) non-expired charges by date."""
    today = as_of or date.today()
    stmt = (
        select(RecurringCharge)
        .where(
            RecurringCharge.user_id == user_id,
            RecurringCharge.status.in_(["suggested", "active", "overdue"]),
        )
        .order_by(RecurringCharge.next_predicted_date.asc())
    )
    charges = (await db.execute(stmt)).scalars().all()
    visible = [
        rc
        for rc in charges
        if (today - rc.next_predicted_date).days
        <= _max_overdue_days(rc.periodicity, rc.status)
    ]
    return [RecurringChargeResponse.model_validate(rc) for rc in visible]


async def get_by_id(
    db: AsyncSession, user_id: uuid.UUID, charge_id: uuid.UUID
) -> RecurringCharge | None:
    """Fetch a single charge owned by user_id, or None."""
    stmt = select(RecurringCharge).where(
        RecurringCharge.id == charge_id,
        RecurringCharge.user_id == user_id,
    )
    return (await db.execute(stmt)).scalar_one_or_none()


def _require_charge(rc: RecurringCharge | None) -> RecurringCharge:
    if rc is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Recurring charge not found",
        )
    return rc


# ---------------------------------------------------------------------------
# Mutations
# ---------------------------------------------------------------------------


async def confirm(
    db: AsyncSession, user_id: uuid.UUID, charge_id: uuid.UUID
) -> RecurringChargeResponse:
    """User manually confirms a suggested charge."""
    rc = _require_charge(await get_by_id(db, user_id, charge_id))
    rc.user_confirmed = True
    if rc.status != SUSPENDED:  # Or it would be back without its bank
        rc.status = "active"
    await db.flush()
    return RecurringChargeResponse.model_validate(rc)


async def dismiss(db: AsyncSession, user_id: uuid.UUID, charge_id: uuid.UUID) -> bool:
    """User rejects/dismisses a charge. Detection will skip it."""
    rc = await get_by_id(db, user_id, charge_id)
    if rc is None:
        return False
    rc.status = "rejected"
    await db.flush()
    return True


async def set_installment(
    db: AsyncSession, user_id: uuid.UUID, charge_id: uuid.UUID, total: int
) -> RecurringChargeResponse:
    """Mark a charge as a fixed-term installment plan."""
    rc = _require_charge(await get_by_id(db, user_id, charge_id))
    rc.is_installment = True
    rc.installment_total = total
    # Seed installment_paid from how many we've already seen
    rc.installment_paid = rc.occurrence_count
    await db.flush()
    return RecurringChargeResponse.model_validate(rc)


async def delete(db: AsyncSession, user_id: uuid.UUID, charge_id: uuid.UUID) -> bool:
    """User denies a charge — permanently remove the row."""
    rc = await get_by_id(db, user_id, charge_id)
    if rc is None:
        return False
    await db.delete(rc)
    await db.flush()
    return True
