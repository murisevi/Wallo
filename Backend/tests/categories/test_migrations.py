"""The migrations keep what users have. It needs the administrator of a PostgreSQL."""

import asyncio
import os
import random
import sys
import uuid
from collections import defaultdict
from collections.abc import AsyncGenerator
from datetime import date
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, create_async_engine

from app.categories.service import categorize_batch, correct_category
from app.transactions.models import Transaction
from app.transactions.schemas import TransactionCategoryUpdate
from app.transactions.service import update_transaction_category

BACKEND = Path(__file__).resolve().parents[2]
# The last version before the categorization migrations, and their last one.
BEFORE = "d4e5f6a7b8c9"
AFTER_CATEGORIES = "956867234d98"
TABLES = (
    "budgets",
    "categories",
    "category_corrections",
    "merchant_mappings",
    "recurring_charges",
    "transactions",
)


class OldDatabase:
    """A database of its own, to go from one version to another."""

    def __init__(self, engine: AsyncEngine) -> None:
        self._engine = engine

    async def alembic(self, *arguments: str) -> None:
        process = await asyncio.create_subprocess_exec(
            sys.executable,
            "-m",
            "alembic",
            *arguments,
            cwd=BACKEND,
            env={
                "PATH": os.environ.get("PATH", ""),
                "PYTHONDONTWRITEBYTECODE": "1",
                "WALLO_DISABLE_DOTENV": "1",
                "DATABASE_URL": self._engine.url.render_as_string(hide_password=False),
            },
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
        )
        output, _ = await process.communicate()
        assert process.returncode == 0, output.decode()

    async def upgrade(self, target: str = "head") -> None:
        await self.alembic("upgrade", target)

    async def go_back(self) -> None:
        await self.alembic("downgrade", BEFORE)

    async def run(self, statement: str, **params: Any) -> None:
        async with self._engine.begin() as connection:
            await connection.execute(text(statement), params)

    async def add(self, table: str, **values: Any) -> uuid.UUID:
        row = {"id": uuid.uuid4(), **values}
        columns, params = ", ".join(row), ", ".join(f":{name}" for name in row)
        await self.run(f"INSERT INTO {table} ({columns}) VALUES ({params})", **row)  # noqa: S608
        return row["id"]

    async def rows(self, query: str, **params: Any) -> list[tuple[Any, ...]]:
        async with self._engine.connect() as connection:
            return [tuple(row) for row in await connection.execute(text(query), params)]

    def session(self) -> AsyncSession:
        """For the application of now. Only in the last version."""
        return AsyncSession(self._engine)

    async def everything(self) -> dict[str, list[dict[str, Any]]]:
        """All the rows that the migrations can touch, with all their columns."""
        return {
            table: [
                row
                for (row,) in await self.rows(
                    f"SELECT to_jsonb({table}) FROM {table} ORDER BY id"  # noqa: S608
                )
            ]
            for table in TABLES
        }


class Person:
    """A user of the version before, with one account."""

    def __init__(self, old: OldDatabase) -> None:
        self._old = old
        self.id = self.account = uuid.UUID(int=0)

    @classmethod
    async def sign_up(cls, old: OldDatabase) -> "Person":
        person = cls(old)
        person.id = await old.add(
            "users",
            email=f"{uuid.uuid4()}@example.com",
            name="Ana",
            hashed_password="x",  # noqa: S106
        )
        connection = await old.add(
            "bank_connections", user_id=person.id, bank_name="Uno", bank_country="ES"
        )
        person.account = await old.add(
            "bank_accounts",
            user_id=person.id,
            connection_id=connection,
            external_uid=uuid.uuid4().hex,
            currency="EUR",
        )
        return person

    async def category(self, name: str, kind: str = "expense") -> uuid.UUID:
        return await self._old.add(
            "categories",
            name=name,
            type=kind,
            icon="x",
            color="#123456",
            is_custom=True,
            user_id=self.id,
        )

    async def movement(
        self, description: str = "x", amount: float = -10, **values: Any
    ) -> uuid.UUID:
        row = {
            "user_id": self.id,
            "account_id": self.account,
            "description": description,
            "amount": amount,
            "currency": "EUR",
            "date": date(2025, 3, 5),
            "credit_debit_indicator": "DBIT" if amount < 0 else "CRDT",
        }
        return await self._old.add("transactions", **row | values)

    async def budget(self, category: uuid.UUID, month: int, limit: int) -> uuid.UUID:
        return await self._old.add(
            "budgets",
            user_id=self.id,
            category_id=category,
            month=month,
            year=2025,
            amount_limit=limit,
        )

    async def correction(
        self, movement: uuid.UUID, category: uuid.UUID | None, **values: Any
    ) -> None:
        """One second after the previous one."""
        await self._old.run(
            """
            UPDATE category_corrections SET created_at = created_at - interval '1 s'
            """
        )
        row = {
            "user_id": self.id,
            "transaction_id": movement,
            "original_description": "x",
            "amount": -10,
            "corrected_category_id": category,
        }
        await self._old.add("category_corrections", **row | values)

    async def says(
        self,
        movement: uuid.UUID,
        category: uuid.UUID | None,
        *,
        only_this: bool = False,
    ) -> None:
        """What the user chooses in the version of now, for all its merchant or not."""
        async with self._old.session() as db:
            if only_this or category is None:
                choice = TransactionCategoryUpdate(category_id=category)
                await update_transaction_category(db, self.id, movement, choice)
            else:
                await correct_category(
                    db, self.id, movement, category, apply_to_similar=True
                )
            await db.commit()

    async def rule(
        self, merchant: str, category: uuid.UUID, times: int = 1
    ) -> uuid.UUID:
        """With 0 times, their choices contradicted each other."""
        return await self._old.add(
            "merchant_mappings",
            user_id=self.id,
            merchant_name=merchant,
            category_id=category,
            confidence=times,
            is_ambiguous=times == 0,
        )

    async def taught(
        self, description: str, merchant: str, *categories: uuid.UUID, amount: int = -10
    ) -> None:
        """A rule with one corrected movement for each category."""
        for category in categories:
            movement = await self.movement(description, amount)
            await self.correction(movement, category, cleaned_merchant=merchant)
        times = 0 if len(set(categories)) > 1 else len(categories)
        await self.rule(merchant, categories[-1], times)

    async def forgets(self, movement: uuid.UUID) -> None:
        await self._old.run("DELETE FROM transactions WHERE id = :id", id=movement)

    async def charge(self, merchant: str, status: str, **values: Any) -> uuid.UUID:
        row = {
            "user_id": self.id,
            "merchant_key": merchant,
            "display_name": merchant.title(),
            "amount": 9,
            "currency": "EUR",
            "periodicity": "MONTHLY",
            "status": status,
            "next_predicted_date": date(2025, 5, 5),
            "last_seen_date": date(2025, 4, 5),
        }
        return await self._old.add("recurring_charges", **row | values)


