"""How far a correction goes, and what is left for the user to say."""

import uuid
from collections.abc import AsyncGenerator
from datetime import datetime, timedelta, timezone
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.models import User
from app.banking.models import BankAccount
from app.categories import service
from app.categories.merchant_name import is_specific, merchant_key
from app.categories.models import Category, CategoryCorrection, Merchant
from app.categories.seed import seed_default_categories
from app.categories.service import categorize_batch, correct_category
from app.dependencies import get_current_user
from app.main import app
from app.refunds.models import Refund
from app.transactions.models import Transaction
from app.transactions.schemas import TransactionCategoryUpdate
from app.transactions.service import update_transaction_category
from app.transfers.models import Transfer
from tests.categories.test_cascade import movement
from tests.conftest import TestSessionLocal
from tests.transfers.factories import add_account, add_user


@pytest.fixture
async def db() -> AsyncGenerator[AsyncSession, None]:
    async with TestSessionLocal() as session:
        await seed_default_categories(session)
        yield session


@pytest.fixture
async def account(db: AsyncSession) -> BankAccount:
    return await add_account(db, await add_user(db), "Banco Inventado")


@pytest.fixture
async def owner(
    db: AsyncSession, account: BankAccount, client: AsyncClient
) -> AsyncGenerator[AsyncClient, None]:
    """The API as the user of ``account``."""
    user = await db.get(User, account.user_id)
    app.dependency_overrides[get_current_user] = lambda: user
    yield client
    app.dependency_overrides.pop(get_current_user, None)


async def add_shop(
    db: AsyncSession,
    key: str,
    *,
    brand: str | None = None,
    sells: str | None = None,
    confidence: float = 0.0,
    status: str | None = None,
) -> Merchant:
    shop = Merchant(
        key=key,
        name=key,
        payment_type="card",
        status=status or ("done" if sells else "unknown"),
        brand=brand,
        category_id=await category(db, sells) if sells else None,
        confidence=confidence,
    )
    db.add(shop)
    await db.flush()
    return shop


async def category(db: AsyncSession, name: str) -> uuid.UUID:
    id_ = await db.scalar(select(Category.id).where(Category.name == name))
    assert id_ is not None
    return id_


async def pay(db: AsyncSession, account: BankAccount, *names: str) -> list[Transaction]:
    """Card payments as a sync stores them."""
    payments = [movement(account, name, code="CARD_PAYMENT") for name in names]
    await categorize_batch(db, payments, account.user_id)
    db.add_all(payments)
    await db.flush()
    return payments


async def correct(
    db: AsyncSession,
    payment: Transaction,
    name: str,
    apply_to_similar: bool | None = True,
) -> int:
    _, also_updated = await correct_category(
        db,
        payment.user_id,
        payment.id,
        await category(db, name),
        apply_to_similar=apply_to_similar,
    )
    return also_updated


async def names_of(db: AsyncSession, payments: list[Transaction]) -> list[str | None]:
    names = []
    for payment in payments:
        await db.refresh(payment)
        names.append(
            await db.scalar(
                select(Category.name).where(Category.id == payment.category_id)
            )
        )
    return names


# ── Chains ────────────────────────────────────────────────────────────────────

NETTIX = ("Nettix Plaza Uno", "Nettix Calle Dos", "Nettix Barrio Tres")


async def add_chain(db: AsyncSession, brand: str, *names: str, **sells: str) -> None:
    for name in names:
        await add_shop(db, name.upper(), brand=brand, **sells)


async def test_a_correction_is_worth_for_the_whole_chain(
    db: AsyncSession, account: BankAccount
) -> None:
    await add_chain(db, "NETTIX", *NETTIX, sells="Alimentación")
    other_bank = await add_account(db, account.user_id, "Otro Banco", currency="DKK")
    stranger = await add_account(db, await add_user(db), "Otro Banco")
    [corrected] = await pay(db, account, NETTIX[0])
    before = await pay(db, other_bank, NETTIX[1])
    theirs = await pay(db, stranger, NETTIX[1])

    assert await correct(db, corrected, "Regalos") == 1

    after = await pay(db, other_bank, NETTIX[1], NETTIX[2])
    theirs += await pay(db, stranger, NETTIX[2])
    assert await names_of(db, before + after) == ["Regalos"] * 3
    assert before[0].categorization_method == "merchant_map"
    assert "Regalos" not in await names_of(db, theirs)


