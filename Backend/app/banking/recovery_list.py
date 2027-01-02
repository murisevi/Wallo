"""The private list of app.banking.recovery: what was or would be done, as HTML.

It has what the bank sent, so every value goes through ``_cell`` or ``escape``. The same
data always gives the same text, because the approval code depends on it.
"""

from __future__ import annotations

import uuid
from collections import Counter
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from html import escape
from typing import Any, NamedTuple

from app.banking.statement import (
    Hidden,
    Matching,
    Movement,
    Row,
    Statement,
    StatementError,
)
from app.core.formatting import format_money
from app.transactions.models import Transaction
from app.transactions.reconciliation import stored_status

_STYLE = """
body{font:15px/1.45 system-ui,sans-serif;margin:0 auto;max-width:72rem;padding:1rem;
color:#1c1c1c;background:#fff}
h2{margin:2rem 0 .5rem}table{border-collapse:collapse;width:100%}
th,td{padding:.35rem .5rem;border-bottom:1px solid #ddd;text-align:left;
vertical-align:top;overflow-wrap:anywhere}
table.m td:nth-child(2){white-space:nowrap;text-align:right}
.aviso{border-left:4px solid #b45309;padding:.5rem 1rem;background:#fff7ed}
"""
# Nothing in it can load or run anything, whatever the bank wrote.
_HEAD = (
    '<!doctype html><html lang="es"><head><meta charset="utf-8">'
    '<meta http-equiv="Content-Security-Policy" '
    "content=\"default-src 'none'; style-src 'unsafe-inline'\">"
    '<meta name="viewport" content="width=device-width,initial-scale=1">'
    f"<title>Extracto de Santander</title><style>{_STYLE}</style></head><body>"
)

_REASONS = {
    "cancelled": "El banco lo anuló",
    "connection_copy": "Copia del mismo movimiento en la otra conexión",
    "pending_copy": "Copia sin confirmar de un pago que ya está",
    "other_text": "Sin confirmar, del mismo día e importe que un pago que ya está, "
    "con otro concepto",
}
_TYPES = {
    "person": "Bizum y otros pagos entre personas",
    "transfer": "Transferencias",
    "cash": "Efectivo",
    "fee": "Comisiones",
    "payroll": "Nóminas",
    "interest": "Intereses",
    "refund": "Devoluciones",
    "direct_debit": "Recibos",
    "card": "Tarjeta",
    "top_up": "Recargas",
}


class Link(NamedTuple):
    """A transfer, or a charge and its refund. What it says, without its own id."""

    outflow_id: uuid.UUID | None
    inflow_id: uuid.UUID | None
    status: str
    reason: str = ""


@dataclass(frozen=True)
class Doubtful:
    """A payment that a sync did not add, because it could be one of the statement."""

    movement: Transaction
    # The visible ones that it could be, and why
    alike: Sequence[tuple[Transaction, str]]
    # How many of its amount around its day. None if the statement does not reach it.
    in_statement: int | None
    in_wallo: int

    @property
    def is_copy(self) -> bool:
        """Somebody has decided it."""
        return self.movement.original_status is not None


@dataclass(kw_only=True)
class Recovery:
    """Everything that the list shows."""

    statement: Statement
    matching: Matching
    # There are later movements that the user has not said to have looked at.
    to_review: bool
    # The movement of each row of the statement, by its number.
    ids: dict[int, uuid.UUID] = field(default_factory=dict)
    # As they end up, by id: the columns of Transaction.
    movements: Mapping[uuid.UUID, Any] = field(default_factory=dict)
    banks: dict[uuid.UUID, str] = field(default_factory=dict)
    categories: dict[uuid.UUID, str] = field(default_factory=dict)
    transfers_added: Collection[Link] = ()
    transfers_removed: Collection[Link] = ()
    refunds_added: Collection[Link] = ()
    refunds_removed: Collection[Link] = ()
    # Possible transfers to or from another account of the user.
    own: Sequence[uuid.UUID] = ()
    # Those in a transfer, which count neither as an expense nor as an income.
    in_transfer: Collection[uuid.UUID] = ()
    # Names that would be sent to Claude, and how many shops cannot be.
    shops: Sequence[str] = ()
    unsendable: int = 0
    # Without a category in the end, and the ones of them that are of no shop.
    gaps: int = 0
    gaps_without_shop: Counter[Any] = field(default_factory=Counter)

    @property
    def counts(self) -> dict[str, int]:
        booked = sum(pair.movement.booked for pair in self.matching.recover)
        return {
            "originals": len(self.matching.originals),
            "booked": booked,
            "pending": len(self.matching.recover) - booked,
            "created": len(self.matching.create),
            "hidden": len(self.matching.hidden),
            "later": len(self.matching.later),
            "review": len(self.matching.review),
            "shops": len(self.shops),
        }