@pytest.fixture
async def old() -> AsyncGenerator[OldDatabase, None]:
    """Already in the version before."""
    url = os.getenv("WALLO_TEST_POSTGRES_URL")
    if not url:
        pytest.skip("Set WALLO_TEST_POSTGRES_URL to a PostgreSQL test server")
    name = f"migration_{uuid.uuid4().hex}"
    admin = create_async_engine(url, isolation_level="AUTOCOMMIT")
    engine = create_async_engine(make_url(url).set(database=name))
    try:
        async with admin.connect() as connection:
            await connection.execute(text(f"CREATE DATABASE {name}"))
        database = OldDatabase(engine)
        await database.alembic("upgrade", BEFORE)
        yield database
    finally:
        await engine.dispose()
        async with admin.connect() as connection:
            await connection.execute(text(f"DROP DATABASE IF EXISTS {name}"))
        await admin.dispose()


@pytest.fixture
async def ana(old: OldDatabase) -> Person:
    return await Person.sign_up(old)


async def _two_categories(old: OldDatabase) -> tuple[uuid.UUID, uuid.UUID]:
    (food,), (fun,) = await old.rows(
        "SELECT id FROM categories WHERE user_id IS NULL AND type = 'expense' "
        "ORDER BY name LIMIT 2"
    )
    return food, fun


async def _travel(old: OldDatabase) -> uuid.UUID:
    ((travel,),) = await old.rows(
        "SELECT id FROM categories WHERE user_id IS NULL AND name = 'Viajes'"
    )
    return travel


# ── The recurring charges ────────────────────────────────────────────────────


async def test_the_recurring_charges_are_not_touched(
    old: OldDatabase, ana: Person
) -> None:
    """Two of them had what for this version is the same merchant."""
    for description in ("SumUp *Musica Uno", "COMPRA MUSICA UNO, MADRID ES"):
        await ana.movement(description, -9, date=date(2025, 4, 5))
    await ana.charge("SUMUP MUSICA", "confirmed", user_confirmed=True)
    await ana.charge("MUSICA UNO", "dismissed")
    await ana.charge("MUSICA", "suggested")
    query = "SELECT to_jsonb(recurring_charges) FROM recurring_charges ORDER BY id"
    before = await old.rows(query)

    await old.upgrade(AFTER_CATEGORIES)

    assert await old.rows(query) == before
    await old.go_back()
    assert await old.rows(query) == before


# ── «Viajes» ─────────────────────────────────────────────────────────────────


