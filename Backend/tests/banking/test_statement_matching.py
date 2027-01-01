from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from uuid import UUID

import pytest

from app.banking.statement import (
    Baseline,
    Doubt,
    DoubtError,
    Hidden,
    Movement,
    Pair,
    Review,
    ReviewRequired,
    Row,
    Statement,
    StatementError,
    match_statement,
)

OLD = date(2032, 4, 17)
RECENT = date(2032, 12, 12)
MEASURED = datetime(2032, 12, 20, tzinfo=timezone.utc)
ACTIVE, FIRST, SECOND = (UUID(int=i) for i in range(1, 4))
DAY = timedelta(days=1)


def row(number=1, text="Café Azul", amount="-7", day=OLD):
    return Row(number, day, day + DAY, text, Decimal(amount), Decimal(100 - number))


def payment(number=1, **fields):
    return replace(
        Movement(
            id=UUID(int=number),
            account_id=FIRST,
            currency="EUR",
            date=OLD,
            amount=Decimal("-7"),
            description="CAFE-az ul!",
            status="BOOK",
            created_at=MEASURED - DAY,
        ),
        **fields,
    )


ORIGINAL = payment(100, account_id=ACTIVE, date=RECENT, created_at=MEASURED)
VISIBLE = row(100, day=RECENT)
LATER = replace(ORIGINAL, id=UUID(int=101), created_at=MEASURED + DAY)
BASE = Baseline(
    active_account_id=ACTIVE,
    hidden_account_ids=frozenset({FIRST, SECOND}),
    measured_at=MEASURED,
    visible_from=RECENT,
    original_ids=frozenset({ORIGINAL.id}),
    originals=1,
    booked=0,
    pending=0,
    created=0,
    other_text=0,
)


def match(
    rows=(),
    movements=(),
    *,
    recent=(VISIBLE,),
    active=(ORIGINAL,),
    reviewed=0,
    **changes,
):
    statement = Statement("EUR", (*rows, *recent), Decimal(0), Decimal(0))
    return match_statement(
        statement, (*movements, *active), replace(BASE, **changes), reviewed=reviewed
    )


def test_unique_booked_can_have_different_description():
    m = payment(description="Texto del banco")
    result = match([row()], [m], booked=1)
    assert result.recover == (Pair(row(), m),)
    assert result.recover[0].different_text
    assert result.originals == (Pair(VISIBLE, ORIGINAL),)
    assert not result.originals[0].different_text
    assert result.create == result.hidden == result.later == ()


@pytest.mark.parametrize("reference", [None, "ref"])
def test_pending_needs_same_text_even_with_reference(reference):
    m = payment(status="PDNG", entry_reference=reference)
    assert match([row()], [m], pending=1).recover == (Pair(row(), m),)
    for wrong in ("Café Azul 2", "Café", None):
        with pytest.raises(StatementError, match=r"inequívoca|concepto"):
            match([row()], [replace(m, description=wrong)], pending=1)


def test_different_payments_same_day_and_amount_keep_their_own_decisions():
    corrected = payment(is_manually_corrected=True, category_id=UUID(int=8))
    other = payment(2, description="Libro")
    rows = [row(1, "Libro"), row(2)]
    result = match(rows, [corrected, other], booked=2)
    assert set(result.recover) == {Pair(rows[1], corrected), Pair(rows[0], other)}
    with pytest.raises(StatementError, match="inequívoca"):
        match([row(), row(2)], [corrected, other], booked=2)


@pytest.mark.parametrize("reference", [None, "reused"])
def test_same_connection_does_not_collapse_identical_payments(reference):
    left, right = (payment(i, entry_reference=reference) for i in (1, 2))
    result = match([row(), row(2)], [right, left], booked=2)
    assert result.recover == (Pair(row(), left), Pair(row(2), right))
    with pytest.raises(StatementError, match="inequívoca"):
        match([row()], [left, right], booked=1)


def test_booked_first_pending_only_kept_hidden_if_it_is_a_copy():
    pending = payment(status="HOLD")
    booked = payment(2)
    result = match([row()], [pending, booked], booked=1)
    assert result.recover == (Pair(row(), booked),)
    assert result.hidden == (Hidden(pending, "pending_copy", booked),)
    both = match([row(), row(2)], [pending, booked], booked=1, pending=1)
    assert both.recover == (Pair(row(), booked), Pair(row(2), pending))


