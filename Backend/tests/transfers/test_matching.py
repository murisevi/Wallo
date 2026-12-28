"""Rules that recognise a transfer. Every name, number and amount is made up."""

import random
import uuid
from datetime import date, timedelta
from decimal import Decimal
from itertools import count, permutations

import pytest

from app.transfers.matching import MAX_DAYS, Movement, Pair, card_use, find_pairs

ME = "Ana Perez Gomez"
_ids = count(1)


def move(
    bank: str,
    amount: str | int,
    day: int,
    description: str | None = "",
    other: str | None = None,
    *,
    value_day: int | None = None,
    currency: str = "EUR",
    holder: str | None = ME,
    code: str | None = None,
) -> Movement:
    """``other`` is the name of the other party, when the bank gives it apart."""
    start = date(2027, 1, 1)
    return Movement(
        id=uuid.UUID(int=next(_ids)),
        account_id=uuid.uuid5(uuid.NAMESPACE_OID, bank + currency),
        bank=bank,
        holder=holder,
        amount=Decimal(amount),
        currency=currency,
        date=start + timedelta(days=day),
        value_date=None if value_day is None else start + timedelta(days=value_day),
        description=description,
        counterparty=other,
        code=code,
    )


# The bank SAN only writes text, and REV gives the name of the other party.
def san_out(amount: int, day: int, to: str = ME, **kwargs: int) -> Movement:
    text = f"TRANSFERENCIA INMEDIATA A FAVOR DE {to.upper()}"
    return move("SAN", -amount, day, text, **kwargs)


def san_in(amount: int, day: int, by: str = ME, concept: str = "COSAS") -> Movement:
    text = f"TRANSFERENCIA INMEDIATA DE {by}, CONCEPTO {concept}"
    return move("SAN", amount, day, text)


def rev_out(amount: str | int, day: int, to: str = ME) -> Movement:
    return move("REV", f"-{amount}", day, f"To {to}", to)


def rev_in(amount: int, day: int, by: str = ME) -> Movement:
    return move("REV", amount, day, f"Payment from {by}", by)


def card(
    amount: int, day: int, value_day: int | None = None, bank: str = "SAN"
) -> Movement:
    text = "COMPRA REVOLUT**1111*, Dublin, TARJETA 555555******4444 , COMISION 0,00"
    return move(bank, -amount, day, text, value_day=value_day)


def top_up(amount: int, day: int, digits: str = "2222") -> Movement:
    text = f"Apple Pay top-up by *{digits}"
    return move("REV", amount, day, text, code="TOPUP")


def shop(amount: int, day: int) -> Movement:
    return move("REV", -amount, day, "Tienda Inventada", "Tienda Inventada")


def ids(pairs: list[Pair]) -> set[tuple[uuid.UUID, uuid.UUID]]:
    return {(pair.outflow.id, pair.inflow.id) for pair in pairs}