async def test_an_own_category_joins_the_system_one_and_comes_back(
    old: OldDatabase, ana: Person
) -> None:
    # As in the version of the recurring charges that is on its way.
    await old.run(
        "ALTER TABLE recurring_charges ADD category_id uuid REFERENCES categories"
    )
    trips, again = await ana.category("Viajes"), await ana.category(" viajes ")
    income = await ana.category("Viajes", "income")
    other = await ana.category("Viajes largos")
    assigned = await ana.movement(category_id=trips)
    suggested = await ana.movement(suggested_category_id=again)
    untouched = await ana.movement(category_id=other)
    await ana.correction(
        assigned, trips, cleaned_merchant="ZURBAX", predicted_category_id=again
    )
    await ana.rule("ZURBAX", trips)
    await ana.charge("ZURBAX", "confirmed", category_id=again)
    # Both had a budget in March, and only one in April.
    for category, month, limit in ((trips, 3, 70), (again, 3, 30), (again, 4, 50)):
        await ana.budget(category, month, limit)
    beto = await Person.sign_up(old)
    await beto.budget(await beto.category("VIAJES"), 3, 20)
    before = await old.everything()

    await old.upgrade(AFTER_CATEGORIES)

    async def joined() -> list[Any]:
        travel = await _travel(old)
        assert set(
            await old.rows("SELECT id FROM categories WHERE user_id IS NOT NULL")
        ) == {(income,), (other,)}
        assert dict(
            await old.rows(
                "SELECT id, coalesce(category_id, suggested_category_id) "
                "FROM transactions"
            )
        ) == {assigned: travel, suggested: travel, untouched: other}
        return [
            [value == travel for value in row]
            for table, columns in (
                (
                    "category_corrections",
                    "predicted_category_id, corrected_category_id",
                ),
                ("merchant_mappings", "category_id"),
                ("recurring_charges", "category_id"),
                ("budgets", "category_id"),
            )
            for row in await old.rows(f"SELECT {columns} FROM {table}")  # noqa: S608
        ] + await old.rows(
            "SELECT month, amount_limit FROM budgets ORDER BY month, amount_limit"
        )

    after = await joined()
    assert after == [
        [True, True],
        *[[True]] * 5,
        (3, 20),
        (3, 100),
        (4, 50),
    ]
    await old.go_back()
    assert await old.everything() == before
    await old.upgrade(AFTER_CATEGORIES)
    assert await joined() == after


async def test_going_back_keeps_what_the_user_did_since_then(
    old: OldDatabase, ana: Person
) -> None:
    trips, again = await ana.category("Viajes"), await ana.category(" viajes ")
    food, _ = await _two_categories(old)
    moved = await ana.movement(category_id=trips)
    kept = await ana.movement(category_id=trips)
    for category, limit in ((trips, 70), (again, 30)):
        await ana.budget(category, 3, limit)
        await ana.budget(category, 4, limit)
    await old.upgrade()
    travel = await _travel(old)
    # They change a category and a budget, remove another one and have a new trip.
    await old.run(
        "UPDATE transactions SET category_id = :food WHERE id = :id",
        food=food,
        id=moved,
    )
    await old.run("UPDATE budgets SET amount_limit = 200 WHERE month = 3")
    await old.run("DELETE FROM budgets WHERE month = 4")
    new = await ana.movement(category_id=travel)

    await old.go_back()

    assert dict(await old.rows("SELECT id, category_id FROM transactions")) == {
        moved: food,
        kept: trips,
        new: travel,
    }
    assert dict(await old.rows("SELECT category_id, amount_limit FROM budgets")) == {
        trips: 140,
        again: 60,
    }


async def test_a_new_category_goes_away_when_going_back_if_nothing_has_it(
    old: OldDatabase,
) -> None:
    before = await old.everything()
    await old.upgrade()
    await old.go_back()
    assert await old.everything() == before


# ── What the user chose ──────────────────────────────────────────────────────


async def test_an_old_choice_is_marked_as_decided_by_the_user(
    old: OldDatabase, ana: Person
) -> None:
    food, fun = await _two_categories(old)
    chosen = await ana.movement(category_id=food, categorization_method="manual")
    later = await ana.movement(category_id=food, categorization_method="manual")
    automatic = await ana.movement(category_id=food, categorization_method="mcc")
    before = await old.everything()

    await old.upgrade()

    query = "SELECT id FROM transactions WHERE is_manually_corrected"
    assert set(await old.rows(query)) == {(chosen,), (later,)}
    await old.go_back()
    assert await old.everything() == before
    # What they decide in this version stays marked.
    await old.upgrade()
    await old.run(
        "UPDATE transactions SET category_id = :fun WHERE id = :id", fun=fun, id=later
    )
    await old.run(
        "UPDATE transactions SET is_manually_corrected = true WHERE id = :id",
        id=automatic,
    )
    await old.go_back()
    assert set(await old.rows(query)) == {(later,), (automatic,)}


async def test_what_is_confirmed_again_stays_decided(
    old: OldDatabase, ana: Person
) -> None:
    """With the category that it had, for that movement or for all of its merchant."""
    food, _ = await _two_categories(old)
    details = {"category_id": food, "categorization_method": "manual"}
    movements = [await ana.movement("COMPRA ZUNEXA, X", **details) for _ in range(3)]
    await old.upgrade()
    for movement, only_this in zip(movements, (True, False), strict=False):
        await ana.says(movement, food, only_this=only_this)

    await old.go_back()

    query = "SELECT id FROM transactions WHERE is_manually_corrected"
    assert set(await old.rows(query)) == {(movements[0],), (movements[1],)}


async def test_the_suggestions_of_the_trained_model_come_back(
    old: OldDatabase, ana: Person
) -> None:
    food, fun = await _two_categories(old)
    suggested = {
        "suggested_category_id": food,
        "suggested_confidence_score": 0.4,
        "suggested_categorization_method": "ml_suggested",
    }
    await ana.movement(**suggested)
    decided = await ana.movement(**suggested)
    await ana.movement(
        **suggested | {"suggested_categorization_method": "keyword_suggested"}
    )
    before = await old.everything()

    await old.upgrade()

    query = "SELECT suggested_categorization_method FROM transactions ORDER BY 1"
    assert await old.rows(query) == [("keyword_suggested",), (None,), (None,)]
    await old.go_back()
    assert await old.everything() == before
    await old.upgrade()
    await old.run(
        "UPDATE transactions SET category_id = :fun WHERE id = :id",
        fun=fun,
        id=decided,
    )
    await old.go_back()
    assert await old.rows(query) == [("keyword_suggested",), ("ml_suggested",), (None,)]


