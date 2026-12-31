"""The user and the bank change a movement at once. It needs WALLO_TEST_POSTGRES_URL."""

from __future__ import annotations

import asyncio
import uuid
from decimal import Decimal
from typing import Any
from unittest.mock import patch

import pytest
from sqlalchemy import select

from app.banking.models import BankAccount
from app.categories import service as categories
from app.categories.service import correct_category
from app.transactions import service as transactions
from app.transactions.models import Transaction
from app.transactions.schemas import TransactionCategoryUpdate
from app.transactions.service import store_transactions, update_transaction_category
from tests.transactions.support import World, bank_data, booked, pending


async def is_waiting(task: asyncio.Task[Any]) -> bool:
    done, _ = await asyncio.wait({task}, timeout=0.5)
    return not done


def check(row: Transaction, chosen: uuid.UUID | None) -> None:
    assert (row.status, row.amount) == ("BOOK", Decimal("-18.00"))
    assert row.description == "MERCADONA"
    assert row.is_manually_corrected
    assert row.category_id == chosen


@pytest.mark.parametrize("with_category", [True, False])
@pytest.mark.parametrize("first", ["user", "bank"])
async def test_both_changes_survive(
    shared_world: World, first: str, with_category: bool
) -> None:
    """Whoever arrives second waits, and sees what the other one did."""
    world = shared_world
    await world.store([pending()])
    id_ = (await world.one()).id
    chosen = world.category_id if with_category else None
    decision = TransactionCategoryUpdate(category_id=chosen)
    lot = [booked(text="MERCADONA")]

    async def decide() -> None:
        async with world.sessions() as db:
            await update_transaction_category(db, world.main.user_id, id_, decision)
            await db.commit()

    async with world.sessions() as db, asyncio.timeout(20):
        if first == "user":
            await update_transaction_category(db, world.main.user_id, id_, decision)
            other: asyncio.Task[Any] = asyncio.create_task(world.store(lot))
        else:
            account = await db.get_one(BankAccount, world.main.id)
            await store_transactions(db, account, lot)
            other = asyncio.create_task(decide())
        assert await is_waiting(other)
        await db.commit()
        await other

    row = await world.one()
    assert row.id == id_
    check(row, chosen)


@pytest.mark.parametrize("position", [0, 1])
async def test_a_decision_about_a_row_that_was_not_chosen_counts(
    shared_world: World, position: int
) -> None:
    """The user decides after the sync has read the rows, and before it locks them."""
    world = shared_world
    await world.store([booked(None), booked(None)])
    ids = sorted(row.id for row in await world.rows())
    lock = transactions._lock_rows

    async def decide_first(*args: Any) -> None:
        async with world.sessions() as db:
            row = await db.get_one(Transaction, ids[position])
            row.is_manually_corrected = True
            await db.commit()
        await lock(*args)

    with patch.object(transactions, "_lock_rows", decide_first):
        result = await world.store([booked("late")])

    assert (result.updated, result.inserted, result.conflicts) == (0, 0, 1)
    assert {row.entry_reference for row in await world.rows()} == {None}


async def test_all_the_rows_that_could_be_chosen_are_locked(
    shared_world: World,
) -> None:
    world = shared_world
    await world.store([booked(None), booked(None), booked(None, amount="7.00")])

    async with world.sessions() as bank, world.sessions() as user:
        account = await bank.get_one(BankAccount, world.main.id)
        assert (await store_transactions(bank, account, [booked("late")])).updated == 1
        free = select(Transaction.amount).with_for_update(skip_locked=True)
        assert list(await user.scalars(free)) == [Decimal("-7.00")]


@pytest.mark.parametrize("has_reference", [True, False])
async def test_a_correction_for_a_whole_shop_and_a_sync_do_not_block_each_other(
    shared_world: World, has_reference: bool
) -> None:
    """The correction locks its movement and then the others, in another order."""
    world = shared_world
    lot = [pending(f"ref-{i}" if has_reference else None) for i in range(4)]
    await world.store(lot)
    ids = sorted(row.id for row in await world.rows())
    has_locked, correct = asyncio.Event(), categories._correct

    async def slow(*args: Any, **kwargs: Any) -> int:
        has_locked.set()
        await asyncio.sleep(0.5)  # Meanwhile, the sync gets as far as it can.
        return await correct(*args, **kwargs)

    async def decide() -> int:
        async with world.sessions() as db:
            _, others = await correct_category(
                db, world.main.user_id, ids[-1], world.category_id
            )
            await db.commit()
            return others

    with patch.object(categories, "_correct", slow):
        async with asyncio.timeout(20):
            decision = asyncio.create_task(decide())
            await has_locked.wait()
            sent = [each(f"ref-{i}") for each in (pending, booked) for i in range(4)]
            result = await world.store(sent)
            assert await decision == 3

    rows = await world.rows()
    if not has_reference:  # One of the four is of the user since then.
        assert (result.updated, result.conflicts) == (0, 4)
        assert {row.entry_reference for row in rows} == {None}
        return
    assert result.updated == 4
    assert {state for state, *_ in bank_data(rows)} == {"BOOK"}
    assert {row.category_id for row in rows} == {world.category_id}
    assert [row.id for row in rows if row.is_manually_corrected] == [ids[-1]]
