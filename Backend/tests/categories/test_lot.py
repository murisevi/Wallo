"""Moving what is stored to the present categories: look at it, apply it, go back."""

import asyncio
import json
import stat
import uuid
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.models import User
from app.budgets.models import Budget
from app.categories import history, lot
from app.categories.lot import LotError, parse_arguments
from app.categories.models import (
    Category,
    CategoryRun,
    CategoryRunChange,
    LearnedCategory,
    Merchant,
)
from app.categories.service import correct_category
from app.recurring_charges.models import RecurringCharge, RecurringOccurrence
from app.transactions.models import Transaction
from tests.banking.test_dashboard_cache import FakeRedis
from tests.categories import test_history
from tests.categories.test_history import (
    TODAY,
    Books,
    add_old,
    categories,
    category,
    spending,
    state,
)
from tests.conftest import TestSessionLocal
from tests.transfers.factories import add_account, add_user

db = test_history.db
books = test_history.books


@pytest.fixture
async def furniture(db: AsyncSession, books: Books) -> Books:
    """And some of the former categories: a shop of furniture, a rent, a doubt."""
    spain = books.spain
    old = {
        "furniture": await add_old(
            db, spain, "Ikea", "-100.00", has="Vivienda", method="global_dict"
        ),
        "residence": await add_old(
            db, spain, "Residex Sur", has="Vivienda", method="merchant_map"
        ),
        "presents": await add_old(
            db, spain, "Floristería Zurbax", has="Regalos", method="mcc"
        ),
        "hairdresser": await add_old(
            db, spain, "Peluqueria Zurbax", has="Otros gastos", method="keyword_rule"
        ),
        "amazon": await add_old(
            db, spain, "Amazon", has="Otros gastos", method="global_dict"
        ),
        "doubt": await add_old(db, spain, "Glovo"),
        "nothing": await add_old(db, spain, "Glovo", "0.00"),
    }
    books.movements |= old
    await db.commit()
    return books


async def email_of(db: AsyncSession, books: Books) -> str:
    email = await db.scalar(select(User.email).where(User.id == books.user_id))
    assert email
    return email


def is_private(path: Path) -> bool:
    return stat.S_IMODE(path.stat().st_mode) == 0o600


async def look(
    db: AsyncSession, books: Books, path: Path, **options: Any
) -> dict[uuid.UUID, dict[str, Any]]:
    await lot.preview(TestSessionLocal, await email_of(db, books), path, **options)
    content = json.loads(await asyncio.to_thread(path.read_text))
    return {uuid.UUID(each["id"]): each for each in content["movements"]}


NOW = {
    "furniture": "Muebles y hogar",
    "hairdresser": "Cuidado personal",
    "wrong": "Pagos a personas",
    "income": "Transferencias recibidas",
}