# ── What Wallo learned ───────────────────────────────────────────────────────

LEARNED = (
    "SELECT merchant_key, is_income, category_id, is_ambiguous "
    "FROM learned_categories ORDER BY 1, 2"
)


async def _in_doubt_since(
    old: OldDatabase, before: dict[str, list[dict[str, Any]]]
) -> set[str]:
    """The rules that are now in doubt, if nothing else has changed."""
    doubted = set()
    for was, now in zip(
        before["merchant_mappings"],
        (await old.everything())["merchant_mappings"],
        strict=True,
    ):
        if now != was:
            assert now == was | {"is_ambiguous": True, "confidence": 0}
            doubted.add(was["merchant_name"])
    others = {**await old.everything(), "merchant_mappings": []}
    assert others == {**before, "merchant_mappings": []}
    return doubted


async def test_what_was_learned_moves_to_the_new_merchants_and_stays(
    old: OldDatabase, ana: Person
) -> None:
    food, fun = await _two_categories(old)
    salary = await ana.category("Sueldo", "income")
    await ana.taught(
        "COMPRA GRØNTEX INVENTADA, SORIA ES", "GRNTEX INVENTADA", food, food
    )
    await ana.taught("COMPRA TIENDA LARGA UNO, MADRID ES", "TIENDA LARGA", food, fun)
    # A refund with a category of expenses is only about itself.
    await ana.taught("COMPRA ZARBO, MADRID ES", "ZARBO", food)
    refund = await ana.movement("COMPRA ZARBO, MADRID ES", 10)
    await ana.correction(refund, fun, cleaned_merchant="ZARBO")
    await ana.taught("TRANSFERENCIA DE LUMBRA SL", "LUMBRA", salary, amount=900)
    # The corrections of these went away with their movements…
    await ana.rule("SUMUP KIOSKO", fun)
    await ana.movement("SumUp *Kiosko Viejo Uno")
    await ana.rule("KIOSKO VIEJO", fun)
    # … as did the one that contradicted this other one.
    await ana.taught("COMPRA DUDOSA, MADRID ES", "DUDOSA", food)
    await old.run(
        "UPDATE merchant_mappings SET is_ambiguous = true, confidence = 0 "
        "WHERE merchant_name = 'DUDOSA'"
    )
    # Two for what now is the same merchant, that say different things.
    await ana.rule("LUZZO", food)
    await ana.rule("SUMUP LUZZO", fun)
    # Many different shops call themselves that.
    await ana.taught("COMPRA FARMACIA, MADRID ES", "FARMACIA", food)
    before = await old.everything()

    await old.upgrade()

    learned = await old.rows(LEARNED)
    assert [row for row in learned if row[0] != "LUZZO"] == [
        ("DUDOSA", False, food, True),
        ("GRONTEX INVENTADA", False, food, False),
        ("KIOSKO VIEJO", False, fun, False),
        ("KIOSKO VIEJO UNO", False, fun, False),
        ("LUMBRA", True, salary, False),
        ("TIENDA LARGA UNO", False, fun, True),
        ("ZARBO", False, food, False),
    ]
    assert [row[3] for row in learned if row[0] == "LUZZO"] == [True]
    assert (await old.everything())["merchant_mappings"] == before["merchant_mappings"]
    await old.go_back()
    assert await _in_doubt_since(old, before) == {"LUZZO", "SUMUP LUZZO"}
    await old.upgrade()
    assert await old.rows(LEARNED) == learned


async def test_two_rules_that_do_not_agree_are_ambiguous(
    old: OldDatabase, ana: Person
) -> None:
    """Whether or not their corrections are still there: none of them wins."""
    food, fun = await _two_categories(old)
    await ana.rule("LUZZO", food)
    await ana.taught("SumUp *Luzzo", "SUMUP LUZZO", fun)
    # The user never knew what to say of one of them.
    await ana.rule("ZIRCO", fun, times=0)
    await ana.taught("SumUp *Zirco", "SUMUP ZIRCO", fun)
    # This one was only corrected in another branch, but it was also for this one.
    await ana.taught("COMPRA TRUX NORTE UNO, SORIA ES", "TRUX NORTE", food)
    await ana.movement("COMPRA TRUX NORTE DOS, SORIA ES")
    await ana.taught("SumUp *Trux Norte Dos", "SUMUP TRUX", fun)
    # These do agree.
    await ana.rule("VELUX", fun)
    await ana.taught("SumUp *Velux", "SUMUP VELUX", fun)
    before = await old.everything()

    await old.upgrade()

    assert [(row[0], row[3]) for row in await old.rows(LEARNED)] == [
        ("LUZZO", True),
        ("TRUX NORTE DOS", True),
        ("TRUX NORTE UNO", False),
        ("VELUX", False),
        ("ZIRCO", True),
    ]
    # Neither does any of them win there.
    await old.go_back()
    assert await _in_doubt_since(old, before) == {
        "LUZZO",
        "SUMUP LUZZO",
        "SUMUP TRUX",
        "SUMUP ZIRCO",
        "TRUX NORTE",
    }


