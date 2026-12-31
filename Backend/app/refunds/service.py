"""Refunds domain service — links each refund with the charge that it gives back."""

import uuid
from collections.abc import Collection
from typing import Any, NamedTuple

from fastapi import HTTPException, status
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.accounting import CATEGORY_KIND, classify
from app.banking.models import BankAccount, BankConnection
from app.categories.models import Category, is_special
from app.categories.schemas import CategoryResponse
from app.refunds.matching import Movement, Result, find_refunds, is_bonus
from app.refunds.models import Refund
from app.refunds.schemas import RefundHalf, RefundResponse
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
        CATEGORY_KIND,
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

    What the user rejected is never touched. Whoever changes the category of a movement
    calls it before the commit: if not, the next sync would change the figures alone.
    Lock the movements first, and with ``key_share``: a sync does it in that order.
    """
    await db.flush()  # The categories that the caller has changed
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


# ── What is shown ─────────────────────────────────────────────────────────────


class Standing(NamedTuple):
    """Why a movement may not count as what it seems."""

    is_cancelled: bool = False
    refund: RefundResponse | None = None


async def load_standings(
    db: AsyncSession, user_id: uuid.UUID, transaction_ids: Collection[uuid.UUID]
) -> dict[uuid.UUID, Standing]:
    """The standing of each movement that has one, in a single query.

    It reads the kind that the figures use, and not only the link: they may differ until
    the next sync.
    """
    if not transaction_ids:
        return {}
    counted = classify(user_id, Transaction.id.in_(transaction_ids))
    # A charge knows about its refund only if it was sent back.
    sent_back, other = aliased(Refund), aliased(Transaction)
    columns: list[Any] = [
        counted.c.id,
        counted.c.kind,
        counted.c.gives_back,
        counted.c.is_unassigned,
        sent_back.refund_id,
        Category,
        Transaction.description,
        Transaction.bank_transaction_code,
        Transaction.merchant_category_code,
        other.id,
        other.amount,
        other.currency,
        other.date,
    ]
    rows = await db.execute(
        select(*columns)
        .select_from(counted)
        .join(Transaction, Transaction.id == counted.c.id)
        .outerjoin(
            sent_back,
            (sent_back.charge_id == counted.c.id) & (sent_back.status == "returned"),
        )
        .outerjoin(
            other,
            other.id == func.coalesce(sent_back.refund_id, counted.c.charge_id),
        )
        .outerjoin(Category, Category.id == counted.c.category_id)
        .where(
            counted.c.kind.in_(("cancelled", "returned", "refund"))
            | (
                counted.c.kind.in_(("income", "investment"))
                & (counted.c.link == "rejected")
            )
        )
    )
    found = {}
    for (
        id_,
        kind,
        gives_back,
        unassigned,
        refund_id,
        category,
        description,
        code,
        mcc,
        *half,
    ) in rows:
        if kind == "cancelled":
            found[id_] = Standing(is_cancelled=True)
            continue
        # In the category of an expense, its charge says nothing about where it counts.
        is_linked = kind == "returned" or (kind == "refund" and gives_back)
        bonus = kind != "returned" and is_bonus(description, code, mcc)
        found[id_] = Standing(
            refund=RefundResponse(
                kind="rejected" if kind in ("income", "investment") else kind,
                refund_id=refund_id or id_,
                can_reject=is_linked,
                category=CategoryResponse.model_validate(category)
                if category and kind == "refund"
                else None,
                is_unassigned=unassigned,
                is_bonus=bonus,
                other=RefundHalf(
                    transaction_id=half[0],
                    amount=half[1],
                    currency=half[2],
                    date=half[3],
                )
                if is_linked and half[0]
                else None,
            )
        )
    return found
