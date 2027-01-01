"""Read and reconcile a single Santander statement, without database access."""

from __future__ import annotations

import csv
import re
import unicodedata
from collections import Counter, defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date as Date
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation
from uuid import UUID


@dataclass(frozen=True)
class Doubt:
    """Rows (by number) and movements that cannot be told apart. Private report only."""

    rows: tuple[int, ...] = ()
    movements: tuple[Movement, ...] = ()


class StatementError(ValueError):
    """Fixed message and code, safe to show. The bank data is only in doubts."""

    code = "statement"

    def __init__(self, message: str, *doubts: Doubt) -> None:
        super().__init__(message)
        self.doubts = doubts


class MeasurementError(StatementError):
    """What Wallo holds is not what was measured."""

    code = "baseline"


class DoubtError(StatementError):
    """A row or a movement could belong to more than one payment, or to none."""

    code = "doubt"


@dataclass(frozen=True)
class Row:
    # One-based data record in the original CSV, independent of balance order.
    number: int
    date: Date
    value_date: Date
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


def _date(value: str) -> Date:
    if re.fullmatch(r"\d{4}-\d\d-\d\d(?:T\d\d:\d\d:\d\d(?:\.\d+)?)?", value):
        return datetime.fromisoformat(value).date()
    if match := re.fullmatch(r"(\d{1,2})([/-])(\d{1,2})\2(\d{4})", value):
        return Date(int(match[4]), int(match[3]), int(match[1]))
    if re.fullmatch(r"4\d{4}(?:\.\d+)?", value):
        return Date(1899, 12, 30) + timedelta(days=int(value[:5]))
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
    rows: list[Row] = []
    seen: dict[tuple[Date, Date, str, Decimal, Decimal], int] = {}
    try:
        _check_header(next(reader, []), currency)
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
                raise StatementError("Fila repetida.", Doubt((seen[fields], number)))
            seen[fields] = number
            rows.append(Row(number, *fields))
        return tuple(rows)
    except StatementError:
        raise
    except (csv.Error, ValueError, InvalidOperation):
        raise StatementError(
            "Hay una fila ilegible.", Doubt((len(rows) + 1,))
        ) from None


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
    days: dict[Date, list[Row]] = defaultdict(list)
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
            raise StatementError(
                "Los saldos no encadenan.", Doubt(tuple(r.number for r in days[day]))
            )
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


@dataclass(frozen=True, kw_only=True)
class Movement:
    id: UUID
    account_id: UUID
    currency: str
    date: Date
    amount: Decimal
    description: str | None
    status: str
    created_at: datetime
    entry_reference: str | None = None
    is_manually_corrected: bool = False
    corrected_at: datetime | None = None
    category_id: UUID | None = None

    @property
    def booked(self) -> bool:
        return self.status.strip().upper() == "BOOK"

    @property
    def cancelled(self) -> bool:
        return self.status.strip().upper() in {"RJCT", "CNCL"}


@dataclass(frozen=True, kw_only=True)
class Baseline:
    """Independent inputs from the measurement, never inferred from today's rows."""

    active_account_id: UUID
    hidden_account_ids: frozenset[UUID]
    visible_from: Date
    measured_at: datetime
    original_ids: frozenset[UUID]
    originals: int
    booked: int
    pending: int
    created: int
    # Pending ones left hidden as "other_text". See _hide_pending.
    other_text: int


@dataclass(frozen=True)
class Pair:
    row: Row
    movement: Movement

    @property
    def different_text(self) -> bool:
        """Only the day and the amount join them. To be shown in the list."""
        return _text(self.row) != _text(self.movement)


@dataclass(frozen=True)
class Hidden:
    """The reason is cancelled, connection_copy, pending_copy or other_text."""

    movement: Movement
    reason: str
    kept: Movement | None = None

    @property
    def category_conflict(self) -> bool:
        return (
            self.kept is not None
            and self.kept.is_manually_corrected
            and self.movement.is_manually_corrected
            and self.movement.category_id != self.kept.category_id
        )