async def test_only_the_last_choice_of_a_movement_teaches_when_moving(
    old: OldDatabase, ana: Person
) -> None:
    food, fun = await _two_categories(old)
    salary = await ana.category("Sueldo", "income")
    # They changed their mind, and the last time it was about that movement alone.
    for name, last in (("ZIRIO", fun), ("TRAMBO", salary)):
        movement = await ana.movement(f"COMPRA {name}, MADRID ES")
        for category in (food, last):
            await ana.correction(movement, category, cleaned_merchant=name)
        await ana.rule(name, food, times=0)

    await old.upgrade()

    assert await old.rows(LEARNED) == [
        ("TRAMBO", False, food, True),
        ("ZIRIO", False, fun, False),
    ]


# ── What of that is left in the version before ───────────────────────────────

RULES = "SELECT merchant_name, category_id, is_ambiguous FROM merchant_mappings"


async def test_a_rule_is_in_doubt_after_changing_a_choice(
    old: OldDatabase, ana: Person
) -> None:
    food, fun = await _two_categories(old)
    names = ("ZIRIO", "TRAMBO", "ZARBO", "LUMBRA")
    for name in names:
        await ana.taught(f"COMPRA {name}, MADRID ES", name, food)
    movements = {
        description: id_
        for id_, description in await old.rows(
            "SELECT id, description FROM transactions"
        )
    }
    zirio, trambo, zarbo, _ = (movements[f"COMPRA {each}, MADRID ES"] for each in names)
    await old.upgrade()
    await ana.says(zirio, fun)
    # Twice, and it ends as it was.
    await ana.says(trambo, fun)
    await ana.says(trambo, food)
    # The first one is now only about itself, so the other one says it all.
    await ana.says(zarbo, food, only_this=True)
    await ana.says(await ana.movement("COMPRA ZARBO, MADRID ES"), fun)

    await old.go_back()

    assert set(await old.rows(RULES)) == {
        ("ZIRIO", food, True),
        ("TRAMBO", food, True),
        ("ZARBO", food, True),
        ("LUMBRA", food, False),
    }
    await old.upgrade()
    assert ("ZIRIO", False, fun, False) in await old.rows(LEARNED)


@pytest.mark.parametrize("has_old_rule", [True, False])
@pytest.mark.parametrize("order", ["all, one", "one, all", "one, all from another"])
async def test_a_choice_for_one_movement_does_not_hide_the_one_for_all(
    old: OldDatabase, ana: Person, order: str, has_old_rule: bool
) -> None:
    """The next purchase has no category in the version before."""
    food, fun = await _two_categories(old)
    if has_old_rule:
        await ana.taught("COMPRA NERIO, MADRID ES, TARJ. *4321", "NERIO", food)
    else:
        await ana.movement("COMPRA NERIO, MADRID ES, TARJ. *4321")
    ((first,),) = await old.rows("SELECT id FROM transactions")
    another = await ana.movement("COMPRA NERIO, MADRID ES, TARJ. *4321")
    await old.upgrade()
    health = await ana.category("Dentista")
    if order == "all, one":
        await ana.says(first, fun)
    await ana.says(first, health, only_this=True)
    if order != "all, one":
        await ana.says(another if "another" in order else first, fun)
    assert await old.rows(LEARNED) == [("NERIO", False, fun, False)]

    await old.go_back()

    assert await old.rows(RULES) == [("NERIO", food, True)] * has_old_rule
    await old.upgrade()
    # What they said of the first one before is not about it alone there.
    is_ambiguous = has_old_rule and "another" in order
    assert await old.rows(LEARNED) == [("NERIO", False, fun, is_ambiguous)]


async def test_a_rule_is_in_doubt_if_another_shop_with_its_name_says_other(
    old: OldDatabase, ana: Person
) -> None:
    food, fun = await _two_categories(old)
    salary = await ana.category("Sueldo", "income")
    await ana.taught("COMPRA PIEDRA AGUA SUR, SORIA ES", "PIEDRA AGUA", food)
    # The movements of this one are gone, but not its rule.
    await ana.rule("KIOSKO VIEJO", food)
    await ana.taught("COMPRA LUMBRA, SORIA ES", "LUMBRA", food)
    await old.upgrade()
    for description, amount, category in (
        ("COMPRA PIEDRA AGUA NORTE, SORIA ES", -10, fun),
        ("COMPRA KIOSKO VIEJO DOS, SORIA ES", -10, fun),
        ("TRANSFERENCIA DE LUMBRA SL", 900, salary),
        # Nobody had said anything of these.
        ("COMPRA TRUX NORTE UNO, SORIA ES", -10, fun),
        ("COMPRA TRUX NORTE DOS, SORIA ES", -10, fun),
    ):
        await ana.says(await ana.movement(description, amount), category)

    await old.go_back()

    assert sorted(await old.rows(RULES)) == [
        ("KIOSKO VIEJO", food, True),
        ("LUMBRA", food, True),
        ("PIEDRA AGUA", food, True),
    ]