def test_pending_with_another_text_stays_hidden_when_every_row_is_booked():
    pending = payment(status="PDNG", description="Otra", entry_reference=" ")
    booked = payment(2)
    result = match([row()], [pending, booked], booked=1, other_text=1)
    assert result.recover == (Pair(row(), booked),)
    assert result.hidden == (Hidden(pending, "other_text", booked),)

    book = payment(3, description="Libro")
    rows = [row(), row(2, "Libro")]
    result = match(rows, [pending, booked, book], booked=2, other_text=1)
    assert result.hidden == (Hidden(pending, "other_text"),)
    # There is a row left, and it could be its own.
    with pytest.raises(DoubtError, match="inequívoca"):
        match(rows, [pending, booked], booked=1, created=1, other_text=1)

    for fields in ({"entry_reference": "bank"}, {"is_manually_corrected": True}):
        with pytest.raises(DoubtError, match="inequívoca") as error:
            match([row()], [replace(pending, **fields), booked], booked=1, other_text=1)
        assert error.value.doubts[0].rows == (1,)


@pytest.mark.parametrize("expected", [0, 2])
def test_pending_with_another_text_must_be_as_many_as_measured(expected):
    pending = payment(status="PDNG", description="Otra")
    with pytest.raises(StatementError, match="otro texto") as error:
        match([row()], [pending, payment(2)], booked=1, other_text=expected)
    assert error.value.code == "baseline"
    assert error.value.doubts == (Doubt(movements=(pending,)),)


@pytest.mark.parametrize("cut, full", [("CAFE", None), (None, "Café Azul Centro")])
def test_booked_with_cut_text_keeps_its_row_next_to_its_pending_copy(cut, full):
    source = row(text=full or "Café Azul")
    booked = payment(2, description=cut or "CAFE AZUL")
    pending = payment(status="PDNG", description=source.description)
    result = match([source], [pending, booked], booked=1, other_text=1)
    assert result.recover == (Pair(source, booked),)
    assert result.recover[0].different_text
    assert result.hidden == (Hidden(pending, "other_text", booked),)
    twin = replace(pending, description=booked.description)
    result = match([source], [twin, booked], booked=1)
    assert result.hidden == (Hidden(twin, "pending_copy", booked),)


@pytest.mark.parametrize("text", ["Libro", "Azul", None])
def test_row_with_the_text_of_the_pending_is_not_given_to_another_booked(text):
    pending = payment(status="PDNG")
    booked = payment(2, description=text)
    with pytest.raises(DoubtError, match=r"inequívoca|concepto"):
        match([row()], [pending, booked], booked=1, other_text=1)


def test_pending_copy_of_two_identical_booked_payments():
    pending = payment(status="PDNG")
    booked = [payment(2), payment(3)]
    rows = [row(), row(2)]
    result = match(rows, [pending, *booked], booked=2)
    assert result.hidden == (Hidden(pending, "pending_copy"),)
    with pytest.raises(DoubtError, match="inequívoca"):
        match(rows, [replace(pending, entry_reference="bank"), *booked], booked=2)


@pytest.mark.parametrize(
    "fields", [{}, {"account_id": SECOND, "entry_reference": "bank"}]
)
def test_manual_correction_of_a_pending_copy_is_never_lost(fields):
    pending = payment(
        status="PDNG",
        entry_reference=fields.get("entry_reference"),
        is_manually_corrected=True,
        category_id=UUID(int=77),
    )
    booked = payment(2, category_id=UUID(int=78), **fields)
    corrected = replace(booked, is_manually_corrected=True)
    # The same category without a manual decision could still change later.
    same = replace(booked, category_id=pending.category_id)
    for kept in (booked, corrected, same):
        with pytest.raises(StatementError, match="corrección"):
            match([row()], [pending, kept], booked=1)
    agreed = replace(corrected, category_id=pending.category_id)
    result = match([row()], [pending, agreed], booked=1)
    assert result.hidden == (Hidden(pending, "pending_copy", agreed),)
    uncorrected = replace(pending, is_manually_corrected=False)
    assert match([row()], [uncorrected, corrected], booked=1).recover == (
        Pair(row(), corrected),
    )


@pytest.mark.parametrize("status", ["BOOK", "PDNG"])
def test_missing_hidden_payment_stops(status):
    for other_text in (0, 1):
        with pytest.raises(StatementError, match="inequívoca"):
            match(movements=[payment(status=status)], other_text=other_text)


def test_identical_pending_payments_with_a_row_each_are_all_recovered():
    pending = [payment(i, status="PDNG", entry_reference=str(i)) for i in (1, 2)]
    result = match([row(), row(2)], pending, pending=2)
    assert result.recover == (Pair(row(), pending[0]), Pair(row(2), pending[1]))
    assert not result.hidden


