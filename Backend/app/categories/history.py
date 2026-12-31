"""Decide again the categories of the movements that are already stored.

Run from Backend/. Without options it only shows what would change:

    python -m app.categories.history [--preview | --apply | --undo NUMBER]

It covers the booked movements of the connected accounts, except for the transfers and
what the user decided. No movement loses the category that it has: if Wallo would not
give one now, it stays. Everything it changes is saved first, so that it can be undone.

This decides for all users at once, and again when it applies. To apply exactly what
somebody has looked at, for one user, see app.categories.lot.
"""

from __future__ import annotations

import argparse
import asyncio
import uuid
from collections import Counter, defaultdict
from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
from itertools import batched
from typing import Any

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.auth.models import User
from app.banking.models import BankAccount, BankConnection
from app.categories.merchant_model import (
    ModelUnavailableError,
    Question,
    build_merchant_model,
)
from app.categories.merchant_profiles import (
    ROUND_SIZE,
    Model,
    ask_pending,
    question_about,
)
from app.categories.models import Category, CategoryRun, CategoryRunChange, Merchant
from app.categories.service import (
    QUERY_SIZE,
    categorize_batch,
    lock_corrections,
    read_merchants,
)
from app.config import settings
from app.core.cache import commit_and_invalidate_dashboard
from app.database import AsyncSessionLocal
from app.exchange_rates.service import converted
from app.refunds.service import match_refunds
from app.transactions.models import Transaction
from app.transfers.service import is_transfer

RESTORED = (
    "category_id",
    "categorization_method",
    "confidence_score",
    "suggested_category_id",
    "suggested_confidence_score",
    "suggested_categorization_method",
    "merchant_key",
)
_NO_CATEGORY = "Sin categoría"

Sessions = async_sessionmaker[AsyncSession]


def _state(row: Transaction | CategoryRunChange) -> dict[str, Any]:
    return {name: getattr(row, name) for name in RESTORED}


@dataclass(frozen=True, slots=True)
class _Movement:
    """A movement with its new category, and what it had before."""

    now: Transaction
    before: dict[str, Any]
    account: str
    merchant: str
    # None if there is no exchange rate for its currency.
    euros: Decimal | None
    # What can be asked about its shop, if its category depends on that.
    question: Question | None
    # Wallo would not give a category now, so it keeps the one that it has.
    is_kept: bool

    @property
    def new_category(self) -> bool:
        return self.now.category_id != self.before["category_id"]


@dataclass(frozen=True, slots=True)
class _Row:
    movement: Transaction
    account: str
    euros: Decimal | None
    # Names that can be the one of the holder.
    holder: tuple[str | None, ...]


async def load_rows(
    db: AsyncSession, user_id: uuid.UUID, *, lock: bool = False
) -> list[_Row]:
    """The movements of the history, with their account and their amount in euros."""
    euros = converted(Transaction.amount, Transaction.currency, Transaction.date)
    statement = (
        select(
            Transaction,
            BankConnection.bank_name,
            BankAccount.currency,
            BankAccount.name,
            User.name,
            euros,
        )
        .join(BankAccount, BankAccount.id == Transaction.account_id)
        .join(BankConnection, BankConnection.id == BankAccount.connection_id)
        .join(User, User.id == Transaction.user_id)
        .where(
            Transaction.user_id == user_id,
            Transaction.status == "BOOK",
            BankConnection.status != "disconnected",
            ~is_transfer(),
        )
        .order_by(Transaction.date, Transaction.id)
    )
    if lock:
        # What the user is correcting right now is theirs: skip it, do not wait.
        statement = statement.with_for_update(
            of=Transaction, key_share=True, skip_locked=True
        )
    found = (await db.execute(statement)).all()
    labels = _label_accounts(
        {
            movement.account_id: f"{bank} {currency}"
            for movement, bank, currency, *_ in found
        }
    )
    return [
        _Row(movement, labels[movement.account_id], amount, tuple(holder))
        for movement, _, _, *holder, amount in found
    ]


def _label_accounts(accounts: dict[uuid.UUID, str]) -> dict[uuid.UUID, str]:
    """Two accounts can be of the same bank and currency: those get a number."""
    repeated = Counter(accounts.values())
    numbers: Counter[str] = Counter()
    labels = {}
    for id_, name in sorted(accounts.items()):
        numbers[name] += 1
        labels[id_] = f"{name} {numbers[name]}" if repeated[name] > 1 else name
    return labels


