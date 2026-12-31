"""Show how pending, cancelled and repeated movements affect the totals of a user.

It only reads the database, and never asks the bank. Usage, from Backend/, with made-up
identifiers:

    python -m scripts.diagnose_reconciliation \\
        --user 00000000-0000-4000-8000-000000000001 \\
        [--account 00000000-0000-4000-8000-0000000000a1] \\
        [--from 2026-03-01] [--to 2026-04-30] [--answer answer.json]

Both days are included. It prints counts and totals, with an opaque name for each
account: no references, names or movements one by one.

``--answer`` simulates in memory what storing an answer of the bank would change in
``--account``. It is a list with the fields of ``EnableBankingClient``. Use synthetic
data, and keep it out of the repository:

    [{"entry_reference": "ref-1", "status": "BOOK", "amount": "18.00",
      "currency": "EUR", "credit_debit_indicator": "DBIT",
      "booking_date": "2026-04-02", "remittance_information": ["Kiosk Inventado"]}]
"""

import argparse
import asyncio
import json
import uuid
from collections.abc import Sequence
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from app.database import AsyncSessionLocal, engine
from app.transactions.diagnostics import (
    Bucket,
    Diagnosis,
    ScopeError,
    Totals,
    diagnose,
    read_only,
)


def parse_arguments(arguments: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="python -m scripts.diagnose_reconciliation",
        description="Diagnóstico de solo lectura de la conciliación bancaria.",
    )
    parser.add_argument("--user", type=uuid.UUID, required=True, help="titular")
    parser.add_argument("--account", type=uuid.UUID, help="una de sus cuentas")
    parser.add_argument("--from", dest="date_from", type=date.fromisoformat)
    parser.add_argument("--to", dest="date_to", type=date.fromisoformat)
    parser.add_argument(
        "--answer", type=Path, help="JSON con una respuesta sintética del banco"
    )
    options = parser.parse_args(arguments)
    if options.answer and not options.account:
        parser.error("--answer necesita --account")
    return options


def read_answer(path: Path) -> list[dict[str, Any]]:
    """The errors do not repeat the content of the file."""
    try:
        rows = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(rows, list):
            raise TypeError
        return [
            {
                **row,
                "amount": None if row.get("amount") is None else Decimal(row["amount"]),
            }
            for row in rows
        ]
    except (AttributeError, InvalidOperation, OSError, TypeError, ValueError):
        raise SystemExit(
            "No se puede leer la respuesta: tiene que ser una lista de movimientos en "
            "JSON, con los importes entre comillas."
        ) from None


def _money(totals: Totals, currency: str, sign: str = "") -> str:
    income, expenses = f"{totals.income:{sign}.2f}", f"{totals.expenses:{sign}.2f}"
    return f"ingresos {income}, gastos {expenses} {currency}"


def show_buckets(buckets: Sequence[Bucket]) -> None:
    if not buckets:
        print("  No hay movimientos.")
    for each in buckets:
        connected = "" if each.is_connected else ", banco desvinculado"
        states = ", ".join(f"{name} {count}" for name, count in each.states.items())
        print(f"\n  {each.month} · {each.currency} · cuenta {each.account}{connected}")
        print(f"    Estados: {states}")
        print(f"    Sin referencia: {each.without_reference}")
        print(f"    Referencias repetidas: {each.repeated_references}")
        print(f"    Pendientes que se parecen a un confirmado: {each.doubtful_groups}")
        print(f"    Afectados con una decisión del usuario: {each.decided_by_hand}")
        print(
            f"    Provisionales, con importe final sin determinar: {each.undetermined}"
        )
        print(f"    Todos los estados: {_money(each.everything, each.currency)}")
        print(f"    Solo BOOK: {_money(each.booked, each.currency)}")
        print(f"    Diferencia: {_money(each.effect, each.currency, '+')}")


def show(diagnosis: Diagnosis) -> None:
    print("Lo que hay guardado")
    show_buckets(diagnosis.buckets)
    print(
        "\n«Solo BOOK» es una resta. No es lo que mostrarían los Informes, que además\n"
        "convierten monedas y dejan fuera traspasos, bancos desvinculados y algunas\n"
        "categorías."
    )
    simulation = diagnosis.simulation
    if simulation is None:
        print("\nLo que cambiaría con otra descarga: sin determinar.")
        return
    print("\nLo que haría esa respuesta del banco, sin guardarla")
    print(f"  Altas: {simulation.inserted}")
    print(f"  Cambios: {simulation.updated}")
    print(f"  Sin cambios: {simulation.unchanged}")
    print(f"  Incompletos: {simulation.incomplete}")
    print(f"  Conflictos: {simulation.conflicts}")
    print(f"  Respuesta completa: {'sí' if simulation.complete else 'no'}")
    print("\nCómo quedaría")
    show_buckets(simulation.buckets)


async def main(options: argparse.Namespace) -> None:
    answer = read_answer(options.answer) if options.answer else None
    try:
        async with read_only(AsyncSessionLocal) as db:
            diagnosis = await diagnose(
                db,
                options.user,
                account_id=options.account,
                date_from=options.date_from,
                date_to=options.date_to,
                answer=answer,
                downloaded_at=datetime.now(timezone.utc),
            )
    except ScopeError:
        raise SystemExit("Ese titular no tiene ninguna cuenta así.") from None
    finally:
        await engine.dispose()
    show(diagnosis)


if __name__ == "__main__":
    asyncio.run(main(parse_arguments()))
