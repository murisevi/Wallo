"""Rules that find what a refund gives back. Every name and amount is made up."""

import random
import uuid
from datetime import date, timedelta
from decimal import Decimal
from itertools import count
from typing import Any

import pytest

from app.refunds.matching import MAX_DAYS, Movement, Result, find_refunds

START = date(2025, 11, 1)
HOUSING, LEISURE, FOOD, BILLS, REFUNDS = (uuid.UUID(int=n) for n in range(1, 6))
_ids = count(100)


def move(
    amount: str | int, day: int, description: str | None = "", **values: Any
) -> Movement:
    """A movement ``day`` days after the start. The category of a charge is leisure."""
    if value_day := values.pop("value_day", None):
        values["valued_on"] = START + timedelta(days=value_day)
    if Decimal(amount) < 0:
        values.setdefault("category_id", LEISURE)
        values.setdefault("category_kind", "expense")
    defaults = {
        "id": uuid.UUID(int=next(_ids)),
        "account_id": uuid.UUID(int=0),
        "currency": "EUR",
        "valued_on": None,
        "creditor": None,
        "debtor": None,
        "code": None,
        "mcc": None,
        "status": "BOOK",
    }
    return Movement(
        amount=Decimal(amount),
        booked_on=START + timedelta(days=day),
        description=description,
        **defaults | values,
    )


def in_refunds(amount: int, day: int, description: str, **values: Any) -> Movement:
    """With the category that Wallo gives on its own, also to what is not a refund."""
    return move(
        amount,
        day,
        description,
        category_id=REFUNDS,
        category_kind="refunds",
        **values,
    )


def bill(day: int, category: uuid.UUID | None = HOUSING, **values: Any) -> Movement:
    text = values.pop("text", "RECIBO RESIDENCIA INVENTADA")
    return move(-500, day, text, category_id=category, **values)


def purchase(amount: int, day: int, shop: str = "TIENDA INVENTADA") -> Movement:
    return move(-amount, day, f"COMPRA EN {shop}, MADRID")


def only(movements: list[Movement]) -> Result:
    (result,) = find_refunds(movements)
    return result


# ── What stays an income ──────────────────────────────────────────────────────