async def _get_answers(sessions: Sessions, model: Model | None) -> None:
    """Complete the profiles of the shops, as far as possible.

    Only of those whose movements Wallo would decide, and with a name that can leave.
    """
    shops = await _find_questions(sessions)
    if model is None:
        print("No hay clave de Claude: no se pregunta por los comercios nuevos.")
    else:
        try:
            for part in batched(sorted(shops), ROUND_SIZE):
                await _ask(sessions, model, part)
        except ModelUnavailableError as exc:
            print(f"Claude no responde: {exc}")
    answered = 0
    async with sessions() as db:
        for keys in batched(shops, QUERY_SIZE):
            answered += await db.scalar(
                select(func.count()).where(
                    Merchant.key.in_(keys), Merchant.status.in_(("done", "unknown"))
                )
            )
    print(f"Comercios: {len(shops)}. Comercios sin respuesta: {len(shops) - answered}")


async def _find_questions(sessions: Sessions) -> dict[str, Question]:
    """What can be asked now, by the key of each shop."""
    shops: dict[str, Question] = {}
    # Nothing is written: closing the session forgets the changes.
    async with sessions(autoflush=False) as db:
        for user_id in (await db.scalars(select(User.id))).all():
            for movement in await _decide_again(db, user_id):
                if movement.question and movement.now.merchant_key:
                    shops[movement.now.merchant_key] = movement.question
    return shops


async def _ask(sessions: Sessions, model: Model, shops: Collection[str]) -> None:
    async def find(_: AsyncSession) -> dict[str, Question]:
        # Since the last batch, the user may have decided some of them, or gone.
        now = await _find_questions(sessions)
        return {key: now[key] for key in shops if key in now}

    await ask_pending(sessions, model, find)


def is_decided(movement: Transaction) -> bool:
    """By the user: that movement, or its merchant."""
    return movement.is_manually_corrected or movement.categorization_method in (
        "manual",
        "merchant_map",
    )


async def _decide_again(
    db: AsyncSession, user_id: uuid.UUID, *, lock: bool = False
) -> list[_Movement]:
    """Change the movements of a user, without saving them."""
    rows = await load_rows(db, user_id, lock=lock)
    before = [_state(row.movement) for row in rows]
    await categorize_batch(
        db, [row.movement for row in rows if not is_decided(row.movement)], user_id
    )
    kept = set()
    for row, state in zip(rows, before, strict=True):
        if row.movement.category_id is None and state["category_id"] is not None:
            kept.add(row.movement.id)
            for name in set(RESTORED) - {"merchant_key"}:
                setattr(row.movement, name, state[name])
    shops = await read_merchants([row.movement for row in rows])
    return [
        _Movement(
            now=row.movement,
            before=state,
            account=row.account,
            merchant=shop.name,
            euros=row.euros,
            question=(
                None
                if is_decided(row.movement)
                else question_about(row.movement, shop, row.holder)
            ),
            is_kept=row.movement.id in kept,
        )
        for row, state, shop in zip(rows, before, shops, strict=True)
    ]


async def preview(sessions: Sessions, model: Model | None) -> None:
    """Show what would change. It only saves what the model answers."""
    await _get_answers(sessions, model)
    movements = []
    # Nothing is written: closing the session forgets the changes.
    async with sessions(autoflush=False) as db:
        for user_id in (await db.scalars(select(User.id))).all():
            movements += await _decide_again(db, user_id)
        names = await _load_names(db)
    _show_totals(movements, names)
    _show_spending(movements, names)
    _show_replaced(movements, names)
    print("\nNo se ha cambiado ningún movimiento.")


async def apply(
    sessions: Sessions, model: Model | None, redis: Any | None = None
) -> None:
    """Change the categories, and save what they were."""
    await _get_answers(sessions, model)
    async with sessions() as db:
        movements = []
        for user_id in (await db.scalars(select(User.id))).all():
            movements += await _decide_again(db, user_id, lock=True)
        names = await _load_names(db)
        _show_totals(movements, names)
        _show_spending(movements, names)
        # What was undone is decided again here, whether or not it changes.
        await db.execute(delete(CategoryRun).where(CategoryRun.undone_at.is_not(None)))
        changed = [each for each in movements if _state(each.now) != each.before]
        if not changed:
            await db.commit()
            print("\nNo hay nada que cambiar.")
            return
        run = CategoryRun()
        db.add(run)
        await db.flush()
        db.add_all(
            CategoryRunChange(
                run_id=run.id,
                transaction_id=movement.now.id,
                new_category_id=movement.now.category_id,
                new_method=movement.now.categorization_method,
                **movement.before,
            )
            for movement in changed
        )
        await commit_for(db, redis, {movement.now.user_id for movement in changed})
    print(
        f"\nCambian de categoría {sum(each.new_category for each in changed)} "
        "movimientos. Para deshacerlo:"
        f"\n    python -m app.categories.history --undo {run.id}"
    )


