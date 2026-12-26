"""Categorising or correcting many transactions at once gives the same as one by one."""

from __future__ import annotations

import csv
import random
import uuid
from collections.abc import AsyncGenerator
from datetime import date
from decimal import Decimal
from pathlib import Path

import pandas as pd
import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.auth.models import User
from app.auth.service import create_access_token
from app.banking.models import BankAccount, BankConnection
from app.categories import service
from app.categories.merchant_mapping import MerchantMapping
from app.categories.ml_categorizer import TransactionCategorizer
from app.categories.models import Category
from app.categories.seed import seed_default_categories
from app.categories.text_cleaner import clean_bank_description, extract_merchant_key
from app.transactions.models import Transaction
from tests.conftest import engine_test
from tests.dashboard.test_dashboard_queries import record_queries

TRAINING_DATA = Path(__file__).resolve().parents[2] / "data" / "training_data.csv"
with TRAINING_DATA.open(encoding="utf-8") as file:
    SAMPLES = random.Random(3).sample(list(csv.DictReader(file)), 400)  # noqa: S311


@pytest.fixture
async def db() -> AsyncGenerator[AsyncSession, None]:
    # Without autoflush, as in production.
    maker = async_sessionmaker(engine_test, expire_on_commit=False, autoflush=False)
    async with maker() as session:
        yield session


@pytest.fixture(scope="module")
def model() -> TransactionCategorizer:
    categorizer = TransactionCategorizer()
    categorizer.train(pd.DataFrame(SAMPLES))
    return categorizer


@pytest.fixture(autouse=True)
def use_model(monkeypatch: pytest.MonkeyPatch, model: TransactionCategorizer) -> None:
    monkeypatch.setattr(service, "_categorizer", model)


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


def test_many_predictions_match_single_ones(model: TransactionCategorizer) -> None:
    rows = [
        (
            sample["description"],
            float(sample["amount"]),
            None,
            "5411" if i % 5 else None,
        )
        for i, sample in enumerate(SAMPLES[:60])
    ]
    together = model.predict_many(rows)
    for row, (category, confidence, margin) in zip(rows, together, strict=True):
        single = model.predict_with_margin(*row)
        assert single[0] == category
        assert single[1:] == pytest.approx((confidence, margin))
    assert model.predict_many([]) == []


async def test_batch_matches_one_by_one_with_two_queries(db: AsyncSession) -> None:
    categories = await seed_default_categories(db)
    account = await make_owner(db)
    db.add(
        MerchantMapping(
            user_id=account.user_id,
            merchant_name=extract_merchant_key("PELUQUERIA MARISA"),
            category_id=categories["Regalos"],
        )
    )
    await db.flush()

    def movements() -> list[Transaction]:
        return [
            spend(account, sample["description"], sample["amount"])
            for sample in SAMPLES[:120]
        ] + [spend(account, "PELUQUERIA MARISA"), spend(account, "ZZQX WVYK")]

    single, batch = movements(), movements()
    for tx in single:
        await service.categorize_transaction(db, tx, account.user_id)
    with record_queries(engine_test) as log:
        await service.categorize_batch(db, batch, account.user_id)

    assert outcome(batch) == outcome(single)
    assert batch[-2].categorization_method == "merchant_map"
    assert len({tx.categorization_method for tx in batch}) > 3
    assert len(log.statements) == 2


async def test_custom_category_named_like_a_system_one(db: AsyncSession) -> None:
    """It used to make the whole sync fail."""
    categories = await seed_default_categories(db)
    account = await make_owner(db)
    db.add(
        Category(
            name="Otros gastos",
            icon="x",
            type="expense",
            user_id=account.user_id,
            is_custom=True,
        )
    )
    await db.flush()
    tx = spend(account, "BIZUM A FAVOR DE ANA")
    await service.categorize_transaction(db, tx, account.user_id)
    assert tx.category_id == categories["Otros gastos"]


def test_grouping_by_merchant_matches_cleaning_every_text() -> None:
    texts = [(uuid.uuid4(), sample["description"]) for sample in SAMPLES]
    texts += [(uuid.uuid4(), text) for text in ("Café Ñandú", "CAFE ÑANDU, MADRID", "")]
    keys = {
        id_: extract_merchant_key(clean_bank_description(text)) for id_, text in texts
    }
    merchants = {key for key in keys.values() if key}

    for wanted in (merchants, {"CAFE NANDU"}, {"NOT THERE"}):
        assert service._group_by_merchant(texts, wanted) == {
            merchant: {id_ for id_, key in keys.items() if key == merchant}
            for merchant in wanted
        }


async def test_accepting_many_matches_accepting_one_by_one(db: AsyncSession) -> None:
    categories = await seed_default_categories(db)
    food, fun = categories["Alimentación"], categories["Ocio"]
    merchants = ["BAR PEPE", "TIENDA LOLA", "SAN JUAN", "KIOSKO PACO"]

    async def scenario() -> tuple[BankAccount, list[Transaction]]:
        rng = random.Random(11)  # noqa: S311
        account = await make_owner(db)
        movements = [
            spend(
                account,
                rng.choice(merchants),
                f"-{i + 1}.00",
                suggested_category_id=rng.choice([food, food, fun, None]),
                is_manually_corrected=i % 9 == 0,
            )
            for i in range(60)
        ]
        db.add_all(movements)
        await db.flush()
        # This merchant is already ambiguous.
        for tx, category in zip(
            [m for m in movements if m.description == "KIOSKO PACO"][:2],
            (food, fun),
            strict=True,
        ):
            await service.correct_category(db, account.user_id, tx.id, category)
        await db.commit()
        return account, movements

    async def state(account: BankAccount) -> object:
        transactions = await db.scalars(
            select(Transaction)
            .where(Transaction.user_id == account.user_id)
            .order_by(Transaction.amount)
            .execution_options(populate_existing=True)
        )
        learned = await db.scalars(
            select(MerchantMapping)
            .where(MerchantMapping.user_id == account.user_id)
            .order_by(MerchantMapping.merchant_name)
            .execution_options(populate_existing=True)
        )
        return outcome(list(transactions)), [
            (m.merchant_name, m.category_id, m.confidence, m.is_ambiguous)
            for m in learned
        ]

    one_by_one, movements = await scenario()
    totals = {"accepted": 0, "skipped": 0, "also_updated": 0}
    for tx in movements[:40]:
        part = await service.accept_suggestions(db, one_by_one.user_id, [tx.id])
        await db.commit()
        totals = {name: totals[name] + part[name] for name in totals}
    together, movements = await scenario()
    with record_queries(engine_test) as log:
        summary = await service.accept_suggestions(
            db, together.user_id, [tx.id for tx in movements[:40]]
        )
    await db.commit()

    assert summary == totals
    assert summary["accepted"] > 5 and summary["also_updated"] > 5
    assert await state(together) == await state(one_by_one)
    selects = [sql for sql in log.statements if sql.startswith("SELECT")]
    assert len(selects) == 4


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