INCOMES = {
    "salary": (
        "type",
        [purchase(900, 1), in_refunds(900, 3, "Transferencia nómina liquidación")],
    ),
    "tax": ("word", [purchase(90, 1), in_refunds(90, 3, "Devolución IRPF")]),
    "tax by the other party": (
        "word",
        [purchase(90, 1), in_refunds(90, 3, "Devolución 2024", debtor="AEAT")],
    ),
    "interests": (
        "word",
        [purchase(9, 3), in_refunds(9, 3, "Liquidación interés cuenta")],
    ),
    "interests by the code": (
        "type",
        [purchase(9, 3), in_refunds(9, 3, "Liquidación", code="INTEREST")],
    ),
    "end of a contract": (
        "word",
        [purchase(900, 3), in_refunds(900, 3, "Liquidación finiquito")],
    ),
    "end of a contract in English": (
        None,
        [purchase(900, 3), move(900, 3, "Contract termination payout")],
    ),
    "bonus of days after an equal charge": (
        "too_old",
        [
            purchase(50, 1, "GASOLINERA INVENTADA"),
            in_refunds(50, 8, "Bonificación plan amigo"),
        ],
    ),
    "sale paid to the card": (None, [move(35, 3, "ABONO VENTA", code="CARD_CREDIT")]),
    "sale of the same amount as a purchase": (
        "no_signal",
        [purchase(35, 1), in_refunds(35, 3, "ABONO VENTA", code="CARD_CREDIT")],
    ),
    "friend by Bizum": (
        "type",
        [purchase(20, 1), move(20, 3, "BIZUM DE JUAN LOPEZ, CONCEPTO DEVOLUCION")],
    ),
    "friend by transfer": (
        "type",
        [
            purchase(20, 1),
            move(20, 3, "TRANSFERENCIA DE JUAN LOPEZ, CONCEPTO DEVOLUCION CENA"),
        ],
    ),
    **{
        text: ("type", [purchase(20, 1), move(20, 3, text)])
        for text in (
            "DEVOLUCION BIZUM DE JUAN LOPEZ",
            "Devolución de Bizum Juan Lopez",
            "DEVOLUCION TRANSFERENCIA A JUAN LOPEZ",
            "ANULACION TRANSFERENCIA INMEDIATA",
            "Refund Transfer to Juan Lopez",
            "DEVOLUCION: BIZUM DE JUAN LOPEZ",
            "DEVOLUCION - TRANSFERENCIA JUAN LOPEZ",
            "Devolución/transferencia de Juan Lopez",
            "REEMBOLSO DE LA TRANSFERENCIA DE JUAN LOPEZ",
            "*ANULACION* - DEL BIZUM A JUAN LOPEZ",
            "Refund of the transfer to Juan Lopez",
        )
    },
    **{
        text: ("word", [purchase(20, 1), in_refunds(20, 1, text)])
        for text in (
            "LIQUIDACION DIVIDENDOS ACCIONES",
            "REEMBOLSO DIVIDENDOS",
            "Refund dividend",
            "REEMBOLSO_DIVIDENDO_2025",
            "LIQUIDACION DE NOMINAS",
            "LIQUIDACION SALARIOS",
        )
    },
    "friend with a shared expense by hand": (
        "no_signal",
        [
            purchase(20, 1),
            move(20, 3, "BIZUM DE JUAN", category_id=FOOD, category_kind="expense"),
        ],
    ),
    "category of another income": (
        "category",
        [
            purchase(20, 1),
            move(20, 3, "DEVOLUCION TIENDA INVENTADA", category_kind="other_income"),
        ],
    ),
    "category of an expense, by the user": (
        "category",
        [
            purchase(20, 1),
            move(20, 3, "x", code="CARD_REFUND", category_kind="expense"),
        ],
    ),
    "bill without its charge, with the category of another income": (
        "category",
        [move(500, 3, "Devolución recibo", category_kind="other_income")],
    ),
    "transfer about a bill, without the code of the bank": (
        None,
        [bill(1), move(500, 3, "TRANSFERENCIA DE JUAN LOPEZ CONCEPTO ADEUDO")],
    ),
    "a transfer about a bill does not come from a company": (
        "other_type",
        [
            move(-500, 1, "TRANSFERENCIA A JUAN LOPEZ CONCEPTO ADEUDO"),
            move(500, 3, "RECIBO RESIDENCIA INVENTADA"),
        ],
    ),
    "the shop has a word of refunds in its name": (
        None,
        [purchase(20, 1), move(20, 3, "ABONO", debtor="REFUND COMPANY LTD")],
    ),
    "bill sent back without its charge": (
        "no_charge",
        [move(500, 3, "RECIBO RESIDENCIA INVENTADA")],
    ),
    "part of a purchase": (
        "no_charge",
        [purchase(50, 1), move(20, 3, "DEVOLUCION TIENDA INVENTADA")],
    ),
    "bonus with charges of different categories": (
        "doubtful",
        [
            move(-5, 3, "CUOTA UNO", category_id=FOOD),
            move(-5, 3, "CUOTA DOS", category_id=BILLS),
            in_refunds(5, 3, "BONIFICACION"),
        ],
    ),
    "bonus with charges without a category": (
        "doubtful",
        [
            move(-5, 3, "CUOTA UNO", category_id=None),
            move(-5, 3, "CUOTA DOS", category_id=None),
            in_refunds(5, 3, "BONIFICACION"),
        ],
    ),
    "a purchase does not send back a bill": (
        "other_type",
        [purchase(500, 1), move(500, 3, "RECIBO RESIDENCIA INVENTADA")],
    ),
    "a purchase does not give back a fee": (
        "other_type",
        [purchase(3, 1), move(3, 3, "COMISION MANTENIMIENTO")],
    ),
    "cash is not given back": (
        "other_type",
        [
            move(-50, 1, "RETIRADA DE EFECTIVO EN CAJERO"),
            move(50, 3, "DEVOLUCION TIENDA INVENTADA"),
        ],
    ),
    "money sent to a person is not given back by a shop": (
        "other_type",
        [
            move(-50, 1, "BIZUM A FAVOR DE JUAN LOPEZ"),
            move(50, 3, "DEVOLUCION TIENDA INVENTADA"),
        ],
    ),
    "other account": (
        "no_charge",
        [
            purchase(20, 1),
            move(20, 3, "DEVOLUCION TIENDA", account_id=uuid.UUID(int=9)),
        ],
    ),
    "other currency": (
        "no_charge",
        [purchase(20, 1), move(20, 3, "DEVOLUCION TIENDA", currency="DKK")],
    ),
    "the charge comes later": (
        "no_charge",
        [purchase(20, 5), move(20, 3, "DEVOLUCION TIENDA INVENTADA")],
    ),
    "pending refund": (
        "not_booked",
        [purchase(20, 1), move(20, 3, "Tienda", code="CARD_REFUND", status="PDNG")],
    ),
    "pending charge": (
        "no_charge",
        [move(-20, 1, "COMPRA EN TIENDA", status="PDNG"), move(20, 3, "DEVOLUCION")],
    ),
    "the charge is an investment": (
        "no_charge",
        [move(-20, 1, "ORDEN", is_investment=True), move(20, 3, "DEVOLUCION")],
    ),
}