@dataclass(frozen=True)
class Review:
    """The rows are payments before visible_from, recovered or about to be created."""

    later: Movement
    possible_matches: tuple[Movement | Row, ...]


class ReviewRequired(StatementError):
    """The details are for the private report only. Count later IDs, not pairs."""

    code = "review"

    def __init__(self, review: tuple[Review, ...]) -> None:
        super().__init__("Hay que revisar las altas posteriores a la medición.")
        self.review = review


@dataclass(frozen=True)
class Matching:
    originals: tuple[Pair, ...]
    recover: tuple[Pair, ...]
    create: tuple[Row, ...]
    hidden: tuple[Hidden, ...]
    later: tuple[Movement, ...]
    review: tuple[Review, ...]


def _text(item: Row | Movement) -> str:
    return "".join(c for c in _plain(item.description or "") if c.isalnum())


def _key(item: Row | Movement) -> tuple[Date, Decimal]:
    return item.date, item.amount


def _check_scope(
    statement: Statement, movements: list[Movement], baseline: Baseline
) -> None:
    if (
        baseline.active_account_id in baseline.hidden_account_ids
        or not baseline.hidden_account_ids
        or baseline.measured_at.utcoffset() is None
        or len({m.id for m in movements}) != len(movements)
        or len({r.number for r in statement.rows}) != len(statement.rows)
    ):
        raise MeasurementError("Medición o identificadores no válidos.")
    for m in movements:
        if (
            m.currency != statement.currency
            or m.created_at.utcoffset() is None
            or not m.status.strip()
            or (
                m.account_id != baseline.active_account_id
                and m.account_id not in baseline.hidden_account_ids
            )
        ):
            raise MeasurementError(
                "Movimiento fuera del ámbito de la medición.", Doubt(movements=(m,))
            )


def _is_cut(a: Row | Movement, b: Row | Movement) -> bool:
    short, long = sorted((_text(a), _text(b)), key=len)
    return bool(short) and long.startswith(short)


def _hide_pending(
    m: Movement, booked: list[Movement], covered: bool, doubt: Doubt
) -> Hidden:
    """A pending payment without a row, on a day and amount with these booked ones.

    It is a copy if just one of them has its text. Otherwise it only stays hidden
    if nothing identifies it and every row already has its booked payment, so no
    payment is missing. The measured count limits how many have another text.
    """
    twins = [b for b in booked if _text(b) == _text(m)]
    if len(twins) == 1:
        [kept] = twins
        if m.is_manually_corrected and (
            not kept.is_manually_corrected or m.category_id != kept.category_id
        ):
            raise DoubtError("Un pendiente oculto tiene otra corrección.", doubt)
        return Hidden(m, "pending_copy", kept)
    has_reference = bool(m.entry_reference and m.entry_reference.strip())
    if not covered or has_reference or m.is_manually_corrected:
        raise DoubtError("No hay fila inequívoca para un movimiento.", doubt)
    reason = "pending_copy" if twins else "other_text"
    return Hidden(m, reason, booked[0] if len(booked) == 1 else None)


def _assign(
    rows: list[Row], movements: list[Movement], *, visible: bool
) -> tuple[list[Pair], list[Row], list[Hidden]]:
    """One day and signed amount. Confirmed payments have first claim."""
    if not movements:
        return [], rows, []
    doubt = Doubt(tuple(r.number for r in rows), tuple(movements))
    booked = [m for m in movements if m.booked]
    pending = [m for m in movements if not m.booked]
    # The only booked payment takes the only row, whatever its text. If there are
    # pending ones too, the row could be theirs unless its text is just cut.
    alone = (
        not visible
        and len(rows) == len(booked) == 1
        and (not pending or _is_cut(rows[0], booked[0]))
    )
    available: dict[str, list[Row]] = defaultdict(list)
    for row in reversed(rows):
        available[_text(booked[0] if alone else row)].append(row)
    paired: list[Pair] = []
    copies: list[Hidden] = []
    waiting = Counter(_text(m) for m in pending)
    for m in [*booked, *pending]:
        text = _text(m)
        if not text and not (alone and m.booked):
            raise DoubtError("Falta el concepto para identificar el movimiento.", doubt)
        if available[text]:
            if not m.booked:
                if waiting[text] > len(available[text]):
                    raise DoubtError("No se distinguen los pendientes.", doubt)
                waiting[text] -= 1
            paired.append(Pair(available[text].pop(), m))
        elif visible or m.booked:
            raise DoubtError("No hay fila inequívoca para un movimiento.", doubt)
        else:
            covered = 0 < len(booked) == len(rows)
            copies.append(_hide_pending(m, booked, covered, doubt))
    used = {p.row.number for p in paired}
    return paired, [row for row in rows if row.number not in used], copies


