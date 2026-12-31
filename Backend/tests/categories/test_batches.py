"""Categorising or correcting many transactions at once gives the same as one by one."""

from __future__ import annotations

import uuid
from collections.abc import AsyncGenerator
from datetime import date
from decimal import Decimal
from itertools import product

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.auth.models import User
from app.auth.service import create_access_token
from app.banking.models import BankAccount, BankConnection
from app.categories import service
from app.categories.merchant_name import clean_name, merchant_key
from app.categories.models import Category, LearnedCategory
from app.categories.seed import seed_default_categories
from app.transactions.models import Transaction
from tests.conftest import engine_test
from tests.dashboard.test_dashboard_queries import record_queries

MERCHANTS = (
    "MERCADONA CENTRO",
    "CAFETERIA LUNA",
    "FARMACIA DEL SOL",
    "TIENDA LOLA",
    "OLIVARES BAR",
    "KIOSKO PACO",
    "ZARA",
    "PayPal *ZZQX WVYK",
    "Peluquería Ñandú",
    "INTERACTIVE BROKERS",
)
FORMATS = (
    "{}",
    "PAGO MOVIL EN {}, MADRID ES, TARJ. :*1234",
    "COMPRA INTERNET EN {}, MADRID ES, TARJ.",
    "RECIBO {} Nº RECIBO 000123",
    "TRANSFERENCIA DE {}, CONCEPTO CENA",
    "BIZUM A FAVOR DE {} CONCEPTO: Sin concepto",
)
SAMPLES = [text.format(name) for text, name in product(FORMATS, MERCHANTS)]


@pytest.fixture
async def db() -> AsyncGenerator[AsyncSession, None]:
    # Without autoflush, as in production.
    maker = async_sessionmaker(engine_test, expire_on_commit=False, autoflush=False)
    async with maker() as session:
        yield session


async def make_owner(db: AsyncSession) -> BankAccount:
    user = User(email=f"{uuid.uuid4()}@example.com", name="T", hashed_password="x")  # noqa: S106
    db.add(user)
    await db.flush()
    connection = BankConnection(user_id=user.id, bank_name="B", bank_country="ES")
    db.add(connection)
    await db.flush()
    account = BankAccount(
        user_id=user.id,
        connection_id=connection.id,
        external_uid=uuid.uuid4().hex,
        currency="EUR",
    )
    db.add(account)
    await db.flush()
    return account


def spend(
    account: BankAccount, description: str, amount: str = "-9.99", **values: object
) -> Transaction:
    return Transaction(
        user_id=account.user_id,
        account_id=account.id,
        amount=Decimal(amount),
        currency="EUR",
        date=date(2026, 1, 1),
        description=description,
        credit_debit_indicator="DBIT" if amount.startswith("-") else "CRDT",
        status="BOOK",
        **values,
    )


def outcome(transactions: list[Transaction]) -> list[tuple[object, ...]]:
    return [
        (
            tx.description,
            tx.category_id,
            tx.categorization_method,
            tx.confidence_score and round(tx.confidence_score, 9),
            tx.suggested_category_id,
            tx.suggested_categorization_method,
            bool(tx.is_manually_corrected),
        )
        for tx in transactions
    ]


async def test_batch_matches_one_by_one_with_three_queries(db: AsyncSession) -> None:
    categories = await seed_default_categories(db)
    account = await make_owner(db)
    db.add(
        LearnedCategory(
            user_id=account.user_id,
            merchant_key=merchant_key(clean_name("PELUQUERIA MARISA")),
            is_income=False,
            category_id=categories["Regalos"],
        )
    )
    await db.flush()

    def movements() -> list[Transaction]:
        return [
            spend(account, text, amount)
            for text, amount in product(SAMPLES, ("-9.99", "9.99"))
        ] + [spend(account, "PELUQUERIA MARISA"), spend(account, "ZZQX WVYK")]

    single, batch = movements(), movements()
    for tx in single:
        await service.categorize_batch(db, [tx], account.user_id)
    with record_queries(engine_test) as log:
        await service.categorize_batch(db, batch, account.user_id)

    assert outcome(batch) == outcome(single)
    assert batch[-2].categorization_method == "merchant_map"
    assert len({tx.categorization_method for tx in batch}) > 3
    assert len(log.statements) == 3