async def test_a_kind_of_shop_is_not_a_chain(
    db: AsyncSession, account: BankAccount
) -> None:
    names = ("Zurbax Uno", "Zurbax Dos")
    await add_chain(db, "FARMACIA", *names, sells="Salud")
    corrected, other = await pay(db, account, *names)

    assert await correct(db, corrected, "Regalos") == 0

    assert await names_of(db, [other, *await pay(db, account, names[1])]) == [None] * 2


@pytest.mark.parametrize(
    ("brand", "expected"),
    [
        ("NETTIX", True),
        ("FARMACIA INVENTADA", True),
        ("BAR DE LA NIT", True),
        ("FARMACIA", False),
        ("BAR", False),
        ("EL ESTANCO", False),
        ("CAFE BAR", False),
        ("PAYPAL", False),
        ("", False),
    ],
)
def test_names_of_chains(brand: str, expected: bool) -> None:
    assert is_specific(merchant_key(brand)) is expected


async def test_the_shop_itself_wins_over_its_chain(
    db: AsyncSession, account: BankAccount
) -> None:
    await add_chain(db, "NETTIX", *NETTIX, sells="Alimentación")
    first, second, third = await pay(db, account, *NETTIX)
    await correct(db, first, "Regalos")

    # Two different ones: from now on, the chain does not tell.
    assert await correct(db, second, "Ocio") == 0

    assert await names_of(db, [first, second]) == ["Regalos", "Ocio"]
    later = await pay(db, account, *NETTIX)
    assert await names_of(db, later) == ["Regalos", "Ocio", None]
    # The one that had followed the chain stays as it was.
    assert await names_of(db, [third]) == ["Regalos"]


async def test_two_chains_with_the_same_name(
    db: AsyncSession, account: BankAccount
) -> None:
    await add_shop(db, "MAYAX CENTRO", brand="MAYAX", sells="Restaurantes y Bares")
    await add_shop(db, "MAYAX PELO", brand="MAYAX", sells="Otros gastos")
    bar, hairdresser = await pay(db, account, "Mayax Centro", "Mayax Pelo")

    assert await correct(db, bar, "Regalos") == 0

    assert await names_of(db, [hairdresser]) == [None]


async def test_a_chain_wins_over_what_wallo_knows(
    db: AsyncSession, account: BankAccount
) -> None:
    """Like the corrections of a shop: the user knows better."""
    names = ("Mercadona Uno", "Mercadona Dos")
    await add_chain(db, "MERCADONA", *names, sells="Alimentación")
    [corrected] = await pay(db, account, names[0])
    await correct(db, corrected, "Regalos")

    assert await names_of(db, await pay(db, account, names[1])) == ["Regalos"]


async def test_the_refunds_of_a_chain_do_not_follow(
    db: AsyncSession, account: BankAccount
) -> None:
    await add_chain(db, "NETTIX", *NETTIX, sells="Alimentación")
    [corrected] = await pay(db, account, NETTIX[0])
    refund = movement(account, NETTIX[1], "5.00", code="CARD_REFUND")
    await categorize_batch(db, [refund], account.user_id)
    db.add(refund)
    await db.flush()

    assert await correct(db, corrected, "Regalos") == 0
    assert await names_of(db, [refund]) == ["Devoluciones"]


