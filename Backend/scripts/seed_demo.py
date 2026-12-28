"""T2.2 — Seed the isolated demo database with purely synthetic data.

It only writes to the database of docker-compose.demo.yml, and only if nobody else has
used it. Never contacts external banks, IBKR, or the ECB.

It can be repeated, also after an interruption: the users and their data are stored in a
single transaction, and the import of the investments goes on from where it stopped.
"""

from __future__ import annotations

import asyncio
import uuid
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

from sqlalchemy import select, update
from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.models import User
from app.auth.service import hash_password
from app.banking.models import BankAccount, BankConnection
from app.budgets.models import Budget
from app.categories.seed import seed_default_categories
from app.config import settings
from app.core.crypto import encrypt_secret
from app.database import AsyncSessionLocal, engine
from app.exchange_rates.service import seed_demo_rates
from app.goals.models import GoalContribution, SavingsGoal
from app.investments.demo import DemoBenchmarkProvider, DemoFlexClient
from app.investments.models import BrokerConnection
from app.investments.sync import run_sync
from app.recurring_charges.service import detect_and_upsert
from app.transactions.models import Transaction

DEMO_USERS = (
    ("demo-a@example.com", "Titular Demo Uno", "WalloDemoPass-Uno!2026"),
    ("demo-b@example.com", "Titular Demo Dos", "WalloDemoPass-Dos!2026"),
)

# The database of docker-compose.demo.yml, and no other: "localhost" could be the one of
# development, or a tunnel to any server.
DEMO_DRIVER = "postgresql+asyncpg"
DEMO_HOST = "db"
DEMO_DATABASE = "wallo_demo"
DEMO_ROLE = "wallo_demo"


def check_target() -> None:
    """Refuse any other database before connecting. The errors never show the URL."""
    if not settings.wallo_isolated_demo:
        raise SystemExit("Refusing to seed: WALLO_ISOLATED_DEMO is not enabled")
    try:
        settings.validate_demo_isolation()
    except RuntimeError as exc:
        raise SystemExit(f"Refusing to seed: {exc}") from None
    if not settings.investments_encryption_key:
        # With a key made here, the backend could not read what this script stores.
        raise SystemExit("Refusing to seed: INVESTMENTS_ENCRYPTION_KEY is not set")

    try:
        url = make_url(settings.database_url)
    except ArgumentError:
        raise SystemExit("Refusing to seed: DATABASE_URL is not valid") from None
    target = (url.drivername, url.host, url.database, url.username)
    # The parameters of the query can replace the host and the database of the path.
    if url.query or target != (DEMO_DRIVER, DEMO_HOST, DEMO_DATABASE, DEMO_ROLE):
        raise SystemExit(
            "Refusing to seed: DATABASE_URL is not the one of docker-compose.demo.yml"
        )


async def find_demo_users(db: AsyncSession) -> set[str]:
    """Emails of the demo users that exist. Refuse a database that has anyone else."""
    emails = set(await db.scalars(select(User.email)))
    if emails - {email for email, _name, _password in DEMO_USERS}:
        raise SystemExit("Refusing to seed: the database has users of somebody else")
    return emails