# ── Pieces ────────────────────────────────────────────────────────────────────


def _cell(value: object) -> str:
    return f"<td>{escape(str(value))}</td>"


def _table(headings: Sequence[str], rows: Iterable[Sequence[object]]) -> str:
    """Nothing if there are no rows, so that the caller can say it in another way."""
    lines = ["<tr>" + "".join(map(_cell, row)) + "</tr>" for row in rows]
    if not lines:
        return "<p>Ninguno.</p>"
    head = "".join(f"<th>{escape(each)}</th>" for each in headings)
    # The amounts are always in the second column.
    kind = ' class="m"' if headings[1:2] in (("Importe",), ("Cuánto",)) else ""
    return f"<table{kind}><tr>{head}</tr>{''.join(lines)}</table>"


def _section(title: str, explanation: str, content: str) -> str:
    return f"<h2>{escape(title)}</h2><p>{escape(explanation)}</p>{content}"


def _page(*parts: str) -> str:
    return _HEAD + "<h1>Extracto de Santander</h1>" + "".join(parts) + "</body></html>"


def _warning(message: str) -> str:
    return f'<p class="aviso">{escape(message)}</p>'


def _name(item: Any) -> str:
    """Of a movement, a row of the statement or the columns of a transaction."""
    parties = (getattr(item, n, None) for n in ("creditor_name", "debtor_name"))
    return item.description or next(filter(None, parties), None) or "Sin concepto"


def _brief(item: Any, currency: str) -> list[str]:
    currency = getattr(item, "currency", currency)
    return [f"{item.date:%d/%m/%Y}", format_money(item.amount, currency), _name(item)]


def _line(item: Any, currency: str) -> str:
    return " · ".join(_brief(item, currency))


def _links(
    links: Iterable[Link],
    movements: Mapping[uuid.UUID, Any],
    banks: Mapping[uuid.UUID, str],
    change: str,
) -> list[list[str]]:
    def half(id_: uuid.UUID | None) -> str:
        if id_ is None:
            return "No está en Wallo"
        movement = movements[id_]
        return f"{banks[movement.account_id]}: {_line(movement, '')}"

    return sorted(
        [change, half(each.outflow_id), half(each.inflow_id)] for each in links
    )


_LINK_HEADINGS = ("Cambio", "Salida", "Entrada")


# ── The whole list ────────────────────────────────────────────────────────────


def render_recovery(recovery: Recovery, warning: str = "") -> str:
    statement = recovery.statement
    currency = statement.currency
    first = min(row.date for row in statement.rows)
    last = max(row.date for row in statement.rows)
    counts = recovery.counts
    parts = [
        _warning(warning) if warning else "",
        _table(
            ("Qué", "Cuánto"),
            [
                (
                    f"Saldo antes del primer movimiento, del {first:%d/%m/%Y}",
                    format_money(statement.opening, currency),
                ),
                (
                    f"Saldo después del último, del {last:%d/%m/%Y}",
                    format_money(statement.closing, currency),
                ),
                ("Movimientos del extracto", len(statement.rows)),
                ("Ya se ven y no cambian", counts["originals"]),
                (
                    "Estaban ocultos y se recuperan",
                    counts["booked"] + counts["pending"],
                ),
                ("No estaban y se crean", counts["created"]),
                ("Siguen ocultos", counts["hidden"]),
                ("Recuperados y creados que quedan sin categoría", recovery.gaps),
            ],
        ),
        _later(recovery),
        _shops(recovery),
        _differences(recovery),
        _section(
            "Traspasos que cambian",
            "Los que Wallo enlaza o desenlaza solo por tener estos movimientos.",
            _table(
                _LINK_HEADINGS,
                [
                    *_links(
                        recovery.transfers_added,
                        recovery.movements,
                        recovery.banks,
                        "Nuevo",
                    ),
                    *_links(
                        recovery.transfers_removed,
                        recovery.movements,
                        recovery.banks,
                        "Desaparece",
                    ),
                ],
            ),
        ),
        _section(
            "Devoluciones que cambian",
            "El cargo y lo que se devolvió de él.",
            _table(
                _LINK_HEADINGS,
                [
                    *_links(
                        recovery.refunds_added,
                        recovery.movements,
                        recovery.banks,
                        "Nueva",
                    ),
                    *_links(
                        recovery.refunds_removed,
                        recovery.movements,
                        recovery.banks,
                        "Desaparece",
                    ),
                ],
            ),
        ),
        _section(
            "Posibles traspasos propios",
            "Parecen ir a otra cuenta tuya o venir de ella. No se marcan solos: hazlo "
            "en Movimientos con «La otra cuenta no está en Wallo».",
            _table(
                ("Fecha", "Importe", "Concepto"),
                (_brief(recovery.movements[id_], currency) for id_ in recovery.own),
            ),
        ),
        _hidden(recovery),
        _all_rows(recovery),
    ]
    return _page(*parts)


