"""Measure a bank sync and the category corrections against a simulated bank.

    python -m scripts.perf.bench_sync [--accounts 4] [--movements 400]

Only for the throwaway database of ``scripts.perf.seed``. It works on a user of its
own, deleted at the end. No request leaves the machine. The digest printed with each
step covers the stored result, to compare two versions of the code.
"""

import argparse
import asyncio
import hashlib
import random
import time
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import delete, func, select

from app.auth.models import User
from app.banking.models import BankAccount, BankConnection
from app.banking.service import BankingService
from app.categories import service as categories
from app.categories.models import Category
from app.database import AsyncSessionLocal, engine
from app.recurring_charges.models import RecurringCharge
from app.transactions.models import Transaction
from scripts.perf.bench import SQL
from scripts.perf.seed import check_database

PAGE = 200
MERCHANTS = [
    "PAGO MOVIL EN MERCADONA CENTRO, VILLAFICTICIA ES, TARJ. :*000000",
    "COMPRA INTERNET EN AMAZON EU, LUXEMBOURG, TARJ. :*000000",
    "RECIBO ENDESA ENERGIA SAU Nº RECIBO 000000",
    "NETFLIX.COM",
    "BIZUM A FAVOR DE PERSONA SINTETICA CONCEPTO: cena",
    "PAGO MOVIL EN FERRETERIA FICTICIA, VILLAFICTICIA ES, TARJ. :*000000",
    "COMPRA EN KIOSKO SINTETICO, VILLAFICTICIA ES",
    "TRANSFERENCIA DE EMPRESA SINTETICA NOMINA ENERO",
    "PAGO MOVIL EN PADEL CLUB SINTETICO, VILLAFICTICIA ES",
    "COMPRA EN TALLER SINTETICO, VILLAFICTICIA ES",
]


