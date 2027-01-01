"""A made-up Santander statement and what Wallo has of it. No name or amount is real.

Two hidden accounts with the same IBAN as the visible one, as when renewing a consent
duplicated them: each payment of the statement is visible, hidden or nowhere.
"""

from __future__ import annotations

import asyncio
import csv
import hashlib
import io
import json
import sys
import uuid
from collections.abc import Iterable
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from typing import Any

from sqlalchemy import inspect, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.auth.models import User
from app.banking.models import BankAccount, BankConnection
from app.banking.recovery import Action, Answer, Measurement, run
from app.categories.models import Category, CategoryCorrection
from app.categories.seed import seed_default_categories
from app.database import AsyncSessionLocal, Base, engine
from app.transactions.models import Transaction
from app.transactions.service import store_transactions

Sessions = async_sessionmaker[AsyncSession]

ME = "Ana Perez Gomez"
IBAN = "ES9121000418450200051332"
CUT = date(2026, 9, 29)
MEASURED = datetime(2026, 12, 31, 14, 41, tzinfo=timezone.utc)
LONG_AGO = datetime(2026, 4, 9, 8, tzinfo=timezone.utc)
SHA = "ab" * 32


def made_up(number: int) -> uuid.UUID:
    """With a letter: SQLite takes the ones that only have digits for a number."""
    return uuid.UUID(int=(0xA << 124) + number)


USER, ACTIVE, FIRST, SECOND, REVOLUT = (made_up(n) for n in range(1, 6))


def shop(name: str) -> str:
    return f"Compra {name}, Madrid, Tarjeta 555555******4444"


KIOSK, BAR, BOOKS = shop("Kiosk Inventado"), shop("Bar Luna"), shop("Libreria Rio")
PHARMACY, MARKET = shop("Farmacia Sol"), shop("Super Norte")
TO_MYSELF = "Transferencia A Favor De Ana Perez Gomez"
TOP_UP = "Compra REVOLUT**1111*, Dublin, Tarjeta 555555******4444"
BIZUM = "Bizum A Favor De Eva Concepto: Cena"

# Day, text and amount of each row, from the oldest.
Payment = tuple[str, str, str]
PAYMENTS: list[Payment] = [
    ("2026-01-02", KIOSK, "-8.00"),
    ("2026-02-03", BAR, "-12.00"),
    ("2026-02-10", "Recibo Luz Inventada Sa, Nº Recibo 0049", "-30.00"),
    ("2026-04-15", BIZUM, "-20.00"),
    ("2026-04-16", PHARMACY, "-5.00"),
    ("2026-04-17", BAR, "-6.50"),
    ("2026-07-01", "Transferencia De Empresa Inventada Sl, Nomina", "1000.00"),
    ("2026-08-02", BOOKS, "-15.00"),
    ("2026-08-02", BOOKS, "-15.00"),
    ("2026-09-26", TOP_UP, "-25.00"),
    ("2026-09-27", TO_MYSELF, "-50.00"),
    ("2026-10-02", BAR, "-9.00"),
    ("2026-12-10", MARKET, "-40.00"),
]
OPENING = Decimal("500.00")


def as_csv(payments: Iterable[Payment] = PAYMENTS, opening: Decimal = OPENING) -> str:
    """From the newest to the oldest, as the bank gives it."""
    balance, rows = opening, []
    for day, text, amount in payments:
        balance += Decimal(amount)
        rows.append([day, day, text, amount, str(balance)])
    stream = io.StringIO(newline="")
    header = ["Fecha operación", "Fecha valor", "Concepto", "Importe", "Saldo"]
    csv.writer(stream).writerows([header, *reversed(rows)])
    return stream.getvalue()


def numbered(number: int) -> uuid.UUID:
    """The id of a movement that Wallo already had."""
    return made_up(1000 + number)


def stored(
    number: int, account_id: uuid.UUID, payment: Payment, **fields: Any
) -> Transaction:
    day, text, amount = payment
    values = {
        "id": numbered(number),
        "account_id": account_id,
        "user_id": USER,
        "date": date.fromisoformat(day),
        "value_date": date.fromisoformat(day),
        "description": text,
        "amount": Decimal(amount),
        "currency": "EUR",
        "credit_debit_indicator": "CRDT" if Decimal(amount) > 0 else "DBIT",
        "status": "BOOK",
        "entry_reference": f"ref-{number}",
        "created_at": LONG_AGO,
        "updated_at": LONG_AGO,
    }
    return Transaction(**{**values, **fields})


def fingerprint(ids: Iterable[uuid.UUID]) -> str:
    return hashlib.sha256("\n".join(map(str, sorted(ids))).encode()).hexdigest()


