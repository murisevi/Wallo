"""What a correction teaches, and what it leaves alone. Every name is made up."""

import uuid
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.banking.models import BankAccount
from app.categories.models import Category, CategoryCorrection, LearnedCategory
from app.categories.service import accept_suggestions, categorize_batch
from app.transactions.models import Transaction
from app.transfers.models import Transfer
from tests.categories import test_learning
from tests.categories.test_cascade import movement
from tests.categories.test_learning import category, correct, names_of

db = test_learning.db
account = test_learning.account
owner = test_learning.owner

PEOPLE = "Pagos a personas"
FOOD, BARS = "Alimentación", "Restaurantes y Bares"


async def store(
    db: AsyncSession, account: BankAccount, *movements: tuple[str, dict[str, Any]]
) -> list[Transaction]:
    """Movements as a sync stores them."""
    stored = [
        movement(account, description, **fields) for description, fields in movements
    ]
    await categorize_batch(db, stored, account.user_id)
    db.add_all(stored)
    await db.flush()
    return stored


async def read(owner: AsyncClient, movement: Transaction) -> dict[str, Any]:
    """What the web receives of it."""
    response = await owner.post("/api/v1/transactions/search", json={})
    assert response.status_code == 200, response.text
    [row] = [
        each
        for each in response.json()["transactions"]
        if each["id"] == str(movement.id)
    ]
    return dict(row)


async def count_rules(db: AsyncSession) -> int:
    return await db.scalar(select(func.count(LearnedCategory.merchant_key))) or 0


SENT: dict[str, Any] = {"code": "TRANSFER"}
RECEIVED: dict[str, Any] = {"code": "TRANSFER", "amount": "9.99"}
CARD: dict[str, Any] = {"code": "CARD_PAYMENT"}


async def test_what_somebody_is_paid_for_changes_each_time(
    db: AsyncSession, account: BankAccount
) -> None:
    dinner, before = await store(
        db, account, ("To Ana Inventada", SENT), ("To Ana Inventada", SENT)
    )

    assert await correct(db, dinner, BARS, apply_to_similar=None) == 0

    [later] = await store(db, account, ("To Ana Inventada", SENT))
    assert await names_of(db, [dinner, before, later]) == [BARS, PEOPLE, PEOPLE]
    assert await count_rules(db) == 0
    [kept] = (await db.scalars(select(CategoryCorrection))).all()
    assert kept.is_one_off


async def test_unless_the_user_says_that_it_does_not(
    db: AsyncSession, account: BankAccount
) -> None:
    dinner, before, received = await store(
        db,
        account,
        ("To Ana Inventada", SENT),
        ("To Ana Inventada", SENT),
        ("From Ana Inventada", RECEIVED),
    )

    assert await correct(db, dinner, BARS, apply_to_similar=True) == 1

    later, back = await store(
        db, account, ("To Ana Inventada", SENT), ("From Ana Inventada", RECEIVED)
    )
    assert await names_of(db, [dinner, before, later]) == [BARS] * 3
    # What they give back is never a dinner.
    assert await names_of(db, [received, back]) == ["Transferencias recibidas"] * 2


@pytest.mark.parametrize(
    ("description", "fields", "scope"),
    [
        ("Zapatería Inventada", CARD, "merchant_default"),
        ("Zapatería Inventada", {"code": "CARD_REFUND", "amount": "5"}, None),
        ("Amazon", CARD, "single_default"),
        # Something that is known, with the name of a shop that sells everything.
        ("Amazon Prime", CARD, "merchant_default"),
        ("To Ana Inventada", SENT, "single_default"),
        ("From Ana Inventada", RECEIVED, "single_default"),
        ("Paypal", CARD, "single_only"),
        ("Cash withdrawal at Banco Inventado", {"code": "ATM"}, None),
        ("Plan fee", {"code": "CHARGE"}, None),
    ],
)
async def test_what_is_offered_is_what_is_done(
    db: AsyncSession,
    account: BankAccount,
    owner: AsyncClient,
    description: str,
    fields: dict[str, Any],
    scope: str | None,
) -> None:
    payment, other = await store(db, account, *[(description, fields)] * 2)
    await db.commit()

    row = await read(owner, payment)
    if scope:
        assert row["correction_scope"] == scope
    follows = row["correction_scope"] == "merchant_default"
    has_income = float(row["amount"]) > 0
    chosen = await category(db, "Otros ingresos" if has_income else "Mascotas")

    response = await owner.patch(
        f"/api/v1/categories/transactions/{payment.id}/category",
        json={"category_id": str(chosen)},
    )
    assert response.status_code == 200, response.text
    assert response.json()["also_updated"] == int(follows)
    await db.refresh(other)
    assert (other.category_id == chosen) is follows

    # And with the box ticked it is for all of them, if they can be told apart.
    asked = await owner.patch(
        f"/api/v1/categories/transactions/{payment.id}/category",
        json={"category_id": str(chosen), "apply_to_similar": True},
    )
    assert asked.status_code == 200
    await db.refresh(other)
    assert (other.category_id == chosen) is (row["correction_scope"] != "single_only")