class FakeBank:
    """Answers like Enable Banking, page by page, after a fixed delay."""

    def __init__(self, uids: list[str], movements: int, delay: float) -> None:
        self.delay = delay
        self.requests = 0
        self.pages = {
            uid: self._movements(index, movements) for index, uid in enumerate(uids)
        }

    @staticmethod
    def _movements(seed: int, count: int) -> list[dict[str, Any]]:
        rng = random.Random(seed)  # noqa: S311 - repeatable data
        rows = []
        for i in range(count):
            text = rng.choice(MERCHANTS)
            if rng.random() < 0.3:
                shop = f"COMERCIO{rng.randint(1, 200)} BARRIO"
                text = f"PAGO MOVIL EN {shop}, VILLAFICTICIA ES"
            day = date.today() - timedelta(days=rng.randint(0, 700))
            rows.append(
                {
                    "entry_reference": f"{seed}-{i}",
                    "amount": Decimal(rng.randint(100, 20000)).scaleb(-2),
                    "booking_date": day.isoformat(),
                    "credit_debit_indicator": "CRDT" if "NOMINA" in text else "DBIT",
                    "status": "BOOK",
                    "remittance_information": [text],
                }
            )
        return rows

    async def _wait(self) -> None:
        self.requests += 1
        await asyncio.sleep(self.delay)

    async def get_account_balances(self, uid: str, **_: Any) -> list[dict[str, Any]]:
        await self._wait()
        return [{"balance_type": "ITAV", "amount": Decimal("1000.00")}]

    async def get_all_transactions(
        self, uid: str, date_from: date | None = None, **_: Any
    ) -> list[dict[str, Any]]:
        since = date_from.isoformat() if date_from else ""
        rows = [row for row in self.pages[uid] if row["booking_date"] >= since]
        for _page in range(max(1, -(-len(rows) // PAGE))):
            await self._wait()
        return rows


async def _digest(user_id: uuid.UUID) -> str:
    async with AsyncSessionLocal() as db:
        rows = await db.execute(
            select(
                Transaction.entry_reference,
                Transaction.amount,
                Category.name,
                Transaction.categorization_method,
                func.round(Transaction.suggested_confidence_score * 1000),
                Transaction.is_manually_corrected,
            )
            .outerjoin(Category, Category.id == Transaction.category_id)
            .where(Transaction.user_id == user_id)
            .order_by(Transaction.entry_reference)
        )
        charges = await db.execute(
            select(
                RecurringCharge.merchant_key,
                RecurringCharge.occurrence_count,
                RecurringCharge.status,
            )
            .where(RecurringCharge.user_id == user_id)
            .order_by(RecurringCharge.merchant_key)
        )
        content = repr([tuple(r) for r in rows]) + repr([tuple(r) for r in charges])
    return hashlib.sha256(content.encode()).hexdigest()[:12]


@asynccontextmanager
async def _step(name: str, user_id: uuid.UUID, bank: FakeBank) -> AsyncIterator[None]:
    longest = 0.0
    stop = asyncio.Event()

    async def probe() -> None:
        nonlocal longest
        while not stop.is_set():
            before = time.perf_counter()
            await asyncio.sleep(0.005)
            longest = max(longest, time.perf_counter() - before - 0.005)

    SQL.reset()
    bank.requests = 0
    watcher = asyncio.create_task(probe())
    start = time.perf_counter()
    yield
    seconds = time.perf_counter() - start
    statements = SQL.statements
    stop.set()
    await watcher
    print(
        f"{name:<26} {seconds:>7.2f} s  sql {statements:>5}  bank {bank.requests:>3}"
        f"  loop blocked {longest * 1000:>6.0f} ms  {await _digest(user_id)}"
    )


async def main(accounts: int, movements: int, delay: float) -> None:
    check_database()
    uids = [f"bench-{uuid.uuid4()}" for _ in range(accounts)]
    bank = FakeBank(uids, movements, delay)
    async with AsyncSessionLocal() as db:
        user = User(email=f"{uids[0]}@example.com", name="Bench", hashed_password="x")  # noqa: S106
        db.add(user)
        await db.flush()
        connection = BankConnection(
            user_id=user.id, bank_name="Bench", bank_country="ES", status="active"
        )
        db.add(connection)
        await db.flush()
        db.add_all(
            BankAccount(
                user_id=user.id,
                connection_id=connection.id,
                external_uid=uid,
                currency="EUR",
            )
            for uid in uids
        )
        await db.commit()
    user_id = user.id
    try:
        for name in ("first sync", "second sync"):
            async with _step(name, user_id, bank), AsyncSessionLocal() as db:
                await BankingService(db, bank).sync_all(user_id)  # type: ignore[arg-type]
                await db.commit()
        async with _step("categorize all", user_id, bank), AsyncSessionLocal() as db:
            stored = await db.scalars(
                select(Transaction).where(Transaction.user_id == user_id)
            )
            await categories.categorize_batch(db, list(stored), user_id)
            await db.commit()
        async with AsyncSessionLocal() as db:
            ids = list(
                await db.scalars(
                    select(Transaction.id)
                    .where(Transaction.user_id == user_id)
                    .order_by(Transaction.entry_reference)
                    .limit(20)
                )
            )
            category = await db.scalar(
                select(Category.id).where(
                    Category.name == "Ocio", Category.user_id.is_(None)
                )
            )
            assert category is not None  # noqa: S101
            await db.execute(
                Transaction.__table__.update()  # type: ignore[attr-defined]
                .where(Transaction.__table__.c.id.in_(ids[1:]))
                .values(suggested_category_id=category)
            )
            await db.commit()
        async with _step("correct one", user_id, bank), AsyncSessionLocal() as db:
            await categories.correct_category(db, user_id, ids[0], category)
            await db.commit()
        name = "accept 19 suggestions"
        async with _step(name, user_id, bank), AsyncSessionLocal() as db:
            print("  ", await categories.accept_suggestions(db, user_id, ids[1:]))
            await db.commit()
    finally:
        async with AsyncSessionLocal() as db:
            await db.execute(delete(User).where(User.id == user_id))
            await db.commit()
        await engine.dispose()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--accounts", type=int, default=4)
    parser.add_argument("--movements", type=int, default=400, help="per account")
    parser.add_argument("--delay", type=float, default=0.3, help="bank latency, s")
    args = parser.parse_args()
    asyncio.run(main(args.accounts, args.movements, args.delay))
