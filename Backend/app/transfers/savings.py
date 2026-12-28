"""How much there is in the savings products of Revolut.

The bank does not give their balance: only the movements of the account that the money
comes from. So it is worked out from them each time, and nothing is added to the
accounts, because a sync would try to download it.
"""

import uuid
from collections import defaultdict
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from fastapi import HTTPException, status
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.banking.models import BankAccount, BankConnection
from app.exchange_rates.service import load_rates
from app.transactions.models import Transaction
from app.transfers.matching import Product, savings_product
from app.transfers.models import SavingsBalance, Transfer
from app.transfers.service import lock_transfers, product_columns

_ZERO = Decimal(0)


@dataclass(slots=True)
class Savings:
    """A savings product of an account."""

    account_id: uuid.UUID
    product: Product
    bank_name: str
    bank_logo: str | None
    currency: str
    moved: dict[date, Decimal]  # What was put aside each day, minus what came back
    correction: SavingsBalance | None = None

    def balance_on(self, day: date) -> Decimal:
        """What there was at the end of that day, without the interests.

        If more came out than went in, the difference was already there at the start.
        """
        balance, moved = _ZERO, self.moved
        if self.correction is not None:
            corrected_on = self.correction.as_of
            if day >= corrected_on:
                balance = self.correction.amount
                moved = {d: net for d, net in moved.items() if d >= corrected_on}
                moved.setdefault(corrected_on, _ZERO)
            else:
                moved = {d: net for d, net in moved.items() if d < corrected_on}

        result, lowest = balance, _ZERO
        for moved_on, net in sorted(moved.items()):
            balance += net
            lowest = min(lowest, balance)
            if moved_on <= day:
                result = balance
        return result - lowest


async def load_savings(db: AsyncSession, user_id: uuid.UUID) -> list[Savings]:
    """The products of the connected banks, also those that are empty now."""
    rows = await db.execute(
        select(
            Transaction.account_id,
            BankConnection.bank_logo,
            BankAccount.currency,
            Transaction.date,
            *product_columns(Transaction, BankConnection),
        )
        .join(
            Transfer,
            or_(
                Transfer.outflow_id == Transaction.id,
                Transfer.inflow_id == Transaction.id,
            ),
        )
        .join(BankAccount, Transaction.account_id == BankAccount.id)
        .join(BankConnection, BankAccount.connection_id == BankConnection.id)
        .where(
            Transfer.user_id == user_id,
            Transfer.status == "active",
            # With both halves, the money went to another account and not to savings.
            or_(Transfer.outflow_id.is_(None), Transfer.inflow_id.is_(None)),
            Transaction.status == "BOOK",
            Transaction.date <= date.today(),
            BankConnection.status != "disconnected",
        )
        .order_by(BankConnection.bank_name, BankAccount.currency, BankAccount.id)
    )
    found: dict[tuple[uuid.UUID, str], Savings] = {}
    for account_id, bank_logo, currency, day, bank_name, amount, *texts in rows:
        product = savings_product(bank_name, amount, *texts)
        if product is None:
            continue
        savings = found.setdefault(
            (account_id, product),
            Savings(
                account_id,
                product,
                bank_name,
                bank_logo,
                currency,
                defaultdict(Decimal),
            ),
        )
        savings.moved[day] -= amount

    if found:
        corrections = await db.scalars(
            select(SavingsBalance).where(SavingsBalance.user_id == user_id)
        )
        for correction in corrections:
            corrected = found.get((correction.account_id, correction.product))
            if corrected is not None:
                corrected.correction = correction
    return list(found.values())


async def get_total_savings(
    db: AsyncSession, user_id: uuid.UUID, currency: str
) -> Decimal:
    """What there is now in all of them. Without an exchange rate, it is left out."""
    products, today = await load_savings(db, user_id), date.today()
    if not products:
        return _ZERO
    rates = await load_rates(db, {currency, *(p.currency for p in products)}, (today,))
    amounts = (
        rates.convert(p.balance_on(today), p.currency, today, currency)
        for p in products
    )
    return sum((amount for amount in amounts if amount is not None), _ZERO)


async def correct_savings(
    db: AsyncSession,
    user_id: uuid.UUID,
    account_id: uuid.UUID,
    product: Product,
    balance: Decimal,
) -> None:
    """Take what the user reads in Revolut as the balance of today.

    What moves from now on is added to it. The interests get in this way.
    """
    await lock_transfers(db, user_id)
    for savings in await load_savings(db, user_id):
        if (savings.account_id, savings.product) == (account_id, product):
            break
    else:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Producto no encontrado.")

    if savings.correction is None:
        savings.correction = SavingsBalance(
            user_id=user_id, account_id=account_id, product=product
        )
        db.add(savings.correction)
    today = date.today()
    savings.correction.as_of = today
    # Without what has already moved today, to tell it from what moves later today.
    savings.correction.amount = balance - savings.moved.get(today, _ZERO)
    await db.flush()
