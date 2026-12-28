"""Link the transfers of the movements that are already stored.

Run from Backend/. Without options it only shows what it would link:

    python -m app.transfers.backfill [--apply | --undo]
"""

import argparse
import asyncio
from collections import defaultdict
from collections.abc import Sequence
from decimal import Decimal
from typing import Literal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.models import User
from app.categories.models import Category  # noqa: F401  Transaction refers to it
from app.database import AsyncSessionLocal
from app.transfers.matching import Pair
from app.transfers.service import (
    delete_automatic_transfers,
    find_transfers,
    match_transfers,
)

Action = Literal["apply", "undo"]


def parse_action(arguments: Sequence[str] | None = None) -> Action | None:
    parser = argparse.ArgumentParser(
        prog="python -m app.transfers.backfill",
        description="Une los traspasos entre cuentas propias. Sin opciones, solo "
        "muestra los que uniría.",
    )
    options = parser.add_mutually_exclusive_group()
    options.add_argument(
        "--apply",
        dest="action",
        action="store_const",
        const="apply",
        help="guarda las uniones",
    )
    options.add_argument(
        "--undo",
        dest="action",
        action="store_const",
        const="undo",
        help="borra las que hizo Wallo; conserva las manuales y los rechazos",
    )
    action: Action | None = parser.parse_args(arguments).action
    return action


def _show(pairs: Sequence[Pair]) -> None:
    """Without names or texts, because the output may end up in a log."""
    totals: dict[str, Decimal] = defaultdict(Decimal)
    for pair in pairs:
        known = next(half for half in (pair.outflow, pair.inflow) if half)
        amount, currency = abs(known.amount), known.currency
        totals[currency] += amount
        outflow, inflow = (
            f"{half.date} {half.bank:<20}" if half else f"{'(ahorro)':<31}"
            for half in (pair.outflow, pair.inflow)
        )
        print(f"{outflow} -> {inflow} {amount:>10} {currency}  {pair.reason}")
    for currency, total in sorted(totals.items()):
        print(f"Total: {total} {currency}")


async def run(db: AsyncSession, action: Action | None = None) -> None:
    if action == "undo":
        deleted = await delete_automatic_transfers(db)
        await db.commit()
        print(f"Traspasos deshechos: {deleted}")
        return

    find = match_transfers if action == "apply" else find_transfers
    users = (await db.scalars(select(User.id))).all()
    pairs = [pair for user_id in users for pair in await find(db, user_id)]
    _show(pairs)
    savings = sum(pair.reason == "product" for pair in pairs)
    if action == "apply":
        await db.commit()
        print(f"Traspasos unidos: {len(pairs) - savings}")
    else:
        print(f"Traspasos encontrados: {len(pairs) - savings}")
    print(f"Movimientos de ahorro: {savings}")
    if action is None:
        print("No se ha guardado nada.")


async def _main(action: Action | None) -> None:
    async with AsyncSessionLocal() as db:
        await run(db, action)


if __name__ == "__main__":
    asyncio.run(_main(parse_action()))
