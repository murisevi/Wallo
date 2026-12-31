"""Transfers are matched after each sync. The bank is simulated."""

import uuid
from collections.abc import AsyncGenerator
from decimal import Decimal
from typing import Any
from unittest.mock import AsyncMock, create_autospec, patch

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.banking.client import EnableBankingClient
from app.banking.models import BankAccount
from app.banking.service import BankingService
from app.transactions.models import Transaction
from app.transfers import service
from app.transfers.models import Transfer
from tests.conftest import engine_test
from tests.transfers.factories import DAY, add_account, add_user


@pytest.fixture
async def db() -> AsyncGenerator[AsyncSession, None]:
    # Without autoflush, as in production.
    maker = async_sessionmaker(engine_test, expire_on_commit=False, autoflush=False)
    async with maker() as session:
        yield session


class Bank:
    """What each account answers from now on."""

    def __init__(self, db: AsyncSession) -> None:
        self._db = db
        self._answers: dict[str, list[dict[str, Any]]] = {}
        self._client = create_autospec(EnableBankingClient, instance=True)
        self._client.get_account_balances.return_value = []
        self._client.get_all_transactions.side_effect = lambda uid, **_: (
            self._answers.get(uid, [])
        )

    def add(self, account: BankAccount, amount: str) -> None:
        is_income = Decimal(amount) > 0
        self._answers.setdefault(account.external_uid, []).append(
            {
                "entry_reference": uuid.uuid4().hex,
                "amount": abs(Decimal(amount)),
                "booking_date": DAY.isoformat(),
                "credit_debit_indicator": "CRDT" if is_income else "DBIT",
                "status": "BOOK",
                "debtor_name" if is_income else "creditor_name": account.name,
            }
        )

    async def sync(self, user_id: uuid.UUID) -> None:
        await BankingService(self._db, self._client).sync_all(user_id)
        await self._db.commit()


@pytest.fixture
def bank(db: AsyncSession) -> Bank:
    return Bank(db)


async def statuses(db: AsyncSession) -> list[str]:
    return list(await db.scalars(select(Transfer.status)))


async def test_the_half_that_comes_later_completes_the_transfer(
    db: AsyncSession, bank: Bank
) -> None:
    user_id = await add_user(db)
    one, other = [await add_account(db, user_id, name) for name in ("Uno", "Dos")]

    bank.add(one, "-75.00")
    await bank.sync(user_id)
    assert await statuses(db) == []

    bank.add(other, "75.00")
    await bank.sync(user_id)
    assert await statuses(db) == ["active"]

    await bank.sync(user_id)
    assert await statuses(db) == ["active"]


async def test_a_sync_does_not_link_again_what_was_rejected(
    db: AsyncSession, bank: Bank
) -> None:
    user_id = await add_user(db)
    one, other = [await add_account(db, user_id, name) for name in ("Uno", "Dos")]
    bank.add(one, "-75.00")
    bank.add(other, "75.00")
    await bank.sync(user_id)
    transfer_id = await db.scalar(select(Transfer.id))
    assert transfer_id is not None
    await service.reject_transfer(db, user_id, transfer_id)
    await db.commit()

    await bank.sync(user_id)

    assert await statuses(db) == ["rejected"]


@pytest.mark.parametrize("step", ["_find_changes", "find_pairs"])
async def test_a_failure_to_match_keeps_the_movements(
    db: AsyncSession, bank: Bank, step: str
) -> None:
    user_id = await add_user(db)
    one, other = [await add_account(db, user_id, name) for name in ("Uno", "Dos")]
    bank.add(one, "-75.00")
    bank.add(other, "75.00")

    with (
        patch.object(service, step, side_effect=RuntimeError),
        patch(
            "app.recurring_charges.service.detect_and_upsert", new=AsyncMock()
        ) as detect,
    ):
        await bank.sync(user_id)

    assert len((await db.scalars(select(Transaction))).all()) == 2
    assert await statuses(db) == []
    detect.assert_awaited_once()
    # The next one tries again.
    await bank.sync(user_id)
    assert await statuses(db) == ["active"]