@pytest.mark.parametrize(("reason", "movements"), INCOMES.values(), ids=INCOMES)
def test_what_stays_an_income(reason: str | None, movements: list[Movement]) -> None:
    results = find_refunds(movements)

    assert [result.reason for result in results] == ([reason] if reason else [])
    assert all(r.status is None and r.charge is None for r in results)


def test_an_amount_of_zero_is_nothing() -> None:
    zero = [move(0, 1, "COMPRA TIENDA"), move(0, 3, "Tienda", code="CARD_REFUND")]
    assert find_refunds(zero) == []


# ── What is linked ────────────────────────────────────────────────────────────

# The kind, the status, which movement is the charge, and the movements. The refund is
# the only one that comes in.
LINKED = {
    "the shop, and not another equal purchase": (
        "purchase",
        "refund",
        0,
        [
            move(-10, 1, "Spotify", code="CARD_PAYMENT"),
            move(-10, 4, "Bar Inventado", code="CARD_PAYMENT", category_id=FOOD),
            in_refunds(10, 6, "Devolución Spotify", code="CARD_REFUND"),
        ],
    ),
    "the shop of a purchase that Santander undoes": (
        "purchase",
        "refund",
        0,
        [
            purchase(10, 1),
            move(-10, 4, "COMPRA EN BAR INVENTADO, MADRID", category_id=FOOD),
            in_refunds(10, 6, "DEVOLUCION COMPRA EN TIENDA INVENTADA, MADRID"),
        ],
    ),
    "bonus on the same day": (
        "bonus",
        "refund",
        0,
        [
            move(-5, 3, "LIQUIDACION CUOTA SERVICIO"),
            in_refunds(5, 3, "BONIFICACION CUOTA SERVICIO"),
        ],
    ),
    "bonus with several charges of one category": (
        "bonus",
        "refund",
        1,
        [
            move(-5, 2, "CUOTA UNO"),
            move(-5, 3, "CUOTA DOS"),
            in_refunds(5, 3, "BONIFICACION"),
        ],
    ),
    "bill with the same text and no creditor": (
        "bill",
        "returned",
        0,
        [
            bill(4, creditor="Residencia Inventada SL"),
            move(500, 6, "RECIBO RESIDENCIA INVENTADA"),
        ],
    ),
    "bill of the last of two equal months": (
        "bill",
        "returned",
        1,
        [bill(1), bill(31), move(500, 33, "RECIBO RESIDENCIA INVENTADA")],
    ),
    "bill with a text that names nobody": (
        "bill",
        "returned",
        0,
        [
            bill(1, text="RECIBO GIMNASIO"),
            bill(4, BILLS, text="RECIBO PARKING"),
            move(500, 6, "RECIBO GIMNASIO"),
        ],
    ),
    "bill only by the code": (
        "bill",
        "returned",
        0,
        [bill(4), move(500, 6, "Movimiento", code="UPDD")],
    ),
    "bill only by the text": (
        "bill",
        "returned",
        0,
        [bill(4), move(500, 6, "Anulación del recibo residencia inventada")],
    ),
    "bill that the bank calls so, whatever the text says": (
        "bill",
        "returned",
        0,
        [bill(4), move(500, 6, "DEVOLUCION TRANSFERENCIA", code="UPDD")],
    ),
    **{
        f"bill sent back, in the category of {kind}": (
            "bill",
            "returned",
            0,
            [bill(4), move(500, 6, "x", code="UPDD", category_kind=kind)],
        )
        for kind in ("expense", "other_income")
    },
    "bill sent back, in the category of an investment": (
        "bill",
        "returned",
        0,
        [bill(4, is_investment=True), move(500, 6, "RECIBO RESIDENCIA INVENTADA")],
    ),
    "bill that the bank says in a transfer": (
        "bill",
        "returned",
        0,
        [bill(4), move(500, 6, "TRANSFERENCIA ADEUDO DEVUELTO", code="PMDD")],
    ),
    "shop after a sign": (
        "purchase",
        "refund",
        0,
        [
            purchase(20, 1),
            move(-20, 2, "COMPRA EN BAR INVENTADO, MADRID", category_id=FOOD),
            move(20, 3, "DEVOLUCION: TIENDA INVENTADA"),
        ],
    ),
    "purchase paid by Bizum in a shop": (
        "purchase",
        "refund",
        0,
        [
            move(-20, 1, "COMPRA BIZUM TIENDA INVENTADA"),
            move(20, 3, "DEVOLUCION COMPRA BIZUM TIENDA INVENTADA"),
        ],
    ),
    "bonus of what a transfer costs": (
        "bonus",
        "refund",
        0,
        [
            move(-5, 3, "LIQUIDACION TRANSFERENCIA"),
            move(5, 3, "BONIFICACION TRANSFERENCIA"),
        ],
    ),
    "bill among purchases of that amount": (
        "bill",
        "returned",
        0,
        [bill(4), purchase(500, 5), move(500, 6, "Movimiento", code="PMNT-RDDT-PRDD")],
    ),
    "fee": (
        "fee",
        "refund",
        0,
        [
            move(-3, 1, "COMISION MANTENIMIENTO", category_id=None),
            purchase(3, 2),
            move(3, 3, "COMISION MANTENIMIENTO"),
        ],
    ),
    "charge of the bank given back 25 days later": (
        "purchase",
        "refund",
        0,
        [
            move(-7, 1, "Premium plan fee", code="CHARGE"),
            in_refunds(7, 26, "Premium plan fee", code="CHARGE_REFUND"),
        ],
    ),
    "the only charge has no category": (
        "purchase",
        "refund",
        0,
        [
            move(-20, 1, "COMPRA EN TIENDA INVENTADA", category_id=None),
            move(20, 3, "DEVOLUCION"),
        ],
    ),
    "a pending copy does not get in the way": (
        "purchase",
        "refund",
        0,
        [
            purchase(20, 1),
            move(-20, 2, "Tienda", status="PDNG", category_id=FOOD),
            move(20, 3, "DEVOLUCION"),
        ],
    ),
    "status written in another way": (
        "purchase",
        "refund",
        0,
        [move(-20, 1, "COMPRA TIENDA", status="book "), move(20, 3, "DEVOLUCION")],
    ),
    "the charge is booked later, with an earlier value date": (
        "purchase",
        "refund",
        0,
        [move(-20, 4, "COMPRA TIENDA", value_day=2), move(20, 3, "DEVOLUCION")],
    ),
}


