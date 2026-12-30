"""Watch whether the categories are getting worse. It never changes anything.

The server writes it down once a week. To see it now, from Backend/:

    python -m app.categories.quality
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone

from sqlalchemy import and_, case, exists, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.auth.models import User  # noqa: F401  Other tables refer to it
from app.banking.models import BankAccount, BankConnection
from app.categories.models import Category, CategoryCorrection, Merchant
from app.database import AsyncSessionLocal
from app.transactions.models import Transaction
from app.transfers.service import is_transfer

logger = logging.getLogger(__name__)

CHECK_EVERY = timedelta(days=7)
CHANGED_IN = timedelta(days=90)
MAX_CHANGED = 5  # %
# With fewer than these, a single correction would be too much.
MIN_ASSIGNED = 50
RECENT = timedelta(days=30)
BEFORE = timedelta(days=90)
MAX_DROP = 10  # Points
MAX_WAIT = timedelta(hours=48)


# What the movement was, but not what for.
_BY_KIND = ("Pagos a personas", "Efectivo retirado")


@dataclass(frozen=True)
class Quality:
    """Only counts, of all users together."""

    # Movements to which Wallo gave a category, also those that the user then confirmed
    # or changed, and those that they changed.
    assigned: int
    changed: int
    # Expenses in the connected accounts.
    expenses: int
    with_category: int
    expenses_before: int
    with_category_before: int
    # Shops without an answer from the model.
    profiles_failed: int
    profiles_waiting: int

    @property
    def warnings(self) -> list[str]:
        found = []
        # With whole numbers: a float does not hit the limit exactly.
        if (
            self.assigned >= MIN_ASSIGNED
            and 100 * self.changed > MAX_CHANGED * self.assigned
        ):
            found.append("changed")
        drop = (
            self.with_category_before * self.expenses
            - self.with_category * self.expenses_before
        )
        total = self.expenses * self.expenses_before
        if total and 100 * drop >= MAX_DROP * total:
            found.append("coverage")
        if self.profiles_failed or self.profiles_waiting:
            found.append("profiles")
        return found


async def measure(db: AsyncSession) -> Quality:
    today = date.today()
    # A correction counts once, although it also reaches the rest of its merchant. It
    # has no previous method if there was no category.
    was_automatic = (
        CategoryCorrection.transaction_id == Transaction.id,
        CategoryCorrection.previous_method != "manual",
    )
    was_changed = exists().where(
        *was_automatic,
        CategoryCorrection.corrected_category_id.is_distinct_from(
            CategoryCorrection.predicted_category_id
        ),
    )
    is_automatic = and_(
        Transaction.category_id.is_not(None),
        Transaction.is_manually_corrected.is_(False),
    )
    assigned, changed = (
        await db.execute(
            select(func.count(), func.count().filter(was_changed)).where(
                Transaction.date > today - CHANGED_IN,
                or_(is_automatic, exists().where(*was_automatic)),
            )
        )
    ).one()

    is_recent = Transaction.date > today - RECENT
    has_category = Transaction.category_id.is_not(None)
    expenses = (
        await db.execute(
            select(
                func.count().filter(is_recent),
                func.count().filter(is_recent, has_category),
                func.count().filter(~is_recent),
                func.count().filter(~is_recent, has_category),
            )
            .select_from(Transaction)
            .join(BankAccount, BankAccount.id == Transaction.account_id)
            .join(BankConnection, BankConnection.id == BankAccount.connection_id)
            .where(
                Transaction.date > today - RECENT - BEFORE,
                Transaction.amount < 0,
                Transaction.status == "BOOK",
                BankConnection.status != "disconnected",
                ~is_transfer(),
            )
        )
    ).one()

    profiles = (
        await db.execute(
            select(
                func.count().filter(Merchant.status == "failed"),
                func.count().filter(
                    Merchant.status == "pending",
                    Merchant.created_at < datetime.now(timezone.utc) - MAX_WAIT,
                ),
            )
        )
    ).one()
    return Quality(assigned, changed, *expenses, *profiles)


async def measure_coverage(db: AsyncSession) -> dict[tuple[str, str], int]:
    """How the recent expenses got their category, and how much it says.

    Many categories are not better if they are "Otros gastos" or say only the kind of
    movement, so those are counted apart.
    """
    is_system = and_(Category.user_id.is_(None), Category.is_custom.is_(False))
    is_suggested = Transaction.suggested_category_id.is_not(None)
    says = case(
        (and_(Transaction.category_id.is_(None), is_suggested), "sugerencia"),
        (Transaction.category_id.is_(None), "sin categoría"),
        (and_(is_system, Category.name.in_(_BY_KIND)), "tipo de movimiento"),
        (and_(is_system, Category.name == "Otros gastos"), "otros gastos"),
        else_="para qué fue",
    ).label("says")
    source = case(
        (Transaction.is_manually_corrected, "a mano"),
        (Transaction.categorization_method == "manual", "a mano"),
        (Transaction.categorization_method == "merchant_map", "aprendida"),
        else_="automática",
    ).label("source")
    rows = await db.execute(
        select(says, source, func.count())
        .select_from(Transaction)
        .join(BankAccount, BankAccount.id == Transaction.account_id)
        .join(BankConnection, BankConnection.id == BankAccount.connection_id)
        .outerjoin(Category, Category.id == Transaction.category_id)
        .where(
            Transaction.date > date.today() - CHANGED_IN,
            Transaction.amount < 0,
            Transaction.status == "BOOK",
            BankConnection.status != "disconnected",
            ~is_transfer(),
        )
        .group_by("says", "source")
    )
    return {(what, how): count for what, how, count in rows}


async def run_quality_checks(sessions: async_sessionmaker[AsyncSession]) -> None:
    """Runs as long as the server does. The first time, as soon as it starts."""
    while True:
        try:
            async with sessions() as db:
                quality = await measure(db)
            logger.info(
                "category_quality "
                + " ".join(f"{name}={count}" for name, count in vars(quality).items())
            )
            for code in quality.warnings:
                logger.warning("category_quality_warning code=%s", code)
        except Exception as exc:
            logger.error("category_quality_failed code=%s", type(exc).__name__)
        await asyncio.sleep(CHECK_EVERY.total_seconds())


_WARNINGS = {
    "changed": "AVISO: el usuario cambia demasiadas categorías.",
    "coverage": "AVISO: cada vez quedan más gastos sin categoría.",
    "profiles": "AVISO: hay comercios sin respuesta de Claude.",
}


def _show(quality: Quality) -> None:
    def share(part: int, total: int) -> str:
        return f"{part} de {total}" + (f" ({part / total:.0%})" if total else "")

    changed = share(quality.changed, quality.assigned)
    recent = share(quality.with_category, quality.expenses)
    before = share(quality.with_category_before, quality.expenses_before)
    print(f"Categorías de Wallo que cambió el usuario, en 90 días: {changed}")
    print(f"Gastos con categoría, en los últimos 30 días: {recent}")
    print(f"Gastos con categoría, en los 90 anteriores: {before}")
    print(f"Comercios sin respuesta de Claude: {quality.profiles_failed}")
    print(f"Comercios que esperan más de 48 horas: {quality.profiles_waiting}")
    for code in quality.warnings:
        print(_WARNINGS[code])


def _show_coverage(coverage: dict[tuple[str, str], int]) -> None:
    total = sum(coverage.values())
    print(f"\nQué dicen las categorías de los {total} gastos de los últimos 90 días:")
    for (what, how), count in sorted(coverage.items(), key=lambda each: -each[1]):
        is_gap = what in ("sugerencia", "sin categoría") and how == "automática"
        label = what if is_gap else f"{what}, {how}"
        print(f"  {label:<36}{count:>6}{count / total:>7.1%}")


async def _main() -> None:
    async with AsyncSessionLocal() as db:
        _show(await measure(db))
        _show_coverage(await measure_coverage(db))


if __name__ == "__main__":
    asyncio.run(_main())