FRIEND = "Juan Lopez Ruiz"
CASES = {
    "between two banks": (1, [san_out(500, 2, value_day=0), rev_in(500, 0)]),
    "the first top-up with a card": (0, [card(80, 2, 0), top_up(80, 0)]),
    "there and back on the same day": (
        2,
        [san_out(1210, 1), rev_in(1210, 1), rev_out(1210, 1), san_in(1210, 1)],
    ),
    "two equal in a row": (
        2,
        [san_out(50, 0), rev_in(50, 0), san_out(50, 2), rev_in(50, 2)],
    ),
    "two equal card top-ups": (
        2,
        [card(50, 2, 0), top_up(50, 0), card(50, 4, 2), top_up(50, 2)],
    ),
    "the other half comes 4 days later": (1, [san_out(300, 0), rev_in(300, 4)]),
    "the other half comes 9 days later": (0, [san_out(300, 0), rev_in(300, 9)]),
    "the other half has not come yet": (0, [san_out(300, 29)]),
    "own account that is not connected": (0, [san_out(500, 0)]),
    "sent once, received in three parts": (
        0,
        [san_out(300, 0), rev_in(100, 0), rev_in(100, 1), rev_in(100, 1)],
    ),
    "with a fee": (0, [san_out(1003, 0), rev_in(1000, 1)]),
    "to another currency": (
        0,
        [
            rev_out(100, 0),
            move(
                "DAN",
                730,
                0,
                f"Transfer from Intermediario Ltd ordenante: {ME}",
                "Intermediario Ltd",
                currency="DKK",
            ),
        ],
    ),
    "in another currency": (
        1,
        [
            move("REV", -100, 0, f"To {ME}", ME, currency="DKK"),
            move("DAN", 100, 0, f"From {ME}", ME, currency="DKK"),
        ],
    ),
    "same amount from euros to kroner": (
        0,
        [rev_out(100, 0), move("DAN", 100, 0, f"From {ME}", ME, currency="DKK")],
    ),
    "same amount from kroner to euros": (
        0,
        [move("DAN", -100, 0, f"To {ME}", ME, currency="DKK"), rev_in(100, 0)],
    ),
    "my name in only one of the halves": (
        0,
        [rev_out(100, 0), move("SAN", 100, 0, "ABONO RECIBIDO")],
    ),
    "exchange inside a bank": (
        0,
        [
            move("REV", -100, 0, "To DKK"),
            move("REV", 745, 0, "To DKK", currency="DKK"),
        ],
    ),
    "to a savings product": (0, [move("REV", -2000, 0, "To Cuenta Remunerada")]),
    "rent, and a returned bill in kroner": (
        0,
        [
            rev_out("385.40", 4, "Casero Inventado"),
            move("DAN", "2870.50", 0, "Casero Inventado", currency="DKK"),
        ],
    ),
    "money from a friend and a purchase": (
        0,
        [move("SAN", 25, 0, f"BIZUM DE {FRIEND} CONCEPTO CENA"), shop(25, 1)],
    ),
    "a relative sends what the rent costs": (
        0,
        [san_in(300, 0, "LUIS PEREZ SOTO", "ANA REGALO."), rev_out(300, 1, "Casero")],
    ),
    "a relative with both surnames": (
        0,
        [san_in(300, 0, "LUIS PEREZ GOMEZ"), rev_out(300, 0)],
    ),
    "a loan that a friend returns to another bank": (
        0,
        [rev_out(40, 0, FRIEND), san_in(40, 2, FRIEND, "GRACIAS")],
    ),
    "cash and money received": (
        0,
        [
            move("SAN", -50, 0, "RETIRADA DE EFECTIVO EN CAJERO AUTOMATICO 000000"),
            rev_in(50, 1, FRIEND),
        ],
    ),
    "my name in what someone else wrote": (
        0,
        [san_in(50, 0, FRIEND, f"PARA {ME.upper()}"), rev_out(50, 0)],
    ),
    "a salary equal to what I send": (
        0,
        [san_in(1210, 0, "EMPRESA INVENTADA SL", "NOMINA"), rev_out(1210, 0)],
    ),
    "to a broker, and money of mine": (
        0,
        [san_out(500, 0, "INTERACTIVE BROKERS IRELAND"), rev_in(500, 0)],
    ),
    "a friend paid through a link": (0, [card(50, 0)]),
    "a friend paid through a link, and a top-up": (
        0,
        [card(50, 0), card(50, 0), top_up(50, 0, "9999")],
    ),
    "a friend paid through a link, and a top-up with a known card": (
        2,
        [card(80, 0), top_up(80, 0), card(50, 9), card(50, 9), top_up(50, 9)],
    ),
    "a top-up that the bank has not booked as such": (
        0,
        [
            *(card(80, 0), move("REV", 80, 0, "Apple Pay top-up by *2222")),
            *(card(50, 0), move("REV", 50, 0, "Apple Pay top-up by *2222")),
        ],
    ),
    "a charge cancelled in the same account": (
        0,
        [
            move("SAN", "-21.49", 0, "SUSCRIPCION INVENTADA"),
            move("SAN", "21.49", 0, "LIQUIDACION POR BONIFICACION"),
        ],
    ),
    "both halves in the same account": (0, [san_out(100, 0), san_in(100, 0)]),
    "around three accounts": (
        3,
        [
            san_out(100, 0),
            rev_in(100, 0),
            rev_out(100, 0),
            move("BBV", 100, 0, f"TRANSFERENCIA DE {ME.upper()}"),
            move("BBV", -100, 0, f"TRANSFERENCIA A FAVOR DE {ME.upper()}"),
            san_in(100, 0),
        ],
    ),
    "two sent and only one received": (
        1,
        [san_out(60, 0), san_out(60, 1), rev_in(60, 0)],
    ),
    "verification of a card": (0, [san_out(0, 0), rev_in(0, 0)]),
    # Accepted limit: only the account number could tell them apart.
    "a relative with exactly my full name": (1, [rev_out(200, 0), san_in(200, 1)]),
}


