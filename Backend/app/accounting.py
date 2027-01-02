"""What each movement counts as. The only place that decides it.

Reports, their CSV, the budgets and the list of movements read it from here, so that
they all say the same.
"""

import uuid
from typing import Literal

from sqlalchemy import (
    ColumnElement,
    Subquery,
    and_,
    case,
    exists,
    func,
    literal,
    or_,
    select,
)
from sqlalchemy.orm import aliased

from app.banking.models import BankAccount, BankConnection
from app.categories.models import Category, is_refunds, is_special
from app.exchange_rates.service import converted
from app.refunds.matching import OPEN
from app.refunds.models import Refund
from app.transactions.models import Transaction
from app.transfers.service import is_transfer

Kind = Literal[
    "cancelled",  # The bank did not carry it out
    "nothing",  # Its amount is zero
    "transfer",
    "returned",  # A bill that was sent back, or the money that came back from it
    "investment",
    "refund",  # Taken off the expenses of its category
    "income",
    "expense",
]

# What the category of an income says about being a refund. With one of ``OPEN``, the
# links decide. Here and where they are made it has to be the same.
CATEGORY_KIND = case(
    (Category.id.is_(None), "none"),
    (is_refunds(), "refunds"),
    (Category.type == "expense", "expense"),
    else_="other_income",
)


def is_cancelled() -> ColumnElement[bool]:
    """SQL expression that says whether the bank did not carry out a Transaction."""
    # Old rows may have it written in another way.
    return func.upper(func.trim(Transaction.status)).in_(("RJCT", "CNCL"))


def is_returned() -> ColumnElement[bool]:
    """SQL expression for a returned bill or the money that came back from it."""
    return or_(
        *(
            exists()
            .where(half == Transaction.id, Refund.status == "returned")
            .correlate(Transaction)
            for half in (Refund.charge_id, Refund.refund_id)
        )
    )


def classify(user_id: uuid.UUID, *conditions: ColumnElement[bool]) -> Subquery:
    """The movements of the connected banks that meet the conditions, with their kind.

    One row for each: ``id``, ``account_id``, ``date``, ``amount``, ``euros`` (NULL
    without an exchange rate) and

    - ``kind``.
    - ``category_id``: where it counts. What comes back is in the category of its
      charge, read now, so that it follows the corrections of the user.
    - ``is_unassigned``: a refund that nobody knows what it gives back. It is not the
      same as giving back a charge without a category.
    - ``is_pending``: the bank has not confirmed it yet.
    - ``gives_back``: it is a refund by its link, or because the user said so without
      choosing a category. If not, a refund is one for its own category.
    - ``link`` and ``charge_id``: those of its row in ``refunds``, if it has one.
    """
    amount = Transaction.amount
    # Old rows may have it written in another way.
    state = func.upper(func.trim(Transaction.status))
    charge, charge_category = aliased(Transaction), aliased(Category)
    returned = aliased(Refund)

    by_user = and_(
        is_refunds(),
        or_(
            Transaction.is_manually_corrected,
            func.coalesce(Transaction.categorization_method, "") == "merchant_map",
        ),
    )
    link = func.coalesce(Refund.status, "")
    gives_back = and_(
        amount > 0,
        or_(
            link == "returned",  # Whatever its category is
            and_(CATEGORY_KIND.in_(OPEN), link == "refund"),
            and_(by_user, link != "rejected"),
        ),
    )
    is_returned = or_(
        link == "returned",
        select(literal(1))
        .where(returned.charge_id == Transaction.id, returned.status == "returned")
        .correlate(Transaction)
        .exists(),
    )
    is_investment = case((gives_back, is_special(charge_category)), else_=is_special())
    # The first one that is true.
    kinds: list[tuple[ColumnElement[bool], Kind]] = [
        (is_cancelled(), "cancelled"),
        (amount == 0, "nothing"),
        (is_transfer(), "transfer"),
        (is_returned, "returned"),
        (is_investment, "investment"),
        # What the user rejected is an income, also in the category of an expense.
        (
            and_(amount > 0, Category.type == "expense", link != "rejected"),
            "refund",
        ),
        (gives_back, "refund"),
        (amount > 0, "income"),
    ]
    otherwise: Kind = "expense"
    kind = case(
        *((condition, literal(name)) for condition, name in kinds),
        else_=literal(otherwise),
    )
    counted = (
        select(
            Transaction.id,
            Transaction.account_id,
            Transaction.date,
            amount,
            Transaction.currency,
            converted(amount, Transaction.currency, Transaction.date).label("euros"),
            Transaction.category_id.label("own_category_id"),
            charge.category_id.label("charge_category_id"),
            gives_back.label("gives_back"),
            Refund.charge_id,
            Refund.status.label("link"),
            kind.label("kind"),
            (state != "BOOK").label("is_pending"),
        )
        .join(BankAccount, Transaction.account_id == BankAccount.id)
        .join(BankConnection, BankAccount.connection_id == BankConnection.id)
        .outerjoin(Category, Transaction.category_id == Category.id)
        .outerjoin(Refund, Refund.refund_id == Transaction.id)
        .outerjoin(charge, charge.id == Refund.charge_id)
        .outerjoin(charge_category, charge_category.id == charge.category_id)
        .where(
            Transaction.user_id == user_id,
            BankConnection.status != "disconnected",
            *conditions,
        )
        .subquery("counted")
    )
    follows_charge = and_(
        counted.c.gives_back,
        counted.c.kind.in_(("refund", "returned", "investment")),
    )
    return select(
        counted.c.id,
        counted.c.account_id,
        counted.c.date,
        counted.c.amount,
        counted.c.currency,
        counted.c.euros,
        counted.c.kind,
        case(
            (follows_charge, counted.c.charge_category_id),
            else_=counted.c.own_category_id,
        ).label("category_id"),
        and_(
            counted.c.kind == "refund",
            counted.c.gives_back,
            counted.c.charge_id.is_(None),
        ).label("is_unassigned"),
        counted.c.is_pending,
        counted.c.gives_back,
        counted.c.link,
        counted.c.charge_id,
    ).subquery("accounted")
