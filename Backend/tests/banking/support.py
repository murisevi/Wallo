"""Synthetic users, banks and connections for the banking tests."""

from __future__ import annotations

import uuid
from datetime import date, timedelta
from decimal import Decimal
from typing import Any
from unittest.mock import create_autospec

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.auth.models import User
from app.banking.client import EnableBankingClient
from app.banking.models import BankAccount, BankConnection
from app.transactions.models import Transaction

Sessions = async_sessionmaker[AsyncSession]

JTI = "test-session-jti"
FIRST_DAY = date.today() - timedelta(days=95)


def make_bank() -> Any:
    """A provider with the real signatures that accepts everything."""
    bank = create_autospec(EnableBankingClient, instance=True)
    bank.list_aspsps.return_value = []
    bank.start_authorization.side_effect = lambda **kwargs: {
        "url": f"https://bank.example/auth?state={kwargs['state']}",
        "authorization_id": uuid.uuid4().hex,
    }
    bank.get_account_balances.return_value = [
        {"balance_type": "ITAV", "amount": Decimal("100.00"), "currency": "EUR"}
    ]
    bank.get_all_transactions.return_value = []
    bank.delete_session.return_value = None
    return bank


def bank_session(
    session_id: str,
    *uids: str,
    bank_name: str = "BBVA",
    country: str = "ES",
    same_accounts_as: str | None = None,
) -> dict[str, Any]:
    """Answer of POST /sessions. The accounts are recognised by ``same_accounts_as``."""
    key = same_accounts_as or session_id
    return {
        "session_id": session_id,
        "accounts": [
            {
                "uid": uid,
                "identification_hash": f"hash-{key}-{position}",
                "currency": "EUR",
                "name": "Cuenta",
            }
            for position, uid in enumerate(uids)
        ],
        "aspsp": {"name": bank_name, "country": country},
        "access": {"valid_until": "2099-01-01T00:00:00Z"},
    }


def movement(reference: str, day: str = "2026-03-04") -> dict[str, Any]:
    return {
        "entry_reference": reference,
        "amount": Decimal("12.50"),
        "booking_date": day,
        "credit_debit_indicator": "DBIT",
        "status": "BOOK",
        "remittance_information": f"Compra {reference}",
    }


async def add_user(db: AsyncSession) -> uuid.UUID:
    user = User(
        email=f"{uuid.uuid4()}@example.com",
        name="T",
        hashed_password="x",  # noqa: S106
    )
    db.add(user)
    await db.commit()
    return user.id


async def add_connection(
    db: AsyncSession,
    user_id: uuid.UUID,
    *uids: str,
    bank_name: str = "BBVA",
    status: str = "active",
    session_id: str | None = None,
    payments: tuple[str, ...] = (),
) -> uuid.UUID:
    """A connection with an account for each uid.

    ``payments`` are merchants paid from the first account, four months in a row.
    """
    connection = BankConnection(
        user_id=user_id,
        bank_name=bank_name,
        bank_country="ES",
        status=status,
        session_id=session_id,
    )
    db.add(connection)
    await db.flush()
    accounts = [
        BankAccount(
            user_id=user_id,
            connection_id=connection.id,
            external_uid=uid,
            identification_hash=f"hash-{bank_name}-{position}",
            currency="EUR",
            balance_amount=Decimal("100.00"),
        )
        for position, uid in enumerate(uids)
    ]
    db.add_all(accounts)
    await db.flush()
    db.add_all(
        Transaction(
            user_id=user_id,
            account_id=accounts[0].id,
            amount=Decimal("-9.99"),
            currency="EUR",
            date=FIRST_DAY + timedelta(days=30 * month),
            credit_debit_indicator="DBIT",
            description=merchant,
            creditor_name=merchant,
            status="BOOK",
        )
        for merchant in payments
        for month in range(4)
    )
    await db.commit()
    return connection.id