@pytest.mark.parametrize(("expected", "movements"), CASES.values(), ids=CASES)
def test_made_up_cases(expected: int, movements: list[Movement]) -> None:
    pairs = find_pairs(movements)

    assert len(pairs) == expected
    assert {pair.reason for pair in pairs} <= {"own_name", "card"}


# ── Whose name it is ──────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "written",
    ["PEREZ GOMEZ ANA", "Ana Pérez Gómez", "ana perez-gomez"],
)
def test_the_name_may_be_written_in_another_way(written: str) -> None:
    assert len(find_pairs([rev_out(80, 0, written), san_in(80, 0, written)])) == 1


@pytest.mark.parametrize(
    ("holder", "written"),
    [
        pytest.param("Ana Perez", "Ana Perez", id="two words are not enough"),
        pytest.param(None, ME, id="account without a name"),
        pytest.param("", ME, id="account with an empty name"),
        pytest.param("Ana Perez Perez", "Ana Lopez Perez", id="repeated surname"),
        pytest.param("Анна Иванова Петрова", "Иван Сидоров Орлов", id="other script"),
    ],
)
def test_names_that_prove_nothing(holder: str | None, written: str) -> None:
    outflow = move("REV", -80, 0, "", written, holder=holder)
    inflow = move("BBV", 80, 0, "", written, holder=holder)

    assert find_pairs([outflow, inflow]) == []


@pytest.mark.parametrize("sender", [ME, "Luis Perez Soto"])
def test_accounts_of_two_people(sender: str) -> None:
    """What I send to myself has not gone to the account of someone else."""
    mine = move("REV", -80, 0, "", ME)
    theirs = move("BBV", 80, 0, "", sender, holder="Luis Perez Soto")
    assert find_pairs([mine, theirs]) == []

    # Nor the other way round.
    theirs = move("BBV", -80, 0, "", sender, holder="Luis Perez Soto")
    mine = move("REV", 80, 0, "", ME)
    assert find_pairs([theirs, mine]) == []


def test_the_name_given_by_the_bank_wins_over_the_text() -> None:
    outflow = move("REV", -80, 0, f"To {ME}", FRIEND)

    assert find_pairs([outflow, san_in(80, 0)]) == []


@pytest.mark.parametrize("longer", ["Ana Maria Perez Gomez", "Ana Perez Gomez SL"])
def test_a_longer_name_is_someone_else(longer: str) -> None:
    """A relative or a company, even though it has every word of mine."""
    assert find_pairs([rev_out(80, 0, longer), move("BBV", 80, 0, "", longer)]) == []
    assert find_pairs([san_out(80, 0, longer), rev_in(80, 0)]) == []


@pytest.mark.parametrize(
    "text",
    [
        f"TRANSFERENCIA DE {ME} A FAVOR DE LUIS SOTO LAGO",
        f"TRANSFERENCIA DE {ME}",
        f"TRANSFERENCIA A FAVOR DE LUIS SOTO LAGO DE {ME}",
        f"RECIBO SEGUROS INVENTADOS, TITULAR {ME}",
        f"ADEUDO SEGUROS INVENTADOS TITULAR {ME}",
        f"COMISION DE MANTENIMIENTO {ME}",
        f"COMISION TRANSFERENCIA A FAVOR DE {ME}",
        ME,
    ],
)
def test_my_name_as_the_one_who_pays_proves_nothing(text: str) -> None:
    assert find_pairs([move("SAN", -80, 0, text), rev_in(80, 0)]) == []


@pytest.mark.parametrize(
    "text",
    [
        f"TRANSFERENCIA DE EVA SOL LUNA A FAVOR DE {ME}",
        f"TRANSFERENCIA A FAVOR DE {ME}",
        f"ABONO NOMINA BENEFICIARIO {ME}",
    ],
)
def test_my_name_as_the_one_who_receives_proves_nothing(text: str) -> None:
    assert find_pairs([rev_out(80, 0), move("SAN", 80, 0, text)]) == []


