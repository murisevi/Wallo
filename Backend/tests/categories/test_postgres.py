"""The background task next to other writers. It needs WALLO_TEST_POSTGRES_URL."""

import asyncio
import os
import sys
import uuid
from collections import Counter
from collections.abc import AsyncGenerator
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.auth.models import User
from app.banking.models import BankAccount
from app.categories import history, lot, service
from app.categories.merchant_model import Answer, Question
from app.categories.merchant_profiles import ask_pending, find_shops, run_round
from app.categories.models import Category, CategoryRun, Merchant
from app.categories.seed import DEFAULT_CATEGORIES, seed_default_categories
from app.categories.service import correct_category
from app.transactions.models import Transaction
from app.transactions.service import store_transactions
from tests.categories.test_cascade import movement
from tests.categories.test_merchant_profiles import raw
from tests.servers import isolated_postgres
from tests.transfers.factories import add_account, add_user

SHOPS = [f"Kiosk Inventado{letter}" for letter in "ABCDEFGHIJKLMNOPQRSTUVWXYZ"]


Sessions = async_sessionmaker[AsyncSession]


class SlowModel:
    """Counts the questions, and whether someone held a connection meanwhile."""

    def __init__(self, sessions: Sessions, confidence: float = 0.9) -> None:
        self.pool = sessions.kw["bind"].pool
        self.confidence = confidence
        self.asked: Counter[str] = Counter()
        self.connections: list[int] = []
        self.started = asyncio.Event()
        self.may_answer = asyncio.Event()
        self.may_answer.set()

    async def ask(self, questions: list[Question]) -> list[Answer | None]:
        self.asked.update(question.name for question in questions)
        self.connections.append(self.pool.checkedout())
        self.started.set()
        await asyncio.sleep(0.05)
        await self.may_answer.wait()
        return [Answer("Ocio", self.confidence, None)] * len(questions)


@pytest.fixture
async def sessions() -> AsyncGenerator[Sessions, None]:
    async with isolated_postgres() as factory:
        yield factory


@pytest.fixture
async def accounts(sessions: Sessions) -> list[BankAccount]:
    """Of two users."""
    async with sessions() as db:
        await seed_default_categories(db)
        found = [await add_account(db, await add_user(db), "Uno") for _ in range(2)]
        await db.commit()
        return found


async def methods(sessions: Sessions) -> dict[str | None, int]:
    async with sessions() as db:
        rows = await db.execute(
            select(Transaction.categorization_method, func.count()).group_by(
                Transaction.categorization_method
            )
        )
        return {method: count for method, count in rows}


async def store(sessions: Sessions, account: BankAccount) -> None:
    async with sessions() as db:
        await store_transactions(db, account, [raw(shop) for shop in SHOPS])
        await db.commit()


async def test_simultaneous_syncs_and_servers(
    sessions: Sessions,
    accounts: list[BankAccount],
) -> None:
    """Each shop is asked once and no movement is lost, whoever arrives first."""
    model = SlowModel(sessions)
    async with asyncio.timeout(30):
        await asyncio.gather(
            *(store(sessions, account) for account in accounts * 2),
            *(run_round(sessions, model) for _ in range(3)),
        )
        # What was stored in the last moment is for the next round.
        await asyncio.gather(*(run_round(sessions, model) for _ in range(3)))
        await run_round(sessions, model)

    assert set(model.asked.values()) == {1}
    assert len(model.asked) == len(SHOPS)
    assert await methods(sessions) == {"merchant_profile": 4 * len(SHOPS)}


async def test_two_servers_do_not_ask_for_the_same_shop(
    sessions: Sessions,
    accounts: list[BankAccount],
) -> None:
    await store(sessions, accounts[0])
    model = SlowModel(sessions)
    asked = await asyncio.gather(
        *(ask_pending(sessions, model, find_shops) for _ in range(5))
    )

    assert sum(asked) == len(SHOPS)
    assert set(model.asked.values()) == {1}


async def test_no_connection_is_held_while_the_model_thinks(
    sessions: Sessions,
    accounts: list[BankAccount],
) -> None:
    await store(sessions, accounts[0])
    model = SlowModel(sessions)
    await run_round(sessions, model)
    assert model.connections == [0, 0]


async def test_an_unfinished_sync_blocks_nobody(
    sessions: Sessions,
    accounts: list[BankAccount],
) -> None:
    first, second = accounts
    await store(sessions, first)
    model = SlowModel(sessions)
    model.may_answer.clear()
    async with asyncio.timeout(20):
        round_ = asyncio.create_task(run_round(sessions, model))
        await model.started.wait()
        async with sessions() as db:
            # It decides without a profile, and commits when there already is one.
            await store_transactions(db, second, [raw(shop) for shop in SHOPS])
            model.may_answer.set()
            await round_
            await db.commit()
        assert await methods(sessions) == {
            "merchant_profile": len(SHOPS),
            None: len(SHOPS),
        }
        await run_round(sessions, model)
    assert await methods(sessions) == {"merchant_profile": 2 * len(SHOPS)}


async def test_a_correction_in_progress_wins(
    sessions: Sessions,
    accounts: list[BankAccount],
) -> None:
    account = accounts[0]
    async with sessions() as db:
        await store_transactions(db, account, [raw(shop) for shop in SHOPS[:2]])
        await db.commit()
    async with sessions() as db, asyncio.timeout(20), asyncio.TaskGroup() as tasks:
        transaction = await db.scalar(
            select(Transaction.id).where(Transaction.description == SHOPS[0])
        )
        category = await db.scalar(select(Category.id).where(Category.name == "Ropa"))
        assert isinstance(transaction, uuid.UUID)
        assert category is not None
        await correct_category(db, account.user_id, transaction, category)
        # The task does not change what the user is correcting. It only waits at the
        # end, to link the refunds.
        tasks.create_task(run_round(sessions, SlowModel(sessions)))
        await asyncio.sleep(0.5)
        await db.commit()

    assert await methods(sessions) == {"manual": 1, "merchant_profile": 1}
    async with sessions() as db:
        assert await db.scalar(select(func.count()).select_from(Merchant)) == 2


