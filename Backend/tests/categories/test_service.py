"""Unit / integration tests for app.categories.service.

DB-level tests run against an in-memory SQLite database (same engine as all
other service tests).
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncGenerator
from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.models import User
from app.banking.models import BankAccount, BankConnection
from app.categories.models import Category, CategoryCorrection, LearnedCategory
from app.categories.service import categorize_batch, correct_category
from app.transactions.models import Transaction

# ── Re-use the in-memory SQLite engine defined in the root conftest ────────────
from tests.conftest import TestSessionLocal

# ── Session fixture ────────────────────────────────────────────────────────────


@pytest.fixture
async def db() -> AsyncGenerator[AsyncSession, None]:
    """Async session backed by the test SQLite engine.

    The autouse *setup_db* fixture (root conftest) has already run
    Base.metadata.create_all, so all tables exist.
    Rolls back at the end to keep tests isolated.
    """
    async with TestSessionLocal() as session:
        yield session
        await session.rollback()


# ── Model fixtures ─────────────────────────────────────────────────────────────


@pytest.fixture
async def user(db: AsyncSession) -> User:
    u = User(
        email=f"svc-test-{uuid.uuid4()}@example.com",
        name="Service Test User",
        hashed_password="hashed_pw",  # noqa: S106 - test-only fixture value
    )
    db.add(u)
    await db.flush()
    return u


@pytest.fixture
async def category(db: AsyncSession) -> Category:
    c = Category(
        name="Alimentación",
        icon="shopping-cart",
        color="#F97316",
        type="expense",
        is_custom=False,
    )
    db.add(c)
    await db.flush()
    return c


@pytest.fixture
async def bank_connection(db: AsyncSession, user: User) -> BankConnection:
    conn = BankConnection(
        user_id=user.id,
        bank_name="Mock Bank",
        bank_country="ES",
        authorization_id=f"auth-{uuid.uuid4()}",
        status="active",
    )
    db.add(conn)
    await db.flush()
    return conn


@pytest.fixture
async def bank_account(
    db: AsyncSession,
    user: User,
    bank_connection: BankConnection,
) -> BankAccount:
    acc = BankAccount(
        user_id=user.id,
        connection_id=bank_connection.id,
        external_uid=f"acc-{uuid.uuid4()}",
        currency="EUR",
    )
    db.add(acc)
    await db.flush()
    return acc


@pytest.fixture
async def transaction(
    db: AsyncSession, user: User, bank_account: BankAccount
) -> Transaction:
    txn = Transaction(
        user_id=user.id,
        account_id=bank_account.id,
        amount=Decimal("-45.00"),
        currency="EUR",
        date=date(2026, 1, 15),
        description="MERCADONA SEVILLA",
        credit_debit_indicator="DBIT",
        status="BOOK",
    )
    db.add(txn)
    await db.flush()
    return txn


# ── categorize_batch ───────────────────────────────────────────────────────────


class TestCategorizeTransaction:
    async def test_merchant_mapping_hit(
        self,
        db: AsyncSession,
        user: User,
        category: Category,
        bank_account: BankAccount,
        transaction: Transaction,
    ) -> None:
        """Layer 1: merchant mapping exists → direct assignment, confidence 1.0."""
        db.add(
            LearnedCategory(
                user_id=user.id,
                merchant_key="MERCADONA SEVILLA",
                is_income=False,
                category_id=category.id,
            )
        )
        await db.flush()

        [result] = await categorize_batch(db, [transaction], user.id)

        assert result.category_id == category.id
        assert result.confidence_score == pytest.approx(1.0)
        assert result.categorization_method == "merchant_map"

    async def test_keyword_strong_assigns_category(
        self,
        db: AsyncSession,
        user: User,
        bank_account: BankAccount,
    ) -> None:
        restaurant = Category(
            name="Restaurantes y Bares",
            icon="utensils",
            color="#F97316",
            type="expense",
            is_custom=False,
        )
        db.add(restaurant)
        txn = Transaction(
            user_id=user.id,
            account_id=bank_account.id,
            amount=Decimal("-9.50"),
            currency="EUR",
            date=date(2026, 1, 20),
            description="PAGO MOVIL EN KEBAB, CORIA DEL RIOES, TARJ. :*554444",
            credit_debit_indicator="DBIT",
            status="BOOK",
        )
        db.add(txn)
        await db.flush()

        [result] = await categorize_batch(db, [txn], user.id)

        assert result.category_id == restaurant.id
        assert result.categorization_method == "keyword_rule"

    async def test_keyword_ambiguous_creates_suggestion_only(
        self,
        db: AsyncSession,
        user: User,
        bank_account: BankAccount,
    ) -> None:
        restaurant = Category(
            name="Restaurantes y Bares",
            icon="utensils",
            color="#F97316",
            type="expense",
            is_custom=False,
        )
        db.add(restaurant)
        txn = Transaction(
            user_id=user.id,
            account_id=bank_account.id,
            amount=Decimal("-12.00"),
            currency="EUR",
            date=date(2026, 1, 20),
            description="PAGO MOVIL EN OLIVARES BAR, SEVILLA ES",
            credit_debit_indicator="DBIT",
            status="BOOK",
        )
        db.add(txn)
        await db.flush()

        [result] = await categorize_batch(db, [txn], user.id)

        assert result.category_id is None
        assert result.suggested_category_id == restaurant.id
        assert result.suggested_categorization_method == "keyword_suggested"

    async def test_mcc_assigns_a_category(
        self,
        db: AsyncSession,
        user: User,
        bank_account: BankAccount,
    ) -> None:
        restaurant = Category(
            name="Restaurantes y Bares",
            icon="utensils",
            color="#F97316",
            type="expense",
            is_custom=False,
        )
        db.add(restaurant)
        txn = Transaction(
            user_id=user.id,
            account_id=bank_account.id,
            amount=Decimal("-18.00"),
            currency="EUR",
            date=date(2026, 1, 20),
            description="UNKNOWN LOCAL",
            credit_debit_indicator="DBIT",
            merchant_category_code="5812",
            status="BOOK",
        )
        db.add(txn)
        await db.flush()

        [result] = await categorize_batch(db, [txn], user.id)

        assert result.category_id == restaurant.id
        assert result.categorization_method == "mcc"


# ── correct_category ───────────────────────────────────────────────────────────


class TestCorrectCategory:
    async def test_transaction_fields_updated(
        self,
        db: AsyncSession,
        user: User,
        category: Category,
        bank_account: BankAccount,
        transaction: Transaction,
    ) -> None:
        """Transaction is marked manual, is_manually_corrected=True, confidence=1."""
        transaction.suggested_category_id = category.id
        transaction.suggested_confidence_score = 0.55
        transaction.suggested_categorization_method = "keyword_suggested"
        result, _also_updated = await correct_category(
            db, user.id, transaction.id, category.id
        )

        assert result.category_id == category.id
        assert result.categorization_method == "manual"
        assert result.confidence_score == pytest.approx(1.0)
        assert result.is_manually_corrected is True
        assert result.suggested_category_id is None
        assert result.suggested_confidence_score is None
        assert result.suggested_categorization_method is None

    async def test_category_correction_row_created(
        self,
        db: AsyncSession,
        user: User,
        category: Category,
        bank_account: BankAccount,
        transaction: Transaction,
    ) -> None:
        """A CategoryCorrection row is persisted."""
        await correct_category(
            db, user.id, transaction.id, category.id, apply_to_similar=True
        )

        rows = (
            (
                await db.execute(
                    select(CategoryCorrection).where(
                        CategoryCorrection.transaction_id == transaction.id,
                        CategoryCorrection.corrected_category_id == category.id,
                    )
                )
            )
            .scalars()
            .all()
        )

        assert len(rows) == 1
        assert rows[0].user_id == user.id
        assert rows[0].original_description == transaction.description

    async def test_merchant_mapping_created(
        self,
        db: AsyncSession,
        user: User,
        category: Category,
        bank_account: BankAccount,
        transaction: Transaction,
    ) -> None:
        """A LearnedCategory is added so next sync auto-categorises the merchant."""
        await correct_category(
            db, user.id, transaction.id, category.id, apply_to_similar=True
        )

        mapping = (
            await db.execute(
                select(LearnedCategory).where(
                    LearnedCategory.user_id == user.id,
                    LearnedCategory.category_id == category.id,
                )
            )
        ).scalar_one_or_none()

        assert mapping is not None
        assert mapping.merchant_key == "MERCADONA SEVILLA"

    async def test_blocked_merchant_key_does_not_create_mapping(
        self,
        db: AsyncSession,
        user: User,
        category: Category,
        bank_account: BankAccount,
    ) -> None:
        """Generic location-like keys are not learned as merchant mappings."""
        txn = Transaction(
            user_id=user.id,
            account_id=bank_account.id,
            amount=Decimal("-12.00"),
            currency="EUR",
            date=date(2026, 1, 16),
            description="PAGO MOVIL EN SAN JUAN, SAN JUAN DE AES",
            credit_debit_indicator="DBIT",
            status="BOOK",
        )
        db.add(txn)
        await db.flush()

        await correct_category(db, user.id, txn.id, category.id)
        mappings = (
            (
                await db.execute(
                    select(LearnedCategory).where(LearnedCategory.user_id == user.id)
                )
            )
            .scalars()
            .all()
        )

        assert mappings == []

    async def test_conflicting_correction_marks_mapping_ambiguous(
        self,
        db: AsyncSession,
        user: User,
        category: Category,
        bank_account: BankAccount,
        transaction: Transaction,
    ) -> None:
        """Conflicting corrections disable merchant-map propagation."""
        other_category = Category(
            name="Otros gastos",
            icon="circle-dot",
            color="#6B7280",
            type="expense",
            is_custom=False,
        )
        db.add(other_category)
        await db.flush()

        await correct_category(
            db, user.id, transaction.id, category.id, apply_to_similar=True
        )

        txn2 = Transaction(
            user_id=user.id,
            account_id=bank_account.id,
            amount=Decimal("-20.00"),
            currency="EUR",
            date=date(2026, 1, 17),
            description="MERCADONA SEVILLA",
            credit_debit_indicator="DBIT",
            status="BOOK",
        )
        txn3 = Transaction(
            user_id=user.id,
            account_id=bank_account.id,
            amount=Decimal("-21.00"),
            currency="EUR",
            date=date(2026, 1, 18),
            description="MERCADONA SEVILLA",
            credit_debit_indicator="DBIT",
            status="BOOK",
        )
        db.add_all([txn2, txn3])
        await db.flush()

        _result, also_updated = await correct_category(
            db, user.id, txn2.id, other_category.id, apply_to_similar=True
        )
        mapping = (
            await db.execute(
                select(LearnedCategory).where(
                    LearnedCategory.user_id == user.id,
                    LearnedCategory.merchant_key == "MERCADONA SEVILLA",
                )
            )
        ).scalar_one()
        await db.refresh(txn3)

        assert also_updated == 0
        assert mapping.is_ambiguous is True
        assert txn3.category_id is None

    async def test_same_merchant_propagation_clears_suggestions(
        self,
        db: AsyncSession,
        user: User,
        category: Category,
        bank_account: BankAccount,
        transaction: Transaction,
    ) -> None:
        """Same-merchant propagation assigns category and removes stale suggestions."""
        txn2 = Transaction(
            user_id=user.id,
            account_id=bank_account.id,
            amount=Decimal("-32.00"),
            currency="EUR",
            date=date(2026, 1, 16),
            description="MERCADONA SEVILLA",
            credit_debit_indicator="DBIT",
            status="BOOK",
            suggested_category_id=category.id,
            suggested_confidence_score=0.55,
            suggested_categorization_method="keyword_suggested",
        )
        db.add(txn2)
        await db.flush()

        _result, also_updated = await correct_category(
            db, user.id, transaction.id, category.id, apply_to_similar=True
        )
        await db.refresh(txn2)

        assert also_updated == 1
        assert txn2.category_id == category.id
        assert txn2.categorization_method == "merchant_map"
        assert txn2.suggested_category_id is None
        assert txn2.suggested_confidence_score is None

    async def test_same_merchant_propagation_does_not_overwrite_manual(
        self,
        db: AsyncSession,
        user: User,
        category: Category,
        bank_account: BankAccount,
        transaction: Transaction,
    ) -> None:
        """Manual corrections on other transactions are never overwritten."""
        txn2 = Transaction(
            user_id=user.id,
            account_id=bank_account.id,
            amount=Decimal("-32.00"),
            currency="EUR",
            date=date(2026, 1, 16),
            description="MERCADONA SEVILLA",
            credit_debit_indicator="DBIT",
            status="BOOK",
            is_manually_corrected=True,
        )
        db.add(txn2)
        await db.flush()

        _result, also_updated = await correct_category(
            db, user.id, transaction.id, category.id, apply_to_similar=True
        )
        await db.refresh(txn2)

        assert also_updated == 0
        assert txn2.category_id is None
        assert txn2.categorization_method is None

    async def test_raises_on_missing_transaction(
        self,
        db: AsyncSession,
        user: User,
        category: Category,
    ) -> None:
        """ValueError is raised when the transaction ID does not exist."""
        with pytest.raises(ValueError, match="not found"):
            await correct_category(db, user.id, uuid.uuid4(), category.id)
