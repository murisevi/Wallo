"""Transfers domain service — links the two halves of each transfer."""

import uuid
from collections import Counter
from collections.abc import Collection
from datetime import timedelta
from decimal import Decimal
from typing import Any

from fastapi import HTTPException, status
from sqlalchemy import ColumnElement, Select, case, delete, exists, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.auth.models import User
from app.banking.models import BankAccount, BankConnection
from app.exchange_rates.service import converted
from app.transactions.models import Transaction
from app.transfers.matching import CardUse, Movement, Pair, card_use, find_pairs
from app.transfers.models import Transfer
from app.transfers.schemas import TransferHalf, TransferResponse

# To choose the other half by hand: it may come later than Wallo accepts on its own.
_CANDIDATE_DAYS = timedelta(days=31)
_MAX_CANDIDATES = 20


def _in_transfer(*conditions: ColumnElement[bool]) -> ColumnElement[bool]:
    """Whether the Transaction of the query is a half of a transfer like that.

    With EXISTS, because a missing half is NULL and would make NOT IN discard
    every movement.
    """
    return or_(
        *(
            exists().where(half == Transaction.id, *conditions).correlate(Transaction)
            for half in (Transfer.outflow_id, Transfer.inflow_id)
        )
    )


def is_transfer() -> ColumnElement[bool]:
    """SQL expression that says whether a Transaction is half of a transfer.

    Everything that adds up expenses or income leaves out the movements for which it
    is true. Balances do not: they need every movement.
    """
    return _in_transfer(Transfer.status == "active")


async def _lock(db: AsyncSession, user_id: uuid.UUID) -> None:
    """Change the transfers of a user one at a time, until the caller commits.

    Two syncs may overlap, and each one must see what the other linked. It is a weak
    lock on purpose: storing movements already holds a reference to the user, so with
    a stronger one two syncs would wait for each other forever.
    """
    await db.execute(
        select(User.id).where(User.id == user_id).with_for_update(key_share=True)
    )


# ── Matching ──────────────────────────────────────────────────────────────────


async def _find_changes(
    db: AsyncSession, user_id: uuid.UUID
) -> tuple[list[Pair], list[Transfer]]:
    """The transfers to link, and those linked by Wallo that no longer hold.

    Wallo thinks again about everything it linked. That way the result depends on
    the movements and on what the user decided, but not on the order they came in.
    """
    counterparty = case(
        (Transaction.amount < 0, Transaction.creditor_name),
        else_=Transaction.debtor_name,
    )
    rows = await db.execute(
        select(
            BankConnection.status,
            Transaction.id,
            Transaction.account_id,
            BankConnection.bank_name,
            BankAccount.name,
            Transaction.amount,
            Transaction.currency,
            Transaction.date,
            Transaction.value_date,
            Transaction.description,
            counterparty,
            Transaction.bank_transaction_code,
        )
        .join(BankAccount, Transaction.account_id == BankAccount.id)
        .join(BankConnection, BankAccount.connection_id == BankConnection.id)
        .where(Transaction.user_id == user_id, Transaction.status == "BOOK")
    )
    movements: dict[uuid.UUID, Movement] = {}
    connected: dict[uuid.UUID, Movement] = {}
    for connection_status, *columns in rows:
        movement = Movement(*columns)
        movements[movement.id] = movement
        if connection_status != "disconnected":
            connected[movement.id] = movement

    linked: dict[tuple[uuid.UUID, uuid.UUID], Transfer] = {}
    card_uses: Counter[CardUse] = Counter()
    decided: set[uuid.UUID | None] = set()
    for transfer in await db.scalars(
        select(Transfer).where(Transfer.user_id == user_id)
    ):
        outflow_id, inflow_id = transfer.outflow_id, transfer.inflow_id
        if (
            transfer.status == "active"
            and transfer.reason != "manual"
            and outflow_id in connected
            and inflow_id in connected
        ):
            linked[outflow_id, inflow_id] = transfer
            continue
        # A movement of a rejected one is left alone: the user has already decided.
        decided |= {outflow_id, inflow_id}
        if outflow_id in movements and inflow_id in movements:
            use = card_use(movements[outflow_id], movements[inflow_id])
            if use:
                card_uses[use] += 1 if transfer.status == "active" else -1

    pairs = find_pairs(
        (movement for id_, movement in connected.items() if id_ not in decided),
        card_uses,
    )
    new = [
        pair
        for pair in pairs
        if linked.pop((pair.outflow.id, pair.inflow.id), None) is None
    ]
    return new, list(linked.values())


