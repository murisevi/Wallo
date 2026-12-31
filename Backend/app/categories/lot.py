"""Move the stored movements of one user to the present categories, after looking.

Run from Backend/:

    python -m app.categories.lot preview --user EMAIL --out FILE
    python -m app.categories.lot apply FILE
    python -m app.categories.history --undo NUMBER

The preview asks nobody and writes nothing in the database. It shows what would change,
and leaves it in a private file, which can be shortened by hand. ``apply`` does exactly
what the file says, or nothing at all if something has changed since then.

No movement loses its category here, nor changes what the user decided.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import uuid
from collections import Counter, defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

from sqlalchemy import exists, func, select
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.models import User
from app.banking.models import BankAccount, BankConnection
from app.budgets.models import Budget
from app.categories.history import (
    RESTORED,
    Sessions,
    commit_for,
    is_decided,
    load_rows,
)
from app.categories.models import (
    Category,
    CategoryRun,
    CategoryRunChange,
    LearnedCategory,
)
from app.categories.service import (
    decide_all,
    lock_corrections,
    read_merchants,
)
from app.config import settings
from app.database import AsyncSessionLocal
from app.recurring_charges.models import RecurringCharge, RecurringOccurrence
from app.transactions.models import Transaction
from app.transfers.service import is_transfer

FORMAT = 1
# The key of the shop is not here: changing it is not what was looked at.
STATE = tuple(name for name in RESTORED if name != "merchant_key")
_NOTHING = dict.fromkeys(STATE) | {"confidence_score": 0.0}

KINDS = {
    "fills": "No tenían categoría y ahora sí",
    "moves": "Cambian de categoría",
    "suggests": "Siguen sin categoría y cambia la sugerencia",
}


@dataclass(frozen=True, slots=True)
class Proposal:
    movement: Transaction
    merchant: str
    # None if there is no exchange rate for its currency.
    euros: Decimal | None
    kind: str
    before: dict[str, Any]
    after: dict[str, Any]

    def as_entry(self) -> dict[str, Any]:
        """What the file says of it. Two that are equal do the same."""
        entry = {
            "id": self.movement.id,
            "kind": self.kind,
            "before": self.before,
            "after": self.after,
        }
        plain: dict[str, Any] = json.loads(json.dumps(entry, default=str))
        return plain


@dataclass(frozen=True, slots=True)
class Plan:
    proposals: list[Proposal]
    # Wallo would not give these a category now, so they keep the one that they have.
    kept: list[Proposal]
    # How many are not even looked at, and why.
    left_out: Counter[str]


def _state(movement: Transaction) -> dict[str, Any]:
    return {name: getattr(movement, name) for name in STATE}


async def make_plan(
    db: AsyncSession, user_id: uuid.UUID, *, include_undone: bool = False
) -> Plan:
    """What would change for a user. It writes nothing."""
    left_out: Counter[str] = Counter()
    undone = set(
        await db.scalars(
            select(CategoryRunChange.transaction_id)
            .join(CategoryRun, CategoryRun.id == CategoryRunChange.run_id)
            .where(CategoryRun.undone_at.is_not(None))
        )
    )
    ambiguous = {
        (rule.merchant_key, rule.is_income)
        for rule in await db.scalars(
            select(LearnedCategory).where(
                LearnedCategory.user_id == user_id, LearnedCategory.is_ambiguous
            )
        )
    }
    found = await load_rows(db, user_id)
    rows = []
    parties = await read_merchants([row.movement for row in found])
    for row, party in zip(found, parties, strict=True):
        movement = row.movement
        if is_decided(movement):
            left_out["Decididos por el usuario, o por su comercio"] += 1
        elif not movement.amount:
            left_out["A cero"] += 1
        elif (party.key, movement.amount > 0) in ambiguous:
            left_out["De un comercio al que el usuario dio varias categorías"] += 1
        elif movement.id in undone and not include_undone:
            left_out["Deshechos en un cambio anterior"] += 1
        else:
            rows.append((row, party.name))

    proposals: list[Proposal] = []
    kept: list[Proposal] = []
    _, decisions = await decide_all(db, [row.movement for row, _ in rows], user_id)
    for (row, merchant), decision in zip(rows, decisions, strict=True):
        before = _state(row.movement)
        after = dict(_NOTHING)
        if decision and decision.suggestion:
            after |= {
                "suggested_category_id": decision.category_id,
                "suggested_confidence_score": decision.confidence,
                "suggested_categorization_method": decision.method,
            }
        elif decision:
            after |= {
                "category_id": decision.category_id,
                "confidence_score": decision.confidence,
                "categorization_method": decision.method,
            }
        old, new = before["category_id"], after["category_id"]
        if old is None and new is None:
            suggested = "suggested_category_id"
            is_same = before[suggested] == after[suggested]
            kind = "" if is_same else "suggests"
        elif new is None:
            kind = "kept"
        else:
            kind = "" if old == new else "moves" if old else "fills"
        if kind:
            proposal = Proposal(row.movement, merchant, row.euros, kind, before, after)
            (kept if kind == "kept" else proposals).append(proposal)
    return Plan(proposals, kept, left_out)


# ── The file ──────────────────────────────────────────────────────────────────


class LotError(Exception):
    """The lot cannot be applied, or its file cannot be used. Nothing was written."""


def _write(path: Path, content: dict[str, Any]) -> None:
    """For its owner only, and where nobody can commit it by mistake."""
    folder = path.absolute().parent
    if any((each / ".git").exists() for each in (folder, *folder.parents)):
        raise LotError("Tiene datos privados: guárdalo fuera del repositorio.")
    try:
        file = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except OSError as exc:
        raise LotError(f"No se puede crear el archivo: {exc.strerror}") from None
    with os.fdopen(file, "w", encoding="utf-8") as stream:
        json.dump(content, stream, ensure_ascii=False, indent=1)


def _read(path: Path) -> tuple[uuid.UUID, bool, dict[uuid.UUID, dict[str, Any]]]:
    """The user, whether it has what was undone, and the entry of each movement."""
    try:
        content = json.loads(path.read_text(encoding="utf-8"))
        if content["format"] != FORMAT:
            raise LotError("El archivo es de otra versión: repite la vista previa.")
        movements = {uuid.UUID(each["id"]): each for each in content["movements"]}
        if len(movements) != len(content["movements"]):
            raise LotError("El archivo repite algún movimiento.")
        return uuid.UUID(content["user_id"]), content["include_undone"], movements
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        raise LotError("El archivo no se puede leer.") from None


# ── Preview ───────────────────────────────────────────────────────────────────


async def preview(
    sessions: Sessions, email: str, path: Path, *, include_undone: bool = False
) -> None:
    async with sessions(autoflush=False) as db:
        user_id = await db.scalar(select(User.id).where(User.email == email))
        if user_id is None:
            raise LotError("No hay ningún usuario con ese correo.")
        plan = await make_plan(db, user_id, include_undone=include_undone)
        _write(
            path,
            {
                "format": FORMAT,
                "user_id": str(user_id),
                "include_undone": include_undone,
                "movements": [each.as_entry() for each in plan.proposals],
            },
        )
        await _show(db, user_id, plan)
        # Nothing is written: this only makes sure.
        await db.rollback()
    print(f"\nNo se ha cambiado nada. Lote de {len(plan.proposals)} en {path}")
    print("Para no aplicar alguno, bórralo de «movements». Después:")
    print(f"    python -m app.categories.lot apply {path}")


def _euros(amount: Decimal) -> str:
    return f"{amount:>11.2f} €"


def _show_group(proposals: Sequence[Proposal], names: dict[Any, str]) -> None:
    lines: dict[tuple[str, str], list[Proposal]] = defaultdict(list)
    for each in proposals:
        field = "suggested_category_id" if each.kind == "suggests" else "category_id"
        change = names[each.before[field]]
        if each.kind != "kept":
            change += f" → {names[each.after[field]]}"
        lines[change, each.merchant].append(each)
    previous = None
    for (change, merchant), group in sorted(lines.items()):
        if change != previous:
            print(f"  {change}")
        previous = change
        total = sum((each.euros or Decimal(0) for each in group), Decimal(0))
        print(f"    {merchant[:44]:<44}{len(group):>5}{_euros(total)}")


async def _show(db: AsyncSession, user_id: uuid.UUID, plan: Plan) -> None:
    categories = {each.id: each for each in await db.scalars(select(Category))}
    names: dict[Any, str] = {None: "Sin categoría"}
    names |= {id_: category.display_name for id_, category in categories.items()}

    for kind, title in KINDS.items():
        group = [each for each in plan.proposals if each.kind == kind]
        print(f"\n{title}: {len(group)}")
        _show_group(group, names)
    print(f"\nConservan una categoría que Wallo no daría ahora: {len(plan.kept)}")
    _show_group(plan.kept, names)
    print("\nNo se miran:")
    left_out = plan.left_out + await _count_others(db, user_id)
    for reason, count in sorted(left_out.items()):
        print(f"  {reason:<62}{count:>5}")
    _show_months(plan, names)
    await _show_budgets(db, user_id, plan, names)

    ids = [each.movement.id for each in plan.proposals if each.kind != "suggests"]
    series = await db.scalar(
        select(func.count(RecurringCharge.id.distinct()))
        .join(RecurringOccurrence, RecurringOccurrence.charge_id == RecurringCharge.id)
        .where(RecurringOccurrence.transaction_id.in_(ids))
    )
    print(f"\nPagos recurrentes con algún movimiento que cambia: {series}")
    print("  Su categoría es aparte y no se toca.")

    former = {id_ for id_, category in categories.items() if not category.selectable}
    rules = await db.scalar(
        select(func.count())
        .select_from(LearnedCategory)
        .where(
            LearnedCategory.user_id == user_id, LearnedCategory.category_id.in_(former)
        )
    )
    print(f"\nComercios que el usuario tiene en una categoría antigua: {rules}")
    print("  Siguen igual hasta que elija otra para ellos.")
    print(
        "\nCompras con tarjeta que Wallo puso en Vivienda, de todos los usuarios: "
        f"{await count_purchases_in_housing(db)}"
    )
    print("  Con alguna, todavía no conviene activar CATEGORY_HOUSING_SPLIT.")


async def count_purchases_in_housing(db: AsyncSession) -> int:
    """Those that may be furniture. A rent is hardly ever paid by card."""
    movements = await db.scalars(
        select(Transaction)
        .join(Category, Category.id == Transaction.category_id)
        .where(
            Category.name == "Vivienda",
            Category.user_id.is_(None),
            Transaction.amount < 0,
            Transaction.is_manually_corrected.is_(False),
            Transaction.categorization_method.not_in(("manual", "merchant_map")),
        )
    )
    return sum(each.type == "card" for each in await read_merchants(movements.all()))


async def _count_others(db: AsyncSession, user_id: uuid.UUID) -> Counter[str]:
    is_gone = exists().where(
        BankAccount.id == Transaction.account_id,
        BankConnection.id == BankAccount.connection_id,
        BankConnection.status == "disconnected",
    )
    gone, pending, transfers = (
        await db.execute(
            select(
                func.count().filter(is_gone),
                func.count().filter(~is_gone, Transaction.status != "BOOK"),
                func.count().filter(
                    ~is_gone, Transaction.status == "BOOK", is_transfer()
                ),
            ).where(Transaction.user_id == user_id)
        )
    ).one()
    return Counter(
        {
            "De un banco desconectado": gone,
            "Pendientes": pending,
            "Traspasos entre cuentas propias": transfers,
        }
    )


def _show_months(plan: Plan, names: dict[Any, str]) -> None:
    """How much goes from one category to another. The total of a month is the same."""
    moved: dict[tuple[str, str], Decimal] = defaultdict(Decimal)
    unknown: Counter[str] = Counter()
    for each in plan.proposals:
        if each.kind == "suggests":
            continue
        if each.euros is None:
            unknown[each.movement.currency] += 1
            continue
        month = f"{each.movement.date:%Y-%m}"
        moved[month, names[each.before["category_id"]]] -= each.euros
        moved[month, names[each.after["category_id"]]] += each.euros
    print("\nLo que cambia cada mes en cada categoría (los gastos, en negativo):")
    for (month, name), amount in sorted(moved.items()):
        if amount:
            print(f"  {month}  {name:<44}{_euros(amount)}")
    for currency, count in sorted(unknown.items()):
        print(f"  Sin cambio a euros, no suman: {count} en {currency}")


async def _show_budgets(
    db: AsyncSession, user_id: uuid.UUID, plan: Plan, names: dict[Any, str]
) -> None:
    changes: dict[tuple[Any, int, int], Decimal] = defaultdict(Decimal)
    for each in plan.proposals:
        day: date = each.movement.date
        if each.euros is not None and each.euros < 0:
            changes[each.before["category_id"], day.year, day.month] += each.euros
            changes[each.after["category_id"], day.year, day.month] -= each.euros
    print("\nPresupuestos con otro gasto (los límites no cambian):")
    for budget in await db.scalars(
        select(Budget)
        .where(Budget.user_id == user_id)
        .order_by(Budget.year, Budget.month, Budget.category_id)
    ):
        if amount := changes.get((budget.category_id, budget.year, budget.month)):
            month = f"{budget.year}-{budget.month:02}"
            print(f"  {month}  {names[budget.category_id]:<44}{_euros(amount)}")


# ── Apply ─────────────────────────────────────────────────────────────────────


async def apply(sessions: Sessions, path: Path, redis: Any | None = None) -> int | None:
    """Do what the file says, or nothing. Returns the number to undo it, if any."""
    user_id, include_undone, wanted = _read(path)
    async with sessions() as db:
        await lock_corrections(db, user_id)
        try:
            # Always in the same order, and without waiting for anybody.
            movements = {
                each.id: each
                for each in await db.scalars(
                    select(Transaction)
                    .where(Transaction.id.in_(wanted), Transaction.user_id == user_id)
                    .order_by(Transaction.id)
                    .with_for_update(key_share=True, nowait=True)
                )
            }
        except DBAPIError:
            raise LotError(
                "Otro proceso está cambiando alguno de esos movimientos. No se ha "
                "aplicado nada: vuelve a intentarlo."
            ) from None
        if all(
            id_ in movements and _is_applied(movements[id_], entry)
            for id_, entry in wanted.items()
        ):
            print("Ese lote ya está aplicado, o está vacío. No hay nada que cambiar.")
            return None
        plan = await make_plan(db, user_id, include_undone=include_undone)
        now = {each.movement.id: each for each in plan.proposals}
        stale = [
            id_
            for id_, entry in wanted.items()
            if id_ not in now or now[id_].as_entry() != entry
        ]
        if stale:
            raise LotError(
                f"Han cambiado {len(stale)} de los {len(wanted)} movimientos desde la "
                "vista previa. No se ha aplicado nada: repítela."
            )
        run = CategoryRun()
        db.add(run)
        await db.flush()
        for id_ in wanted:
            each = now[id_]
            db.add(
                CategoryRunChange(
                    run_id=run.id,
                    transaction_id=id_,
                    new_category_id=each.after["category_id"],
                    new_method=each.after["categorization_method"],
                    merchant_key=each.movement.merchant_key,
                    **each.before,
                )
            )
            for name, value in each.after.items():
                setattr(each.movement, name, value)
        await commit_for(db, redis, {user_id})
    print(f"Movimientos cambiados: {len(wanted)}. Para deshacerlo:")
    print(f"    python -m app.categories.history --undo {run.id}")
    return run.id


def _is_applied(movement: Transaction, entry: dict[str, Any]) -> bool:
    state = json.loads(json.dumps(_state(movement), default=str))
    return bool(state == entry["after"])


# ── Command ───────────────────────────────────────────────────────────────────


def parse_arguments(arguments: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="python -m app.categories.lot",
        description="Pasa los movimientos guardados de un usuario a las categorías "
        "actuales, después de mirarlos. No toca los traspasos ni lo que decidió.",
    )
    commands = parser.add_subparsers(dest="command", required=True)
    look = commands.add_parser("preview", help="muestra lo que cambiaría y lo guarda")
    look.add_argument("--user", required=True, metavar="CORREO")
    look.add_argument("--out", required=True, type=Path, metavar="ARCHIVO")
    look.add_argument(
        "--include-undone",
        action="store_true",
        help="también los movimientos que alguien deshizo antes",
    )
    do = commands.add_parser("apply", help="aplica justo lo que dice el archivo")
    do.add_argument("file", type=Path, metavar="ARCHIVO")
    return parser.parse_args(arguments)


async def _main(options: argparse.Namespace) -> None:
    from redis.asyncio import Redis

    if options.command == "preview":
        await preview(
            AsyncSessionLocal,
            options.user,
            options.out,
            include_undone=options.include_undone,
        )
        return
    redis = Redis.from_url(settings.redis_url, socket_connect_timeout=1)
    try:
        await apply(AsyncSessionLocal, options.file, redis)
    finally:
        await redis.aclose()


if __name__ == "__main__":
    try:
        asyncio.run(_main(parse_arguments()))
    except LotError as error:
        raise SystemExit(str(error)) from None