async def test_custom_category_named_like_a_system_one(db: AsyncSession) -> None:
    """It used to make the whole sync fail."""
    categories = await seed_default_categories(db)
    account = await make_owner(db)
    db.add(
        Category(
            name="Efectivo retirado",
            icon="x",
            type="expense",
            user_id=account.user_id,
            is_custom=True,
        )
    )
    await db.flush()
    tx = spend(account, "RETIRADA DE EFECTIVO EN CAJERO")
    await service.categorize_batch(db, [tx], account.user_id)
    assert tx.category_id == categories["Efectivo retirado"]


async def test_grouping_by_merchant_matches_reading_every_movement(
    db: AsyncSession,
) -> None:
    account = await make_owner(db)
    movements = [
        (uuid.uuid4(), None, service._Item.of(spend(account, text, amount)))
        for text in (*SAMPLES, "Café Ñandú", "CAFE ÑANDU", "")
        for amount in ("-9.99", "9.99")
    ]
    keys = {id_: (item.party().key, item.amount > 0) for id_, _, item in movements}
    merchants = {key for key, _ in keys.values() if key}

    for wanted in (merchants, {"CAFE NANDU"}, {"NOT THERE"}):
        groups = service._group_by_merchant(movements, wanted)
        assert groups == {
            group: {id_ for id_, key in keys.items() if key == group}
            for group in keys.values()
            if group[0] in wanted
        }


async def test_accepting_many_does_what_was_suggested_for_each_one(
    db: AsyncSession,
) -> None:
    """The others of their merchant follow, but only where the user says the same."""
    categories = await seed_default_categories(db)
    food, fun = categories["Alimentación"], categories["Ocio"]
    account = await make_owner(db)

    def suggested(name: str, *choices: uuid.UUID | None) -> list[Transaction]:
        return [
            spend(
                account,
                name,
                f"-{number}.00",
                suggested_category_id=choice,
                bank_transaction_code="CARD_PAYMENT",
            )
            for number, choice in enumerate(choices, 1)
        ]

    same = suggested("BAR PEPE", *[food] * 3, None, None)
    different = suggested("KIOSKO PACO", food, fun, food, None)
    unknown = suggested("SAN JUAN", fun, None)
    db.add_all([*same, *different, *unknown])
    await db.commit()
    seen = {
        tx.id: tx.suggested_category_id
        for tx in (*same, *different, *unknown)
        if tx.suggested_category_id
    }

    with record_queries(engine_test) as log:
        # The last one has no suggestion.
        summary = await service.accept_suggestions(
            db, account.user_id, {**seen, unknown[1].id: fun}
        )
    await db.commit()

    assert summary == {"accepted": 7, "skipped": 1, "also_updated": 2}
    # The categories, the transfers, the rules, the movements that follow, and then the
    # refunds: their lock, the movements and the links.
    assert len([sql for sql in log.statements if sql.startswith("SELECT")]) == 12
    for tx in (*same, *different, *unknown):
        await db.refresh(tx)
    assert {tx.id: tx.category_id for tx in (*same, *different, *unknown)} == {
        **seen,
        same[3].id: food,
        same[4].id: food,
        different[3].id: None,
        unknown[1].id: None,
    }
    assert {tx.categorization_method for tx in same[3:]} == {"merchant_map"}
    learned = await db.execute(
        select(LearnedCategory.merchant_key, LearnedCategory.is_ambiguous)
    )
    assert dict(learned.tuples().all()) == {"BAR PEPE": False, "KIOSKO PACO": True}


async def test_only_own_transactions_and_categories_can_be_corrected(
    db: AsyncSession, client: AsyncClient
) -> None:
    categories = await seed_default_categories(db)
    victim, attacker = await make_owner(db), await make_owner(db)
    tx, own = spend(victim, "BAR PEPE"), spend(attacker, "BAR PEPE")
    private = Category(
        name="Mine", icon="x", type="expense", user_id=victim.user_id, is_custom=True
    )
    db.add_all([tx, own, private])
    await db.commit()
    token = create_access_token({"sub": str(attacker.user_id)})

    async def correct(tx_id: uuid.UUID, category_id: uuid.UUID) -> int:
        response = await client.patch(
            f"/api/v1/categories/transactions/{tx_id}/category",
            json={"category_id": str(category_id)},
            headers={"Authorization": f"Bearer {token}"},
        )
        return response.status_code

    assert await correct(tx.id, categories["Ocio"]) == 404
    assert await correct(own.id, private.id) == 404
    assert await correct(own.id, categories["Ocio"]) == 200
    await db.refresh(tx)
    assert tx.category_id is None