async def test_look_apply_and_go_back(
    db: AsyncSession,
    furniture: Books,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    before, had = await state(db), await categories(db, furniture)
    spent = await spending(db, furniture)
    ids, path = furniture.movements, tmp_path / "lot.json"

    seen = await look(db, furniture, path)

    assert await state(db) == before
    assert await db.scalar(select(func.count(CategoryRun.id))) == 0
    assert is_private(path)
    assert {ids[name]: "moves" if had[name] else "fills" for name in NOW} | {
        ids["doubt"]: "suggests"
    } == {id_: each["kind"] for id_, each in seen.items()}
    shown = capsys.readouterr().out
    assert "Vivienda → Muebles y hogar" in shown
    # The florist and the shop with everything stay where they were.
    assert "Conservan una categoría que Wallo no daría ahora: 3" in shown

    redis = FakeRedis()
    number = await lot.apply(TestSessionLocal, path, redis)

    assert number is not None
    assert await categories(db, furniture) == had | NOW
    assert await spending(db, furniture) == spent
    assert redis.deleted == [f"dashboard:{furniture.user_id}"]
    after = await state(db)
    assert {id_ for id_ in after if after[id_] != before[id_]} == set(seen)

    # Once more changes nothing, not even with a new preview.
    assert await lot.apply(TestSessionLocal, path) is None
    assert await look(db, furniture, tmp_path / "again.json") == {}
    assert await lot.apply(TestSessionLocal, tmp_path / "again.json") is None
    assert await state(db) == after

    await history.undo(TestSessionLocal, number)
    assert await state(db) == before


async def test_what_the_user_does_later_survives(
    db: AsyncSession, furniture: Books, tmp_path: Path
) -> None:
    path = tmp_path / "lot.json"
    await look(db, furniture, path)
    number = await lot.apply(TestSessionLocal, path)
    assert number is not None
    ids = furniture.movements
    await correct_category(
        db, furniture.user_id, ids["furniture"], await category(db, "Regalos")
    )
    blank = await db.get(Transaction, ids["hairdresser"], populate_existing=True)
    assert blank
    blank.category_id = None
    blank.is_manually_corrected = True
    await db.commit()

    await history.undo(TestSessionLocal, number)

    names = await categories(db, furniture)
    assert (names["furniture"], names["hairdresser"]) == ("Regalos", None)
    assert (names["wrong"], names["income"]) == ("Suscripciones", None)
    # What went back is only proposed again if somebody asks for it.
    assert await look(db, furniture, tmp_path / "next.json") == {}
    again = await look(db, furniture, tmp_path / "asked.json", include_undone=True)
    assert set(again) == {ids[name] for name in ("wrong", "income", "doubt")}
    assert await lot.apply(TestSessionLocal, tmp_path / "asked.json")
    assert (await categories(db, furniture))["wrong"] == "Pagos a personas"


async def test_a_line_can_be_left_out(
    db: AsyncSession, furniture: Books, tmp_path: Path
) -> None:
    path = tmp_path / "lot.json"
    await look(db, furniture, path)
    content = json.loads(path.read_text())
    wanted = str(furniture.movements["furniture"])
    content["movements"] = [e for e in content["movements"] if e["id"] == wanted]
    path.write_text(json.dumps(content))
    had = await categories(db, furniture)

    await lot.apply(TestSessionLocal, path)

    assert await categories(db, furniture) == had | {"furniture": "Muebles y hogar"}


async def change_shop(db: AsyncSession, books: Books) -> None:
    """The user teaches the shop meanwhile."""
    db.add(
        LearnedCategory(
            user_id=books.user_id,
            merchant_key="IKEA",
            is_income=False,
            category_id=await category(db, "Mascotas"),
        )
    )


async def change_movement(db: AsyncSession, books: Books) -> None:
    movement = await db.get(Transaction, books.movements["hairdresser"])
    assert movement
    movement.category_id = await category(db, "Salud")
    movement.is_manually_corrected = True


async def disconnect(db: AsyncSession, books: Books) -> None:
    from app.banking.models import BankConnection

    connection = await db.get(BankConnection, books.spain.connection_id)
    assert connection
    connection.status = "disconnected"


async def remove(db: AsyncSession, books: Books) -> None:
    await db.execute(
        delete(Transaction).where(Transaction.id == books.movements["furniture"])
    )


@pytest.mark.parametrize(
    "meanwhile", [change_shop, change_movement, disconnect, remove]
)
async def test_if_something_has_changed_nothing_is_applied(
    db: AsyncSession, furniture: Books, tmp_path: Path, meanwhile: Any
) -> None:
    path = tmp_path / "lot.json"
    await look(db, furniture, path)
    await meanwhile(db, furniture)
    await db.commit()
    before = await state(db)

    with pytest.raises(LotError, match="No se ha aplicado nada"):
        await lot.apply(TestSessionLocal, path)

    assert await state(db) == before
    assert await db.scalar(select(func.count(CategoryRunChange.transaction_id))) == 0


async def test_the_file_cannot_ask_for_anything_else(
    db: AsyncSession, furniture: Books, tmp_path: Path
) -> None:
    """Neither another category nor the movement of another user."""
    path = tmp_path / "lot.json"
    seen = await look(db, furniture, path)
    stranger = await add_account(db, await add_user(db), "Banco Uno")
    theirs = await add_old(db, stranger, "Ikea", has="Vivienda", method="global_dict")
    pets = str(await category(db, "Mascotas"))
    await db.commit()
    before = await state(db)
    content = json.loads(path.read_text())
    mine = seen[furniture.movements["furniture"]]

    for entry in (
        mine | {"after": mine["after"] | {"category_id": pets}},
        mine | {"id": str(theirs)},
        mine | {"id": str(furniture.movements["residence"])},
    ):
        path.write_text(json.dumps(content | {"movements": [entry]}))
        with pytest.raises(LotError, match="No se ha aplicado nada"):
            await lot.apply(TestSessionLocal, path)

    for broken in (
        "{",
        "[]",
        "{}",
        json.dumps(content | {"format": 0}),
        json.dumps(content | {"movements": [mine, mine]}),
        json.dumps(content | {"movements": [{"id": "x"}]}),
    ):
        path.write_text(broken)
        with pytest.raises(LotError):
            await lot.apply(TestSessionLocal, path)
    with pytest.raises(LotError):
        await lot.apply(TestSessionLocal, tmp_path / "missing.json")
    assert await state(db) == before


async def test_where_the_file_can_be(
    db: AsyncSession, books: Books, tmp_path: Path
) -> None:
    (tmp_path / "repo" / ".git").mkdir(parents=True)
    (tmp_path / "repo" / "docs").mkdir()
    email = await email_of(db, books)
    there = tmp_path / "lot.json"
    there.write_text("mine")

    for path in (tmp_path / "repo" / "docs" / "lot.json", there, tmp_path / "no" / "x"):
        with pytest.raises(LotError):
            await lot.preview(TestSessionLocal, email, path)
    assert there.read_text() == "mine"
    with pytest.raises(LotError, match="ningún usuario"):
        await lot.preview(TestSessionLocal, "nobody@example.com", tmp_path / "other")


async def test_nothing_else_changes(
    db: AsyncSession,
    furniture: Books,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Rules, profiles, limits and series: they are only counted."""
    user_id, home = furniture.user_id, await category(db, "Vivienda")
    former = Category(name="Ocio y Cenas", icon="x", type="expense")
    other = await add_account(db, await add_user(db), "Banco Uno")
    db.add(former)
    await db.flush()
    series = RecurringCharge(
        user_id=user_id,
        merchant_key="ikea",
        display_name="Ikea",
        amount=Decimal("100.00"),
        periodicity="MONTHLY",
        next_predicted_date=TODAY,
        last_seen_date=TODAY,
        category_id=home,
    )
    budget = Budget(
        user_id=user_id,
        category_id=home,
        amount_limit=Decimal("500.00"),
        month=TODAY.month,
        year=TODAY.year,
    )
    rule = LearnedCategory(
        user_id=user_id,
        merchant_key="KLUB ZURBAX",
        is_income=False,
        category_id=former.id,
    )
    shop = Merchant(key="KLUB", name="Klub", payment_type="card", status="pending")
    db.add_all([series, budget, rule, shop])
    await db.flush()
    db.add(
        RecurringOccurrence(
            user_id=user_id,
            charge_id=series.id,
            transaction_id=furniture.movements["furniture"],
        )
    )
    theirs = await add_old(db, other, "Ikea", has="Vivienda", method="global_dict")
    await db.commit()

    path = tmp_path / "lot.json"
    seen = await look(db, furniture, path)
    shown = capsys.readouterr().out
    await lot.apply(TestSessionLocal, path)

    assert theirs not in seen
    assert f"{TODAY:%Y-%m}  Vivienda" in shown
    assert "-100.00 €" in shown
    assert "Pagos recurrentes con algún movimiento que cambia: 1" in shown
    assert "Comercios que el usuario tiene en una categoría antigua: 1" in shown
    # Those of all the users: the setting is the same for everyone.
    assert "Vivienda, de todos los usuarios: 2" in shown
    for each in (series, budget, rule, shop):
        await db.refresh(each)
    assert (series.category_id, budget.category_id) == (home, home)
    assert budget.amount_limit == Decimal("500.00")
    assert (rule.category_id, rule.is_ambiguous) == (former.id, False)
    assert shop.status == "pending"
    assert await lot.count_purchases_in_housing(db) == 1


async def test_a_shop_with_several_categories_is_left_alone(
    db: AsyncSession, furniture: Books, tmp_path: Path
) -> None:
    db.add(
        LearnedCategory(
            user_id=furniture.user_id,
            merchant_key="IKEA",
            is_income=False,
            category_id=await category(db, "Regalos"),
            is_ambiguous=True,
        )
    )
    await db.commit()

    seen = await look(db, furniture, tmp_path / "lot.json")

    assert furniture.movements["furniture"] not in seen


def test_the_options(capsys: pytest.CaptureFixture[str]) -> None:
    look = parse_arguments(["preview", "--user", "a@example.com", "--out", "x.json"])
    assert (look.user, look.out, look.include_undone) == (
        "a@example.com",
        Path("x.json"),
        False,
    )
    assert parse_arguments(["apply", "x.json"]).file == Path("x.json")
    for wrong in ([], ["preview"], ["apply"], ["preview", "--user", "a"]):
        with pytest.raises(SystemExit):
            parse_arguments(wrong)
    capsys.readouterr()
