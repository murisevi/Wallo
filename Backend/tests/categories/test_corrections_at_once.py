"""Several corrections at the same time. It needs WALLO_TEST_POSTGRES_URL."""

import asyncio
import uuid
from collections.abc import AsyncGenerator
from contextlib import suppress
from itertools import islice, product
from string import ascii_uppercase
from typing import Any

import pytest
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.banking.models import BankAccount
from app.categories.merchant_profiles import (
    find_shops,
    follow_corrections,
    run_round,
)
from app.categories.models import (
    Category,
    CategoryCorrection,
    LearnedCategory,
    Merchant,
)
from app.categories.seed import seed_default_categories
from app.categories.service import categorize_batch, correct_category
from app.transactions.models import Transaction
from app.transactions.schemas import TransactionCategoryUpdate
from app.transactions.service import store_transactions, update_transaction_category
from tests.categories.test_cascade import movement
from tests.categories.test_merchant_profiles import raw
from tests.categories.test_postgres import SlowModel
from tests.servers import isolated_postgres
from tests.transfers.factories import add_account, add_user

Sessions = async_sessionmaker[AsyncSession]


@pytest.fixture
async def sessions() -> AsyncGenerator[Sessions, None]:
    async with isolated_postgres() as factory:
        yield factory


@pytest.fixture
async def account(sessions: Sessions) -> BankAccount:
    async with sessions() as db:
        await seed_default_categories(db)
        account = await add_account(db, await add_user(db), "Uno")
        await db.commit()
        return account


async def purchases(
    sessions: Sessions, account: BankAccount, count: int
) -> list[uuid.UUID]:
    """In the same shop."""
    async with sessions() as db:
        await store_transactions(db, account, [raw("Zunexa") for _ in range(count)])
        await db.commit()
        return list(await db.scalars(select(Transaction.id).order_by(Transaction.id)))


async def category(db: AsyncSession, name: str) -> uuid.UUID:
    id_ = await db.scalar(select(Category.id).where(Category.name == name))
    assert id_ is not None
    return id_


async def stored(sessions: Sessions) -> dict[uuid.UUID, tuple[Any, ...]]:
    async with sessions() as db:
        return {
            id_: tuple(values)
            for id_, *values in await db.execute(
                select(
                    Transaction.id, Category.name, Transaction.categorization_method
                ).outerjoin(Category, Category.id == Transaction.category_id)
            )
        }


async def test_a_correction_for_all_respects_what_was_decided_meanwhile(
    sessions: Sessions, account: BankAccount
) -> None:
    first, blank, chosen, other = await purchases(sessions, account, 4)
    user = account.user_id

    async def correct_all() -> int:
        async with sessions() as db:
            _, changed = await correct_category(
                db, user, first, await category(db, "Educación")
            )
            await db.commit()
            return changed

    async with sessions() as db, asyncio.timeout(20):
        for id_, chosen_id in ((blank, None), (chosen, await category(db, "Salud"))):
            await update_transaction_category(
                db, user, id_, TransactionCategoryUpdate(category_id=chosen_id)
            )
        general = asyncio.create_task(correct_all())
        # It has already read the movements, and waits to write them.
        done, _ = await asyncio.wait({general}, timeout=1)
        assert not done
        await db.commit()
        changed = await general

    assert await stored(sessions) == {
        first: ("Educación", "manual"),
        blank: (None, None),
        chosen: ("Salud", "manual"),
        other: ("Educación", "merchant_map"),
    }
    assert changed == 1


async def test_two_corrections_for_all_do_not_block_each_other(
    sessions: Sessions, account: BankAccount
) -> None:
    ids = await purchases(sessions, account, 3)
    waiting, together = 0, asyncio.Event()

    class PausedSession(AsyncSession):
        """After locking its movement, it waits a moment for the other one."""

        async def scalar(self, statement: Any, *args: Any, **kwargs: Any) -> Any:
            nonlocal waiting
            found = await super().scalar(statement, *args, **kwargs)
            if getattr(statement, "_for_update_arg", None) is not None:
                waiting += 1
                if waiting == 2:
                    together.set()
                with suppress(TimeoutError):
                    await asyncio.wait_for(together.wait(), 1)
            return found

    paused = async_sessionmaker(
        sessions.kw["bind"],
        class_=PausedSession,
        expire_on_commit=False,
        autoflush=False,
    )

    async def correct(id_: uuid.UUID, name: str) -> None:
        async with paused() as db:
            await correct_category(db, account.user_id, id_, await category(db, name))
            await db.commit()

    async with asyncio.timeout(20):
        await asyncio.gather(correct(ids[0], "Educación"), correct(ids[1], "Salud"))

    after = await stored(sessions)
    assert after[ids[0]] == ("Educación", "manual")
    assert after[ids[1]] == ("Salud", "manual")