async def test_only_the_movements_without_a_key_are_read(
    db: AsyncSession, account: BankAccount, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The others already say which shop they are from."""
    corrected, other, *_ = await pay(
        db, account, "Kiosk Zurbax", "Kiosk Zurbax", "Kiosk Zurbax"
    )
    old = movement(account, "Kiosk Zurbax", code="CARD_PAYMENT")
    db.add(old)
    await db.flush()
    read = []
    party = service._Item.party

    def record(item: service._Item) -> service.Party:
        read.append(item)
        return party(item)

    monkeypatch.setattr(service._Item, "party", record)
    assert await correct(db, corrected, "Regalos") == 3
    assert len(read) == 2  # The one to correct and the old one
    assert await names_of(db, [other, old]) == ["Regalos"] * 2


# ── Which movements are of the same merchant ──────────────────────────────────


async def test_two_shops_that_differ_in_their_last_word(
    db: AsyncSession, account: BankAccount
) -> None:
    """The profile of one, that another user needed, is not the one of the other."""
    shoes, dentist = "Luna Norte Plaza Zapatos", "Luna Norte Plaza Dental"
    other = await add_account(db, await add_user(db), "Otro Banco")
    [first] = await pay(db, account, shoes)
    assert first.merchant_key
    await add_shop(db, first.merchant_key, sells="Ropa", confidence=0.95)
    known, unknown = (
        movement(other, name, code="CARD_PAYMENT", mcc="8021")
        for name in (shoes, dentist)
    )
    await categorize_batch(db, [known, unknown], other.user_id)
    db.add_all([known, unknown])
    await db.flush()

    assert await names_of(db, [known, unknown]) == ["Ropa", "Salud"]
    assert await correct(db, known, "Regalos") == 0
    assert await names_of(db, [unknown]) == ["Salud"]


async def test_a_kind_of_shop_is_not_a_merchant(
    db: AsyncSession, account: BankAccount
) -> None:
    one, other = await pay(db, account, "FARMACIA 101", "FARMACIA 202")
    assert await names_of(db, [one, other]) == ["Salud"] * 2

    assert await correct(db, one, "Ropa") == 0

    later = await pay(db, account, "FARMACIA 303")
    assert await names_of(db, [one, other, *later]) == ["Ropa", "Salud", "Salud"]


async def test_a_refund_does_not_contradict_a_purchase(
    db: AsyncSession, account: BankAccount
) -> None:
    [purchase] = await pay(db, account, "Zunexa")
    refunds = [
        movement(account, "Zunexa", "5.00", code="CARD_REFUND") for _ in range(3)
    ]
    db.add_all(refunds)
    await db.flush()

    await correct(db, purchase, "Salud")
    assert await correct(db, refunds[0], "Devoluciones") == 2
    assert await names_of(db, await pay(db, account, "Zunexa")) == ["Salud"]

    # Nor does Wallo give a category of expenses to what comes in.
    assert await correct(db, refunds[1], "Ropa") == 0
    later = movement(account, "Zunexa", "5.00", code="CARD_REFUND")
    await categorize_batch(db, [later], account.user_id)
    db.add(later)
    await db.flush()
    assert await names_of(db, [*refunds, later]) == [
        "Devoluciones",
        "Ropa",
        "Devoluciones",
        "Devoluciones",
    ]


async def test_a_bill_that_only_names_paypal(
    db: AsyncSession, account: BankAccount, owner: AsyncClient
) -> None:
    """The code is the one of PayPal, or of whatever was bought the first time."""
    bills = [
        movement(account, name, code="RDDT-PMDD", mcc="5411")
        for name in ("RECIBO PAYPAL EUROPE", "RECIBO PAYPAL EUROPE", "PayPal *Zunexa")
    ]
    await categorize_batch(db, bills, account.user_id)
    db.add_all(bills)
    await db.commit()

    assert await names_of(db, bills) == [None, None, "Alimentación"]
    # The page only offers to change the others if there is a way to know them.
    response = await owner.post("/api/v1/transactions/search", json={})
    assert sorted(
        (each["description"], each["has_merchant"])
        for each in response.json()["transactions"]
    ) == [
        ("PayPal *Zunexa", True),
        ("RECIBO PAYPAL EUROPE", False),
        ("RECIBO PAYPAL EUROPE", False),
    ]


# ── Only one movement ─────────────────────────────────────────────────────────


async def test_correcting_only_one_movement(
    db: AsyncSession, account: BankAccount
) -> None:
    one, other = await pay(db, account, "Kiosk Zurbax", "Kiosk Zurbax")
    data = TransactionCategoryUpdate(category_id=await category(db, "Regalos"))
    await update_transaction_category(db, account.user_id, one.id, data)

    assert await names_of(db, [one, other]) == ["Regalos", None]
    assert await names_of(db, await pay(db, account, "Kiosk Zurbax")) == [None]

    # Nor does it contradict what is taught later about the same shop.
    assert await correct(db, other, "Ocio") == 1
    assert await names_of(db, [one, *await pay(db, account, "Kiosk Zurbax")]) == [
        "Regalos",
        "Ocio",
    ]


@pytest.mark.parametrize("chosen", ["Regalos", None])
async def test_a_decision_on_one_movement_is_written_down(
    db: AsyncSession, account: BankAccount, chosen: str | None
) -> None:
    await add_shop(db, "KIOSK ZURBAX", sells="Ocio", confidence=0.9)
    [payment] = await pay(db, account, "Kiosk Zurbax")
    id_ = await category(db, chosen) if chosen else None
    await update_transaction_category(
        db, account.user_id, payment.id, TransactionCategoryUpdate(category_id=id_)
    )

    [stored] = await db.scalars(select(CategoryCorrection))
    assert stored.is_one_off
    assert stored.merchant_key == "KIOSK ZURBAX"
    assert stored.predicted_category_id == await category(db, "Ocio")
    assert stored.previous_method == "merchant_profile"
    assert stored.corrected_category_id == id_


# ── To confirm ────────────────────────────────────────────────────────────────


async def unconfirmed(owner: AsyncClient) -> list[tuple[str, int, str | None]]:
    response = await owner.get("/api/v1/categories/unconfirmed")
    assert response.status_code == 200, response.text
    return [
        (
            each["name"],
            each["movements"],
            (each["suggested_category"] or {}).get("name"),
        )
        for each in response.json()
    ]


async def test_shops_to_confirm(
    db: AsyncSession, account: BankAccount, owner: AsyncClient
) -> None:
    await add_shop(db, "KIOSK ZURBAX", sells="Ocio", confidence=0.6)
    await add_shop(db, "TIENDEX DESCONOCIDA")
    await add_shop(db, "RECIENTEX", status="pending")
    late = await add_shop(db, "OLVIDADEX", status="pending")
    late.created_at = datetime.now(timezone.utc) - timedelta(days=2)
    await add_shop(db, "SABIDEX", sells="Ocio", confidence=0.9)
    gone = await add_account(db, account.user_id, "Banco", status="disconnected")
    stranger = await add_account(db, await add_user(db), "Banco")
    other_bank = await add_account(db, account.user_id, "Otro", currency="DKK")

    await pay(db, account, "Tiendex Desconocida", *["Kiosk Zurbax"] * 2)
    await pay(db, other_bank, "KIOSK ZURBAX", "Olvidadex", "Olvidadex")
    # Nothing to ask about these.
    await pay(db, account, "Recientex", "Sabidex")
    await pay(db, gone, "Desconectadex")
    await pay(db, stranger, "Ajenox")
    [cleared, linked] = await pay(db, account, "Borradex", "Traspasex")
    await update_transaction_category(
        db, account.user_id, cleared.id, TransactionCategoryUpdate(category_id=None)
    )
    db.add(Transfer(user_id=account.user_id, outflow_id=linked.id, reason="manual"))
    person = movement(account, "To Ana Inventada GmbH", code="TRANSFER")
    await categorize_batch(db, [person], account.user_id)
    db.add(person)
    # Each visit was for something else, as the user said.
    first, second, _ = await pay(db, account, *["Mixtex"] * 3)
    await correct(db, first, "Ocio")
    [again] = await pay(db, account, "Mixtex")
    await correct(db, second, "Regalos")
    again.category_id = None
    await db.commit()

    assert await unconfirmed(owner) == [
        ("Kiosk Zurbax", 3, "Ocio"),
        ("Olvidadex", 2, None),
        ("Tiendex Desconocida", 1, None),
    ]


async def test_a_shop_to_confirm_opens_its_movements(
    db: AsyncSession, account: BankAccount, owner: AsyncClient
) -> None:
    other_bank = await add_account(db, account.user_id, "Otro", currency="DKK")
    gone = await add_account(db, account.user_id, "Banco", status="disconnected")
    stranger = await add_account(db, await add_user(db), "Banco")
    waiting = await pay(db, account, "Kiosk Zurbax", "Kiosk Zurbax")
    waiting += await pay(db, other_bank, "KIOSK ZURBAX")
    [decided, linked, _] = await pay(
        db, account, "Kiosk Zurbax", "Kiosk Zurbax", "Tiendex"
    )
    await pay(db, gone, "Kiosk Zurbax")
    [foreign] = await pay(db, stranger, "Kiosk Zurbax")
    await update_transaction_category(
        db,
        account.user_id,
        decided.id,
        TransactionCategoryUpdate(category_id=await category(db, "Ocio")),
    )
    db.add(Transfer(user_id=account.user_id, outflow_id=linked.id, reason="manual"))
    unnamed = movement(account, "To Ana Inventada GmbH", code="TRANSFER")
    unnamed.merchant_key = None
    db.add(unnamed)
    await db.commit()

    async def opened(of: uuid.UUID, **filters: str) -> set[str]:
        params = {"merchant_of": str(of), **filters}
        listed = await owner.get("/api/v1/transactions/", params=params)
        searched = await owner.post("/api/v1/transactions/search", json=params)
        assert listed.status_code == searched.status_code == 200, listed.text
        assert listed.json() == searched.json()
        return {each["id"] for each in listed.json()["transactions"]}

    [shop] = [
        each
        for each in (await owner.get("/api/v1/categories/unconfirmed")).json()
        if each["name"] == "Kiosk Zurbax"
    ]
    of_the_shop = await opened(
        uuid.UUID(shop["transaction_id"]), category_id="uncategorized"
    )
    assert of_the_shop == {str(each.id) for each in waiting}
    assert len(of_the_shop) == shop["movements"]
    assert shop["transaction_id"] in of_the_shop
    # Without the category, also those that have one.
    assert str(decided.id) in await opened(waiting[0].id)
    # A movement of another user, without a merchant or that does not exist.
    for nothing in (foreign.id, unnamed.id, uuid.uuid4()):
        assert await opened(nothing) == set()


async def test_shop_waiting_list_excludes_manual_gaps_while_uncategorized_keeps_them(
    db: AsyncSession, account: BankAccount, owner: AsyncClient
) -> None:
    [pending, cleared] = await pay(db, account, "Kiosk Zurbax", "Kiosk Zurbax")
    pending.date = pending.date - timedelta(days=2)
    await update_transaction_category(
        db,
        account.user_id,
        cleared.id,
        TransactionCategoryUpdate(category_id=None),
    )
    await db.commit()

    [shop] = (await owner.get("/api/v1/categories/unconfirmed")).json()
    assert shop["movements"] == 1
    assert shop["transaction_id"] == str(pending.id)

    params = {"merchant_of": shop["transaction_id"], "category_id": "uncategorized"}
    listed = (await owner.get("/api/v1/transactions/", params=params)).json()
    searched = (await owner.post("/api/v1/transactions/search", json=params)).json()
    assert listed == searched
    assert listed["total"] == 1
    assert [each["id"] for each in listed["transactions"]] == [str(pending.id)]

    # Plain "uncategorized" (used by Reports) still shows manual gaps too.
    all_uncategorized = (
        await owner.get(
            "/api/v1/transactions/", params={"category_id": "uncategorized"}
        )
    ).json()
    assert {each["id"] for each in all_uncategorized["transactions"]} == {
        str(pending.id),
        str(cleared.id),
    }

    # Once the pending movement is categorized, the shop view is empty too.
    await update_transaction_category(
        db,
        account.user_id,
        pending.id,
        TransactionCategoryUpdate(category_id=await category(db, "Ocio")),
    )
    await db.commit()
    assert (await owner.get("/api/v1/categories/unconfirmed")).json() == []
    after = (await owner.get("/api/v1/transactions/", params=params)).json()
    assert after["total"] == 0
    assert after["transactions"] == []


async def test_unconfirmed_and_uncategorized_exclude_cancelled_and_returned(
    db: AsyncSession, account: BankAccount, owner: AsyncClient
) -> None:
    [good, cancelled, only_cancelled, returned_bill, returned_money] = await pay(
        db,
        account,
        "Kiosk Zurbax",
        "Kiosk Zurbax",
        "Tiendex",
        "Recibo Luz",
        "Recibo Luz",
    )
    good.date = good.date - timedelta(days=2)
    cancelled.status = "CNCL"
    only_cancelled.status = "RJCT"
    returned_money.amount = -returned_bill.amount
    returned_money.credit_debit_indicator = "CRDT"
    db.add(
        Refund(
            user_id=account.user_id,
            refund_id=returned_money.id,
            charge_id=returned_bill.id,
            status="returned",
        )
    )
    await db.commit()

    [shop] = (await owner.get("/api/v1/categories/unconfirmed")).json()
    assert shop["name"] == "Kiosk Zurbax"
    assert shop["movements"] == 1
    assert shop["transaction_id"] == str(good.id)

    for merchant_ref in (shop["transaction_id"], str(cancelled.id)):
        params = {"merchant_of": merchant_ref, "category_id": "uncategorized"}
        listed = (await owner.get("/api/v1/transactions/", params=params)).json()
        searched = (await owner.post("/api/v1/transactions/search", json=params)).json()
        assert listed == searched
        assert listed["total"] == 1
        assert [each["id"] for each in listed["transactions"]] == [str(good.id)]

    for excluded in (only_cancelled, returned_bill, returned_money):
        params = {"merchant_of": str(excluded.id), "category_id": "uncategorized"}
        listed = (await owner.get("/api/v1/transactions/", params=params)).json()
        assert listed["total"] == 0
        assert listed["transactions"] == []

    all_uncategorized = (
        await owner.get(
            "/api/v1/transactions/", params={"category_id": "uncategorized"}
        )
    ).json()
    assert all_uncategorized["total"] == 1
    assert [each["id"] for each in all_uncategorized["transactions"]] == [str(good.id)]


async def test_announced_movement_lands_on_first_page_without_repeating(
    db: AsyncSession, account: BankAccount, owner: AsyncClient
) -> None:
    same_day = datetime(2026, 12, 10, 10, 0, tzinfo=timezone.utc)
    purchases = [movement(account, "Glovo", code="CARD_PAYMENT") for _ in range(21)]
    for i, txn in enumerate(purchases):
        txn.id = uuid.UUID(int=i + 1)
        txn.date = same_day.date()
        txn.created_at = same_day + timedelta(seconds=i)
    await categorize_batch(db, purchases, account.user_id)
    db.add_all(purchases)
    await db.commit()

    [shop] = (await owner.get("/api/v1/categories/unconfirmed")).json()
    assert shop["movements"] == 21
    announced_id = shop["transaction_id"]
    all_ids = {str(txn.id) for txn in purchases}

    for ref_id in (announced_id, str(purchases[0].id)):
        p1 = (
            await owner.get(
                "/api/v1/transactions/",
                params={
                    "merchant_of": ref_id,
                    "category_id": "uncategorized",
                    "page": 1,
                    "page_size": 20,
                },
            )
        ).json()
        p2 = (
            await owner.get(
                "/api/v1/transactions/",
                params={
                    "merchant_of": ref_id,
                    "category_id": "uncategorized",
                    "page": 2,
                    "page_size": 20,
                },
            )
        ).json()
        ids1 = [each["id"] for each in p1["transactions"]]
        ids2 = [each["id"] for each in p2["transactions"]]
        assert p1["total"] == p2["total"] == 21
        assert ids1[0] == ref_id
        assert len(ids1) == 20 and len(ids2) == 1
        assert set(ids1).isdisjoint(ids2)
        assert set(ids1) | set(ids2) == all_ids


async def confirm(owner: AsyncClient, *shops: dict[str, Any]) -> dict[str, int]:
    """As the web does, with the suggestions that it shows."""
    response = await owner.post(
        "/api/v1/categories/suggestions/accept",
        json={
            "suggestions": [
                {
                    "transaction_id": shop["transaction_id"],
                    "category_id": shop["suggested_category"]["id"],
                }
                for shop in shops
            ]
        },
    )
    return response.json()


async def test_confirming_a_shop_settles_all_its_movements(
    db: AsyncSession, account: BankAccount, owner: AsyncClient
) -> None:
    await add_shop(db, "KIOSK ZURBAX", sells="Ocio", confidence=0.6)
    payments = await pay(db, account, *["Kiosk Zurbax"] * 3, "Tiendex")
    await db.commit()
    shop, _ = (await owner.get("/api/v1/categories/unconfirmed")).json()

    assert await confirm(owner, shop) == {
        "accepted": 1,
        "skipped": 0,
        "also_updated": shop["movements"] - 1,
    }
    assert await names_of(db, payments) == ["Ocio"] * 3 + [None]
    assert await unconfirmed(owner) == [("Tiendex", 1, None)]


async def test_what_changed_since_the_user_saw_it_is_not_confirmed(
    db: AsyncSession, account: BankAccount, owner: AsyncClient
) -> None:
    payments = await pay(
        db,
        account,
        "Bar Zunexa",
        "Eventos Zunexa",
        "Bar Lunex",
        "Bar Zurbax",
        "Bar Uno",
    )
    await db.commit()
    shops = {
        each["name"]: each
        for each in (await owner.get("/api/v1/categories/unconfirmed")).json()
    }
    assert {each["suggested_category"]["name"] for each in shops.values()} == {
        "Restaurantes y Bares",
        "Ocio",
    }
    # Their profiles arrive and suggest something else…
    for name in ("BAR ZUNEXA", "EVENTOS ZUNEXA"):
        await add_shop(db, name, sells="Ropa", confidence=0.7)
    await categorize_batch(db, payments[:2], account.user_id)
    # … and in another tab the user leaves one blank, and gives another its category.
    await update_transaction_category(
        db, account.user_id, payments[2].id, TransactionCategoryUpdate(category_id=None)
    )
    await correct(db, payments[3], "Ocio")
    await db.commit()

    assert await confirm(owner, shops["Bar Lunex"]) == {
        "accepted": 0,
        "skipped": 1,
        "also_updated": 0,
    }
    assert await confirm(owner, *shops.values()) == {
        "accepted": 1,
        "skipped": 4,
        "also_updated": 0,
    }

    assert await names_of(db, payments) == [
        None,
        None,
        None,
        "Ocio",
        "Restaurantes y Bares",
    ]


async def test_confirming_several_shops_of_the_same_chain(
    db: AsyncSession, account: BankAccount, owner: AsyncClient
) -> None:
    """Each one gets what the user saw, not what follows from the previous one."""
    for name in ("BAR ZUNEXA", "EVENTOS ZUNEXA", "ZUNEXA"):
        await add_shop(db, name, brand="ZUNEXA", sells="Salud", confidence=0.55)
    payments = await pay(db, account, "Bar Zunexa", "Eventos Zunexa", "Zunexa")
    payments[2].suggested_category_id = None
    await db.commit()
    shops = (await owner.get("/api/v1/categories/unconfirmed")).json()
    seen = {
        each["name"]: (each["suggested_category"] or {}).get("name") for each in shops
    }
    assert seen == {
        "Bar Zunexa": "Restaurantes y Bares",
        "Eventos Zunexa": "Ocio",
        "Zunexa": None,
    }

    suggested = [each for each in shops if each["suggested_category"]]
    assert await confirm(owner, *suggested) == {
        "accepted": 2,
        "skipped": 0,
        "also_updated": 0,
    }
    assert await names_of(db, payments) == [
        "Restaurantes y Bares",
        "Ocio",
        # The user said two things about the chain, so it does not tell.
        None,
    ]


# ── Changing a choice ─────────────────────────────────────────────────────────


async def test_only_the_last_choice_of_each_movement_counts(
    db: AsyncSession, account: BankAccount
) -> None:
    first, second = await pay(db, account, "Zunexa", "Zunexa")
    await correct(db, first, "Salud")
    # Now it is only about itself, so it does not contradict the other one.
    await update_transaction_category(
        db,
        account.user_id,
        first.id,
        TransactionCategoryUpdate(category_id=await category(db, "Ocio")),
    )
    await correct(db, second, "Viajes")

    [later] = await pay(db, account, "Zunexa")
    assert await names_of(db, [first, second, later]) == ["Ocio", "Viajes", "Viajes"]
    # Two movements that say different things do.
    await correct(db, first, "Salud")
    [last] = await pay(db, account, "Zunexa")
    assert await names_of(db, [last]) == [None]
