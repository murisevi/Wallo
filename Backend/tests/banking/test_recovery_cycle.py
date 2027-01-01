"""The statement along the life of the account, next to a Wallo that never saw it.

The bank is simulated, and so is the model. Every name and amount is made up.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.banking import recovery
from app.banking.models import BankAccount, BankConnection
from app.banking.service import BankingService
from app.categories.merchant_model import Answer, Question
from app.categories.merchant_profiles import find_shops, run_round
from app.categories.models import Category, CategoryCorrection, LearnedCategory
from app.categories.service import correct_category
from app.categories.unconfirmed import list_unconfirmed
from app.dashboard.service import DashboardService
from app.database import Base
from app.recurring_charges.models import RecurringCharge
from app.refunds.models import Refund
from app.transactions.models import Transaction
from app.transfers.models import Transfer
from tests.banking.recovery_support import (
    ACTIVE,
    FIRST,
    IBAN,
    KIOSK,
    MARKET,
    ORIGINALS,
    PAYMENTS,
    REVOLUT,
    SECOND,
    USER,
    Payment,
    Sessions,
    World,
    make_world,
    numbered,
    shop,
    stored,
)
from tests.banking.support import make_bank
from tests.banking.test_recovery import Pause, is_waiting
from tests.servers import isolated_postgres

CLOUD = shop("Brumas Azules")
EXTRA: list[Payment] = [
    ("2026-07-02", CLOUD, "-3.33"),
    ("2026-07-20", CLOUD, "-4.44"),
    # The charge is only in the statement, and what comes back is too.
    ("2026-08-10", shop("Zapateria Norte"), "-60.00"),
    ("2026-08-12", "Devolucion Compra Zapateria Norte, Madrid", "60.00"),
]
SANTANDER = "Santander Inventado"


class Model:
    """Knows every shop but one, which only the user can tell."""

    def __init__(self) -> None:
        self.asked: list[str] = []

    async def ask(self, questions: list[Question]) -> list[Answer | None]:
        self.asked += [question.name for question in questions]
        return [
            Answer("Otros gastos", 0.3, "")
            if question.name == "BRUMAS AZULES"
            else Answer("Restaurantes y Bares", 0.9, question.name)
            for question in questions
        ]


def sent(reference: str, payment: Payment, **values: Any) -> dict[str, Any]:
    """A movement as the bank gives it."""
    day, text, amount = payment
    return {
        "entry_reference": reference,
        "amount": abs(Decimal(amount)),
        "currency": "EUR",
        "booking_date": day,
        "value_date": day,
        "credit_debit_indicator": "CRDT" if Decimal(amount) > 0 else "DBIT",
        "status": "BOOK",
        "remittance_information": text,
        **values,
    }


class Life:
    """A Wallo and its bank."""

    def __init__(self, world: World) -> None:
        self.world, self.model, self.bank = world, Model(), make_bank()
        self.santander = [
            sent("ref-11", PAYMENTS[11]),
            sent("ref-12", PAYMENTS[12]),
        ]
        self.bank.get_account_balances.side_effect = None
        self.bank.get_account_balances.return_value = [
            {"balance_type": "ITAV", "amount": Decimal("99.00"), "currency": "EUR"}
        ]
        self.bank.get_all_transactions.side_effect = self._download

    async def _download(self, uid: str, **_: Any) -> list[dict[str, Any]]:
        return list(self.santander) if uid != f"uid-{REVOLUT}" else []

    async def sync(self) -> None:
        async with self.world.sessions() as db:
            await BankingService(db, self.bank).sync_all(USER)
            await db.commit()

    async def ask(self) -> None:
        while await run_round(self.world.sessions, self.model):
            pass

    async def connect(self, uid: str) -> None:
        """Renew or link again. The bank gives another identifier and no hash."""
        self.bank.create_session.return_value = {
            "session_id": uuid.uuid4().hex,
            "accounts": [{"uid": uid, "iban": IBAN, "currency": "EUR", "name": None}],
            "aspsp": {"name": SANTANDER, "country": "ES"},
            "access": {},
        }
        async with self.world.sessions() as db:
            service = BankingService(db, self.bank)
            start = await service.initiate_connection(
                USER, SANTANDER, "ES", session_jti="jti"
            )
            await service.complete_connection(
                USER, "code", state=start["state"], session_jti="jti"
            )
            await db.commit()

    async def disconnect(self) -> None:
        async with self.world.sessions() as db:
            account = await db.get_one(BankAccount, ACTIVE)
            await BankingService(db, self.bank).disconnect_bank(
                USER, account.connection_id
            )
            await db.commit()

    async def correct(self, id_: uuid.UUID, category: str) -> None:
        async with self.world.sessions() as db:
            await correct_category(db, USER, id_, self.world.categories[category])
            await db.commit()

    async def unconfirmed(self) -> dict[str, uuid.UUID]:
        async with self.world.sessions() as db:
            found = await list_unconfirmed(db, USER)
            return {each.name.upper(): each.transaction_id for each in found}

    async def shops(self) -> set[str]:
        async with self.world.sessions() as db:
            return set(await find_shops(db, None))


@pytest.fixture(params=["sqlite", "postgres"])
async def lives(
    request: pytest.FixtureRequest, tmp_path: Path
) -> AsyncIterator[tuple[Life, Life]]:
    """One with the statement and another that will never have it."""
    async with AsyncExitStack() as stack:
        found = []
        for name in ("with", "without"):
            if request.param == "postgres":
                sessions: Sessions = await stack.enter_async_context(
                    isolated_postgres()
                )
            else:
                engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / name}")
                stack.push_async_callback(engine.dispose)
                async with engine.begin() as connection:
                    await connection.run_sync(Base.metadata.create_all)
                sessions = async_sessionmaker(
                    engine, expire_on_commit=False, autoflush=False
                )
            found.append(Life(await make_world(sessions, *EXTRA)))
        yield found[0], found[1]


# ── What there is, in a way that two databases can be compared ────────────────

IGNORED = {"created_at", "updated_at", "id"}
OF_THE_CATEGORY = recovery._CATEGORISED - {"updated_at"}


async def everything(life: Life) -> dict[str, Any]:
    """Without moments or random ids: a movement that came later has its reference."""
    world = life.world
    async with world.sessions() as db:
        names = {id_: name for name, id_ in world.categories.items()}
        movements = (await db.scalars(select(Transaction))).all()
        kept = {numbered(n): f"stored-{n}" for n in range(1, 40)}
        name_of = {
            row.id: kept.get(row.id, f"{row.entry_reference}") for row in movements
        }
        name_of |= {world.m.id_of(n + 1): f"row-{n + 1}" for n in range(world.m.rows)}
        assert len({name_of[row.id] for row in movements}) == len(movements)

        def line(row: Any, *without: str) -> dict[str, Any]:
            found = {}
            for column in row.__table__.columns:
                if column.name not in IGNORED | {*without}:
                    name = "category_text" if column.name == "category" else column.name
                    value = getattr(row, name)
                    value = value and str(value) if name == "category_text" else value
                    if isinstance(value, uuid.UUID):
                        value = name_of.get(value) or names.get(value) or str(value)
                    found[name] = value
            return found

        async def lines(model: Any, *without: str) -> list[str]:
            rows = await db.scalars(select(model))
            return sorted(str(line(row, *without)) for row in rows)

        shown = await DashboardService(db).get_dashboard(USER, "EUR")
        return {
            "movements": {name_of[row.id]: line(row) for row in movements},
            "accounts": await lines(
                BankAccount, "connection_id", "last_synced_at", "history_synced_at"
            ),
            "connections": sorted(
                (each.bank_name, each.status)
                for each in await db.scalars(select(BankConnection))
            ),
            "transfers": await lines(Transfer),
            "refunds": await lines(Refund),
            "series": await lines(RecurringCharge),
            "learned": await lines(LearnedCategory),
            "corrections": await lines(CategoryCorrection),
            "categories": await db.scalar(select(func.count()).select_from(Category)),
            "dashboard": shown.model_dump(
                exclude={"recent_transactions", "last_synced_at"}
            ),
        }


async def visible(life: Life) -> dict[uuid.UUID, tuple[Any, ...]]:
    return {
        row.id: (
            row.date,
            row.amount,
            row.description,
            row.status,
            row.category_id,
            row.is_manually_corrected,
            row.original_account_id,
            row.original_status,
        )
        for row in await life.world.rows(ACTIVE)
    }


# ── The important one ─────────────────────────────────────────────────────────


async def test_after_a_whole_life_undo_leaves_what_there_would_be_without_it(
    lives: tuple[Life, Life],
) -> None:
    life, other = lives
    world = life.world
    await world.apply()

    later = sent("ref-50", ("2026-12-30", KIOSK, "-4.00"))
    for each in lives:
        # The same payments again, and a new one of a shop that the statement has too.
        each.santander.append(later)
        for _ in range(2):
            await each.sync()
        await each.ask()
    assert len(await visible(life)) == len(PAYMENTS) + len(EXTRA) + 1
    assert set(other.model.asked) < set(life.model.asked)
    assert len(life.model.asked) == len(set(life.model.asked))

    # Only the user can tell what this one sells. The other answer is of both.
    assert "BRUMAS AZULES" not in await other.unconfirmed()
    waiting = await life.unconfirmed()
    await life.correct(waiting["BRUMAS AZULES"], "Educación")
    for each in lives:
        await each.correct(numbered(12), "Vivienda")
    taught = [
        row for row in await world.rows(ACTIVE) if (row.description or "") == CLOUD
    ]
    assert {row.category_id for row in taught} == {world.categories["Educación"]}

    # There is something to take back: a refund and the half of a transfer.
    mine, others = await everything(life), await everything(other)
    for links in ("refunds", "transfers"):
        assert len(mine[links]) == len(others[links]) + 1

    before = await visible(life)
    for each in lives:
        await each.connect("renewed")
    assert await visible(life) == before

    for each in lives:
        await each.disconnect()
    assert await life.shops() == set()
    assert (await world.run("status")).state == "applied"
    assert (await world.run("undo")).stopped == "accounts"
    for each in lives:
        await each.connect("linked-again")
        await each.sync()
        await each.ask()
    assert await visible(life) == before
    async with world.sessions() as db:
        assert (await db.get_one(BankAccount, ACTIVE)).external_uid == "linked-again"
        assert (await db.get_one(BankAccount, ACTIVE)).identification_hash is None

    assert (await world.run("undo")).state == "undone"
    asked = list(life.model.asked)
    for each in lives:
        await each.sync()
        await each.ask()
    assert life.model.asked == asked
    compare(world, await everything(life), await everything(other))

    # Again: the same, with what the user said, and without asking twice.
    await world.apply(reviewed=(await world.run("preview")).counts["review"])
    assert await visible(life) == before
    await life.sync()
    await life.ask()
    assert await visible(life) == before
    assert life.model.asked == asked


def compare(world: World, mine: dict[str, Any], other: dict[str, Any]) -> None:
    """Only what the plan allows to be different."""
    for name in mine.keys() - {"movements", "learned", "corrections"}:
        assert mine[name] == other[name], name

    # What the user decided, which is only about the shop of the statement.
    assert len(mine["corrections"]) == len(other["corrections"]) + 1
    for name in ("learned", "corrections"):
        extra = set(mine[name]) - set(other[name])
        assert set(other[name]) < set(mine[name])
        assert extra and all("BRUMAS AZULES" in each for each in extra)

    created = {name for name in mine["movements"] if name.startswith("row-")}
    assert mine["movements"].keys() - created == other["movements"].keys()
    assert len(created) == world.m.created
    for name in created:
        row = mine["movements"][name]
        assert row["account_id"] == row["original_account_id"] == str(SECOND)
        assert row["original_status"] is None
    for name, row in other["movements"].items():
        found = mine["movements"][name]
        changed = {column for column in row if row[column] != found[column]}
        if changed:
            # Recovered without a category, which it got while it was there.
            seen = name, {column: (row[column], found[column]) for column in changed}
            assert row["account_id"] in (str(FIRST), str(SECOND)), seen
            assert row["category_id"] is None, seen
            assert changed <= OF_THE_CATEGORY


LAST: Payment = ("2026-09-28", CLOUD, "-7.77")


@pytest.mark.parametrize("kind", ["created", "recovered"])
async def test_a_payment_that_the_bank_moves_out_of_the_statement_is_not_repeated(
    committed: Sessions, kind: str
) -> None:
    life = Life(await make_world(committed, LAST))
    world = life.world
    if kind == "recovered":
        await world.add(stored(30, FIRST, LAST))
        world.measured(created=world.m.created - 1, booked=world.m.booked + 1)
    await world.apply()
    life.santander.append(sent("ref-30", LAST))
    await life.sync()
    before = await visible(life)
    assert len(before) == len(PAYMENTS) + 1

    life.santander[-1]["booking_date"] = "2026-09-29"
    for change in (life.sync, life.sync, lambda: life.connect("renewed"), life.sync):
        await change()
        assert await visible(life) == before
    await life.disconnect()
    await life.connect("linked-again")
    await life.sync()
    assert await visible(life) == before

    # Another one of the same price, on a day that the statement cannot reach.
    life.santander.append(sent("ref-31", ("2026-10-04", MARKET, "-7.77")))
    await life.sync()
    assert len(await visible(life)) == len(before) + 1

    # Without the statement it is only once too, and then it has to be looked at.
    await world.run("undo")
    await life.sync()
    assert len(await visible(life)) == len(ORIGINALS) + 2
    assert (await world.run("preview")).stopped == "review"


# ── A sync at the same time ───────────────────────────────────────────────────


@pytest.mark.parametrize("first", ["apply", "sync"])
async def test_a_sync_at_once_waits_and_nothing_is_lost(
    postgres: Sessions, first: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Whoever arrives second sees what the other one did."""
    life = Life(await make_world(postgres))
    world = life.world
    code = (await world.run("preview")).code
    # Of the period of the statement, and a new one.
    life.santander += [
        sent("late", PAYMENTS[10]),
        sent("new", ("2026-12-30", MARKET, "-2.22")),
    ]
    async with asyncio.timeout(40):
        if first == "apply":
            pause = Pause(monkeypatch)
            apply = asyncio.create_task(world.run("apply", code=code))
            await pause.reached.wait()
            sync = asyncio.create_task(life.sync())
            assert await is_waiting(sync)
            pause.go_on.set()
            assert (await apply).state == "applied"
            await sync
            rows = await world.rows(ACTIVE)
            # The one of the period is the one of the statement.
            assert len(rows) == len(PAYMENTS) + 1
            assert [r.entry_reference for r in rows].count("late") == 0
            return
        reached, go_on = asyncio.Event(), asyncio.Event()

        async def paused(*_: Any) -> None:
            reached.set()
            await go_on.wait()

        monkeypatch.setattr("app.recurring_charges.service.detect_and_upsert", paused)
        life.santander.pop(2)
        sync = asyncio.create_task(life.sync())
        await reached.wait()
        apply = asyncio.create_task(world.run("apply", code=code))
        assert await is_waiting(apply)
        go_on.set()
        await sync
        # It was not in the approved list.
        assert (await apply).stopped == "code"
        await world.apply()
        assert len(await world.rows(ACTIVE)) == len(PAYMENTS) + 1


async def test_a_correction_at_once_is_kept(
    postgres: Sessions, monkeypatch: pytest.MonkeyPatch
) -> None:
    life = Life(await make_world(postgres))
    code = (await life.world.run("preview")).code
    pause = Pause(monkeypatch)
    async with asyncio.timeout(40):
        apply = asyncio.create_task(life.world.run("apply", code=code))
        await pause.reached.wait()
        decision = asyncio.create_task(life.correct(numbered(11), "Educación"))
        assert await is_waiting(decision)
        pause.go_on.set()
        assert (await apply).state == "applied"
        await decision
    # It also reaches the ones that have just arrived from the same shop.
    row = await life.world.one(numbered(7))
    assert row.category_id == life.world.categories["Educación"]