async def test_a_sync_and_a_correction_that_do_not_see_each_other(
    sessions: Sessions, account: BankAccount
) -> None:
    """Neither waits for the other. Then the background task makes them agree."""
    user = account.user_id
    pay = {"merchant_category_code": "5411"}
    income = {
        "credit_debit_indicator": "CRDT",
        "bank_transaction_code": "TRANSFER",
        "debtor_name": "Lumbra SL",
    }
    async with sessions() as db:
        await store_transactions(
            db,
            account,
            [
                raw("Zunexa", **pay),
                raw("Trux Uno", **pay),
                raw("Bizum A Favor De Ada Uno", bank_transaction_code="TRANSFER"),
                raw("Transferencia De Lumbra SL", **income),
            ],
        )
        gifts, other_income = [
            await category(db, name) for name in ("Educación", "Otros ingresos")
        ]
        for key in ("TRUX UNO", "TRUX DOS"):
            db.add(
                Merchant(
                    key=key,
                    name=key,
                    payment_type="card",
                    status="done",
                    brand="TRUX",
                    category_id=await category(db, "Ropa"),
                    confidence=0.5,
                )
            )
        await db.commit()
        old = list(await db.scalars(select(Transaction).order_by(Transaction.amount)))

    async with sessions() as syncing, asyncio.timeout(20):
        await store_transactions(
            syncing,
            account,
            [
                raw("Zunexa", **pay),
                raw("Trux Dos", **pay),
                raw("Bizum A Favor De Ada Uno", bank_transaction_code="TRANSFER"),
                raw("Transferencia De Lumbra SL", **income),
            ],
        )
        async with sessions() as db:
            for each in old:
                chosen = other_income if each.amount > 0 else gifts
                _, changed = await correct_category(
                    db, user, each.id, chosen, apply_to_similar=True
                )
                assert changed == 0
            await db.commit()
        # Not even if the task is there in between.
        await run_round(sessions, None)
        await syncing.commit()

    model = SlowModel(sessions)
    await run_round(sessions, model)

    before = {each.id for each in old}
    async with sessions() as db:
        new = select(Transaction).where(Transaction.id.not_in(before))
        assert {
            (each.category_id, each.categorization_method)
            for each in await db.scalars(new)
        } == {(gifts, "merchant_map"), (other_income, "merchant_map")}
    assert not model.asked


async def test_a_shop_that_the_user_taught_is_not_asked(
    sessions: Sessions, account: BankAccount
) -> None:
    """Whatever a movement says, like the one that the user is changing right now."""
    first, second = await purchases(sessions, account, 2)
    async with sessions() as db:
        await correct_category(
            db, account.user_id, first, await category(db, "Educación")
        )
        await db.execute(
            update(Transaction)
            .where(Transaction.id == second)
            .values(category_id=None, categorization_method=None)
        )
        await db.commit()

    async with sessions() as busy, sessions() as db:
        await busy.execute(
            select(Transaction.id).where(Transaction.id == second).with_for_update()
        )
        async with asyncio.timeout(20):
            await follow_corrections(sessions, None)
        assert (await stored(sessions))[second] == (None, None)
        assert await find_shops(db) == {}

    await follow_corrections(sessions, None)
    assert (await stored(sessions))[second] == ("Educación", "merchant_map")


async def test_the_last_choice_is_the_one_that_was_saved_last(
    sessions: Sessions, account: BankAccount
) -> None:
    """And not the one of the last transaction to start."""
    [movement_id] = await purchases(sessions, account, 1)
    async with sessions() as slow:
        await slow.execute(select(Transaction.id))  # It starts here
        for db, name in ((sessions(), "Salud"), (slow, "Viajes")):
            async with db:
                await correct_category(
                    db, account.user_id, movement_id, await category(db, name)
                )
                await db.commit()

    async with sessions() as db:
        names = select(Category.name).join(
            CategoryCorrection, CategoryCorrection.corrected_category_id == Category.id
        )
        assert (
            await db.scalars(names.order_by(CategoryCorrection.created_at))
        ).all() == ["Salud", "Viajes"]
        rule = await db.scalar(select(LearnedCategory))
        assert rule is not None
        assert (rule.category_id, rule.is_ambiguous) == (
            await category(db, "Viajes"),
            False,
        )
    [another] = set(await purchases(sessions, account, 1)) - {movement_id}
    assert (await stored(sessions))[another] == ("Viajes", "merchant_map")


async def test_a_batch_with_many_shops(
    sessions: Sessions, account: BankAccount
) -> None:
    """PostgreSQL does not accept as many values in a query as shops there are here."""
    shops = islice(product(ascii_uppercase, repeat=4), 32_768)
    movements = [
        movement(account, f"Zunexa{''.join(letters)}", code="CARD_PAYMENT", mcc="5411")
        for letters in shops
    ]
    async with sessions() as db:
        await categorize_batch(db, movements, account.user_id)

    assert len({each.merchant_key for each in movements}) == len(movements)
    assert all(each.category_id for each in movements)