async def find_transfers(db: AsyncSession, user_id: uuid.UUID) -> list[Pair]:
    """Return the transfers that are not linked yet, without storing them."""
    pairs, _ = await _find_changes(db, user_id)
    return pairs


async def match_transfers(db: AsyncSession, user_id: uuid.UUID) -> list[Pair]:
    """Link the transfers that are not linked yet and return them."""
    await _lock(db, user_id)
    pairs, outdated = await _find_changes(db, user_id)
    # First of all, so that their movements are free to go with others.
    await db.execute(
        delete(Transfer).where(Transfer.id.in_([transfer.id for transfer in outdated]))
    )
    db.add_all(
        Transfer(
            user_id=user_id,
            outflow_id=pair.outflow.id,
            inflow_id=pair.inflow.id,
            reason=pair.reason,
        )
        for pair in pairs
    )
    await db.flush()
    return pairs


async def delete_automatic_transfers(db: AsyncSession) -> int:
    """Remove what Wallo linked, for every user, and return how many there were.

    What the user linked or rejected stays.
    """
    deleted = await db.scalars(
        delete(Transfer)
        .where(Transfer.status == "active", Transfer.reason != "manual")
        .returning(Transfer.id)
    )
    return len(deleted.all())


# ── By hand ───────────────────────────────────────────────────────────────────


async def link_transfer(
    db: AsyncSession,
    user_id: uuid.UUID,
    transaction_id: uuid.UUID,
    other_id: uuid.UUID | None,
) -> TransferResponse:
    """Link what the user says is a transfer, whatever the amounts are."""
    await _lock(db, user_id)
    ids = {transaction_id} if other_id is None else {transaction_id, other_id}
    rows = await db.execute(
        select(Transaction.id, Transaction.account_id, Transaction.amount).where(
            Transaction.id.in_(ids), Transaction.user_id == user_id
        )
    )
    halves = rows.all()
    if len(halves) != len(ids):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Movimiento no encontrado.")
    outflows = [id_ for id_, _, amount in halves if amount < 0]
    inflows = [id_ for id_, _, amount in halves if amount > 0]
    expected = 1 if other_id is None else 2
    if len(outflows) > 1 or len(inflows) > 1 or len(outflows + inflows) != expected:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            "Un traspaso tiene una salida y una entrada.",
        )
    if len({account_id for _, account_id, _ in halves}) != expected:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            "Los dos movimientos son de la misma cuenta.",
        )
    # The indexes do not stop a movement from being each half of a different one.
    if await db.scalar(
        select(Transfer.id)
        .where(Transfer.status == "active", _has_any_of(ids))
        .limit(1)
    ):
        raise HTTPException(
            status.HTTP_409_CONFLICT, "Ese movimiento ya está en un traspaso."
        )

    outflow_id, inflow_id = next(iter(outflows), None), next(iter(inflows), None)
    # Linking what had been rejected takes the rejection back.
    transfer = await db.scalar(
        select(Transfer)
        .where(
            Transfer.user_id == user_id,
            Transfer.outflow_id.is_not_distinct_from(outflow_id),
            Transfer.inflow_id.is_not_distinct_from(inflow_id),
        )
        .limit(1)
    )
    if transfer is None:
        transfer = Transfer(user_id=user_id, outflow_id=outflow_id, inflow_id=inflow_id)
        db.add(transfer)
    transfer.status, transfer.reason = "active", "manual"
    await db.flush()
    return (await load_transfers(db, user_id, [transaction_id]))[transaction_id]


async def reject_transfer(
    db: AsyncSession, user_id: uuid.UUID, transfer_id: uuid.UUID
) -> None:
    """Undo a transfer. Its movements count again and are not linked on their own."""
    await _lock(db, user_id)
    transfer = await db.scalar(
        select(Transfer).where(Transfer.id == transfer_id, Transfer.user_id == user_id)
    )
    if transfer is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Traspaso no encontrado.")
    transfer.status = "rejected"
    await db.flush()