def test_ambiguous_pending_references_never_assigned_by_order():
    with pytest.raises(StatementError, match="distinguen"):
        match(
            [row()],
            [payment(i, status="PDNG", entry_reference=str(i)) for i in (1, 2)],
            pending=1,
        )


@pytest.mark.parametrize("status", ["RJCT", " cncl "])
def test_cancelled_never_recovered(status):
    m = payment(status=status)
    result = match([row()], [m], created=1)
    assert result.hidden == (Hidden(m, "cancelled"),)
    assert result.create == (row(),)
    assert not result.recover


@pytest.mark.parametrize(
    "extra",
    [
        row(2, day=OLD + 5 * DAY, text="Otro"),
        row(2, day=OLD - DAY),
        row(2, amount="-9"),
        row(2, text="Café Azul Sucursal", amount="-10"),
        row(2, text="Café Sur", amount="-11"),
    ],
)
def test_free_row_near_an_unexplained_movement_stops(extra):
    booked = payment()
    copy = payment(2, status="PDNG")
    with pytest.raises(DoubtError, match="libre") as error:
        match([row(), extra], [booked, copy], booked=1, created=1)
    assert error.value.doubts == (Doubt((2,), (copy,)),)
    # Without the copy, the only movement has its own row and explains nothing else.
    result = match([row(), extra], [booked], booked=1, created=1)
    assert result.create == (extra,)

    # The movement keeps a row with another text, so its own could be the free one.
    pair = row(text="Libreria Sol")
    with pytest.raises(DoubtError, match="libre") as error:
        match([pair, extra], [booked], booked=1, created=1)
    assert error.value.doubts == (Doubt((2,), (booked,)),)


@pytest.mark.parametrize(
    "stored, free",
    [
        (row(1, "Bizum a Ana", "-10"), row(2, "Bizum a Luis", "-25")),
        (row(1, "Bus", "-2"), row(2, "Bus", "-2", OLD + 3 * DAY)),
        (row(1, "Panaderia", "-10"), row(2, "Libreria", "-10", OLD + 4 * DAY)),
        (row(1, "Transferencia", "-90"), row(2, "Comision transferencia", "-3")),
        (row(1, "Hotel Mar", "-50"), row(2, "Devolucion Hotel Mar", "50")),
        (row(1), row(2)),
    ],
    ids=["bizum", "ticket", "round amount", "fee", "refund", "identical"],
)
@pytest.mark.parametrize("status", ["BOOK", "PDNG"])
def test_free_row_near_an_explained_movement_is_another_payment(stored, free, status):
    m = payment(
        date=stored.date,
        amount=stored.amount,
        description=stored.description,
        status=status,
        entry_reference="bank",
    )
    twin = replace(m, id=UUID(int=2), account_id=SECOND)
    count = {"booked": 1} if m.booked else {"pending": 1}
    result = match([stored, free], [m, twin], created=1, **count)
    assert result.recover == (Pair(stored, m),)
    assert result.create == (free,)
    assert result.hidden == (Hidden(twin, "connection_copy", m),)


@pytest.mark.parametrize("ids", [(11, 12), (12, 11)])
@pytest.mark.parametrize("status", ["BOOK", "PDNG"])
def test_free_row_is_compared_with_the_copy_of_each_connection(status, ids):
    """Only one of them separates the words, and the identifiers choose which stays."""
    spaced, joined = (
        payment(
            number,
            account_id=account,
            description=text,
            status=status,
            entry_reference="R",
        )
        for number, account, text in zip(
            ids, (FIRST, SECOND), ("Cafe Azul", "CafeAzul"), strict=True
        )
    )
    near = row(2, "Cafe Verde", "-8")
    if status == "PDNG":
        # Both are copies of a booked payment that has its row.
        rows, movements = (
            [row(1, "Cafe Azul"), near],
            [payment(1, description="Cafe Azul")],
        )
    else:
        # The booked payment takes the only row, which has another text.
        rows, movements = [row(1, "Libreria"), near], []
    movements += [spaced, joined]
    with pytest.raises(DoubtError, match="fila libre") as error:
        match(rows, movements, booked=1, created=1)
    assert error.value.doubts == (Doubt((2,), (spaced,)),)
    # Without anything like them, the other payment is created.
    other = [rows[0], row(2, "Zapatos", "-8")]
    assert match(other, movements, booked=1, created=1).create == (other[1],)


