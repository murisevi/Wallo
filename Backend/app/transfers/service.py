"""Transfers domain service — links the two halves of each transfer."""

import uuid

from sqlalchemy import ColumnElement, case, delete, exists, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.banking.models import BankAccount, BankConnection
from app.transactions.models import Transaction
from app.transfers.matching import Movement, Pair, find_pairs
from app.transfers.models import Transfer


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


async def find_transfers(db: AsyncSession, user_id: uuid.UUID) -> list[Pair]:
    """Return the transfers that are not linked yet, without storing them.

    A movement of a rejected one is left alone: the user has already decided.
    """
    counterparty = case(
        (Transaction.amount < 0, Transaction.creditor_name),
        else_=Transaction.debtor_name,
    )
    rows = await db.execute(
        select(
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
        )
        .join(BankAccount, Transaction.account_id == BankAccount.id)
        .join(BankConnection, BankAccount.connection_id == BankConnection.id)
        .where(
            Transaction.user_id == user_id,
            Transaction.status == "BOOK",
            BankConnection.status != "disconnected",
            ~_in_transfer(),
        )
    )
    return find_pairs(Movement(*row) for row in rows)


async def match_transfers(db: AsyncSession, user_id: uuid.UUID) -> list[Pair]:
    """Link the transfers that are not linked yet and return them."""
    pairs = await find_transfers(db, user_id)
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