def _later(recovery: Recovery) -> str:
    currency = recovery.statement.currency
    matches = {
        each.later.id: each.possible_matches for each in recovery.matching.review
    }
    explanation = (
        "No están en el extracto o llegaron después de medirlo, y no cambian. Si "
        "alguno se parece a otro pago, mira en la web del banco si son dos distintos."
    )
    return _section(
        "Guardados después de medir",
        explanation,
        _table(
            ("Fecha", "Importe", "Concepto", "Se parece a"),
            (
                [
                    *_brief(each, currency),
                    " | ".join(
                        sorted(_line(m, currency) for m in matches.get(each.id, ()))
                    ),
                ]
                for each in recovery.matching.later
            ),
        ),
    )


def _shops(recovery: Recovery) -> str:
    others = [
        ("Comercios que no se pueden consultar por privacidad", recovery.unsendable),
        *sorted(
            (f"{_TYPES.get(kind, 'Otros')}, sin comercio y sin categoría", count)
            for kind, count in recovery.gaps_without_shop.items()
        ),
    ]
    return _section(
        f"Comercios que se consultarían a Claude: {len(recovery.shops)}",
        "Son los que se preguntarían como mucho. Solo se envía este nombre, y si se "
        "paga con tarjeta o por recibo. No se pregunta nada hasta aplicar. Están "
        "también los que esperan otro intento. Alguno puede no llegar a preguntarse, "
        "porque ya se agotaron sus intentos o porque otro pago suyo más reciente no "
        "se puede consultar.",
        _table(("Nombre",), ([name] for name in recovery.shops))
        + _table(("No se consultan", "Cuántos"), others),
    )


def _category(recovery: Recovery, id_: uuid.UUID | None) -> str:
    return recovery.categories.get(id_, "Sin categoría") if id_ else "Sin categoría"


def _differences(recovery: Recovery) -> str:
    """Copies whose category is not the one of the movement that stays."""
    rows = []
    for each in recovery.matching.hidden:
        kept = each.kept
        if kept is None or kept.category_id == each.movement.category_id:
            continue
        if each.category_conflict:
            why = "Las dos las pusiste tú: se queda la última"
        elif kept.is_manually_corrected:
            why = "Se queda la que pusiste tú"
        else:
            why = "Las dos eran automáticas"
        final = recovery.movements[kept.id].category_id
        rows.append(
            [
                *_brief(each.movement, recovery.statement.currency),
                _category(recovery, each.movement.category_id),
                _category(recovery, final),
                why,
            ]
        )
    return _section(
        "Copias con otra categoría",
        "El mismo pago estaba guardado más de una vez con categorías distintas.",
        _table(
            (
                "Fecha",
                "Importe",
                "Concepto",
                "La de la copia",
                "La que queda",
                "Por qué",
            ),
            rows,
        ),
    )


def _hidden(recovery: Recovery) -> str:
    currency = recovery.statement.currency
    by_id: dict[uuid.UUID, Hidden] = {
        each.movement.id: each for each in recovery.matching.hidden
    }

    def chain(kept: Movement | None) -> str:
        """The one that stays can be hidden too, as a copy of another."""
        found: list[str] = []
        while kept is not None:
            found.append(_line(kept, currency))
            kept = by_id[kept.id].kept if kept.id in by_id else None
        return " → ".join(found)

    return _section(
        "Siguen ocultos",
        "No se borran. Son copias de pagos que ya están, o pagos que el banco anuló.",
        _table(
            ("Fecha", "Importe", "Concepto", "Motivo", "El que queda"),
            (
                [
                    *_brief(each.movement, currency),
                    _REASONS[each.reason],
                    chain(each.kept),
                ]
                for each in recovery.matching.hidden
            ),
        ),
    )