async def test_a_choice_is_about_all_the_names_of_its_shop(
    old: OldDatabase, ana: Person
) -> None:
    """The version before has another merchant for each way of writing the same shop."""
    food, fun = await _two_categories(old)
    await ana.rule("LUZZO", food)
    await ana.rule("SUMUP LUZZO", food)
    luzzo = await ana.movement("COMPRA LUZZO, SORIA ES")
    await ana.movement("SumUp *Luzzo")
    await ana.taught("COMPRA ZARBO, SORIA ES", "ZARBO", food)
    await ana.taught("COMPRA TRAMBO, SORIA ES", "TRAMBO", food, fun)
    untouched = (
        "SELECT * FROM merchant_mappings WHERE merchant_name IN ('ZARBO', 'TRAMBO')"
    )
    before = await old.rows(untouched)
    await old.upgrade()
    await ana.says(luzzo, fun)

    await old.go_back()

    assert sorted(await old.rows(RULES)) == [
        ("LUZZO", food, True),
        ("SUMUP LUZZO", food, True),
        ("TRAMBO", fun, True),
        ("ZARBO", food, False),
    ]
    assert sorted(await old.rows(untouched)) == sorted(before)


async def test_a_shop_does_not_give_its_category_to_another_one_when_going_back(
    old: OldDatabase, ana: Person
) -> None:
    food, fun = await _two_categories(old)
    beto = await Person.sign_up(old)
    health = await beto.category("Dentista")
    card = "COMPRA {}, MADRID ES, TARJ. *4321".format
    # The bank says that the creditor is any pharmacy: it is no merchant of now.
    pharmacy = await ana.movement(
        card("PLAZA NORTE FARMACIA"), creditor_name="FARMACIA"
    )
    await ana.correction(pharmacy, food, cleaned_merchant="PLAZA NORTE")
    await ana.rule("PLAZA NORTE", food)
    # Nothing is left of this one but its rule.
    await ana.rule("KIOSKO VIEJO", food)
    for name in ("PLAZA NORTE", "KIOSKO VIEJO"):
        await beto.rule(name, health)
    of_beto = "SELECT * FROM merchant_mappings WHERE user_id = :id ORDER BY id"
    before = await old.rows(of_beto, id=beto.id)
    await old.upgrade()
    for name in ("KIOSKO VIEJO", "PLAZA NORTE"):
        await ana.movement(card(f"SUMUP *{name}"))
        await ana.movement(card(f"{name} ZAPATERIA"))
        last = await ana.movement(card(f"SUMUP *{name} ZAPATERIA"))
        await ana.says(last, fun)

    await old.go_back()

    assert sorted(await old.rows(f"{RULES} WHERE user_id = :id", id=ana.id)) == [
        ("KIOSKO VIEJO", food, True),
        ("PLAZA NORTE", food, True),
    ]
    assert await old.rows(of_beto, id=beto.id) == before


async def test_a_choice_counts_for_every_way_of_writing_its_shop(
    old: OldDatabase,
) -> None:
    """Also if the rule or the choice are left without movements with their name."""
    food, fun = await _two_categories(old)
    cases = (
        ("KIOSKO VIEJO", "COMPRA SUMUP *KIOSKO VIEJO, MADRID ES, TARJ. *4321"),
        ("KIOSKO VIEJO", "SumUp *Kiosko Viejo Dos"),
        ("SUMUP KIOSKO", "COMPRA KIOSKO VIEJO, SORIA ES"),
        ("LUZZO", "SumUp *Luzzo"),
        ("SUMUP LUZZO", "COMPRA LUZZO, SORIA ES"),
        ("LUZZO", "CARD PAYMENT TO LUZZO"),
        ("CARD PAYMENT", "COMPRA LUZZO, SORIA ES"),
        ("LUZZO COM", "COMPRA LUZZO, SORIA ES"),
        ("LUZZO246SUR 0012", "SumUp *Luzzo"),
        ("LUZZO&CO", "SumUp *Luzzo"),
        ("GRNTEX", "SumUp *Grøntex"),
    )
    people = {}
    for name, description in cases:
        for is_gone in (False, True):
            person = await Person.sign_up(old)
            await person.rule(name, food)
            await person.rule("NERIO", food)
            people[person] = (name, description, is_gone)
    # This one comes from a refund, that is still there.
    person = await Person.sign_up(old)
    refund = await person.movement("COMPRA LUZZO, SORIA ES", 10)
    await person.correction(refund, food, cleaned_merchant="LUZZO")
    await person.rule("LUZZO", food)
    await person.rule("NERIO", food)
    people[person] = ("LUZZO", "SumUp *Luzzo", False)
    await old.upgrade()
    for person, (_, description, is_gone) in people.items():
        movement = await person.movement(description)
        await person.says(movement, fun)
        if is_gone:
            await person.forgets(movement)

    await old.go_back()

    for person, case in people.items():
        rules = await old.rows(f"{RULES} WHERE user_id = :id", id=person.id)
        expected = {(case[0], food, True), ("NERIO", food, False)}
        assert set(rules) == expected, case


async def test_a_doubt_stays_when_the_choice_that_made_it_is_gone(
    old: OldDatabase, ana: Person
) -> None:
    food, fun = await _two_categories(old)
    await ana.taught("COMPRA ZARBO, MADRID ES", "ZARBO", food)
    await old.upgrade()
    movement = await ana.movement("COMPRA ZARBO, MADRID ES")
    await ana.says(movement, fun)
    await ana.forgets(movement)
    assert await old.rows(LEARNED) == [("ZARBO", False, fun, True)]

    await old.go_back()

    assert await old.rows(RULES) == [("ZARBO", food, True)]


