"""T3.9 — Field types with the limits of the database columns.

What PostgreSQL would reject, or round without saying so, is a validation error here.
The messages never include the value.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Annotated, TypeVar

from pydantic import AfterValidator

T = TypeVar("T")

# NUMERIC(12, 2)
MAX_MONEY = Decimal("9999999999.99")
_CENT = Decimal("0.01")


def _check_money(value: Decimal) -> Decimal:
    if not value.is_finite() or abs(value) > MAX_MONEY:
        raise ValueError("El importe está fuera del rango admitido.")
    if value != value.quantize(_CENT):
        raise ValueError("El importe admite como máximo dos decimales.")
    return value


def _check_positive(value: Decimal) -> Decimal:
    if value <= 0:
        raise ValueError("El importe debe ser mayor que cero.")
    return value


def _check_text(value: str) -> str:
    # PostgreSQL cannot store it, and JSON allows it.
    if "\x00" in value:
        raise ValueError("El texto contiene caracteres no admitidos.")
    return value


def reject_null(value: T | None) -> T:
    """For the optional fields of a PATCH: they can be left out, but not emptied.

    Pydantic does not validate defaults, so it only sees a null sent on purpose.
    """
    if value is None:
        raise ValueError("Este campo no se puede dejar vacío.")
    return value


Money = Annotated[Decimal, AfterValidator(_check_money)]
PositiveMoney = Annotated[Money, AfterValidator(_check_positive)]
# After the length: Annotated[str, Field(max_length=100), STORABLE]
STORABLE = AfterValidator(_check_text)