@pytest.mark.parametrize(
    ("kind", "status", "charge", "movements"), LINKED.values(), ids=LINKED
)
def test_the_charge_of_each_refund(
    kind: str, status: str, charge: int, movements: list[Movement]
) -> None:
    result = only(movements)

    assert (result.kind, result.status) == (kind, status)
    assert result.charge is movements[charge]
    assert result.reason is None


# ── Without its charge ────────────────────────────────────────────────────────

UNASSIGNED = {
    "card, by the code": ("no_charge", [move(20, 3, "Tienda", code="CARD_REFUND")]),
    "bill, by the code": ("no_charge", [move(20, 3, "x", code="PMNT-IDDT-UPDD")]),
    "purchase, by the text": (
        "no_charge",
        [move(20, 3, "Devolución compra en Tienda Inventada, Madrid")],
    ),
    "mobile payment, by the text": (
        "no_charge",
        [move(20, 3, "ANULACION PAGO MOVIL EN TIENDA INVENTADA")],
    ),
    "card, by the text": (
        "no_charge",
        [move(20, 3, "REEMBOLSO DE PAGO CON TARJETA EN TIENDA INVENTADA")],
    ),
    "part of a purchase": (
        "no_charge",
        [purchase(50, 1), move(20, 3, "Tienda Inventada", code="CARD_REFUND")],
    ),
    "equal bills of different categories": (
        "doubtful",
        [
            bill(1, text="RECIBO UNO"),
            bill(2, BILLS, text="RECIBO DOS"),
            move(500, 3, "Devolución recibo"),
        ],
    ),
}