async def test_the_rules_of_the_expenses_and_of_the_income_do_not_contradict_each_other(
    old: OldDatabase, ana: Person
) -> None:
    food, _ = await _two_categories(old)
    salary = await ana.category("Sueldo", "income")
    # The expenses of a merchant have the name of the rule of its income.
    await ana.taught("SumUp *Lumbra", "SUMUP LUMBRA", food)
    await ana.movement("COMPRA LUMBRA, SORIA ES")
    await ana.taught("TRANSFERENCIA DE LUMBRA SL", "LUMBRA", salary, amount=900)
    before = await old.everything()

    await old.upgrade()

    assert [(row[0], row[2]) for row in await old.rows(LEARNED)] == [
        ("LUMBRA", food),
        ("LUMBRA", salary),
    ]
    await old.go_back()
    assert await old.everything() == before


async def test_the_version_before_only_keeps_what_the_user_said_since_then(
    old: OldDatabase, ana: Person
) -> None:
    food, fun = await _two_categories(old)
    await ana.taught("COMPRA ZARBO, MADRID ES", "ZARBO", food)
    await ana.taught("COMPRA LUMBRA, MADRID ES", "LUMBRA", food)
    await ana.taught("COMPRA FUXIA, MADRID ES", "FUXIA", food)
    before = await old.everything()
    await old.upgrade()
    # The last ones are only for one movement.
    for description, category, only_this in (
        ("COMPRA PIEDRA AGUA NORTE, MADRID ES", fun, False),
        ("COMPRA ZARBO, MADRID ES", food, False),
        ("COMPRA LUMBRA, MADRID ES", fun, False),
        ("COMPRA FUXIA, MADRID ES", fun, True),
        ("COMPRA FUXIA, MADRID ES", None, True),
    ):
        await ana.says(await ana.movement(description), category, only_this=only_this)

    await old.go_back()

    assert await old.rows(
        "SELECT merchant_name, category_id, confidence, is_ambiguous "
        "FROM merchant_mappings ORDER BY 1"
    ) == [
        ("FUXIA", food, 1, False),
        ("LUMBRA", food, 0, True),
        ("ZARBO", food, 1, False),
    ]
    assert await old.rows(
        "SELECT cleaned_merchant, count(*) FROM category_corrections "
        "GROUP BY 1 ORDER BY 1"
    ) == [("FUXIA", 1), ("LUMBRA", 2), ("PIEDRA AGUA", 1), ("ZARBO", 2)]
    # The others are the same ones, and the movements keep what the user chose.
    after = (await old.everything())["merchant_mappings"]
    assert [row for row in before["merchant_mappings"] if row not in after] == [
        row for row in before["merchant_mappings"] if row["merchant_name"] == "LUMBRA"
    ]
    assert await old.rows(
        "SELECT category_id FROM transactions WHERE description LIKE '%FUXIA%' "
        "ORDER BY created_at"
    ) == [(None,), (fun,), (None,)]


# How the bank writes each movement, its creditor and its amount, and which merchant it
# is in the version before and in this one. The one of 10 is a refund.
WRITTEN = (
    ("COMPRA PLAZA NORTE FARMACIA, SORIA ES", "FARMACIA", -10, "PLAZA NORTE", None),
    ("COMPRA PLAZA NORTE UNO, SORIA ES", None, -10, "PLAZA NORTE", "PLAZA NORTE UNO"),
    ("SumUp *Plaza Norte Uno", None, -10, "SUMUP PLAZA", "PLAZA NORTE UNO"),
    ("SumUp *Plaza Norte Dos", None, -10, "SUMUP PLAZA", "PLAZA NORTE DOS"),
    ("COMPRA KIOSKO VIEJO, SORIA ES", None, -10, "KIOSKO VIEJO", "KIOSKO VIEJO"),
    ("SumUp *Kiosko Viejo", None, -10, "SUMUP KIOSKO", "KIOSKO VIEJO"),
    ("COMPRA KIOSKO VIEJO DOS", None, -10, "KIOSKO VIEJO", "KIOSKO VIEJO DOS"),
    ("SumUp *Kiosko Viejo Dos", None, -10, "SUMUP KIOSKO", "KIOSKO VIEJO DOS"),
    ("COMPRA LUMBRA, SORIA ES", None, -10, "LUMBRA", "LUMBRA"),
    ("COMPRA LUMBRA II, SORIA ES", None, -10, "LUMBRA", "LUMBRA II"),
    ("SumUp *Lumbra", None, -10, "SUMUP LUMBRA", "LUMBRA"),
    ("TRANSFERENCIA DE LUMBRA SL", None, 900, "LUMBRA", "LUMBRA"),
    ("COMPRA LUZZO, SORIA ES", None, -10, "LUZZO", "LUZZO"),
    ("COMPRA LUZZO, SORIA ES", None, 10, "LUZZO", "LUZZO"),
    ("SumUp *Luzzo", None, -10, "SUMUP LUZZO", "LUZZO"),
    ("CARD PAYMENT TO LUZZO", None, -10, "CARD PAYMENT", "LUZZO"),
    ("COMPRA GRØNTEX, SORIA ES", None, -10, "GRNTEX", "GRONTEX"),
    ("SumUp *Grøntex", None, -10, "SUMUP GRNTEX", "GRONTEX"),
)