def _pair_groups(
    rows: list[Row], movements: list[Movement], *, visible: bool
) -> tuple[list[Pair], list[Row], list[Hidden]]:
    by_row: dict[tuple[Date, Decimal], list[Row]] = defaultdict(list)
    by_movement: dict[tuple[Date, Decimal], list[Movement]] = defaultdict(list)
    for row in rows:
        by_row[_key(row)].append(row)
    for movement in movements:
        by_movement[_key(movement)].append(movement)
    pairs: list[Pair] = []
    free: list[Row] = []
    copies: list[Hidden] = []
    for key in sorted(by_row.keys() | by_movement.keys()):
        assigned, unused, remaining = _assign(
            by_row[key], by_movement[key], visible=visible
        )
        pairs.extend(assigned)
        free.extend(unused)
        copies.extend(remaining)
    return pairs, free, copies


def _possible_copy(a: Row | Movement, b: Row | Movement) -> bool:
    if a.amount == b.amount:
        return abs((a.date - b.date).days) <= 5
    return a.date == b.date and bool(_text(a)) and _text(a) == _text(b)


def _near_hidden(row: Row, movement: Movement) -> bool:
    """The measurement's looser text check can veto creation, never assign a row."""
    if row.amount == movement.amount or row.date != movement.date:
        return _possible_copy(row, movement)
    a, b = _text(row), _text(movement)
    # A missing text is in any other: it cannot rule out a copy.
    if a in b or b in a:
        return True
    left = set(re.findall(r"[^\W_]+", _plain(row.description)))
    right = set(re.findall(r"[^\W_]+", _plain(movement.description or "")))
    return 2 * len(left & right) >= min(len(left), len(right))


def _visible(rows: list[Row], active: list[Movement], baseline: Baseline) -> list[Pair]:
    originals = [m for m in active if m.created_at <= baseline.measured_at]
    if (
        len(originals) != baseline.originals
        or {m.id for m in originals} != baseline.original_ids
        or any(m.cancelled for m in originals)
        or any(m.date < baseline.visible_from for m in active)
    ):
        raise MeasurementError("Han cambiado los originales o su periodo.")
    pairs, extra, _ = _pair_groups(rows, originals, visible=True)
    if extra:
        raise DoubtError(
            "Sobran filas en el periodo visible.",
            Doubt(tuple(r.number for r in extra)),
        )
    return pairs


def _review(
    later: tuple[Movement, ...],
    active: list[Movement],
    old: list[Row],
    recover: list[Pair],
) -> tuple[Review, ...]:
    # Every old row ends up as exactly one visible payment, so compare them too.
    payments: list[Movement | Row] = [*active, *old]
    recovered = {pair.row.number: pair.movement for pair in recover}

    def has_reference_of(a: Movement, b: Movement | Row) -> bool:
        """The bank can send a payment again on any other day."""
        other = recovered.get(b.number) if isinstance(b, Row) else b
        reference = (a.entry_reference or "").strip()
        return other is not None and (
            bool(reference) and reference == (other.entry_reference or "").strip()
        )

    return tuple(
        Review(m, others)
        for m in later
        if (
            others := tuple(
                n
                for n in payments
                if n != m and (_possible_copy(m, n) or has_reference_of(m, n))
            )
        )
    )


