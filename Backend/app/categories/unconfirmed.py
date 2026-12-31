"""The shops that only the user can tell what they sell."""

from __future__ import annotations

import string
import uuid
from datetime import datetime, timedelta, timezone

from sqlalchemy import ColumnElement, and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.accounting import is_cancelled, is_returned
from app.banking.models import BankAccount, BankConnection
from app.categories.models import Category, LearnedCategory, Merchant
from app.categories.schemas import CategoryResponse, UnconfirmedMerchant
from app.categories.service import read_merchant, scope_of
from app.transactions.models import Transaction
from app.transfers.service import is_transfer

_LIMIT = 100
# A new shop usually gets its category in a few minutes, without asking the user.
_WAIT_FOR_PROFILE = timedelta(days=1)

# Same tie-break as the transaction list: latest date, then latest creation, then id.
MOVEMENT_ORDER = (
    Transaction.date.desc(),
    Transaction.created_at.desc(),
    Transaction.id,
)


def waiting_for_confirmation() -> tuple[ColumnElement[bool], ...]:
    """Movements of a shop waiting to be confirmed.

    Excludes manual gaps, transfers, cancelled movements and returned bills.
    """
    return (
        Transaction.category_id.is_(None),
        Transaction.is_manually_corrected.is_(False),
        ~is_transfer(),
        ~is_cancelled(),
        ~is_returned(),
    )


async def list_unconfirmed(
    db: AsyncSession, user_id: uuid.UUID
) -> list[UnconfirmedMerchant]:
    """Shops without a category in the connected accounts, the most repeated first.

    In those that sell a bit of everything, each purchase is decided on its own: see
    ``correction_scope``.
    """
    waits_since = datetime.now(timezone.utc) - _WAIT_FOR_PROFILE
    gaps = (
        select(
            Transaction.id,
            func.count().over(partition_by=Transaction.merchant_key).label("total"),
            func.row_number()
            .over(
                partition_by=Transaction.merchant_key,
                order_by=MOVEMENT_ORDER,
            )
            .label("position"),
        )
        .join(BankAccount, BankAccount.id == Transaction.account_id)
        .join(BankConnection, BankConnection.id == BankAccount.connection_id)
        .outerjoin(Merchant, Merchant.key == Transaction.merchant_key)
        .outerjoin(
            LearnedCategory,
            and_(
                LearnedCategory.user_id == user_id,
                LearnedCategory.merchant_key == Transaction.merchant_key,
                LearnedCategory.is_income.is_(False),
            ),
        )
        .where(
            Transaction.user_id == user_id,
            Transaction.merchant_key.is_not(None),
            *waiting_for_confirmation(),
            BankConnection.status != "disconnected",
            # The user gave it several categories, so one would not settle the rest.
            func.coalesce(LearnedCategory.is_ambiguous, False).is_(False),
            or_(
                Merchant.key.is_(None),
                Merchant.status != "pending",
                Merchant.created_at < waits_since,
            ),
        )
        .subquery()
    )
    rows = await db.execute(
        select(Transaction, gaps.c.total, Category)
        .join(gaps, gaps.c.id == Transaction.id)
        .outerjoin(Category, Category.id == Transaction.suggested_category_id)
        .where(gaps.c.position == 1)
        .order_by(gaps.c.total.desc(), Transaction.date.desc(), Transaction.id)
        .limit(_LIMIT)
    )
    return [
        UnconfirmedMerchant(
            transaction_id=transaction.id,
            date=transaction.date,
            amount=transaction.amount,
            currency=transaction.currency,
            name=string.capwords(merchant.name),
            movements=total,
            correction_scope=scope_of(merchant),
            suggested_category=(
                CategoryResponse.model_validate(suggested) if suggested else None
            ),
        )
        for transaction, total, suggested in rows
        for merchant in [read_merchant(transaction)]
    ]