def test_the_name_of_a_product_is_not_a_person() -> None:
    name = "Cuenta corriente EUR"
    fee = move("SAN", -80, 0, f"Comision {name}", holder=name)
    interest = move("REV", 80, 0, f"Intereses {name}", holder=name)

    assert find_pairs([fee, interest]) == []


# ── Shared reference ──────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("out_text", "in_text", "expected"),
    [
        ("AB12345678", "Recibido ab12345678.", 1),
        ("AB1234567", "Recibido AB1234567", 0),  # Too short
        ("1234567890", "Recibido 1234567890", 0),  # Only digits
        ("MOVIMIENTO", "Recibido MOVIMIENTO", 0),  # Only letters
        ("AB12345678", "Recibido AB12345679", 0),
        ("AB12345678", None, 0),
        ("AB12345678", f"BIZUM DE {FRIEND} CONCEPTO AB12345678", 0),
        ("AB12345678", "TRANSFERENCIA CONCEPTO AB12345678", 0),
    ],
)
def test_reference(out_text: str, in_text: str | None, expected: int) -> None:
    """One half names me, and the other one does not say who it is."""
    outflow = move("SAN", -80, 0, f"TRANSFERENCIA A FAVOR DE {ME} CONCEPTO {out_text}")
    pairs = find_pairs([outflow, move("REV", 80, 0, in_text)])

    assert [pair.reason for pair in pairs] == ["reference"] * expected


@pytest.mark.parametrize(
    ("out_text", "in_text"),
    [
        ("TRF. A LUIS SOTO LAGO AB12345678", "TRF. DE EVA SOL LUNA AB12345678"),
        ("Card payment to Tienda AB12345678", "Refund from Tienda AB12345678"),
        ("RECIBO LUZ INVENTADA AB12345678", "Abono AB12345678"),
        ("Envio AB12345678", "Recibido AB12345678"),
    ],
)
def test_a_reference_without_my_name_is_not_enough(out_text: str, in_text: str) -> None:
    """A purchase and its refund share it too."""
    pairs = find_pairs([move("SAN", -80, 0, out_text), move("REV", 80, 0, in_text)])

    assert pairs == []


@pytest.mark.parametrize("bill", ["ADEUDO", "COMPRA", "PAGO", "RECIBO"])
def test_a_bill_does_not_match_by_reference(bill: str) -> None:
    outflow = move("SAN", -80, 0, f"{bill} TIENDA INVENTADA AB12345678")

    assert find_pairs([outflow, move("REV", 80, 0, "AB12345678", ME)]) == []


def test_a_reference_shared_with_someone_else_is_not_enough() -> None:
    text = "Pedido AB12345678"

    for outflow, inflow in (
        (move("REV", -80, 0, text, FRIEND), move("SAN", 80, 0, text, ME)),
        (move("SAN", -80, 0, text, ME), move("REV", 80, 0, text, FRIEND)),
    ):
        assert find_pairs([outflow, inflow]) == []


def test_a_reference_counts_before_the_name() -> None:
    text = f"TRANSFERENCIA A FAVOR DE {ME} CONCEPTO AB12345678"
    outflow = move("SAN", -80, 0, text)
    inflow = move("REV", 80, 0, "Payment AB12345678", ME)

    assert [pair.reason for pair in find_pairs([outflow, inflow])] == ["reference"]


# ── Card top-ups ──────────────────────────────────────────────────────────────


def test_a_card_is_known_from_its_second_top_up() -> None:
    first, second = [card(80, 0), top_up(80, 0)], [card(50, 9), top_up(50, 9)]

    assert find_pairs(first) == []
    pairs = find_pairs(first + second)
    assert ids(pairs) == {(o.id, i.id) for o, i in (first, second)}
    assert {pair.reason for pair in pairs} == {"card"}
    # Another card has to prove it on its own.
    assert len(find_pairs([*first, *second, card(30, 20), top_up(30, 20, "9")])) == 2
    assert len(find_pairs([*first, *second, card(3, 20), top_up(3, 20, "9999")])) == 2