async def find_candidates(
    db: AsyncSession, user_id: uuid.UUID, transaction_id: uuid.UUID
) -> list[TransferHalf]:
    """Movements that may be the other half of one, the most likely first.

    Those of the same amount go before the rest, which are sorted by their value.
    """
    in_euros = converted(Transaction.amount, Transaction.currency, Transaction.date)
    row = (
        await db.execute(
            select(Transaction, in_euros).where(
                Transaction.id == transaction_id, Transaction.user_id == user_id
            )
        )
    ).one_or_none()
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Movimiento no encontrado.")
    movement, value = row

    rows = await db.execute(
        _select_halves(in_euros).where(
            Transaction.user_id == user_id,
            Transaction.amount < 0 if movement.amount > 0 else Transaction.amount > 0,
            Transaction.account_id != movement.account_id,
            Transaction.date >= movement.date - _CANDIDATE_DAYS,
            Transaction.date <= movement.date + _CANDIDATE_DAYS,
            BankConnection.status != "disconnected",
            ~is_transfer(),
        )
    )

    def order(half: TransferHalf, half_value: Decimal | None) -> tuple[Any, ...]:
        days = abs((half.date - movement.date).days)
        if (half.currency, half.amount) == (movement.currency, -movement.amount):
            return 0, 0, days
        if value is None or half_value is None:
            return 2, 0, days
        return 1, abs(value + half_value), days

    found = [
        (order(half, half_value), half)
        for *columns, half_value in rows
        if (half := _half(columns))
    ]
    found.sort(key=lambda item: (item[0], item[1].transaction_id))
    return [half for _, half in found[:_MAX_CANDIDATES]]


# ── What is shown ─────────────────────────────────────────────────────────────


def _has_any_of(transaction_ids: Collection[uuid.UUID]) -> ColumnElement[bool]:
    return or_(
        Transfer.outflow_id.in_(transaction_ids),
        Transfer.inflow_id.in_(transaction_ids),
    )


def _half_columns(
    movement: type[Transaction], connection: type[BankConnection]
) -> list[Any]:
    """The columns that ``_half`` reads, in its order."""
    text = func.coalesce(
        func.nullif(movement.description, ""),
        func.nullif(movement.creditor_name, ""),
        movement.debtor_name,
    )
    return [
        movement.id,
        connection.bank_name,
        movement.currency,
        movement.amount,
        movement.date,
        text,
    ]


def _half(columns: Collection[Any]) -> TransferHalf | None:
    id_, bank_name, currency, amount, day, description = columns
    if id_ is None:
        return None
    return TransferHalf(
        transaction_id=id_,
        bank_name=bank_name,
        currency=currency,
        amount=amount,
        date=day,
        description=description,
    )


def _select_halves(*extra: ColumnElement[Any]) -> Select[Any]:
    return (
        select(*_half_columns(Transaction, BankConnection), *extra)
        .join(BankAccount, Transaction.account_id == BankAccount.id)
        .join(BankConnection, BankAccount.connection_id == BankConnection.id)
    )


async def load_transfers(
    db: AsyncSession, user_id: uuid.UUID, transaction_ids: Collection[uuid.UUID]
) -> dict[uuid.UUID, TransferResponse]:
    """The transfer of each movement that has one, in a single query.

    If it was rejected several times, the last one, unless it is now in another.
    """
    if not transaction_ids:
        return {}
    columns: list[Any] = []
    joins = []
    for half_id in (Transfer.outflow_id, Transfer.inflow_id):
        movement, account = aliased(Transaction), aliased(BankAccount)
        connection = aliased(BankConnection)
        columns += _half_columns(movement, connection)
        joins += [
            (movement, movement.id == half_id),
            (account, account.id == movement.account_id),
            (connection, connection.id == account.connection_id),
        ]
    query = select(Transfer.id, Transfer.status, Transfer.reason, *columns)
    for target, condition in joins:
        query = query.outerjoin(target, condition)
    rows = await db.execute(
        query.where(Transfer.user_id == user_id, _has_any_of(transaction_ids)).order_by(
            Transfer.status == "active", Transfer.updated_at
        )
    )

    found = {}
    middle = len(columns) // 2
    for id_, state, reason, *halves in rows:
        transfer = TransferResponse(
            id=id_,
            status=state,
            reason=reason,
            outflow=_half(halves[:middle]),
            inflow=_half(halves[middle:]),
        )
        for half in (transfer.outflow, transfer.inflow):
            if half is not None:
                found[half.transaction_id] = transfer
    return found