async def undo(sessions: Sessions, number: int, redis: Any | None = None) -> None:
    """Give back what the movements had, except for what the user decided later.

    The background task does not decide them again until somebody applies another time.
    """
    is_there = CategoryRun.undone_at.is_(None)
    changes = select(Transaction, CategoryRunChange).join(
        CategoryRunChange, CategoryRunChange.transaction_id == Transaction.id
    )
    async with sessions() as db:
        run = await db.scalar(
            select(CategoryRun)
            .where(CategoryRun.id == number, is_there)
            .with_for_update()
        )
        if run is None:
            raise SystemExit(f"No hay ningún cambio con el número {number}.")
        latest = await db.scalar(select(func.max(CategoryRun.id)).where(is_there))
        if latest != number:
            raise SystemExit(f"Deshaz antes el cambio {latest}, que es posterior.")
        user_ids = (
            await db.scalars(
                changes.with_only_columns(Transaction.user_id)
                .where(CategoryRunChange.run_id == number)
                .distinct()
            )
        ).all()
        # A correction in progress locks the same movements, in another order.
        for user_id in sorted(user_ids):
            await lock_corrections(db, user_id)
        rows = (
            await db.execute(
                changes.where(CategoryRunChange.run_id == number)
                .order_by(Transaction.id)
                .with_for_update(of=Transaction, key_share=True)
            )
        ).all()
        kept = 0
        for movement, old in rows:
            before = _state(old)
            movement.merchant_key = old.merchant_key
            if _was_decided_later(movement, old):
                kept += _state(movement) != before
                continue
            for name, value in before.items():
                setattr(movement, name, value)
        run.undone_at = datetime.now(timezone.utc)
        await commit_for(db, redis, user_ids)
    print(f"Movimientos devueltos: {len(rows) - kept}")
    print(f"Se quedan como dijo el usuario después: {kept}")


def _was_decided_later(movement: Transaction, old: CategoryRunChange) -> bool:
    """By the user: on that movement, or on another one of its merchant."""
    is_new = (movement.category_id, movement.categorization_method) != (
        old.new_category_id,
        old.new_method,
    )
    return movement.is_manually_corrected or (
        is_new and movement.categorization_method == "merchant_map"
    )


async def commit_for(
    db: AsyncSession, redis: Any | None, user_ids: Collection[uuid.UUID]
) -> None:
    """Commit new categories, and what follows from them."""
    for user_id in sorted(user_ids):
        await match_refunds(db, user_id)
    await db.commit()  # Also if the users are gone
    for user_id in user_ids:
        await commit_and_invalidate_dashboard(db, redis, user_id)


# ── What it shows ─────────────────────────────────────────────────────────────


class _Names(dict[uuid.UUID | None, str]):
    """How each category is called, and which ones the reports leave out."""

    def __init__(self, categories: Collection[Category]) -> None:
        super().__init__({category.id: category.name for category in categories})
        self[None] = _NO_CATEGORY
        self.special = {category.id for category in categories if category.is_special}


async def _load_names(db: AsyncSession) -> _Names:
    return _Names((await db.scalars(select(Category))).all())


class _Total:
    """How many movements, and how much."""

    def __init__(self) -> None:
        self.count = 0
        self.euros = Decimal(0)

    def add(self, movement: _Movement) -> None:
        self.count += 1
        self.euros += movement.euros or 0

    def __str__(self) -> str:
        return f"{self.count:>7} {self.euros:>12.2f} €"


def _show_table(
    title: str, columns: Sequence[str], rows: dict[str, list[_Total]]
) -> None:
    print(f"\n{title:<38}" + "".join(f"{column:>22}" for column in columns))
    for label, totals in sorted(rows.items()):
        print(f"  {label:<36}" + "".join(str(total) for total in totals))


