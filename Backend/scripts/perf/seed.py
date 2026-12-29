"""Fill a throwaway PostgreSQL database with synthetic data for measurements.

Run it from Backend/ with DATABASE_URL pointing at a database whose name ends in
``_perf``; it refuses any other one. See docs/PERFORMANCE_AUDIT.md.
"""

import asyncio
import random
import uuid
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

from cryptography.fernet import Fernet
from sqlalchemy import insert, select
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.models import User
from app.auth.service import hash_password
from app.banking.models import BankAccount, BankConnection
from app.budgets.models import Budget
from app.categories.models import Category
from app.categories.seed import seed_default_categories
from app.config import settings
from app.core.crypto import encrypt_secret
from app.database import AsyncSessionLocal, engine
from app.goals.models import GoalContribution, SavingsGoal
from app.investments.demo import DemoBenchmarkProvider, DemoFlexClient
from app.investments.models import BrokerConnection
from app.investments.sync import run_sync
from app.recurring_charges.service import detect_and_upsert
from app.transactions.models import Transaction

PASSWORD = "perf-password"  # noqa: S105 - synthetic users of a throwaway database
EMAILS = ("perf-a@example.com", "perf-b@example.com")
TRANSACTIONS = {EMAILS[0]: 12_000, EMAILS[1]: 1_500}
DAYS = 3 * 365

MERCHANTS = {
    "Alimentación": ("MERCADONA", "CARREFOUR EXPRESS", "LIDL SUPERMERCADOS"),
    "Restaurantes y Bares": ("BAR LA ESQUINA", "TELEPIZZA", "CAFETERIA CENTRAL"),
    "Transporte": ("REPSOL ESTACION", "RENFE VIAJEROS", "UBER TRIP"),
    "Vivienda": ("ALQUILER PISO",),
    "Suministros": ("ENDESA ENERGIA", "MOVISTAR"),
    "Salud": ("FARMACIA CENTRO",),
    "Ocio": ("CINES YELMO", "STEAM GAMES"),
    "Ropa": ("ZARA", "DECATHLON"),
    "Suscripciones": ("NETFLIX", "SPOTIFY"),
    "Inversión": ("INTERACTIVE BROKERS",),
}
INCOME = {
    "Nómina": ("EMPRESA SINTETICA SL",),
    "Transferencias recibidas": tuple(f"PERSONA SINTETICA {n}" for n in range(12)),
    "Devoluciones": ("AMAZON DEVOLUCION",),
}


def check_database() -> None:
    url = make_url(settings.database_url)
    # A "database" in the query replaces the one in the path.
    name = str(url.query.get("database", url.database))
    if not name.endswith("_perf"):
        raise SystemExit(f"Refusing to write to '{name}': its name must end in _perf")


async def check_synthetic(db: AsyncSession) -> None:
    """Refuse a database with anything else, such as a renamed copy of a real one."""
    emails = await db.scalars(select(User.email))
    # bench_sync.py works on "bench-..." users, left behind if it is interrupted.
    unknown = any(
        email not in EMAILS
        and not (email.startswith("bench-") and email.endswith("@example.com"))
        for email in emails
    )
    # Neither script links a bank: only a real consent has a session.
    linked = await db.scalar(
        select(BankConnection.id).where(BankConnection.session_id.is_not(None)).limit(1)
    )
    if unknown or linked is not None:
        raise SystemExit("Refusing to read data that scripts.perf.seed did not create")