def test_only_the_account_of_the_card_is_paired() -> None:
    known = [card(80, 0), top_up(80, 0), card(50, 9), top_up(50, 9)]
    elsewhere = [card(30, 20, bank="BBV"), top_up(30, 20)]

    assert len(find_pairs(known + elsewhere)) == 2


def test_a_card_that_could_be_of_two_accounts_is_not_used() -> None:
    twice = [top_up(80, 0), top_up(50, 9)]
    one, other = (
        [card(80, 0, bank=bank), card(50, 9, bank=bank)] for bank in ("SAN", "BBV")
    )
    assert find_pairs([*twice, *one, *other]) == []

    # Until it is used once more.
    pairs = find_pairs([*twice, *one, *other, card(30, 20), top_up(30, 20)])
    assert {pair.outflow.bank for pair in pairs} == {"SAN"}
    assert len(pairs) == 3


@pytest.mark.parametrize(
    ("known", "rejected", "expected"),
    [(0, 0, 0), (1, 0, 1), (2, 0, 1), (1, 1, 0), (2, 1, 1)],
)
def test_what_is_already_known_of_a_card_counts(
    known: int, rejected: int, expected: int
) -> None:
    outflow, inflow = card(80, 0), top_up(80, 0)
    use = card_use(outflow, inflow)
    assert use == ("2222", outflow.account_id)

    assert len(find_pairs([outflow, inflow], {use: known}, {use: rejected})) == expected


def test_a_rejection_never_hands_the_card_to_another_account() -> None:
    """Two accounts tie at 2 matches; rejecting one on SAN must not let BBV win."""
    top_ups = [top_up(80, 0), top_up(50, 9)]
    san = [card(80, 0, bank="SAN"), card(50, 9, bank="SAN")]
    bbv = [card(80, 0, bank="BBV"), card(50, 9, bank="BBV")]
    san_use = ("2222", san[0].account_id)

    assert find_pairs([*top_ups, *san, *bbv], rejected_uses={san_use: 1}) == []


def test_strong_proof_wins_over_card() -> None:
    """A strong proof at 4 days beats a weaker card match on the same day."""
    known_out = card(80, 0)
    by_card = top_up(80, 10)
    by_name = move("REV", 80, 14, f"Payment from {ME}", ME)
    outflow = move(
        "SAN",
        -80,
        10,
        f"COMPRA REVOLUT**1111*, TRANSFERENCIA A FAVOR DE {ME}",
        ME,
    )
    use = ("2222", known_out.account_id)

    [pair] = find_pairs([outflow, by_card, by_name], known_uses={use: 3})
    assert (pair.inflow.id, pair.reason) == (by_name.id, "own_name")


def test_a_known_card_may_tie_with_what_is_known_of_another_account() -> None:
    movements = [card(80, 0), top_up(80, 0), card(50, 9), top_up(50, 9)]
    other = uuid.uuid4()

    assert len(find_pairs(movements, {("2222", other): 1})) == 2
    assert find_pairs(movements, {("2222", other): 2}) == []


@pytest.mark.parametrize(
    ("text", "code", "expected"),
    [
        ("Apple Pay top-up by *2222", "TOPUP", 1),
        ("Google Pay Top\u2011Up by\u00a0*2222", "TOPUP", 1),
        ("Topup by *2222", "TOPUP", 1),
        ("Apple Pay top-up by *2222", "TRANSFER", 0),
        ("Apple Pay top-up by *2222", None, 0),
        ("Apple Pay top-up by *22222", "TOPUP", 0),
        ("Apple Pay top-up by *222", "TOPUP", 0),
        ("Payment from *2222", "TOPUP", 0),
        (None, "TOPUP", 0),
    ],
)
def test_text_of_a_top_up(text: str | None, code: str | None, expected: int) -> None:
    movements = [card(80, 0), move("REV", 80, 0, text, code=code)]

    assert (
        len(find_pairs(movements, {("2222", movements[0].account_id): 5})) == expected
    )


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("COMPRA REVOLUT**1111*, Dublin", 1),
        ("Compra Revolut**1111", 1),
        ("COMPRA REVOLUT**11111*, Dublin", 0),
        ("COMPRA REVOLUT**ANA*, Dublin", 0),
        ("COMPRA REVOLUT, Dublin", 0),
        ("COMPRA NOREVOLUT**1111*", 0),
    ],
)
def test_text_of_a_card_payment(text: str, expected: int) -> None:
    movements = [move("SAN", -80, 0, text), top_up(80, 0)]

    assert (
        len(find_pairs(movements, {("2222", movements[0].account_id): 5})) == expected
    )


