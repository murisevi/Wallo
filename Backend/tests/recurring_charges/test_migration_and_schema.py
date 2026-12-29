"""Schema constraint and Alembic migration tests for recurring series & occurrences."""

from __future__ import annotations

import importlib.util
import uuid
from collections.abc import AsyncGenerator
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import create_engine, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.models import User
from app.banking.models import BankAccount, BankConnection
from app.recurring_charges.models import RecurringCharge, RecurringOccurrence
from app.transactions.models import Transaction
from tests.conftest import TestSessionLocal

MIGRATION_PATH = (
    Path(__file__).resolve().parents[2]
    / "alembic"
    / "versions"
    / "e6f7a8b9c0d1_upgrade_recurring_series_and_occurrences.py"
)


def _load_migration():
    spec = importlib.util.spec_from_file_location("recurring_v2_mig", MIGRATION_PATH)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture
async def db() -> AsyncGenerator[AsyncSession, None]:
    async with TestSessionLocal() as session:
        yield session
        await session.rollback()


@pytest.fixture
async def user(db: AsyncSession) -> User:
    u = User(
        email=f"schema-rc-{uuid.uuid4()}@example.com",
        name="Schema User",
        hashed_password="hashed",  # noqa: S106
    )
    db.add(u)
    await db.flush()
    return u


@pytest.fixture
async def account(db: AsyncSession, user: User) -> BankAccount:
    conn = BankConnection(
        user_id=user.id,
        bank_name="Bank",
        bank_country="ES",
        session_id=str(uuid.uuid4()),
        status="active",
    )
    db.add(conn)
    await db.flush()
    acc = BankAccount(
        connection_id=conn.id,
        user_id=user.id,
        external_uid=str(uuid.uuid4()),
        name="Main",
        currency="EUR",
    )
    db.add(acc)
    await db.flush()
    return acc