def _show_totals(movements: Sequence[_Movement], names: _Names) -> None:
    def expenses_by(label: Callable[[_Movement], str]) -> dict[str, list[_Total]]:
        rows: dict[str, list[_Total]] = defaultdict(lambda: [_Total() for _ in "123"])
        for movement in movements:
            if movement.now.amount >= 0:
                continue
            everything, before, after = rows[label(movement)]
            everything.add(movement)
            if movement.before["category_id"] is None:
                before.add(movement)
            if movement.now.category_id is None:
                after.add(movement)
        return rows

    columns = ("gastos", "sin categoría ahora", "sin categoría después")
    _show_table("Por cuenta", columns, expenses_by(lambda each: each.account))
    _show_table("Por mes", columns, expenses_by(lambda each: f"{each.now.date:%Y-%m}"))

    categories: dict[str, list[_Total]] = defaultdict(lambda: [_Total(), _Total()])
    for movement in movements:
        categories[names[movement.before["category_id"]]][0].add(movement)
        categories[names[movement.now.category_id]][1].add(movement)
    _show_table("Por categoría", ("ahora", "después"), categories)

    # An account can have movements in other currencies, which do not add up.
    unknown: dict[tuple[str, str], list[Decimal]] = defaultdict(list)
    for movement in movements:
        if movement.euros is None:
            now = movement.now
            unknown[movement.account, now.currency].append(now.amount)
    if unknown:
        print("\nSin cambio a euros. Arriba se cuentan, pero no suman nada:")
        for (account, currency), amounts in sorted(unknown.items()):
            print(f"  {account:<36}{len(amounts):>7} {sum(amounts):>12.2f} {currency}")


def _show_spending(movements: Sequence[_Movement], names: _Names) -> None:
    """What the reports add up, which leave some categories out."""

    def counts(category_id: uuid.UUID | None) -> bool:
        return category_id not in names.special

    months: dict[str, list[_Total]] = defaultdict(lambda: [_Total(), _Total()])
    moved: dict[str, _Total] = defaultdict(_Total)
    for movement in movements:
        old_id, new_id = movement.before["category_id"], movement.now.category_id
        before, after = counts(old_id), counts(new_id)
        if movement.now.amount < 0:
            totals = months[f"{movement.now.date:%Y-%m}"]
            for total, is_in in zip(totals, (before, after), strict=True):
                if is_in:
                    total.add(movement)
        if before != after:
            change = f"{names[old_id]} → {names[new_id]}"
            moved[f"{movement.merchant}: {change}"].add(movement)
    _show_table("Gasto en los informes, sin pendientes", ("ahora", "después"), months)
    if moved:
        print("\nRevisa estos: entran en los informes o salen de ellos")
        for label, total in sorted(moved.items()):
            print(f"  {label:<62}{total}")


def _show_replaced(movements: Sequence[_Movement], names: _Names) -> None:
    """The categories that become another one, for each merchant."""
    kept: dict[str, _Total] = defaultdict(_Total)
    replaced: dict[str, dict[str, _Total]] = defaultdict(lambda: defaultdict(_Total))
    for movement in movements:
        before = movement.before["category_id"]
        if before is not None and movement.new_category:
            change = f"{names[before]} → {names[movement.now.category_id]}"
            replaced[change][movement.merchant].add(movement)
        if movement.is_kept:
            kept[names[before]].add(movement)
    if kept:
        print("\nWallo ya no sabría su categoría, así que conservan la que tienen:")
        for name, total in sorted(kept.items()):
            print(f"  {name:<32}{total}")
    print("\nCambian de categoría:")
    for change, merchants in sorted(replaced.items()):
        print(f"  {change}")
        for merchant, total in sorted(merchants.items()):
            print(f"    {merchant:<30}{total}")


# ── Command ───────────────────────────────────────────────────────────────────


def parse_arguments(arguments: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="python -m app.categories.history",
        description="Vuelve a decidir la categoría de los movimientos ya guardados. "
        "No toca los traspasos ni lo que decidió el usuario.",
    )
    options = parser.add_mutually_exclusive_group()
    options.add_argument(
        "--preview",
        action="store_true",
        help="solo muestra lo que cambiaría; es lo que hace sin opciones",
    )
    options.add_argument("--apply", action="store_true", help="guarda los cambios")
    options.add_argument(
        "--undo",
        type=int,
        metavar="NÚMERO",
        help="devuelve lo que había antes de ese cambio, salvo lo corregido después",
    )
    parsed = parser.parse_args(arguments)
    parsed.preview = not parsed.apply and parsed.undo is None
    return parsed


async def _main(options: argparse.Namespace) -> None:
    from redis.asyncio import Redis

    model = None if options.undo is not None else build_merchant_model()
    redis = Redis.from_url(settings.redis_url, socket_connect_timeout=1)
    try:
        if options.undo is not None:
            await undo(AsyncSessionLocal, options.undo, redis)
        elif options.apply:
            await apply(AsyncSessionLocal, model, redis)
        else:
            await preview(AsyncSessionLocal, model)
    finally:
        if model is not None:
            await model.close()
        await redis.aclose()


if __name__ == "__main__":
    asyncio.run(_main(parse_arguments()))