# ── Which goes with which ─────────────────────────────────────────────────────


@pytest.mark.parametrize("days", [MAX_DAYS, MAX_DAYS + 1])
def test_days_between_the_halves(days: int) -> None:
    pairs = find_pairs([san_out(80, 0), rev_in(80, days)])

    assert len(pairs) == (days == MAX_DAYS)


@pytest.mark.parametrize(("out_value", "in_value"), [(1, None), (None, 7)])
def test_the_value_date_may_be_the_closest(
    out_value: int | None, in_value: int | None
) -> None:
    outflow = move("REV", -80, 8, "", ME, value_day=out_value)
    inflow = move("BBV", 80, 0, "", ME, value_day=in_value)

    assert len(find_pairs([outflow, inflow])) == 1


def test_as_many_pairs_as_possible_and_then_the_closest() -> None:
    first, second = san_out(80, 0), san_out(80, 5)
    early, late = rev_in(80, 4), rev_in(80, 10)

    # The closest pair is (second, early), but it would leave the other two alone.
    assert ids(find_pairs([first, second, early, late])) == {
        (first.id, early.id),
        (second.id, late.id),
    }
    # With one left over, the closest wins.
    assert ids(find_pairs([first, second, early])) == {(second.id, early.id)}


def _random_movements(rng: random.Random, size: int) -> list[Movement]:
    """Few amounts and days, so that many of them compete."""
    movements = []
    for _ in range(size):
        amount, day = rng.choice([50, 80]), rng.randint(0, 14)
        other = rng.choice([ME, ME, ME, FRIEND])
        make = rng.choice([san_out, san_in, rev_out, rev_in])
        movements.append(make(amount, day, other))
    return movements


def _gap(outflow: Movement, inflow: Movement) -> int:
    return abs((outflow.date - inflow.date).days)


def _best_by_brute_force(movements: list[Movement]) -> tuple[int, int]:
    """Most pairs and, among those, fewest days, by trying every combination."""
    mine = [
        m
        for m in movements
        if ME.upper() in f"{m.description} {m.counterparty}".upper()
    ]
    total_pairs = total_days = 0
    for amount in {abs(m.amount) for m in mine}:
        outs = [m for m in mine if m.amount == -amount]
        ins: list[Movement | None] = [m for m in mine if m.amount == amount]
        best = (0, 0)
        for order in permutations([*ins, *[None] * len(outs)], len(outs)):
            days = [
                _gap(o, i)
                for o, i in zip(outs, order, strict=True)
                if i and i.account_id != o.account_id and _gap(o, i) <= MAX_DAYS
            ]
            best = max(best, (len(days), -sum(days)))
        total_pairs, total_days = total_pairs + best[0], total_days - best[1]
    return total_pairs, total_days


@pytest.mark.parametrize("seed", range(40))
def test_the_choice_is_the_best_one(seed: int) -> None:
    movements = _random_movements(random.Random(seed), 9)  # noqa: S311

    pairs = find_pairs(movements)

    days = sum(_gap(pair.outflow, pair.inflow) for pair in pairs)
    assert (len(pairs), days) == _best_by_brute_force(movements)


@pytest.mark.parametrize("seed", range(20))
def test_properties(seed: int) -> None:
    rng = random.Random(seed)  # noqa: S311 - repeatable test data
    movements = _random_movements(rng, 120)

    pairs = find_pairs(movements)

    assert pairs
    halves = [half.id for pair in pairs for half in (pair.outflow, pair.inflow)]
    assert len(halves) == len(set(halves)), "a movement is in two transfers"
    for pair in pairs:
        assert pair.outflow.amount == -pair.inflow.amount < 0
        assert pair.outflow.account_id != pair.inflow.account_id
        assert FRIEND.upper() not in str(pair).upper()

    shuffled = rng.sample(movements, len(movements))
    assert find_pairs(shuffled) == pairs, "the order of arrival changes the result"