class TestSchemaConstraints:
    async def test_multiple_series_same_merchant_key_coexist(
        self, db: AsyncSession, user: User
    ) -> None:
        """Two PayPal subscriptions with different amounts coexist for same user."""
        s1 = RecurringCharge(
            user_id=user.id,
            series_key="DBIT|PAYPAL EUROPE|MONTHLY|5",
            merchant_key="PAYPAL EUROPE",
            display_name="PayPal Europe (5 €)",
            direction="DBIT",
            amount=Decimal("5.00"),
            currency="EUR",
            periodicity="MONTHLY",
            status="active",
            next_predicted_date=date(2026, 5, 1),
            last_seen_date=date(2026, 4, 1),
        )
        s2 = RecurringCharge(
            user_id=user.id,
            series_key="DBIT|PAYPAL EUROPE|MONTHLY|9",
            merchant_key="PAYPAL EUROPE",
            display_name="PayPal Europe (7.49 €)",
            direction="DBIT",
            amount=Decimal("7.49"),
            currency="EUR",
            periodicity="MONTHLY",
            status="active",
            next_predicted_date=date(2026, 5, 10),
            last_seen_date=date(2026, 4, 10),
        )
        db.add_all([s1, s2])
        await db.flush()
        assert s1.id != s2.id

    async def test_same_merchant_dbit_and_crdt_coexist(
        self, db: AsyncSession, user: User
    ) -> None:
        outflow = RecurringCharge(
            user_id=user.id,
            series_key="DBIT|RENTING TEC|MONTHLY|main",
            merchant_key="RENTING TEC",
            display_name="Renting Tec",
            direction="DBIT",
            amount=Decimal("21.49"),
            currency="EUR",
            periodicity="MONTHLY",
            status="active",
            next_predicted_date=date(2026, 5, 19),
            last_seen_date=date(2026, 4, 19),
        )
        inflow = RecurringCharge(
            user_id=user.id,
            series_key="CRDT|RENTING TEC|MONTHLY|main",
            merchant_key="RENTING TEC",
            display_name="Renting Tec Rebate",
            direction="CRDT",
            amount=Decimal("21.49"),
            currency="EUR",
            periodicity="MONTHLY",
            status="active",
            next_predicted_date=date(2026, 5, 19),
            last_seen_date=date(2026, 4, 19),
        )
        db.add_all([outflow, inflow])
        await db.flush()
        assert outflow.direction == "DBIT"
        assert inflow.direction == "CRDT"

    async def test_transaction_cannot_link_to_two_series(
        self, db: AsyncSession, user: User, account: BankAccount
    ) -> None:
        txn = Transaction(
            account_id=account.id,
            user_id=user.id,
            amount=Decimal("-9.99"),
            currency="EUR",
            date=date(2026, 4, 1),
            credit_debit_indicator="DBIT",
            description="STREAMING",
            status="BOOK",
        )
        c1 = RecurringCharge(
            user_id=user.id,
            series_key="DBIT|STREAMING|MONTHLY|a",
            merchant_key="STREAMING",
            display_name="Streaming A",
            amount=Decimal("9.99"),
            currency="EUR",
            periodicity="MONTHLY",
            status="active",
            next_predicted_date=date(2026, 5, 1),
            last_seen_date=date(2026, 4, 1),
        )
        c2 = RecurringCharge(
            user_id=user.id,
            series_key="DBIT|STREAMING|MONTHLY|b",
            merchant_key="STREAMING",
            display_name="Streaming B",
            amount=Decimal("9.99"),
            currency="EUR",
            periodicity="MONTHLY",
            status="active",
            next_predicted_date=date(2026, 5, 1),
            last_seen_date=date(2026, 4, 1),
        )
        db.add_all([txn, c1, c2])
        await db.flush()

        db.add(
            RecurringOccurrence(
                user_id=user.id,
                charge_id=c1.id,
                transaction_id=txn.id,
                match_method="auto",
            )
        )
        await db.flush()

        db.add(
            RecurringOccurrence(
                user_id=user.id,
                charge_id=c2.id,
                transaction_id=txn.id,
                match_method="manual",
            )
        )
        with pytest.raises(IntegrityError):
            await db.flush()

    async def test_partial_unique_series_key_allows_rejected_duplicate(
        self, db: AsyncSession, user: User
    ) -> None:
        key = "DBIT|CLOUD|MONTHLY|main"
        rejected = RecurringCharge(
            user_id=user.id,
            series_key=key,
            merchant_key="CLOUD",
            display_name="Cloud",
            amount=Decimal("9.99"),
            currency="EUR",
            periodicity="MONTHLY",
            status="rejected",
            next_predicted_date=date(2026, 5, 1),
            last_seen_date=date(2026, 4, 1),
        )
        active = RecurringCharge(
            user_id=user.id,
            series_key=key,
            merchant_key="CLOUD",
            display_name="Cloud",
            amount=Decimal("9.99"),
            currency="EUR",
            periodicity="MONTHLY",
            status="active",
            next_predicted_date=date(2026, 5, 1),
            last_seen_date=date(2026, 4, 1),
        )
        db.add_all([rejected, active])
        await db.flush()

        dup_active = RecurringCharge(
            user_id=user.id,
            series_key=key,
            merchant_key="CLOUD",
            display_name="Cloud Dup",
            amount=Decimal("9.99"),
            currency="EUR",
            periodicity="MONTHLY",
            status="suggested",
            next_predicted_date=date(2026, 5, 1),
            last_seen_date=date(2026, 4, 1),
        )
        db.add(dup_active)
        with pytest.raises(IntegrityError):
            await db.flush()