@pytest.mark.parametrize(("reason", "movements"), UNASSIGNED.values(), ids=UNASSIGNED)
def test_a_sure_refund_counts_without_its_charge(
    reason: str, movements: list[Movement]
) -> None:
    result = only(movements)

    assert (result.status, result.charge, result.reason) == ("refund", None, reason)


# ── Limits, and several at once ───────────────────────────────────────────────

LIMITS = {
    "bill": ("RECIBO RESIDENCIA", "RECIBO RESIDENCIA"),
    "fee": ("COMISION TRANSFERENCIA", "COMISION TRANSFERENCIA"),
    "purchase": ("COMPRA EN TIENDA", "DEVOLUCION TIENDA"),
    "bonus": ("CUOTA", "BONIFICACION CUOTA"),
}


def test_the_days_of_each_kind() -> None:
    assert MAX_DAYS == {"bill": 60, "fee": 31, "purchase": 31, "bonus": 3}


@pytest.mark.parametrize("kind", LIMITS)
def test_the_last_day_to_give_back_a_charge(kind: Any) -> None:
    charge, refund = LIMITS[kind]
    days = MAX_DAYS[kind]

    in_time = only([move(-20, 0, charge), move(20, days, refund)])
    late = only([move(-20, 0, charge), move(20, days + 1, refund)])

    assert (in_time.kind, in_time.charge is not None) == (kind, True)
    assert (late.kind, late.charge, late.reason) == (kind, None, "too_old")


def test_a_charge_is_given_back_once() -> None:
    charge = purchase(20, 1)
    first = move(20, 3, "Tienda Inventada", code="CARD_REFUND")
    second = move(20, 4, "Tienda Inventada", code="CARD_REFUND")

    found = {r.refund.id: r.charge for r in find_refunds([second, charge, first])}

    assert found == {first.id: charge, second.id: None}


def test_the_category_of_the_user_does_not_take_the_charge_of_another() -> None:
    """A bill goes first with the one that the user did not put anywhere."""
    by_hand = move(500, 5, "x", code="UPDD", category_kind="expense")
    other = move(500, 6, "x", code="UPDD")
    charge = bill(4)

    found = {
        r.refund: (r.charge, r.status) for r in find_refunds([charge, by_hand, other])
    }

    assert found == {other: (charge, "returned"), by_hand: (None, None)}


def test_on_the_same_day_the_lowest_identifier() -> None:
    one, other = purchase(20, 1), purchase(20, 1)
    refund = move(20, 3, "DEVOLUCION TIENDA INVENTADA")

    assert only([other, one, refund]).charge is one

    # Also if one was booked after the refund: its value date is the same day.
    late, early = move(-20, 4, "COMPRA", value_day=1), move(-20, 1, "COMPRA")
    assert only([early, late, move(20, 3, "DEVOLUCION")]).charge is late


def test_the_order_does_not_matter() -> None:
    """Everything of a few equal amounts in one account, a hundred times shuffled."""
    movements = [
        *(purchase(20, day, shop) for day in (1, 2, 2, 9) for shop in ("UNO", "DOS")),
        *(move(-20, day, "RECIBO LUZ", category_id=BILLS) for day in (1, 2, 8)),
        *(move(20, day, "DEVOLUCION UNO") for day in (2, 3, 3, 10)),
        *(move(20, day, "DEVOLUCION DE RECIBO LUZ") for day in (3, 9)),
        *(move(20, day, "BONIFICACION") for day in (2, 9)),
    ]

    def found() -> set[tuple[Any, ...]]:
        return {
            (r.refund.id, r.charge and r.charge.id, r.status, r.reason)
            for r in find_refunds(movements)
        }

    expected = found()
    assert len(expected) == 8
    charges = [charge for _, charge, *_ in expected if charge]
    assert len(set(charges)) == len(charges) >= 6
    shuffle = random.Random(1).shuffle  # noqa: S311
    for _ in range(100):
        shuffle(movements)
        assert found() == expected