def test_doubts_name_every_row_only_in_the_private_details():
    m = payment()
    rows = [
        row(1, "Libreria"),
        row(2, day=OLD + DAY),
        row(3, day=OLD + 9 * DAY),
        row(4, "Café", "-5"),
    ]
    with pytest.raises(DoubtError, match="libre") as error:
        match(rows, [m], booked=1, created=3)
    assert error.value.code == "doubt"
    assert error.value.doubts == (Doubt((4,), (m,)), Doubt((2,), (m,)))
    assert str(error.value) == "Una fila libre podría duplicar un oculto."

    other = payment(2, description="Libro")
    with pytest.raises(DoubtError, match="inequívoca") as error:
        match([row(), row(2)], [m, other], booked=2)
    assert error.value.doubts == (Doubt((1, 2), (m, other)),)
    with pytest.raises(DoubtError, match="Sobran") as error:
        match(recent=[VISIBLE, row(7, day=RECENT)])
    assert error.value.doubts == (Doubt((7,)),)


def test_free_rows_outside_collision_window_and_signed_amounts():
    extras = [row(2, day=OLD + 6 * DAY), row(3, text="Regalo", amount="7")]
    result = match([row(), *extras], [payment()], booked=1, created=2)
    assert set(result.create) == set(extras)
    with pytest.raises(StatementError, match="inequívoca"):
        match([row(amount="7")], [payment()], booked=1)


def test_connection_copy_prefers_manual_including_manual_gap():
    uncorrected = payment(entry_reference="bank", category_id=UUID(int=7))
    manual = payment(
        2, account_id=SECOND, entry_reference="bank", is_manually_corrected=True
    )
    for order in ([uncorrected, manual], [manual, uncorrected]):
        result = match([row()], order, booked=1)
        assert result.recover == (Pair(row(), manual),)
        assert result.hidden == (Hidden(uncorrected, "connection_copy", manual),)
        assert not result.hidden[0].category_conflict


def test_newest_manual_correction_wins_and_conflict_is_reported():
    a = payment(
        1,
        entry_reference="bank",
        is_manually_corrected=True,
        corrected_at=MEASURED,
        category_id=UUID(int=8),
    )
    b = replace(
        a,
        id=UUID(int=2),
        account_id=SECOND,
        category_id=None,
        corrected_at=MEASURED + DAY,
    )
    result = match([row()], [a, b], booked=1)
    assert result.recover == (Pair(row(), b),)
    assert result.hidden[0].category_conflict
    for when in (None, MEASURED):
        with pytest.raises(StatementError, match="corrección"):
            match([row()], [a, replace(b, corrected_at=when)], booked=1)


def test_no_cross_connection_guess_without_reference_or_with_ambiguous_reuse():
    a = payment()
    b = payment(2, account_id=SECOND)
    assert len(match([row(), row(2)], [a, b], booked=2).recover) == 2
    with pytest.raises(StatementError, match="ambigua"):
        match(
            [row(), row(2)],
            [replace(m, entry_reference="ref") for m in (a, b, payment(3))],
            booked=2,
        )


def test_distinct_by_text_or_booking_state_despite_same_reference():
    a = payment(entry_reference="ref")
    b = payment(2, entry_reference="ref", account_id=SECOND, description="Libro")
    c = payment(3, entry_reference="ref", account_id=SECOND, status="PDNG")
    result = match([row(), row(2, "Libro"), row(3)], [a, b, c], booked=2, pending=1)
    assert set(result.recover) == {
        Pair(row(), a),
        Pair(row(2, "Libro"), b),
        Pair(row(3), c),
    }


def test_original_ids_checked_before_later_arrivals_even_if_count_is_unchanged():
    replacement = replace(ORIGINAL, id=UUID(int=500))
    for active in (
        [replacement],
        [LATER],
        [replacement, LATER],
        [ORIGINAL, replacement],
        [],
    ):
        with pytest.raises(StatementError, match="originales"):
            match(active=active, reviewed=1)


def test_original_cannot_be_substituted_by_identical_later_charge():
    with pytest.raises(StatementError, match="inequívoca"):
        match(active=[replace(ORIGINAL, amount=Decimal("-8")), LATER], reviewed=1)


@pytest.mark.parametrize(
    "fields, reason",
    [
        ({"description": "Otro texto"}, "inequívoca"),
        ({"description": "Café"}, "inequívoca"),
        ({"description": None}, "concepto"),
        ({"status": "RJCT"}, "originales"),
    ],
)
def test_original_needs_the_text_of_its_row_and_not_be_cancelled(fields, reason):
    with pytest.raises(StatementError, match=reason):
        match(active=[replace(ORIGINAL, **fields)])