class TestAlembicMigrationSQLite:
    def test_lossless_upgrade_and_downgrade_on_sqlite(self, tmp_path: Path) -> None:
        """Verify upgrade migrates legacy rows cleanly and downgrade reverts them."""
        db_file = tmp_path / "mig.sqlite"
        engine = create_engine(f"sqlite:///{db_file}")
        mig = _load_migration()

        u_id = str(uuid.uuid4())
        row_ids = {
            "possible": str(uuid.uuid4()),
            "confirmed": str(uuid.uuid4()),
            "dismissed": str(uuid.uuid4()),
            "suspended": str(uuid.uuid4()),
        }

        with engine.begin() as conn:
            # Minimal referenced tables + exact pre-migration recurring_charges schema
            conn.execute(text("CREATE TABLE users (id CHAR(32) PRIMARY KEY)"))
            conn.execute(text("CREATE TABLE categories (id CHAR(32) PRIMARY KEY)"))
            conn.execute(text("CREATE TABLE bank_accounts (id CHAR(32) PRIMARY KEY)"))
            conn.execute(text("CREATE TABLE transactions (id CHAR(32) PRIMARY KEY)"))
            conn.execute(text("INSERT INTO users (id) VALUES (:id)"), {"id": u_id})
            conn.execute(
                text(
                    """
                    CREATE TABLE recurring_charges (
                        id CHAR(32) PRIMARY KEY,
                        user_id CHAR(32) NOT NULL
                            REFERENCES users(id) ON DELETE CASCADE,
                        merchant_key VARCHAR(100) NOT NULL,
                        display_name VARCHAR(200) NOT NULL,
                        amount NUMERIC(12, 2) NOT NULL,
                        currency VARCHAR(3) NOT NULL DEFAULT 'EUR',
                        periodicity VARCHAR(10) NOT NULL,
                        status VARCHAR(20) NOT NULL DEFAULT 'possible',
                        user_confirmed BOOLEAN NOT NULL DEFAULT 0,
                        occurrence_count INTEGER NOT NULL DEFAULT 0,
                        next_predicted_date DATE NOT NULL,
                        last_seen_date DATE NOT NULL,
                        is_installment BOOLEAN NOT NULL DEFAULT 0,
                        installment_total INTEGER,
                        installment_paid INTEGER,
                        created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
                        updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
                        CONSTRAINT uq_recurring_charges_user_merchant
                            UNIQUE (user_id, merchant_key)
                    )
                    """
                )
            )
            for idx, (st, confirmed) in enumerate(
                [
                    ("possible", 0),
                    ("confirmed", 1),
                    ("dismissed", 0),
                    ("suspended", 1),
                ],
                start=1,
            ):
                conn.execute(
                    text(
                        """
                        INSERT INTO recurring_charges (
                            id, user_id, merchant_key, display_name, amount, currency,
                            periodicity, status, user_confirmed, occurrence_count,
                            next_predicted_date, last_seen_date
                        ) VALUES (
                            :id, :uid, :mk, :dn, :amt, 'EUR', 'MONTHLY', :st, :conf, 3,
                            '2026-05-15', '2026-04-15'
                        )
                        """
                    ),
                    {
                        "id": row_ids[st],
                        "uid": u_id,
                        "mk": f"MERCHANT_{idx}",
                        "dn": f"Merchant {idx}",
                        "amt": f"{10 * idx}.00",
                        "st": st,
                        "conf": confirmed,
                    },
                )

            ctx = MigrationContext.configure(conn)
            with Operations.context(ctx):
                mig.upgrade()

            migrated = (
                conn.execute(
                    text(
                        "SELECT id, status, user_confirmed, first_seen_date, "
                        "amount_min, amount_max, anchor_value, series_key, "
                        "direction, source FROM recurring_charges"
                    )
                )
                .mappings()
                .all()
            )
            by_id = {r["id"]: r for r in migrated}
            assert by_id[row_ids["possible"]]["status"] == "suggested"
            assert by_id[row_ids["confirmed"]]["status"] == "active"
            assert by_id[row_ids["confirmed"]]["user_confirmed"] in (1, True)
            assert by_id[row_ids["dismissed"]]["status"] == "rejected"
            assert by_id[row_ids["suspended"]]["status"] == "suspended"
            assert by_id[row_ids["suspended"]]["user_confirmed"] in (1, True)
            assert by_id[row_ids["confirmed"]]["anchor_value"] == 15
            assert by_id[row_ids["confirmed"]]["first_seen_date"] == "2026-04-15"
            assert by_id[row_ids["confirmed"]]["direction"] == "DBIT"
            assert by_id[row_ids["confirmed"]]["source"] == "auto"
            assert by_id[row_ids["confirmed"]]["series_key"].endswith("|legacy")

            # Verify recurring_occurrences table exists
            insp = sa.inspect(conn)
            assert "recurring_occurrences" in insp.get_table_names()

            # Verify downgrade cleanly reverts statuses and drops recurring_occurrences
            with Operations.context(ctx):
                mig.downgrade()

            reverted = (
                conn.execute(
                    text("SELECT id, status, user_confirmed FROM recurring_charges")
                )
                .mappings()
                .all()
            )
            rev_by_id = {r["id"]: r for r in reverted}
            assert rev_by_id[row_ids["possible"]]["status"] == "possible"
            assert rev_by_id[row_ids["confirmed"]]["status"] == "confirmed"
            assert rev_by_id[row_ids["dismissed"]]["status"] == "dismissed"
            assert rev_by_id[row_ids["suspended"]]["status"] == "suspended"
            assert "recurring_occurrences" not in sa.inspect(conn).get_table_names()

        engine.dispose()