def _all_rows(recovery: Recovery) -> str:
    done = {p.row.number: ("Ya estaba", p) for p in recovery.matching.originals}
    done |= {p.row.number: ("Se recupera", p) for p in recovery.matching.recover}

    def line(row: Row) -> list[str]:
        what, pair = done.get(row.number, ("Se crea", None))
        final = recovery.movements[recovery.ids[row.number]]
        category = _category(recovery, final.category_id)
        if final.id in recovery.in_transfer:
            category = "Traspaso"
        elif final.category_id is None and final.suggested_category_id:
            category += (
                f" (sugerencia: {_category(recovery, final.suggested_category_id)})"
            )
        notes = []
        if pair is not None and not pair.movement.booked:
            notes.append("Estaba sin confirmar")
        if pair is not None and pair.different_text:
            notes.append(f"En Wallo: {_name(pair.movement)}")
        return [
            *_brief(row, recovery.statement.currency),
            f"{what}. {'. '.join(notes)}" if notes else what,
            category,
        ]

    return _section(
        "Todos los movimientos del extracto",
        "En el orden del archivo.",
        _table(
            ("Fecha", "Importe", "Concepto", "Qué se hace", "Categoría"),
            map(line, recovery.statement.rows),
        ),
    )


# ── Other answers ─────────────────────────────────────────────────────────────


def render_notice(message: str) -> str:
    return _page(f"<p>{escape(message)}</p>")


def render_stop(error: StatementError, records: Sequence[Sequence[str]]) -> str:
    """Why it stopped, with the rows and the movements that cannot be told apart."""
    parts = [_warning(f"{error} No se ha cambiado nada.")]
    for doubt in error.doubts:
        rows = (
            f"Fila {number} del extracto: " + " · ".join(records[number - 1])
            if number <= len(records)
            else f"Fila {number} del extracto"
            for number in doubt.rows
        )
        stored = (
            ("En Wallo: " if each.booked else "En Wallo, sin confirmar: ")
            + _line(each, each.currency)
            for each in doubt.movements
        )
        items = "".join(f"<li>{escape(each)}</li>" for each in (*rows, *stored))
        parts.append(f"<ul>{items}</ul>")
    return _page(*parts)


def render_doubts(doubts: Sequence[Doubtful], warning: str) -> str:
    def line(number: int, each: Doubtful) -> list[str]:
        row = each.movement
        state = "Decidido: es una copia" if each.is_copy else "Por decidir"
        if stored_status(row) != "BOOK":
            state += ". Sin confirmar"
        found = "no llega a ese día" if each.in_statement is None else each.in_statement
        settled = f"{row.value_date:%d/%m/%Y}" if row.value_date else "No la dice"
        return [
            str(number),
            format_money(row.amount, row.currency),
            f"{row.date:%d/%m/%Y}",
            settled,
            _name(row),
            state,
            f"En el extracto: {found}. En Wallo: {each.in_wallo}",
            " | ".join(f"{_line(o, '')} ({why})" for o, why in each.alike) or "Nada",
        ]

    return _page(
        _warning(warning),
        _section(
            "Pagos apartados",
            "El banco los ha mandado después de aplicar el extracto, y pueden ser "
            "alguno de sus pagos con otra fecha o con otro texto. No se ven en Wallo. "
            "Mira cada uno en la web del banco: si es otro pago, añádelo; si ya está, "
            "di que es una copia. Los recuentos son de su mismo importe, a 5 días o "
            "menos: si el extracto llega a ese día y los dos coinciden, lo normal es "
            "que sea una copia.",
            _table(
                (
                    "Número",
                    "Importe",
                    "Fecha",
                    "Fecha valor",
                    "Concepto",
                    "Estado",
                    "Cuántos hay",
                    "Se parece a",
                ),
                (line(n, each) for n, each in enumerate(doubts, 1)),
            ),
        ),
        "<p>Lo que añadas será un movimiento más: puede preguntarse a Claude por su "
        "comercio, como con los de cualquier sincronización.</p>",
    )


def render_undo(
    *,
    movements: Mapping[uuid.UUID, Any],
    banks: Mapping[uuid.UUID, str],
    removed: Collection[Link],
    added: Collection[Link],
    kept: Collection[Link],
    shown: int,
) -> str:
    return _page(
        "<p>Deshecho. Los movimientos vuelven a estar ocultos y conservan su "
        "categoría.</p>",
        f"<p>Pagos que estaban apartados por dudosos y ahora se ven: {shown}.</p>"
        if shown
        else "",
        _section(
            "Traspasos que cambian",
            "Los automáticos que tenían una mitad del extracto.",
            _table(
                _LINK_HEADINGS,
                [
                    *_links(removed, movements, banks, "Desaparece"),
                    *_links(added, movements, banks, "Nuevo"),
                ],
            ),
        ),
        _section(
            "Traspasos que marcaste tú",
            "Siguen como estaban, aunque una mitad ya no se vea. Si la otra tiene que "
            "volver a contar, deshaz el traspaso en Movimientos.",
            _table(_LINK_HEADINGS, _links(kept, movements, banks, "Se conserva")),
        ),
    )