def test_visible_pending_is_never_taken_for_a_copy():
    pending = replace(ORIGINAL, id=UUID(int=800), status="PDNG")
    ids = frozenset({ORIGINAL.id, pending.id})
    for other_text, text in ((0, pending.description), (1, "Otro texto")):
        with pytest.raises(DoubtError, match="inequívoca"):
            match(
                active=[ORIGINAL, replace(pending, description=text)],
                originals=2,
                original_ids=ids,
                other_text=other_text,
            )


def test_every_original_must_have_a_distinct_row_and_no_visible_row_can_be_created():
    other = replace(ORIGINAL, id=UUID(int=800))
    with pytest.raises(StatementError, match="inequívoca"):
        match(
            active=[ORIGINAL, other], originals=2, original_ids={ORIGINAL.id, other.id}
        )
    with pytest.raises(StatementError, match="Sobran"):
        match(recent=[VISIBLE, row(2, day=RECENT)], created=1)


def test_new_december_charge_stays_separate():
    new = replace(LATER, date=RECENT + 6 * DAY)
    result = match(active=[new, ORIGINAL])
    assert result.later == (new,)
    assert result.originals == (Pair(VISIBLE, ORIGINAL),)
    assert not result.create and not result.review


@pytest.mark.parametrize(
    "late",
    [
        LATER,
        replace(LATER, date=RECENT + 5 * DAY, description="Otro"),
        replace(LATER, amount=Decimal("-8"), description="café azul"),
    ],
)
def test_late_possible_copy_or_substitution_requires_exact_review(late):
    for reviewed in (0, 2):
        with pytest.raises(ReviewRequired) as error:
            match(active=[ORIGINAL, late], reviewed=reviewed)
        assert error.value.review == (Review(late, (ORIGINAL,)),)
        assert late.description not in str(error.value)
    result = match(active=[ORIGINAL, late], reviewed=1)
    assert result.review == (Review(late, (ORIGINAL,)),)
    assert result.later == (late,)


@pytest.mark.parametrize("gap, found", [(1, True), (5, True), (6, False)])
@pytest.mark.parametrize("recovered", [True, False])
def test_late_arrival_is_checked_against_recovered_and_created(recovered, gap, found):
    old = row(day=RECENT - DAY, amount="-50")
    late = replace(
        LATER, amount=old.amount, date=old.date + gap * DAY, description="Hotel"
    )
    hidden = [payment(date=old.date, amount=old.amount)] if recovered else []
    counts = {"booked": 1} if recovered else {"created": 1}
    if found:
        with pytest.raises(ReviewRequired) as error:
            match([old], hidden, active=[ORIGINAL, late], **counts)
        assert error.value.review == (Review(late, (old,)),)
    result = match(
        [old], hidden, active=[ORIGINAL, late], reviewed=int(found), **counts
    )
    assert result.later == (late,)


def test_review_is_the_last_reason_to_stop():
    with pytest.raises(StatementError, match="recuentos"):
        match([row()], active=[ORIGINAL, LATER])


def test_later_arrivals_are_checked_against_one_another_and_counted_once_each():
    other = replace(LATER, id=UUID(int=102))
    with pytest.raises(ReviewRequired) as error:
        match(active=[ORIGINAL, LATER, other], reviewed=1)
    assert len(error.value.review) == 2
    result = match(active=[other, ORIGINAL, LATER], reviewed=2)
    assert result.review == (
        Review(LATER, (ORIGINAL, other)),
        Review(other, (ORIGINAL, LATER)),
    )


@pytest.mark.parametrize(
    "field", ["originals", "booked", "pending", "created", "other_text"]
)
def test_every_expected_count_is_checked(field):
    with pytest.raises(StatementError, match=r"originales|recuentos|otro texto"):
        match(**{field: 2})


@pytest.mark.parametrize(
    "m",
    [
        payment(currency="GBP"),
        payment(account_id=UUID(int=55)),
        payment(created_at=MEASURED.replace(tzinfo=None)),
        payment(status=""),
    ],
)
def test_scope_and_private_errors(m):
    with pytest.raises(StatementError, match="ámbito") as error:
        match([row()], [m], booked=1)
    assert m.description not in str(error.value)
    assert str(m.id) not in str(error.value)


def test_repeated_id_or_row_number_and_unexpected_period_stop():
    with pytest.raises(StatementError, match="identificadores"):
        match([row(), row(2)], [payment(), payment()], booked=2)
    with pytest.raises(StatementError, match="identificadores"):
        match([row(), row(1, "Otro")], created=2)
    with pytest.raises(StatementError, match="periodo"):
        match(active=[ORIGINAL, replace(LATER, date=OLD)])
