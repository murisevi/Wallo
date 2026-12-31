"""What each movement counts as. The only place that decides it.

Reports, their CSV and the budgets read it from here, so that they give the same figure.
"""

import uuid
from typing import Literal

from sqlalchemy import ColumnElement, Subquery, case, literal, select

from app.banking.models import BankAccount, BankConnection
from app.categories.models import Category, is_special
from app.exchange_rates.service import converted
from app.transactions.models import Transaction
from app.transfers.service import is_transfer

Kind = Literal[
    "nothing",  # Its amount is zero
    "transfer",
    "investment",
    "income",
    "expense",
]


def classify(user_id: uuid.UUID, *conditions: ColumnElement[bool]) -> Subquery:
    """The movements of the connected banks that meet the conditions, with their kind.

    One row for each: ``id``, ``account_id``, ``date``, ``amount``, ``euros`` (NULL
    without an exchange rate), ``category_id`` and ``kind``.
    """
    amount = Transaction.amount
    # The first one that is true.
    kinds: list[tuple[ColumnElement[bool], Kind]] = [
        (amount == 0, "nothing"),
        (is_transfer(), "transfer"),
        (is_special(), "investment"),
        (amount > 0, "income"),
    ]
    otherwise: Kind = "expense"
    return (
        select(
            Transaction.id,
            Transaction.account_id,
            Transaction.date,
            amount,
            converted(amount, Transaction.currency, Transaction.date).label("euros"),
            Transaction.category_id,
            case(
                *((condition, literal(kind)) for condition, kind in kinds),
                else_=literal(otherwise),
            ).label("kind"),
        )
        .join(BankAccount, Transaction.account_id == BankAccount.id)
        .join(BankConnection, BankAccount.connection_id == BankConnection.id)
        .outerjoin(Category, Transaction.category_id == Category.id)
        .where(
            Transaction.user_id == user_id,
            BankConnection.status != "disconnected",
            *conditions,
        )
        .subquery("accounted")
    )
