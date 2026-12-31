"""Link the refunds of the movements that are already stored.

Run from Backend/. Without options it only counts what it would link:

    python -m app.refunds.backfill [--apply]
"""

import argparse
import asyncio
from collections import Counter
from collections.abc import Iterable, Sequence

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.models import User
from app.categories.models import Category
from app.database import AsyncSessionLocal
from app.refunds.matching import CategoryKind, Kind, Reason, Result
from app.refunds.service import look_for_refunds, match_refunds

_KINDS: dict[Kind | None, str] = {
    "bill": "recibo",
    "fee": "comisión",
    "purchase": "compra",
    "bonus": "bonificación",
    None: "sin señal",
}
_CATEGORIES: dict[CategoryKind, str] = {
    "none": "sin categoría",
    "refunds": "Devoluciones",
    "expense": "una de gasto",
    "other_income": "otra de ingreso",
}
_REASONS: dict[Reason | None, str] = {
    "not_booked": "sin confirmar",
    "type": "es transferencia, persona, nómina, intereses, efectivo o recarga",
    "word": "su texto habla de nómina, intereses o impuestos",
    "category": "tiene otra categoría de ingreso",
    "no_signal": "solo su categoría dice que es una devolución",
    "no_charge": "no hay un cobro igual antes en esa cuenta",
    "too_old": "hay un cobro igual, pero fuera de plazo",
    "other_type": "hay un cobro igual, pero de otro tipo",
    "doubtful": "varios cobros iguales, de categoría distinta o sin ella",
}


def should_apply(arguments: Sequence[str] | None = None) -> bool:
    parser = argparse.ArgumentParser(
        prog="python -m app.refunds.backfill",
        description="Une cada devolución con su cobro. Sin opciones, solo cuenta las "
        "que uniría.",
    )
    parser.add_argument("--apply", action="store_true", help="guarda las uniones")
    return bool(parser.parse_args(arguments).apply)


def _show(title: str, names: Iterable[str]) -> None:
    counter = Counter(names)
    print(f"{title}: {counter.total()}")
    for name, times in sorted(counter.items()):
        print(f"  {name}: {times}")


def _show_all(results: Sequence[Result], system_names: dict[object, str]) -> None:
    """Only counts, because the output may end up in a log."""
    pairs = [result for result in results if result.charge]
    _show("Parejas por clase", (f"{r.status}, {_KINDS[r.kind]}" for r in pairs))
    _show("Parejas por mes", (f"{r.refund.booked_on:%Y-%m}" for r in pairs))
    charges = [r.charge.category_id for r in pairs if r.charge]
    _show(
        "Parejas por categoría del cobro",
        (system_names.get(id_, "personalizada") for id_ in charges),
    )
    _show(
        "Parejas por categoría de la entrada",
        (_CATEGORIES[r.refund.category_kind] for r in pairs),
    )
    for title, has_status in (
        ("Sin cobro, pero son devoluciones (sin asignar)", True),
        ("Candidatas que siguen siendo un ingreso", False),
    ):
        alone = [r for r in results if not r.charge and bool(r.status) is has_status]
        _show(title, (f"{_KINDS[r.kind]}, {_REASONS[r.reason]}" for r in alone))


async def run(db: AsyncSession, apply: bool = False) -> None:
    find = match_refunds if apply else look_for_refunds
    users = (await db.scalars(select(User.id))).all()
    results = [result for user_id in users for result in await find(db, user_id)]
    system = await db.execute(
        select(Category.id, Category.name).where(
            Category.user_id.is_(None), Category.is_custom.is_(False)
        )
    )
    names: dict[object, str] = {id_: name for id_, name in system}
    _show_all(results, names | {None: "sin categoría"})
    if apply:
        await db.commit()
        print("Guardado.")
    else:
        print("No se ha guardado nada.")


async def _main(apply: bool) -> None:
    async with AsyncSessionLocal() as db:
        await run(db, apply)


if __name__ == "__main__":
    asyncio.run(_main(should_apply()))
