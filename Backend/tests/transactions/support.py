"""Synthetic users, accounts and answers of a bank. Every name and amount is made up."""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.banking.models import BankAccount
from app.categories.models import Category
from app.categories.seed import seed_default_categories
from app.transactions.models import Transaction
from app.transactions.service import StorageResult, store_transactions
from tests.transfers.factories import add_account, add_user

Sessions = async_sessionmaker[AsyncSession]

SHOP = "Kiosk Inventado"
PENDING_DAY = "2026-03-30"
BOOKED_DAY = "2026-04-02"


def answer(
    reference: str | None = "ref-1",
    amount: str | None = "20.00",
    status: str | None = "PDNG",
    day: str | None = PENDING_DAY,
    *,
    indicator: str | None = "DBIT",
    text: str | None = SHOP,
    **fields: Any,
) -> dict[str, Any]:
    """A movement as ``EnableBankingClient.get_all_transactions`` returns it."""
    return {
        "transaction_id": uuid.uuid4().hex,  # Different in each download
        "entry_reference": reference,
        "booking_date": day,
        "transaction_date": None,
        "value_date": None,
        "credit_debit_indicator": indicator,
        "status": status,
        "amount": None if amount is None else Decimal(amount),
        "currency": "EUR",
        "debtor_name": None,
        "creditor_name": None,
        "remittance_information": text,
        "merchant_category_code": None,
        "bank_transaction_code": "CARD_PAYMENT",
        **fields,
    }


def pending(reference: str | None = "ref-1", **fields: Any) -> dict[str, Any]:
    return answer(reference, **fields)


def booked(reference: str | None = "ref-1", **fields: Any) -> dict[str, Any]:
    """The same payment, once the bank knows its amount and its day."""
    fields = {"amount": "18.00", "day": BOOKED_DAY, **fields}
    return answer(reference, status="BOOK", **fields)


@dataclass(frozen=True)
class World:
    """Two holders. The first one has two accounts."""

    sessions: Sessions
    main: BankAccount
    second: BankAccount
    foreign: BankAccount
    category_id: uuid.UUID

    async def store(
        self,
        rows: list[dict[str, Any]],
        account: BankAccount | None = None,
        **options: Any,
    ) -> StorageResult:
        """Store an answer in a session of its own, as each sync does."""
        async with self.sessions() as db:
            stored_account = await db.get_one(BankAccount, (account or self.main).id)
            result = await store_transactions(db, stored_account, rows, **options)
            await db.commit()
            return result

    async def rows(self, account: BankAccount | None = None) -> list[Transaction]:
        async with self.sessions() as db:
            found = await db.scalars(
                select(Transaction)
                .where(Transaction.account_id == (account or self.main).id)
                .order_by(Transaction.date, Transaction.amount, Transaction.id)
            )
            return list(found)

    async def one(self, account: BankAccount | None = None) -> Transaction:
        [row] = await self.rows(account)
        return row


async def make_world(sessions: Sessions) -> World:
    async with sessions() as db:
        await seed_default_categories(db)
        holder, stranger = await add_user(db), await add_user(db)
        main = await add_account(db, holder, "Uno")
        second = await add_account(db, holder, "Dos")
        foreign = await add_account(db, stranger, "Uno")
        category = await db.scalar(
            select(Category.id).where(Category.name == "Educación")
        )
        assert category is not None
        await db.commit()
    return World(sessions, main, second, foreign, category)


def bank_data(rows: Sequence[Transaction]) -> list[tuple[str, Decimal, date]]:
    return [(row.status, row.amount, row.date) for row in rows]


def everything(rows: Sequence[Transaction]) -> list[dict[str, Any]]:
    """Every column, to compare two moments."""
    columns = Transaction.__table__.columns.keys()
    names = ["category_text" if name == "category" else name for name in columns]
    return [{name: getattr(row, name) for name in names} for row in rows]