async def add_demo_user(
    db: AsyncSession,
    idx: int,
    categories: dict[str, uuid.UUID],
    now: datetime,
) -> None:
    """Add a user with all their data, without committing."""
    email, full_name, password = DEMO_USERS[idx]
    today = date.today()
    user = User(
        email=email,
        name=full_name,
        hashed_password=hash_password(password),
    )
    db.add(user)
    await db.flush()

    conn = BankConnection(
        user_id=user.id,
        bank_name=f"Banco Demo {idx + 1}",
        bank_country="ES",
        status="active",
        session_id=f"demo-seed-session-{idx + 1}",
        session_valid_until=now + timedelta(days=90),
    )
    db.add(conn)
    await db.flush()

    acc_eur = BankAccount(
        user_id=user.id,
        connection_id=conn.id,
        external_uid=f"demo-uid-eur-{idx + 1}",
        iban=f"ES0000000000000000000{idx + 1}01",
        name="Cuenta Principal Demo",
        currency="EUR",
        balance_amount=Decimal("3450.25") + Decimal(idx * 500),
        balance_type="ITAV",
        last_synced_at=now,
    )
    acc_dkk = BankAccount(
        user_id=user.id,
        connection_id=conn.id,
        external_uid=f"demo-uid-dkk-{idx + 1}",
        iban=f"DK0000000000000{idx + 1}02",
        name="Cuenta Divisa Demo",
        currency="DKK",
        balance_amount=Decimal("7450.00"),
        balance_type="ITAV",
        last_synced_at=now,
    )
    db.add_all([acc_eur, acc_dkk])
    await db.flush()

    txns = (
        [
            Transaction(
                account_id=acc_eur.id,
                user_id=user.id,
                entry_reference=f"DEMO-{idx}-NOM-{m}",
                amount=Decimal("2400.00"),
                currency="EUR",
                date=today - timedelta(days=30 * m + 1),
                description="NOMINA EMPRESA SINTETICA",
                debtor_name="EMPRESA SINTETICA SL",
                credit_debit_indicator="CRDT",
                status="BOOK",
                category_id=categories.get("Nómina"),
                categorization_method="rule_based",
                confidence_score=0.95,
            )
            for m in range(3)
        ]
        + [
            Transaction(
                account_id=acc_eur.id,
                user_id=user.id,
                entry_reference=f"DEMO-{idx}-SUB-{m}",
                amount=Decimal("-12.99"),
                currency="EUR",
                date=today - timedelta(days=30 * m + 3),
                description="SUSCRIPCION STREAMING DEMO",
                creditor_name="STREAMING DEMO",
                credit_debit_indicator="DBIT",
                status="BOOK",
                category_id=categories.get("Suscripciones"),
                categorization_method="rule_based",
                confidence_score=0.95,
            )
            for m in range(3)
        ]
        + [
            Transaction(
                account_id=acc_dkk.id,
                user_id=user.id,
                entry_reference=f"DEMO-{idx}-DKK-1",
                amount=Decimal("-220.00"),
                currency="DKK",
                date=today - timedelta(days=4),
                description="SUPERMERCADO NORDICO DEMO",
                creditor_name="SUPERMERCADO NORDICO DEMO",
                credit_debit_indicator="DBIT",
                status="BOOK",
                category_id=categories.get("Alimentación"),
                categorization_method="rule_based",
                confidence_score=0.9,
            )
        ]
    )
    db.add_all(txns)

    if "Alimentación" in categories:
        db.add(
            Budget(
                user_id=user.id,
                category_id=categories["Alimentación"],
                amount_limit=Decimal("450.00"),
                month=today.month,
                year=today.year,
            )
        )

    goal = SavingsGoal(
        user_id=user.id,
        name="Fondo de Emergencia Demo",
        target_amount=Decimal("5000.00"),
        current_amount=Decimal("1000.00"),
        priority=0,
    )
    db.add(goal)
    await db.flush()
    db.add(
        GoalContribution(
            goal_id=goal.id,
            user_id=user.id,
            amount=Decimal("250.00"),
            note="Aportación sintética",
        )
    )
    await detect_and_upsert(db, user.id)

    db.add(
        BrokerConnection(
            user_id=user.id,
            token_encrypted=encrypt_secret("1" * 20),
            query_id="42",
        )
    )
    await db.flush()


async def import_investments() -> None:
    """Import the synthetic portfolios that are missing or were left half done.

    A connection that a user removed is not created again.
    """
    demo_emails = [email for email, _name, _password in DEMO_USERS]
    async with AsyncSessionLocal() as db:
        pending = list(
            await db.scalars(
                select(BrokerConnection.id)
                .join(User, BrokerConnection.user_id == User.id)
                .where(
                    User.email.in_(demo_emails),
                    BrokerConnection.history_complete.is_(False),
                )
                .order_by(User.email)
            )
        )

    for connection_id in pending:
        # Not claim_sync: it would wait 15 minutes for the claim of an interrupted run.
        # Whoever still had it notices and stops without writing.
        claim_id = uuid.uuid4()
        async with AsyncSessionLocal() as db:
            await db.execute(
                update(BrokerConnection)
                .where(BrokerConnection.id == connection_id)
                .values(
                    sync_status="running",
                    sync_claim_id=claim_id,
                    sync_started_at=datetime.now(timezone.utc),
                )
            )
            await db.commit()

        await run_sync(
            AsyncSessionLocal,
            DemoFlexClient(),
            connection_id,
            claim_id=claim_id,
            benchmark=DemoBenchmarkProvider(),
        )

        # run_sync never raises: without this, the demo could start half filled.
        async with AsyncSessionLocal() as db:
            complete = await db.scalar(
                select(BrokerConnection.history_complete).where(
                    BrokerConnection.id == connection_id
                )
            )
        if not complete:
            raise SystemExit("The synthetic investments are incomplete: run it again")


async def seed_demo() -> None:
    check_target()
    try:
        async with AsyncSessionLocal() as db:
            # Before the first write.
            existing = await find_demo_users(db)
            await seed_demo_rates(db)
            categories = await seed_default_categories(db)

            now = datetime.now(timezone.utc)
            missing = [
                idx
                for idx, (email, _name, _password) in enumerate(DEMO_USERS)
                if email not in existing
            ]
            for idx in missing:
                await add_demo_user(db, idx, categories, now)
            # All of them or none: an interruption never leaves a user without data.
            await db.commit()

        await import_investments()
        print(f"Isolated demo ready: {len(missing)} users added")
    finally:
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(seed_demo())
