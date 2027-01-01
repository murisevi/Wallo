"""A user with a bank account and its answers. Every name and amount is made up."""

import uuid
from datetime import date, timedelta
from decimal import Decimal
from typing import Any
from unittest.mock import create_autospec

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.banking.client import EnableBankingClient
from app.banking.models import BankAccount
from app.banking.service import AccountToAsk, BankingService
from app.refunds.models import Refund
from app.transactions.models import Transaction

DAY = date(2025, 11, 5)
SHOP = "Tienda Inventada"


def movement(
    account: BankAccount,
    amount: str,
    days: int = 0,
    text: str = SHOP,
    code: str | None = None,
    **values: Any,
) -> Transaction:
    """Some days after DAY. By default, what comes in is the refund of a card."""
    is_income = Decimal(amount) > 0
    defaults = {
        "id": uuid.uuid4(),
        "account_id": account.id,
        "user_id": account.user_id,
        "currency": account.currency,
        "status": "BOOK",
    }
    return Transaction(
        amount=Decimal(amount),
        date=DAY + timedelta(days=days),
        description=text,
        bank_transaction_code=code or ("CARD_REFUND" if is_income else "CARD_PAYMENT"),
        credit_debit_indicator="CRDT" if is_income else "DBIT",
        **defaults | values,
    )


def answer(
    amount: str, days: int = 0, reference: str = "", **values: Any
) -> dict[str, Any]:
    """The same, as the bank sends it."""
    is_income = Decimal(amount) > 0
    return {
        "entry_reference": reference or uuid.uuid4().hex,
        "amount": abs(Decimal(amount)),
        "booking_date": (DAY + timedelta(days=days)).isoformat(),
        "credit_debit_indicator": "CRDT" if is_income else "DBIT",
        "status": "BOOK",
        "remittance_information": SHOP,
        "bank_transaction_code": "CARD_REFUND" if is_income else "CARD_PAYMENT",
        **values,
    }


async def sync(
    db: AsyncSession, account: BankAccount, *answers: dict[str, Any]
) -> None:
    """What happens when the bank sends that. The caller commits."""
    bank = create_autospec(EnableBankingClient, instance=True)
    bank.get_account_balances.return_value = []
    bank.get_all_transactions.return_value = list(answers)
    stored = await db.get_one(BankAccount, account.id)
    await BankingService(db, bank)._refresh_accounts(
        account.user_id, [AccountToAsk.of(stored, None)]
    )


async def links(
    db: AsyncSession, user_id: uuid.UUID
) -> set[tuple[uuid.UUID, uuid.UUID | None, str]]:
    rows = await db.execute(
        select(Refund.refund_id, Refund.charge_id, Refund.status).where(
            Refund.user_id == user_id
        )
    )
    return {(refund, charge, status) for refund, charge, status in rows}