ORIGINALS = (numbered(11), numbered(12))
MEASUREMENT = Measurement(
    sha256=SHA,
    user_id=USER,
    active_id=ACTIVE,
    hidden_ids=frozenset({FIRST, SECOND}),
    visible_from=CUT,
    measured_at=MEASURED,
    rows=len(PAYMENTS),
    closing=OPENING + sum(Decimal(amount) for *_, amount in PAYMENTS),
    originals=2,
    originals_sha256=fingerprint(ORIGINALS),
    booked=4,
    pending=1,
    created=6,
    other_text=1,
)


@dataclass
class World:
    sessions: Sessions
    categories: dict[str, uuid.UUID]
    m: Measurement = MEASUREMENT
    payments: list[Payment] = field(default_factory=lambda: PAYMENTS)
    source: str = field(default_factory=as_csv)

    async def run(self, action: Action, **options: Any) -> Answer:
        return await run(self.sessions, action, self.m, self.source, **options)

    async def apply(self, **options: Any) -> Answer:
        """Look at it and say yes."""
        preview = await self.run("preview", **options)
        assert preview.stopped is None, preview.html
        assert preview.code
        answer = await self.run("apply", code=preview.code, **options)
        assert (answer.state, answer.counts) == ("applied", preview.counts), answer.html
        return answer

    def measured(self, **changes: Any) -> None:
        self.m = replace(self.m, **changes)

    async def add(self, *rows: Any) -> None:
        async with self.sessions() as db:
            db.add_all(rows)
            await db.commit()

    async def change(self, model: Any, id_: uuid.UUID, **values: Any) -> None:
        async with self.sessions() as db:
            row = await db.get_one(model, id_)
            for name, value in values.items():
                setattr(row, name, value)
            await db.commit()

    async def rows(self, account_id: uuid.UUID) -> list[Transaction]:
        async with self.sessions() as db:
            found = await db.scalars(
                select(Transaction)
                .where(Transaction.account_id == account_id)
                .order_by(Transaction.date, Transaction.amount, Transaction.id)
            )
            return list(found)

    async def one(self, id_: uuid.UUID) -> Transaction:
        async with self.sessions() as db:
            return await db.get_one(Transaction, id_)

    def created(self, text: str) -> uuid.UUID:
        """The id of a payment. The order of the file is the opposite of the list."""
        position = next(i for i, each in enumerate(self.payments) if each[1] == text)
        return self.m.id_of(self.m.rows - position)

    async def dump(self) -> dict[str, list[tuple[Any, ...]]]:
        """Every row of every table, to compare two moments."""
        async with self.sessions() as db:
            return {
                table.name: sorted(map(tuple, await db.execute(select(table))), key=str)
                for table in Base.metadata.sorted_tables
            }


def _account(
    id_: uuid.UUID, connection: uuid.UUID, synced_at: datetime, **fields: Any
) -> BankAccount:
    values = {
        "user_id": USER,
        "connection_id": connection,
        "external_uid": f"uid-{id_}",
        "iban": IBAN,
        "name": ME.upper(),
        "currency": "EUR",
        "balance_amount": MEASUREMENT.closing,
        "balance_type": "ITAV",
        "last_synced_at": synced_at,
        "created_at": synced_at,
    }
    return BankAccount(id=id_, **{**values, **fields})


