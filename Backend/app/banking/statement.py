"""Read and reconcile a single Santander statement, without database access."""

from __future__ import annotations

import csv
import re
import unicodedata
from collections import Counter, defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation


class StatementError(ValueError):
    """Only fixed messages, safe to report without the underlying bank data."""


@dataclass(frozen=True)
class Row:
    # One-based data record in the original CSV, independent of balance order.
    number: int
    date: date
    value_date: date
    description: str
    amount: Decimal
    balance: Decimal


@dataclass(frozen=True)
class Statement:
    currency: str
    rows: tuple[Row, ...]
    opening: Decimal
    closing: Decimal


def _plain(text: str) -> str:
    decomposed = unicodedata.normalize("NFKD", text.upper())
    return "".join(c for c in decomposed if not unicodedata.combining(c))


def _without_currency(text: str, currency: str) -> str:
    # A bare number inherits the explicitly supplied account currency.
    suffix = "EUR|€" if currency == "EUR" else currency
    return re.sub(rf"\s*(?:EN )?(?:{suffix}|\((?:{suffix})\))$", "", text)


def _check_header(header: list[str], currency: str) -> None:
    if not re.fullmatch("[A-Z]{3}", currency):
        raise StatementError("Moneda no válida.")
    names = [" ".join(_plain(name).split()) for name in header]
    names[3:] = [_without_currency(name, currency) for name in names[3:]]
    if names != ["FECHA OPERACION", "FECHA VALOR", "CONCEPTO", "IMPORTE", "SALDO"]:
        raise StatementError("Columnas o moneda incorrectas.")


def _date(value: str) -> date:
    if re.fullmatch(r"\d{4}-\d\d-\d\d(?:T\d\d:\d\d:\d\d(?:\.\d+)?)?", value):
        return datetime.fromisoformat(value).date()
    if match := re.fullmatch(r"(\d{1,2})([/-])(\d{1,2})\2(\d{4})", value):
        return date(int(match[4]), int(match[3]), int(match[1]))
    if re.fullmatch(r"4\d{4}(?:\.\d+)?", value):
        return date(1899, 12, 30) + timedelta(days=int(value[:5]))
    raise ValueError


def _money(value: str, currency: str) -> Decimal:
    value = _without_currency(value.replace("\u2212", "-"), currency)
    if re.fullmatch(r"[+-]?(?:\d{1,3}(?:\.\d{3})+|\d+),\d{1,2}", value):
        value = value.replace(".", "").replace(",", ".")
    if not re.fullmatch(r"[+-]?\d{1,10}(?:\.\d{1,2})?", value):
        raise ValueError
    return Decimal(value)


def _read_rows(source: Iterable[str], currency: str) -> tuple[Row, ...]:
    reader = csv.reader(source, strict=True)
    try:
        _check_header(next(reader, []), currency)
        rows = []
        seen = set()
        for number, record in enumerate(reader, 1):
            day, value_day, text, amount, balance = (s.strip() for s in record)
            if not text or "\x00" in text:
                raise ValueError
            fields = (
                _date(day),
                _date(value_day),
                text,
                _money(amount, currency),
                _money(balance, currency),
            )
            if fields in seen:
                raise StatementError("Fila repetida.")
            seen.add(fields)
            rows.append(Row(number, *fields))
        return tuple(rows)
    except StatementError:
        raise
    except (csv.Error, ValueError, InvalidOperation):
        raise StatementError("Hay una fila ilegible.") from None


def _starts(rows: list[Row]) -> set[Decimal]:
    """Each row is a directed edge from the previous balance to the new one.

    An Euler trail uses every edge once. Its non-isolated vertices must be
    connected ignoring direction. Either all degrees balance (a circuit can
    start anywhere), or just the start and end have one extra exit/entry.
    """
    neighbors: dict[Decimal, set[Decimal]] = defaultdict(set)
    excess: Counter[Decimal] = Counter()
    for row in rows:
        before, after = row.balance - row.amount, row.balance
        neighbors[before].add(after)
        neighbors[after].add(before)
        excess[before] += 1
        excess[after] -= 1

    reachable: set[Decimal] = set()
    stack = [rows[0].balance]
    while stack:
        node = stack.pop()
        if node not in reachable:
            reachable.add(node)
            stack.extend(neighbors[node] - reachable)
    if len(reachable) != len(neighbors):
        return set()
    if not +excess:
        return reachable
    if (+excess).total() == 1:
        return set(+excess)
    return set()


def _balances(rows: tuple[Row, ...]) -> tuple[Decimal, Decimal]:
    days: dict[date, list[Row]] = defaultdict(list)
    dates = [row.date for row in rows]
    if dates != sorted(dates) and dates != sorted(dates, reverse=True):
        raise StatementError("Las fechas del extracto están desordenadas.")
    for row in rows:
        days[row.date].append(row)

    # Translate each day's possible starts back to the first day's opening.
    # A later day may disambiguate a circuit on the first day.
    openings = None
    delta = Decimal(0)
    for day in sorted(days):
        starts = {s - delta for s in _starts(days[day])}
        openings = starts if openings is None else openings & starts
        if not openings:
            raise StatementError("Los saldos no encadenan.")
        delta += sum(row.amount for row in days[day])
    if not openings or len(openings) != 1:
        raise StatementError("El saldo inicial no es único.")
    opening = openings.pop()
    return opening, opening + delta


def read_statement(
    source: Iterable[str], *, currency: str, expected_rows: int, closing: Decimal
) -> Statement:
    """Check the file against the measured closing, never today's account balance."""
    rows = _read_rows(source, currency)
    if not rows or len(rows) != expected_rows:
        raise StatementError("El número de filas no coincide.")
    opening, end = _balances(rows)
    if end != closing:
        raise StatementError("El saldo final no coincide.")
    return Statement(currency, rows, opening, end)