async def test_a_suggestion_does_not_arrive_in_the_middle_of_a_correction(
    sessions: Sessions,
    accounts: list[BankAccount],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The correction has already read the movement, but has not written it."""
    account = accounts[0]
    async with sessions() as db:
        await store_transactions(db, account, [raw(SHOPS[0])])
        await db.commit()
    write = service._correct

    async def slow_write(*arguments: Any) -> int:
        await run_round(sessions, SlowModel(sessions, confidence=0.5))
        return await write(*arguments)

    monkeypatch.setattr(service, "_correct", slow_write)
    async with sessions() as db, asyncio.timeout(20):
        transaction = await db.scalar(select(Transaction.id))
        category = await db.scalar(select(Category.id).where(Category.name == "Ropa"))
        assert transaction is not None
        assert category is not None
        await correct_category(db, account.user_id, transaction, category)
        await db.commit()

    async with sessions() as db:
        stored = await db.scalar(select(Transaction))
        assert stored is not None
        assert stored.category_id == category
        assert stored.suggested_category_id is None


# ── The history ───────────────────────────────────────────────────────────────


async def test_a_correction_in_progress_wins_over_the_history(
    sessions: Sessions,
    accounts: list[BankAccount],
) -> None:
    account = accounts[0]
    async with sessions() as db:
        await store_transactions(db, account, [raw(shop) for shop in SHOPS[:3]])
        await db.commit()
        chosen = await db.scalar(select(Category.id).where(Category.name == "Ropa"))
        first, second, _ = await db.scalars(select(Transaction.id))
    assert chosen is not None

    async with sessions() as db, asyncio.timeout(20), asyncio.TaskGroup() as tasks:
        await correct_category(db, account.user_id, first, chosen)
        # The same, for all the history.
        tasks.create_task(history.apply(sessions, SlowModel(sessions)))
        await asyncio.sleep(0.5)
        await db.commit()
    assert await methods(sessions) == {"manual": 1, "merchant_profile": 2}

    async with sessions() as db, asyncio.timeout(20):
        run = await db.scalar(select(CategoryRun.id))
        assert run is not None
        await correct_category(db, account.user_id, second, chosen)
        undoing = asyncio.create_task(history.undo(sessions, run))
        # This one does: it can only be undone once.
        done, _ = await asyncio.wait({undoing}, timeout=0.5)
        assert not done
        await db.commit()
        await undoing
    assert await methods(sessions) == {"manual": 2, None: 1}


async def test_the_command_runs_on_its_own() -> None:
    """The other tests import the whole app, which hides a missing model."""
    url = os.environ.get("WALLO_TEST_POSTGRES_URL")
    if not url:
        pytest.skip("Set WALLO_TEST_POSTGRES_URL to a migrated PostgreSQL test DB")
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-m",
        "app.categories.history",
        "--undo",
        "0",
        env={**os.environ, "DATABASE_URL": url},
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    _, errors = await process.communicate()

    assert "No hay ningún cambio con el número 0" in errors.decode()


# ── The catalogue ─────────────────────────────────────────────────────────────


async def test_two_servers_that_start_at_once(sessions: Sessions) -> None:
    async def start() -> dict[str, uuid.UUID]:
        async with sessions() as db:
            return await seed_default_categories(db)

    async with asyncio.timeout(20):
        first, *others = await asyncio.gather(*(start() for _ in range(4)))

    assert others == [first] * 3
    async with sessions() as db:
        total = await db.scalar(select(func.count(Category.id)))
    assert total == len(first) == len(DEFAULT_CATEGORIES)


async def test_the_lot_does_not_wait_nor_do_half(
    sessions: Sessions, accounts: list[BankAccount], tmp_path: Path
) -> None:
    account, path = accounts[0], tmp_path / "lot.json"
    async with sessions() as db:
        home = await db.scalar(select(Category.id).where(Category.name == "Vivienda"))
        old = [movement(account, "Ikea", code="CARD_PAYMENT") for _ in range(3)]
        for each in old:
            each.category_id = home
            each.categorization_method = "global_dict"
        db.add_all(old)
        await db.commit()
        email = await db.scalar(select(User.email).where(User.id == account.user_id))
    assert email
    await lot.preview(sessions, email, path)

    async with sessions() as db, asyncio.timeout(20):
        # A sync that is writing one of them.
        await db.get(Transaction, old[1].id, with_for_update=True)
        with pytest.raises(lot.LotError, match="Otro proceso"):
            await lot.apply(sessions, path)
        await db.rollback()
    assert await methods(sessions) == {"global_dict": 3}

    async with asyncio.timeout(20):
        # Twice at the same time is the same as once.
        applied = await asyncio.gather(*(lot.apply(sessions, path) for _ in range(2)))
    [number] = [each for each in applied if each is not None]
    async with sessions() as db:
        names = await db.scalars(
            select(Category.name).join(
                Transaction, Transaction.category_id == Category.id
            )
        )
        assert set(names) == {"Muebles y hogar"}

    await history.undo(sessions, number)
    async with sessions() as db:
        assert set(await db.scalars(select(Transaction.category_id))) == {home}
