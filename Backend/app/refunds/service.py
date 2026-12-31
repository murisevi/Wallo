"""Refunds domain service — links each refund with the charge that it gives back."""

import uuid
from typing import Any

from fastapi import HTTPException, status
from sqlalchemy import case, delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.banking.models import BankAccount, BankConnection
from app.categories.models import Category, is_refunds, is_special
from app.refunds.matching import Movement, Result, find_refunds
from app.refunds.models import Refund
from app.transactions.models import Transaction
from app.transfers.service import is_transfer, lock_transfers


async def look_for_refunds(db: AsyncSession, user_id: uuid.UUID) -> list[Result]:
    """What the movements say now, without storing it.

    Wallo thinks again about everything. That way the result depends on the movements
    and on what the user rejected, but not on the order they came in.
    """
    rejected = select(Refund.refund_id).where(
        Refund.user_id == user_id, Refund.status == "rejected"
    )
    # In the order of Movement
    columns: list[Any] = [
        Transaction.id,
        Transaction.account_id,
        Transaction.amount,
        Transaction.currency,
        Transaction.date,
        Transaction.value_date,
        Transaction.description,
        Transaction.creditor_name,
        Transaction.debtor_name,
        Transaction.bank_transaction_code,
        Transaction.merchant_category_code,
        Transaction.status,
        Transaction.category_id,
        case(
            (Category.id.is_(None), "none"),
            (is_refunds(), "refunds"),
            (Category.type == "expense", "expense"),
            else_="other_income",
        ),
        is_special(),
    ]
    rows = await db.execute(
        select(*columns)
        .join(BankAccount, Transaction.account_id == BankAccount.id)
        .join(BankConnection, BankAccount.connection_id == BankConnection.id)
        .outerjoin(Category, Transaction.category_id == Category.id)
        .where(
            Transaction.user_id == user_id,
            BankConnection.status != "disconnected",
            ~is_transfer(),
            Transaction.id.not_in(rejected),
        )
    )
    return find_refunds(Movement(*row) for row in rows)


async def match_refunds(db: AsyncSession, user_id: uuid.UUID) -> list[Result]:
    """Link the refunds, and remove the links that no longer hold.

    What the user rejected is never touched.
    """
    await lock_transfers(db, user_id)  # A transfer is not a refund: both change at once
    results = await look_for_refunds(db, user_id)
    wanted = {
        (r.refund.id, r.charge.id if r.charge else None, r.status)
        for r in results
        if r.status
    }
    rows = await db.execute(
        select(Refund.id, Refund.refund_id, Refund.charge_id, Refund.status).where(
            Refund.user_id == user_id, Refund.status != "rejected"
        )
    )
    stored = {(refund, charge, state): id_ for id_, refund, charge, state in rows}
    outdated = [id_ for link, id_ in stored.items() if link not in wanted]
    # First of all, so that their charges are free to go with others.
    if outdated:
        await db.execute(
            delete(Refund).where(Refund.id.in_(outdated), Refund.status != "rejected")
        )
    db.add_all(
        Refund(user_id=user_id, refund_id=refund_id, charge_id=charge_id, status=state)
        for refund_id, charge_id, state in wanted - stored.keys()
    )
    await db.flush()
    return results


# ── By hand ───────────────────────────────────────────────────────────────────


async def reject_refund(
    db: AsyncSession, user_id: uuid.UUID, transaction_id: uuid.UUID
) -> None:
    """Say that it is not a refund. It is an income again, until it is restored."""
    await _lock_income(db, user_id, transaction_id)
    refund = await db.scalar(select(Refund).where(Refund.refund_id == transaction_id))
    if refund is None:
        refund = Refund(user_id=user_id, refund_id=transaction_id)
        db.add(refund)
    refund.status, refund.charge_id = "rejected", None
    await db.flush()
    await match_refunds(db, user_id)  # Its charge may be the one of another refund


async def restore_refund(
    db: AsyncSession, user_id: uuid.UUID, transaction_id: uuid.UUID
) -> None:
    """Take back what ``reject_refund`` did."""
    await _lock_income(db, user_id, transaction_id)
    await db.execute(
        delete(Refund).where(
            Refund.refund_id == transaction_id, Refund.status == "rejected"
        )
    )
    await match_refunds(db, user_id)


async def _lock_income(
    db: AsyncSession, user_id: uuid.UUID, transaction_id: uuid.UUID
) -> None:
    await lock_transfers(db, user_id)
    if not await db.scalar(
        select(Transaction.id).where(
            Transaction.id == transaction_id,
            Transaction.user_id == user_id,
            Transaction.amount > 0,
        )
    ):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Movimiento no encontrado.")