async def test_a_transfer_teaches_nothing(
    db: AsyncSession, account: BankAccount, owner: AsyncClient
) -> None:
    """The user can still give it a category, for the day when it is undone."""
    sent, received, other = await store(
        db,
        account,
        ("To Ana Inventada", SENT),
        ("From Ana Inventada", RECEIVED),
        ("To Ana Inventada", SENT),
    )
    db.add(
        Transfer(
            user_id=account.user_id,
            outflow_id=sent.id,
            inflow_id=received.id,
            reason="manual",
        )
    )
    await db.commit()

    row = await read(owner, sent)
    assert row["correction_scope"] == "single_only"
    assert await correct(db, sent, BARS, apply_to_similar=True) == 0
    assert await names_of(db, [sent, other]) == [BARS, PEOPLE]
    assert await count_rules(db) == 0


async def test_a_present_says_nothing_of_the_shop(
    db: AsyncSession, account: BankAccount
) -> None:
    flowers, other = await store(
        db, account, *[("Floristería Inventada", CARD), ("Floristería Inventada", CARD)]
    )

    assert await correct(db, flowers, "Regalos", apply_to_similar=None) == 0
    assert await count_rules(db) == 0
    assert await correct(db, flowers, "Regalos", apply_to_similar=True) == 1
    assert await names_of(db, [flowers, other]) == ["Regalos"] * 2


async def test_only_this_one_stops_teaching(
    db: AsyncSession, account: BankAccount
) -> None:
    """The last choice of a movement counts, also if it is only about itself."""
    first, second = await store(db, account, *[("Zapatería Inventada", CARD)] * 2)
    await correct(db, first, "Mascotas", apply_to_similar=None)
    await correct(db, first, "Salud", apply_to_similar=False)

    # So what it said before does not contradict this.
    await correct(db, second, "Educación", apply_to_similar=None)

    [rule] = (await db.scalars(select(LearnedCategory))).all()
    assert not rule.is_ambiguous
    assert rule.category_id == await category(db, "Educación")
    assert await names_of(db, [first, second]) == ["Salud", "Educación"]


async def test_accepting_many_does_not_go_further_than_what_was_seen(
    db: AsyncSession, account: BankAccount
) -> None:
    shop, same_shop, mixed, same_mixed = await store(
        db,
        account,
        *[("Bar Inventado", CARD)] * 2,
        *[("Glovo", CARD)] * 2,
    )
    bars = await category(db, BARS)
    assert {each.suggested_category_id for each in (shop, mixed)} == {bars}

    result = await accept_suggestions(
        db, account.user_id, {shop.id: bars, mixed.id: bars}
    )

    assert result == {"accepted": 2, "skipped": 0, "also_updated": 1}
    assert await names_of(db, [shop, same_shop, mixed]) == [BARS] * 3
    assert await names_of(db, [same_mixed]) == [None]
    assert await count_rules(db) == 1


async def test_what_cannot_be_accepted_is_left_out(
    db: AsyncSession, account: BankAccount
) -> None:
    former = Category(name="Ocio y Cenas", icon="x", type="expense")
    db.add(former)
    await db.flush()
    old, sent, received = await store(
        db,
        account,
        ("Comercio Raro", CARD),
        ("To Ana Inventada", SENT),
        ("From Ana Inventada", RECEIVED),
    )
    for each in (old, sent):
        each.suggested_category_id = former.id
    bars = await category(db, BARS)
    sent.suggested_category_id = bars
    db.add(
        Transfer(
            user_id=account.user_id,
            outflow_id=sent.id,
            inflow_id=received.id,
            reason="manual",
        )
    )
    await db.flush()

    seen = {old.id: former.id, sent.id: bars, uuid.uuid4(): bars}
    result = await accept_suggestions(db, account.user_id, seen)

    assert result == {"accepted": 0, "skipped": 3, "also_updated": 0}
    assert await db.scalar(select(func.count(CategoryCorrection.id))) == 0


async def test_the_block_to_confirm_says_how_far_it_goes(
    db: AsyncSession, account: BankAccount, owner: AsyncClient
) -> None:
    await store(db, account, *[("Bar Inventado", CARD)] * 2, *[("Amazon", CARD)] * 2)
    await db.commit()

    response = await owner.get("/api/v1/categories/unconfirmed")

    assert response.status_code == 200, response.text
    assert {(each["date"], each["amount"]) for each in response.json()} == {
        ("2025-03-05", "-9.99")
    }
    scopes = {
        each["name"].upper(): each["correction_scope"] for each in response.json()
    }
    assert scopes == {"BAR INVENTADO": "merchant_default", "AMAZON": "single_default"}