def _transactions(
    rng: random.Random,
    user_id: uuid.UUID,
    accounts: list[uuid.UUID],
    categories: dict[str, uuid.UUID],
    count: int,
) -> list[dict[str, object]]:
    today = date.today()
    rows = []
    for n in range(count):
        is_income = rng.random() < 0.08
        name = rng.choice(list(INCOME if is_income else MERCHANTS))
        merchant = rng.choice((INCOME if is_income else MERCHANTS)[name])
        cents = rng.randint(2_000, 220_000) if is_income else -rng.randint(90, 18_000)
        # Some rows stay without category, as after a real sync.
        category = None if rng.random() < 0.07 else categories[name]
        rows.append(
            {
                "id": uuid.UUID(int=rng.getrandbits(128), version=4),
                "account_id": rng.choice(accounts),
                "user_id": user_id,
                "entry_reference": f"PERF-{n}",
                "amount": Decimal(cents) / 100,
                "currency": "EUR",
                "date": today - timedelta(days=rng.randrange(DAYS)),
                "description": f"COMPRA {merchant} REF {n}",
                "creditor_name": merchant,
                "credit_debit_indicator": "CRDT" if is_income else "DBIT",
                "status": "BOOK",
                "category_id": category,
                "categorization_method": "global_dict" if category else None,
                "confidence_score": 0.9 if category else 0.0,
                "is_manually_corrected": False,
            }
        )
    return rows


async def _seed_user(email: str, categories: dict[str, uuid.UUID]) -> uuid.UUID:
    rng = random.Random(email)  # noqa: S311 - reproducible data, not security
    now = datetime.now(timezone.utc)
    async with AsyncSessionLocal() as db:
        user = User(
            email=email,
            name="Persona Sintética",
            hashed_password=hash_password(PASSWORD),
        )
        db.add(user)
        await db.flush()
        accounts = []
        for n in range(3):
            connection = BankConnection(
                user_id=user.id,
                bank_name=f"Banco sintético {n}",
                bank_country="ES",
                status="active",
            )
            db.add(connection)
            await db.flush()
            for m in range(2):
                account = BankAccount(
                    connection_id=connection.id,
                    user_id=user.id,
                    external_uid=uuid.uuid4().hex,
                    iban=f"ES00000000000000000{n}{m}",
                    name=f"Cuenta {n}{m}",
                    balance_amount=Decimal(rng.randint(10_000, 900_000)) / 100,
                    balance_type="ITAV",
                    last_synced_at=now,
                )
                db.add(account)
                await db.flush()
                accounts.append(account.id)
        await db.execute(
            insert(Transaction),
            _transactions(rng, user.id, accounts, categories, TRANSACTIONS[email]),
        )
        for back in range(6):
            index = now.year * 12 + now.month - 1 - back
            for name in MERCHANTS:
                if name != "Inversión":
                    db.add(
                        Budget(
                            user_id=user.id,
                            category_id=categories[name],
                            amount_limit=Decimal(rng.randint(100, 900)),
                            month=index % 12 + 1,
                            year=index // 12,
                        )
                    )
        for n in range(4):
            goal = SavingsGoal(
                user_id=user.id,
                name=f"Objetivo {n}",
                target_amount=Decimal(3_000 * (n + 1)),
                current_amount=Decimal(600),
                priority=n,
            )
            db.add(goal)
            await db.flush()
            for _ in range(12):
                db.add(
                    GoalContribution(
                        goal_id=goal.id, user_id=user.id, amount=Decimal(50)
                    )
                )
        await detect_and_upsert(db, user.id)
        claim_id = uuid.uuid4()
        broker = BrokerConnection(
            id=uuid.uuid4(),
            user_id=user.id,
            token_encrypted=encrypt_secret("1" * 20),
            query_id="42",
            sync_status="running",
            sync_claim_id=claim_id,
            sync_started_at=now,
        )
        db.add(broker)
        await db.commit()
    await run_sync(
        AsyncSessionLocal,
        DemoFlexClient(),
        broker.id,
        claim_id=claim_id,
        benchmark=DemoBenchmarkProvider(),
    )
    return user.id


async def main() -> None:
    check_database()
    if not settings.investments_encryption_key:
        settings.investments_encryption_key = Fernet.generate_key().decode()
    async with AsyncSessionLocal() as db:
        if await db.scalar(select(User.id).limit(1)):
            print("Already seeded")
            return
        categories = await seed_default_categories(db)
        extra = await db.scalar(select(Category.id).limit(1))
        assert extra is not None  # noqa: S101
    for email in EMAILS:
        print(email, await _seed_user(email, categories))
    async with engine.connect() as connection:
        await connection.exec_driver_sql("COMMIT")
        await connection.exec_driver_sql("VACUUM ANALYZE")
    await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