def _winner(group: list[Movement]) -> Movement:
    corrected = [m for m in group if m.is_manually_corrected]
    if not corrected:
        # Same bank identity and no manual decision. Stable across query orders.
        return group[0]
    if len(corrected) == 1:
        return corrected[0]
    doubt = Doubt(movements=tuple(group))
    times = [m.corrected_at for m in corrected if m.corrected_at is not None]
    if len(times) != len(corrected) or any(t.utcoffset() is None for t in times):
        raise DoubtError("Falta la fecha de una corrección.", doubt)
    latest = max(times)
    if times.count(latest) != 1:
        raise DoubtError("No se distingue la última corrección.", doubt)
    return next(m for m in corrected if m.corrected_at == latest)


def _deduplicate(movements: list[Movement]) -> tuple[list[Movement], list[Hidden]]:
    # A reference is neither required nor unique within one connection.
    groups: dict[tuple[str, Date, Decimal, str, bool], list[Movement]] = defaultdict(
        list
    )
    unique: list[Movement] = []
    hidden: list[Hidden] = []
    for m in movements:
        if m.cancelled:
            hidden.append(Hidden(m, "cancelled"))
        elif m.entry_reference and m.entry_reference.strip():
            groups[m.entry_reference, m.date, m.amount, _text(m), m.booked].append(m)
        else:
            unique.append(m)
    for group in groups.values():
        accounts = {m.account_id for m in group}
        if len(accounts) == 1:
            unique.extend(group)
            continue
        if len(accounts) != len(group) or not _text(group[0]):
            raise DoubtError(
                "Referencia repetida ambigua entre conexiones.",
                Doubt(movements=tuple(group)),
            )
        winner = _winner(group)
        unique.append(winner)
        hidden.extend(
            Hidden(m, "connection_copy", winner) for m in group if m != winner
        )
    return unique, hidden


def match_statement(
    statement: Statement,
    movements: Iterable[Movement],
    baseline: Baseline,
    *,
    reviewed: int = 0,
) -> Matching:
    """Match one account group. Exclude prior synthetic creations before calling.

    Never let a later arrival replace a missing original. All results retain
    the IDs and categories of the source movements, including rejected copies.
    """
    ordered = sorted(movements, key=lambda m: m.id)
    _check_scope(statement, ordered, baseline)
    active = [m for m in ordered if m.account_id == baseline.active_account_id]
    recent = [r for r in statement.rows if r.date >= baseline.visible_from]
    originals = _visible(recent, active, baseline)

    old = [r for r in statement.rows if r.date < baseline.visible_from]
    candidates, hidden = _deduplicate(
        [m for m in ordered if m.account_id in baseline.hidden_account_ids]
    )
    recover, create, copies = _pair_groups(old, candidates, visible=False)
    # A movement whose row has the same text is explained, and so is its copy from
    # another connection: a free row is then another payment. Only these are not.
    unclear = [h.movement for h in copies]
    unclear += [p.movement for p in recover if p.different_text]
    # Their copies can separate the words in another way. Compare them all, because
    # which one is kept says nothing about the payment.
    unexplained = [
        *unclear,
        *(h.movement for h in hidden if h.kept is not None and h.kept in unclear),
    ]
    hidden.extend(copies)
    doubts = [
        Doubt((row.number,), near)
        for row in create
        if (near := tuple(m for m in unexplained if _near_hidden(row, m)))
    ]
    if doubts:
        raise DoubtError("Una fila libre podría duplicar un oculto.", *doubts)
    booked = sum(p.movement.booked for p in recover)
    if (booked, len(recover) - booked, len(create)) != (
        baseline.booked,
        baseline.pending,
        baseline.created,
    ):
        raise MeasurementError("No coinciden los recuentos de la medición.")
    other_text = [h.movement for h in copies if h.reason == "other_text"]
    if len(other_text) != baseline.other_text:
        raise MeasurementError(
            "No coinciden los pendientes ocultos con otro texto.",
            *(Doubt(movements=(m,)) for m in other_text),
        )
    later = tuple(m for m in active if m.created_at > baseline.measured_at)
    review = _review(later, active, old, recover)
    # Last, so that nobody reviews payments when something else stops anyway.
    if reviewed != len(review):
        raise ReviewRequired(review)
    return Matching(
        tuple(originals), tuple(recover), tuple(create), tuple(hidden), later, review
    )