async def make_world(sessions: Sessions, *extra: Payment) -> World:
    """``extra`` are more payments that are only in the statement."""
    async with sessions() as db:
        await seed_default_categories(db)
        categories = {
            name: id_
            for name, id_ in await db.execute(select(Category.name, Category.id))
        }
        db.add(
            User(id=USER, email="ana@example.com", name=ME, hashed_password="x")  # noqa: S106
        )
        await db.flush()
        for number, bank, status in (
            (ACTIVE, "Santander Inventado", "active"),
            (FIRST, "Santander Inventado", "disconnected"),
            (SECOND, "Santander Inventado", "disconnected"),
            (REVOLUT, "Revolut", "active"),
        ):
            db.add(
                BankConnection(
                    id=uuid.UUID(int=100 + number.int),
                    user_id=USER,
                    bank_name=bank,
                    bank_country="ES",
                    status=status,
                    session_id=f"session-{number}" if status == "active" else None,
                )
            )
        await db.flush()

        def connection(id_: uuid.UUID) -> uuid.UUID:
            return uuid.UUID(int=100 + id_.int)

        june = datetime(2026, 6, 8, tzinfo=timezone.utc)
        db.add_all(
            [
                _account(ACTIVE, connection(ACTIVE), MEASURED),
                _account(FIRST, connection(FIRST), LONG_AGO),
                _account(SECOND, connection(SECOND), june),
                _account(REVOLUT, connection(REVOLUT), MEASURED, iban="LT1", name=ME),
            ]
        )
        await db.flush()

        eating, home = categories["Restaurantes y Bares"], categories["Vivienda"]
        automatic = {"categorization_method": "keyword_rule", "confidence_score": 0.9}
        by_hand = {"categorization_method": "manual", "is_manually_corrected": True}
        bar, bill, bizum = PAYMENTS[1], PAYMENTS[2], PAYMENTS[3]
        db.add_all(
            [
                stored(1, FIRST, bar, category_id=eating, **automatic),
                # The copy of the other connection, which only differs in this.
                stored(
                    2,
                    SECOND,
                    bar,
                    entry_reference="ref-1",
                    category_id=categories["Otros gastos"],
                    **automatic,
                ),
                stored(3, FIRST, bill, category_id=home, **by_hand),
                stored(4, SECOND, bizum, status="PDNG"),
                stored(5, SECOND, PAYMENTS[4]),
                # Copies of payments that are already there
                stored(6, SECOND, PAYMENTS[4], status="PDNG", entry_reference=None),
                stored(7, SECOND, PAYMENTS[5]),
                stored(
                    8,
                    SECOND,
                    ("2026-04-17", "Pendiente", "-6.50"),
                    status="PDNG",
                    entry_reference=None,
                ),
                stored(9, FIRST, ("2026-02-04", "Anulado", "-77.00"), status="RJCT"),
                stored(11, ACTIVE, PAYMENTS[11], category_id=eating, **automatic),
                stored(12, ACTIVE, PAYMENTS[12]),
                # The other half of the last transfer before the first visible day.
                stored(
                    20,
                    REVOLUT,
                    ("2026-09-30", "Transferencia recibida", "50.00"),
                    debtor_name=ME,
                    bank_transaction_code="TRANSFER",
                ),
                stored(21, REVOLUT, ("2026-10-05", "Bar Luna", "-3.00")),
            ]
        )
        await db.flush()
        db.add(
            CategoryCorrection(
                user_id=USER,
                transaction_id=numbered(3),
                original_description="x",
                amount=Decimal("-30.00"),
                corrected_category_id=home,
                is_one_off=True,
                created_at=LONG_AGO + timedelta(days=1),
            )
        )
        await db.commit()
    payments = sorted([*PAYMENTS, *extra], key=lambda payment: payment[0])
    world = World(sessions, categories, payments=payments, source=as_csv(payments))
    world.measured(
        rows=len(payments),
        created=MEASUREMENT.created + len(extra),
        closing=OPENING + sum(Decimal(amount) for *_, amount in payments),
    )
    return world


def arguments(m: Measurement) -> list[str]:
    return [
        f"--sha256={m.sha256}",
        f"--usuario={m.user_id}",
        f"--cuenta={m.active_id}",
        "--ocultas",
        *map(str, sorted(m.hidden_ids)),
        f"--visible-desde={m.visible_from}",
        f"--medido={m.measured_at.isoformat()}",
        f"--filas={m.rows}",
        f"--cierre={m.closing}",
        f"--originales={m.originals}",
        f"--huella-originales={m.originals_sha256}",
        f"--confirmados={m.booked}",
        f"--sin-confirmar={m.pending}",
        f"--nuevos={m.created}",
        f"--otro-texto={m.other_text}",
    ]


# ── For tools/extracto/test_recovery.py, which runs outside ───────────────────


async def _create() -> None:
    """Only in a database without a single table: it cannot be the one of anybody."""
    async with engine.begin() as connection:
        if await connection.run_sync(lambda c: inspect(c).get_table_names()):
            raise SystemExit("The database is not empty")
        await connection.run_sync(Base.metadata.create_all)
    world = await make_world(AsyncSessionLocal)
    print(json.dumps({"csv": world.source, "options": arguments(world.m)[1:]}))


async def _send() -> None:
    """A sync brings the last payment of the statement again, with another date."""
    day, text, amount = PAYMENTS[10]
    async with AsyncSessionLocal() as db:
        raw = {
            "entry_reference": "sent-again",
            "booking_date": CUT.isoformat(),
            "value_date": day,
            "credit_debit_indicator": "DBIT",
            "status": "BOOK",
            "amount": abs(Decimal(amount)),
            "currency": "EUR",
            "remittance_information": text,
        }
        await store_transactions(db, await db.get_one(BankAccount, ACTIVE), [raw])
        await db.commit()


async def _hold(seconds: float) -> None:
    """Nobody else can start meanwhile."""
    async with AsyncSessionLocal() as db:
        await db.execute(select(BankConnection).with_for_update())
        print("held", flush=True)
        await asyncio.sleep(seconds)


if __name__ == "__main__":
    if sys.argv[1:] == ["send"]:
        asyncio.run(_send())
    else:
        asyncio.run(_hold(float(sys.argv[1])) if sys.argv[1:] else _create())
