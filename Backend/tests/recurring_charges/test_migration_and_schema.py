"""Schema constraint and Alembic migration tests for recurring series & occurrences."""

from __future__ import annotations

import importlib.util
import uuid
from collections.abc import AsyncGenerator
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.runtime.environment import EnvironmentContext
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.models import User
from app.banking.models import BankAccount, BankConnection
from app.database import Base
from app.recurring_charges.models import RecurringCharge, RecurringOccurrence
from app.transactions.models import Transaction
from tests.conftest import TestSessionLocal
from tests.servers import empty_postgres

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


def _create_previous_schema(conn: sa.Connection, user_id: str) -> None:
    """Referenced tables and the exact recurring_charges before the migration."""
    conn.execute(text("CREATE TABLE users (id CHAR(32) PRIMARY KEY)"))
    conn.execute(text("CREATE TABLE categories (id CHAR(32) PRIMARY KEY)"))
    conn.execute(text("CREATE TABLE bank_accounts (id CHAR(32) PRIMARY KEY)"))
    conn.execute(text("CREATE TABLE transactions (id CHAR(32) PRIMARY KEY)"))
    conn.execute(text("INSERT INTO users (id) VALUES (:id)"), {"id": user_id})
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
    conn.execute(
        text("CREATE INDEX ix_recurring_charges_user_id ON recurring_charges (user_id)")
    )


# Several series of the same merchant, which the previous version cannot store. The one
# to keep has the last identifier, so that keeping the first one is not enough.
REPEATED = [
    # id, merchant, direction, status, confirmed, payments, last payment
    ("10", "PAYPAL EUROPE", "DBIT", "rejected", True, 9, "2026-06-20"),
    ("11", "PAYPAL EUROPE", "DBIT", "suggested", False, 2, "2026-06-15"),
    ("12", "PAYPAL EUROPE", "DBIT", "active", False, 5, "2026-06-18"),
    ("13", "PAYPAL EUROPE", "CRDT", "active", True, 5, "2026-06-19"),
    ("19", "PAYPAL EUROPE", "DBIT", "active", True, 4, "2026-06-10"),
    ("21", "GIMNASIO INVENTADO", "DBIT", "ended", True, 9, "2026-02-01"),
    ("29", "GIMNASIO INVENTADO", "DBIT", "suspended", False, 3, "2026-01-01"),
    ("31", "NOMINA INVENTADA", "CRDT", "active", True, 5, "2026-06-01"),
]
KEPT = {
    ("PAYPAL EUROPE", "confirmed", True, 4),
    ("GIMNASIO INVENTADO", "suspended", False, 3),
}
# What the first version could have, and what it becomes.
UPGRADED = [
    # merchant, status, confirmed, payments, new status
    ("UNO", "possible", False, 3, "suggested"),
    ("DOS", "confirmed", True, 2, "active"),
    ("TRES", "confirmed", False, 2, "suggested"),
    ("CUATRO", "confirmed", False, 4, "active"),
    ("CINCO", "dismissed", False, 4, "rejected"),
    ("SEIS", "suspended", True, 4, "suspended"),
]


def _row_id(number: str) -> str:
    return str(uuid.UUID(int=int(number)))


def _insert_repeated(conn: sa.Connection, user_id: str) -> None:
    for number, merchant, direction, status, confirmed, payments, last in REPEATED:
        conn.execute(
            text(
                """
                INSERT INTO recurring_charges (
                    id, user_id, series_key, merchant_key, display_name, direction,
                    amount, periodicity, status, user_confirmed, occurrence_count,
                    is_installment, next_predicted_date, last_seen_date
                ) VALUES (
                    :id, :user, :key, :merchant, :merchant, :direction,
                    9.99, 'MONTHLY', :status, :confirmed, :payments,
                    :no, :last, :last
                )
                """
            ),
            {
                "id": _row_id(number),
                "user": user_id,
                "key": f"key {number}",
                "merchant": merchant,
                "direction": direction,
                "status": status,
                "confirmed": confirmed,
                "payments": payments,
                "no": False,
                "last": date.fromisoformat(last),
            },
        )


def _insert_previous(conn: sa.Connection, user_id: str) -> None:
    for number, (merchant, status, confirmed, payments, _new) in enumerate(UPGRADED):
        conn.execute(
            text(
                """
                INSERT INTO recurring_charges (
                    id, user_id, merchant_key, display_name, amount, currency,
                    periodicity, status, user_confirmed, occurrence_count,
                    is_installment, next_predicted_date, last_seen_date
                ) VALUES (
                    :id, :user, :merchant, :merchant, 9.99, 'EUR',
                    'MONTHLY', :status, :confirmed, :payments,
                    :no, :last, :last
                )
                """
            ),
            {
                "id": _row_id(str(100 + number)),
                "user": user_id,
                "merchant": merchant,
                "status": status,
                "confirmed": confirmed,
                "payments": payments,
                "no": False,
                "last": date(2026, 6, 1),
            },
        )