class _Anybody:
    """Someone that does things at random."""

    def __init__(
        self,
        person: Person,
        chance: random.Random,
        categories: dict[bool, list[uuid.UUID]],
    ) -> None:
        self.person = person
        self._chance = chance
        self._categories = categories
        # Its place in WRITTEN.
        self._movements: dict[uuid.UUID, int] = {}
        # What they said to the version of now of all the movements of a merchant.
        self.said: dict[tuple[str | None, int], set[uuid.UUID]] = defaultdict(set)

    async def _moves(self) -> uuid.UUID:
        place = self._chance.randrange(len(WRITTEN))
        description, creditor, amount, *_ = WRITTEN[place]
        id_ = await self.person.movement(description, amount, creditor_name=creditor)
        self._movements[id_] = place
        return id_

    async def _sometimes_forgets(self, movement: uuid.UUID) -> None:
        if self._chance.random() < 0.3:
            await self.person.forgets(movement)
            _, _, amount, _, now = WRITTEN[self._movements.pop(movement)]
            if now is None:
                # Nothing is left of what they said: that was of no merchant.
                self.said.pop((now, amount), None)

    async def corrects(self) -> None:
        """In the version before, that has one rule for each of its merchants."""
        said: dict[str, list[uuid.UUID]] = defaultdict(list)
        for _ in range(self._chance.randrange(1, 6)):
            movement = await self._moves()
            _, _, amount, before, _ = WRITTEN[self._movements[movement]]
            category = self._chance.choice(self._categories[amount == 900])
            await self.person.correction(movement, category, cleaned_merchant=before)
            said[before].append(category)
            await self._sometimes_forgets(movement)
        for name, each in said.items():
            await self.person.rule(name, each[0], 0 if len(set(each)) > 1 else 1)

    async def chooses(self) -> None:
        """In the version of now."""
        for _ in range(self._chance.randrange(6)):
            is_new = not self._movements or self._chance.random() < 0.6
            movement = (
                await self._moves()
                if is_new
                else self._chance.choice(list(self._movements))
            )
            _, _, amount, _, now = WRITTEN[self._movements[movement]]
            choices = self._categories[amount == 900]
            category = self._chance.choice([*choices, *choices, None])
            only_this = self._chance.random() < 0.3
            await self.person.says(movement, category, only_this=only_this)
            if category and not only_this:
                self.said[now, amount].add(category)
            await self._sometimes_forgets(movement)

    async def buys(self, db: AsyncSession) -> list[uuid.UUID | None]:
        """What the version of now says of a new movement of each kind."""
        movements = [
            Transaction(description=text, creditor_name=creditor, amount=amount)
            for text, creditor, amount, *_ in WRITTEN
        ]
        await categorize_batch(db, movements, self.person.id)
        return [each.category_id for each in movements]


async def test_going_back_gives_no_category_that_the_user_no_longer_wants(
    old: OldDatabase,
) -> None:
    """Whatever they did, a new movement has the same one as before, or a gap."""
    food, fun = await _two_categories(old)
    salary, gift = [
        await old.add("categories", name=name, type="income", icon="x", color="#123456")
        for name in ("Sueldo", "Regalos")
    ]
    # They repeat the first one more, so that both versions can agree.
    categories = {False: [food, food, food, fun], True: [salary, gift]}
    chance = random.Random(7)  # noqa: S311
    people = [
        _Anybody(await Person.sign_up(old), chance, categories) for _ in range(60)
    ]
    for each in people:
        await each.corrects()
    before = (await old.everything())["merchant_mappings"]
    await old.upgrade()
    for each in people:
        await each.chooses()
    async with old.session() as db:
        bought = {each: await each.buys(db) for each in people}

    await old.go_back()

    # There is no other rule, and the ones that are not in doubt are the same.
    after = (await old.everything())["merchant_mappings"]
    assert len(after) == len(before)
    for was, now in zip(before, after, strict=True):
        assert now in (was, was | {"is_ambiguous": True, "confidence": 0})
    # That version only uses a rule for the movements of the type of its category.
    rules = {
        (row["user_id"], row["merchant_name"]): uuid.UUID(row["category_id"])
        for row in after
        if not row["is_ambiguous"]
    }
    seen = defaultdict(int)
    for each in people:
        for (_, _, amount, name, merchant), now in zip(
            WRITTEN, bought[each], strict=True
        ):
            category = rules.get((str(each.person.id), name))
            if category not in categories[amount > 0]:
                category = None
            if said := each.said.get((merchant, amount)):
                # It does not learn from what is of no merchant.
                expected = {now} if merchant else said
                assert category is None or {category} == expected, (name, merchant)
                seen["a gap" if category is None else "the same"] += 1
    assert min(seen["a gap"], seen["the same"], len(rules)) > 10, seen


async def test_stored_movements_have_no_profile_yet(
    old: OldDatabase, ana: Person
) -> None:
    """The history is filled in later, once the user has seen what would change."""
    await ana.movement("COMPRA KIOSK INVENTADO, MADRID ES")

    await old.upgrade()

    assert await old.rows("SELECT merchant_key FROM transactions") == [(None,)]
    assert await old.rows("SELECT key FROM merchants") == []
    await old.go_back()
    assert await old.rows("SELECT count(*) FROM transactions") == [(1,)]
