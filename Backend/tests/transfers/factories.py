"""Accounts and movements for the tests. Every name and amount is made up."""

import uuid
from datetime import date
from decimal import Decimal

from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.models import User
from app.banking.models import BankAccount, BankConnection
from app.transactions.models import Transaction

ME = "Ana Perez Gomez"
DAY = date(2025, 3, 5)


async def add_user(db: AsyncSession) -> uuid.UUID:
    user = User(email=f"{uuid.uuid4()}@example.com", name="Ana", hashed_password="x")  # noqa: S106
    db.add(user)
    await db.flush()
    return user.id


async def add_account(
    db: AsyncSession,
    user_id: uuid.UUID,
    bank: str,
    *,
    status: str = "active",
    currency: str = "EUR",
) -> BankAccount:
    connection = BankConnection(
        user_id=user_id, bank_name=bank, bank_country="ES", status=status
    )
    db.add(connection)
    await db.flush()
    account = BankAccount(
        user_id=user_id,
        connection_id=connection.id,
        external_uid=uuid.uuid4().hex,
        currency=currency,
        name=ME.upper(),
        balance_amount=Decimal("1000.00"),
    )
    db.add(account)
    await db.flush()
    return account


def movement(
    account: BankAccount,
    amount: str,
    day: date = DAY,
    *,
    other: str = ME,
    category_id: uuid.UUID | None = None,
    status: str = "BOOK",
) -> Transaction:
    """A transfer sent to ``other`` or received from them."""
    is_income = Decimal(amount) > 0
    return Transaction(
        id=uuid.uuid4(),
        account_id=account.id,
        user_id=account.user_id,
        amount=Decimal(amount),
        currency=account.currency,
        date=day,
        description="Movimiento inventado",
        debtor_name=other if is_income else ME,
        creditor_name=ME if is_income else other,
        credit_debit_indicator="CRDT" if is_income else "DBIT",
        category_id=category_id,
        status=status,
    )


def card_payment(account: BankAccount, amount: str, day: date = DAY) -> Transaction:
    """What the bank of the card writes for a top-up, or for a friend paid by link."""
    payment = movement(account, f"-{amount}", day, other="")
    payment.description = "COMPRA REVOLUT**1111*, Dublin, TARJETA 5555555555554444"
    return payment


def top_up(
    account: BankAccount, amount: str, day: date = DAY, card: str = "2222"
) -> Transaction:
    received = movement(account, amount, day, other="")
    received.description = f"Apple Pay top-up by *{card}"
    received.bank_transaction_code = "TOPUP"
    return received


# Revolut writes one of the names with a hard space.
SAVINGS = "Cuenta\u00a0Remunerada"
FUND = "Fondos monetarios flexibles"


def savings(
    account: BankAccount, amount: str, day: date = DAY, product: str = SAVINGS
) -> Transaction:
    """Money put aside inside Revolut (negative) or taken back."""
    moved = movement(account, amount, day, other="")
    moved.debtor_name = moved.creditor_name = None
    moved.description = f"{'From' if moved.amount > 0 else 'To'} {product}"
    moved.bank_transaction_code = "TRANSFER"
    return moved