def _statuses(conn: sa.Connection) -> dict[str, str]:
    rows = conn.execute(text("SELECT merchant_key, status FROM recurring_charges"))
    return {merchant: status for merchant, status in rows}


def _rows(conn: sa.Connection) -> set[tuple[str, str, bool, int]]:
    rows = conn.execute(
        text(
            "SELECT merchant_key, status, user_confirmed, occurrence_count "
            "FROM recurring_charges"
        )
    )
    return {(key, status, bool(yes), count) for key, status, yes, count in rows}


def _migrate(conn: sa.Connection, target: str) -> None:
    """Run the real migrations up or down to ``target``, as ``alembic`` does."""
    root = MIGRATION_PATH.parents[2]
    config = Config()
    config.set_main_option("script_location", str(root / "alembic"))
    script = ScriptDirectory.from_config(config)

    def steps(current: Any, _context: Any) -> Any:
        heads = {current} if isinstance(current, str) else set(current)
        done = {
            rev.revision
            for head in heads
            for rev in script.iterate_revisions(head, "base")
        }
        if target in done:
            return script._downgrade_revs(target, current)
        return script._upgrade_revs(target, current)

    with EnvironmentContext(config, script, fn=steps) as env:
        env.configure(connection=conn, target_metadata=Base.metadata)
        env.run_migrations()


async def test_migration_with_data_on_postgres() -> None:
    """Up, down with several series per merchant, and up again."""
    mig = _load_migration()
    user_id = str(uuid.uuid4())

    def run(conn: sa.Connection) -> None:
        _migrate(conn, mig.down_revision)
        conn.execute(
            text(
                "INSERT INTO users (id, email, name, hashed_password) "
                "VALUES (:id, 'migration@example.com', 'Inventada', 'hashed')"
            ),
            {"id": user_id},
        )
        _insert_previous(conn, user_id)

        _migrate(conn, mig.revision)
        expected = {merchant: new for merchant, *_old, new in UPGRADED}
        assert _statuses(conn) == expected
        context = MigrationContext.configure(conn, opts={"compare_type": True})
        differences = [
            difference
            for difference in compare_metadata(context, Base.metadata)
            if "recurring" in str(difference)
        ]
        assert differences == []

        conn.execute(text("DELETE FROM recurring_charges"))
        _insert_repeated(conn, user_id)
        # One absorbed another: keeping either of them must not fail.
        conn.execute(
            text("UPDATE recurring_charges SET merged_into_id = :to WHERE id = :id"),
            {"to": _row_id("12"), "id": _row_id("11")},
        )
        _migrate(conn, mig.down_revision)
        assert _rows(conn) == KEPT
        assert "recurring_exclusions" not in sa.inspect(conn).get_table_names()

        _migrate(conn, mig.revision)
        assert _statuses(conn) == {
            "PAYPAL EUROPE": "active",
            "GIMNASIO INVENTADO": "suspended",
        }

    async with empty_postgres() as engine, engine.connect() as connection:
        await connection.run_sync(run)
        await connection.rollback()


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
            _create_previous_schema(conn, u_id)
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

    def test_downgrade_keeps_the_series_that_the_user_confirmed(
        self, tmp_path: Path
    ) -> None:
        engine = create_engine(f"sqlite:///{tmp_path / 'repeated.sqlite'}")
        mig = _load_migration()
        user_id = str(uuid.uuid4())
        with engine.begin() as conn:
            _create_previous_schema(conn, user_id)
            with Operations.context(MigrationContext.configure(conn)):
                mig.upgrade()
                _insert_repeated(conn, user_id)
                mig.downgrade()
            assert _rows(conn) == KEPT
        engine.dispose()

    def test_two_payments_are_not_confirmed_by_the_upgrade(
        self, tmp_path: Path
    ) -> None:
        engine = create_engine(f"sqlite:///{tmp_path / 'upgraded.sqlite'}")
        mig = _load_migration()
        user_id = str(uuid.uuid4())
        with engine.begin() as conn:
            _create_previous_schema(conn, user_id)
            _insert_previous(conn, user_id)
            with Operations.context(MigrationContext.configure(conn)):
                mig.upgrade()
            assert _statuses(conn) == {
                merchant: new for merchant, *_old, new in UPGRADED
            }
        engine.dispose()
