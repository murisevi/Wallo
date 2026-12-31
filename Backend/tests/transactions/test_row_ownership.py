"""Whose is a row stored without a reference, when several payments could be it.

Without a database. In every case the answer is stored several times, because what is
not decided in one download must not be decided by chance in the next one.
"""

from __future__ import annotations

import random
import uuid
from collections.abc import Collection, Sequence
from datetime import date, timedelta
from decimal import Decimal
from itertools import permutations
from typing import Any

import pytest

from app.transactions.models import Transaction
from app.transactions.reconciliation import FINAL, read_movement
from tests.transactions.support import answer, booked, pending
from tests.transactions.test_reconciliation import (
    LATER,
    STORED_AT,
    counts,
    plan_for,
    stored,
    summary,
)

Lot = list[dict[str, Any]]


class Account:
    """The rows of an account, that change as ``store_transactions`` does it."""

    def __init__(self, *rows: Transaction, linked: Collection[uuid.UUID] = ()) -> None:
        self.rows = list(rows)
        self.linked = set(linked)
        self.now = STORED_AT

    def sync(self, lot: Lot) -> dict[str, int]:
        self.now += timedelta(hours=1)
        plan = plan_for(self.rows, lot, self.now, linked=self.linked)
        for row, changes in plan.updates:
            for name, value in {**changes, "updated_at": self.now}.items():
                setattr(row, name, value)
        for new in plan.inserts:
            row = stored(
                str(new.status),
                str(new.amount),
                str(new.date),
                new.entry_reference,
                description=new.description,
                value_date=new.value_date,
                creditor_name=new.creditor_name,
                created_at=self.now,
                updated_at=self.now,
            )
            self.rows.append(row)
        return counts(plan)

    def amounts(self) -> dict[str | None, list[int]]:
        found: dict[str | None, list[int]] = {}
        for row in self.rows:
            found.setdefault(row.entry_reference, []).append(int(row.amount))
        return found


def protected(
    kind: str, *args: Any, **fields: Any
) -> tuple[Transaction, set[uuid.UUID]]:
    """A row that the user decided about, or that something else points to."""
    row = stored(*args, reference=None, **fields)
    if kind == "category":
        row.is_manually_corrected = True
    elif kind == "no category":
        row.categorization_method = "manual"
    return row, {row.id} if kind == "link" else set()


PROTECTIONS = ["category", "no category", "link"]
WRITTEN = {"inserted", "updated"}


@pytest.mark.parametrize("kind", PROTECTIONS)
def test_the_last_one_does_not_get_a_protected_row_in_the_next_download(
    kind: str,
) -> None:
    for lot in permutations([booked("a"), booked("b")]):
        row, linked = protected(kind, "BOOK", "-18", "2026-04-02")
        account = Account(row, linked=linked)

        assert account.sync(list(lot)) == {"inserted": 1, "conflicts": 1}
        for _ in range(3):
            assert account.sync(list(lot)) == {"unchanged": 1, "conflicts": 1}
        assert row.entry_reference is None
        # Neither when the bank stops sending the other one.
        for each in lot:
            account.sync([each])
        assert row.entry_reference is None and len(account.rows) == 2


CHANGED = [pending("a"), booked("a"), pending("b"), booked("b", amount="17")]


@pytest.mark.parametrize("kind", PROTECTIONS)
def test_a_protected_pending_row_outlives_its_rivals(kind: str) -> None:
    """Until similar movements are matched, the three of them stay."""
    row, linked = protected(kind)
    account = Account(row, linked=linked)

    assert account.sync(CHANGED) == {"inserted": 1, "conflicts": 1}
    assert account.sync(CHANGED[::-1]) == {"unchanged": 1, "conflicts": 1}
    without_pending = [each for each in CHANGED if each["status"] == "BOOK"]
    # The one that was not stored has nothing in common with the row any more.
    assert account.sync(without_pending) == {"unchanged": 1, "inserted": 1}
    assert account.sync(without_pending) == {"unchanged": 2}
    assert account.sync(CHANGED) == {"unchanged": 2}
    assert account.amounts() == {None: [-20], "a": [-18], "b": [-17]}
    assert (row.status, row.entry_reference) == ("PDNG", None)


def test_a_row_that_nobody_decided_about_is_given_in_the_same_download() -> None:
    """It ends up as the bank says, whoever its owner was."""
    for lot in permutations(CHANGED):
        account = Account(stored(reference=None))

        assert account.sync(list(lot)) == {"inserted": 1, "updated": 1}
        assert account.sync(list(lot)) == {"unchanged": 2}
        assert account.sync([booked("a"), booked("b", amount="17")]) == {"unchanged": 2}
        assert account.amounts() == {"a": [-18], "b": [-17]}


@pytest.mark.parametrize("fields", [{"creditor_name": "Tienda"}, {}])
def test_what_only_the_row_says_is_not_given_to_any_of_them(
    fields: dict[str, Any],
) -> None:
    account = Account(stored("BOOK", "-18", "2026-04-02", None, creditor_name="Tienda"))
    lot = [booked("a", **fields), booked("b", creditor_name="Tienda")]

    for _ in range(2):
        found = account.sync(lot)
    assert found == ({"unchanged": 2} if fields else {"unchanged": 1, "conflicts": 1})


def test_rows_that_say_different_things_are_not_the_same() -> None:
    """Which one is confirmed would depend on chance."""
    rows = [stored(reference=None, creditor_name=name) for name in ("Uno", "Dos")]
    account = Account(*rows)

    for _ in range(2):
        assert account.sync([pending("a"), booked("a")]) == {"conflicts": 1}


def test_the_row_in_dispute_stands_for_the_one_that_will_still_be_like_it() -> None:
    """So that the other one does not end up twice when only the final ones come."""
    last = [booked("a"), answer("b", status="BOOK")]
    for lot in permutations([pending("a"), pending("b"), *last]):
        row, _ = protected("category")
        account = Account(row)

        assert account.sync(list(lot)) == {"inserted": 1, "conflicts": 1}
        assert account.sync(last) == {"unchanged": 1, "conflicts": 1}
        assert account.amounts() == {None: [-20], "a": [-18]}


def test_a_copy_in_the_same_state_is_the_stored_row() -> None:
    for lot in permutations([answer(None, status="HOLD"), pending(None)]):
        [new] = plan_for([stored(reference=None)], lot).inserts
        assert new.status == "HOLD"


# ── Every payment of the answer is a rival ───────────────────────────────────

RIVALS = {
    "without a reference": [pending(None)],
    "without a reference nor a state": [answer(None, status=None)],
    "without a state": [answer("x", status=None)],
    "with two amounts": [pending("x"), booked("x"), booked("x", amount="17")],
    "without the final amount": [pending("x"), booked("x", amount=None)],
    "with another reference": [pending("x")],
}


@pytest.mark.parametrize("rival", RIVALS)
@pytest.mark.parametrize("kind", PROTECTIONS)
def test_any_payment_that_could_be_the_row_is_a_rival(kind: str, rival: str) -> None:
    row, linked = protected(kind)
    lot = [*RIVALS[rival], pending("a"), booked("a", text="Otro comercio")]
    account = Account(row, linked=linked)

    first = account.sync(lot)
    assert "updated" not in first
    for _ in range(2):
        assert not account.sync(lot[::-1]).keys() & WRITTEN
    account.sync([pending("a")])
    account.sync([booked("a", text="Otro comercio")])
    assert row.entry_reference is None and row.amount == Decimal("-20")


@pytest.mark.parametrize("rival", ["without a reference", "with another reference"])
def test_a_booking_has_rivals_too(rival: str) -> None:
    [other] = RIVALS[rival]
    row, _ = protected("category", "BOOK")
    account = Account(row)

    lot = [other | {"status": "BOOK"}, answer("a", status="BOOK")]
    first = account.sync(lot)
    assert first["inserted"] == 1 and "updated" not in first
    assert not account.sync(lot).keys() & WRITTEN
    assert row.entry_reference is None


@pytest.mark.parametrize(
    "unknown",
    [
        booked("x", amount=None),
        booked(None, day=None),
        booked("x", currency="EURO"),
        booked("x" * 101),
    ],
)
def test_a_payment_that_cannot_be_compared_could_be_any_row(
    unknown: dict[str, Any],
) -> None:
    row, _ = protected("category", "BOOK", "-18", "2026-04-02")
    account = Account(row)

    for _ in range(2):
        found = account.sync([unknown, booked("a")])
        assert found == {"incomplete": 1, "conflicts": 1}
    assert account.sync([booked("a")]) == {"updated": 1}


def test_a_stored_payment_is_still_a_rival() -> None:
    """Also when the answer does not bring it."""
    for lot in ([booked("b")], [booked("a"), booked("b")]):
        row, _ = protected("category", "BOOK", "-18", "2026-04-02")
        account = Account(row, stored("BOOK", "-18", "2026-04-02", "a"))
        for _ in range(2):
            assert account.sync(lot)["conflicts"] == 1
        assert row.entry_reference is None and len(account.rows) == 2


# ── A protected row with only one possible owner ─────────────────────────────


@pytest.mark.parametrize("kind", PROTECTIONS)
@pytest.mark.parametrize("status", ["PDNG", "BOOK"])
def test_the_only_possible_owner_gets_the_row(kind: str, status: str) -> None:
    row, linked = protected(kind, status)
    account = Account(row, linked=linked)
    lot = [answer("a", status=status)]

    assert account.sync(lot) == {"updated": 1}
    assert account.sync(lot) == {"unchanged": 1}
    assert row.entry_reference == "a" and len(account.rows) == 1
    if status == "PDNG":
        assert account.sync([booked("a")]) == {"updated": 1}
        assert row.amount == Decimal("-18")
    assert _is_protected(row, linked)


@pytest.mark.parametrize("when", ["before", "since"])
def test_a_pending_row_may_have_had_rivals_that_changed(when: str) -> None:
    """What is stored later could have cost the same while it was pending."""
    moment = STORED_AT + timedelta(hours=1 if when == "since" else -1)
    other = stored("BOOK", "-7", reference="x", created_at=moment, updated_at=moment)
    for status, is_given in (("PDNG", when == "before"), ("BOOK", True)):
        row, _ = protected("category", status)
        account = Account(row, other)
        account.sync([answer("a", status=status)])
        assert (row.entry_reference == "a") == is_given


@pytest.mark.parametrize("has_other_orphan", [False, True])
def test_a_pending_row_and_other_payments_that_arrive_at_once(
    has_other_orphan: bool,
) -> None:
    """Another one could have been like it earlier, and be taken for the other row."""
    lot = [pending("a"), booked("x", amount="7")]
    row, _ = protected("category")
    others = [stored("BOOK", "-3", reference=None)] if has_other_orphan else []
    account = Account(row, *others)

    if not has_other_orphan:
        assert account.sync(lot) == {"inserted": 1, "updated": 1}
        assert account.sync(lot) == {"unchanged": 2}
        return
    assert account.sync(lot) == {"inserted": 1, "conflicts": 1}
    assert account.sync(lot) == {"unchanged": 1, "conflicts": 1}
    assert account.sync([pending("a")]) == {"conflicts": 1}


# ── Copies that do not say their state ───────────────────────────────────────


def test_a_copy_that_was_ruled_out_does_not_find_rows() -> None:
    other = stored(amount="-99", day="2026-04-02", reference=None)
    lot = [booked(), booked(amount="99.00") | {"status": None}]

    for order in permutations(lot):
        assert counts(plan_for([other], order)) == {"conflicts": 1}


@pytest.mark.parametrize("fields", [{}, {"value_date": "2026-04-03"}])
def test_a_copy_without_a_state_completes_the_final_one(fields: dict[str, Any]) -> None:
    lot = [booked(day=None), booked(**fields) | {"status": None}]

    for order in permutations(lot):
        plan = plan_for([], order)
        assert (counts(plan), plan.complete) == ({"inserted": 1}, True)
        [new] = plan.inserts
        assert (new.status, new.date) == ("BOOK", date(2026, 4, 2))
        assert str(new.value_date) == fields.get("value_date", "None")


def test_an_earlier_version_in_any_provisional_state_finds_its_row() -> None:
    """Those do say that they came before the final one."""
    for status in ("PDNG", "HOLD", "OTHR"):
        row = stored(status, "-99", reference=None)
        lot = [answer(status=status, amount="99.00"), booked()]
        assert counts(plan_for([row], lot)) == {"updated": 1}
        # The final one is not an earlier version of anything.
        row = stored(status, "-99", reference=None)
        lot = [answer(status="RJCT", amount="99.00"), booked()]
        assert counts(plan_for([row], lot)) == {"conflicts": 1}


# ── Sharing out ──────────────────────────────────────────────────────────────


@pytest.mark.parametrize("status", ["ACCP", "HOLD", "XPTO"])
def test_the_name_of_a_state_does_not_decide_which_row_is_left(status: str) -> None:
    rows = [stored(status, reference=None), stored("BOOK", reference=None)]
    lot = [
        answer("a", status="RJCT"),
        answer("b", status="RJCT"),
        answer(None, status=None),
    ]
    for order in permutations(lot):
        account = Account(*rows)
        assert account.sync(list(order))["inserted"] == 1
        assert len(account.rows) == 3
        assert not account.sync(list(order)).keys() & WRITTEN


@pytest.mark.parametrize("reference", [[], {}, True, 7, 1.5, b"ref"])
def test_a_reference_that_is_not_text_is_not_one(reference: object) -> None:
    """Two payments would seem the same one."""
    sent = answer(status="BOOK") | {"entry_reference": reference}

    assert read_movement(sent).entry_reference is None


# ── Any answer ───────────────────────────────────────────────────────────────


def _is_protected(row: Transaction, linked: Collection[uuid.UUID]) -> bool:
    is_manual = row.is_manually_corrected or row.categorization_method == "manual"
    return bool(is_manual) or row.id in linked


def _could_be(copy: dict[str, Any], row: Transaction) -> bool:
    """Written apart from the code: the same day, amount and text."""
    is_same = (
        copy["booking_date"] == str(row.date)
        and copy["amount"] == -row.amount
        and copy["remittance_information"] == row.description
    )
    state, status = copy["status"], row.status.strip().upper()
    if copy["entry_reference"] is None:  # The same state, or not one of the cancelled
        return is_same and (state == status or not {state, status} & {"RJCT", "CNCL"})
    return is_same and (status not in FINAL or state in (None, status))


def _fit(payments: Sequence[Lot], rows: Sequence[Transaction]) -> bool:
    """Whether there is a different row for each one."""
    if not payments:
        return True
    first, *others = payments
    return any(
        any(_could_be(copy, row) for copy in first)
        and _fit(others, [*rows[:i], *rows[i + 1 :]])
        for i, row in enumerate(rows)
    )


class Chance(random.Random):
    """Made-up accounts and answers where almost everything looks alike."""

    AMOUNTS = ("20.00", "19.00", "18.00")

    def row(self) -> Transaction:
        kind = self.choice(["free", "free", *PROTECTIONS])
        status = self.choice(["PDNG", "PDNG", "BOOK", "book ", "HOLD", "RJCT"])
        row, _ = protected(kind, status, f"-{self.choice(self.AMOUNTS)}")
        row.id = uuid.UUID(int=self.getrandbits(128))
        row.entry_reference = self.choice([None, None, None, "z", "a", "b"])
        return row

    def payment(self, reference: str | None) -> Lot:
        """Its versions, that may be split, or repeated without a state."""
        if reference is None:
            state = self.choice(["PDNG", "BOOK", "BOOK", "RJCT", None])
            return [answer(None, self.choice(self.AMOUNTS), state)]
        before = self.sample(self.AMOUNTS, self.choice([0, 1, 1, 1, 2]))
        copies = [pending(reference, amount=each) for each in before]
        if not before or self.random() < 0.8:
            final = self.choice(["BOOK", "BOOK", "BOOK", "RJCT"])
            copies.append(answer(reference, self.choice(self.AMOUNTS), final))
        if self.random() < 0.2:
            copies.append(self.choice(copies) | {"status": None})
        if self.random() < 0.05:
            copies.append(answer(reference, self.choice(self.AMOUNTS), "BOOK"))
        return copies

    def lot(self) -> Lot:
        names: list[str | None] = [*self.sample("abcd", self.randint(0, 4))]
        names += [None] * self.randint(0, 2)
        return [each for name in names for each in self.payment(name)]


def _owners(lot: Lot, rows: Sequence[Transaction], row: Transaction) -> set[str]:
    """The payments that could be the row, as far as this answer and the rows tell."""
    states = {each.entry_reference: each.status.strip() for each in rows}
    for each in lot:
        name, state = each["entry_reference"], each["status"]
        states[name] = state if state in FINAL else states.get(name) or state
    copies = [
        # Of a payment with a reference, a copy without a state is in the one known.
        each | ({} if each["status"] or name is None else {"status": states[name]})
        for each in lot
        for name in [each["entry_reference"]]
    ]
    found = {each["entry_reference"] or "" for each in copies if _could_be(each, row)}
    return found | {
        each.entry_reference
        for each in rows
        if each.entry_reference
        and (each.date, each.amount) == (row.date, row.amount)
        and each.status.strip() == row.status.strip()
    }


def check(chance: Chance) -> int:
    """Store an answer twice, in any order, and then without what was pending.

    Returns how many protected rows were given after a rival had left no trace.
    """
    rows = [chance.row() for _ in range(chance.randint(0, 4))]
    linked = {row.id for row in rows if chance.random() < 0.2}
    account = Account(*rows, linked=linked)
    lot = chance.lot()
    final = [each for each in lot if each["status"] != "PDNG"]
    guarded = {
        row.id: (row, row.amount, row.date, row.status)
        for row in rows
        if row.entry_reference is None and _is_protected(row, linked)
    }
    rivals: dict[uuid.UUID, set[str]] = {id_: set() for id_ in guarded}
    older = {row.entry_reference for row in rows}
    without_trace = 0

    for turn, sent in enumerate([lot, lot, lot, final, final, lot]):
        before = list(account.rows)
        now = {id_: _owners(sent, before, row) for id_, (row, *_) in guarded.items()}
        order = chance.sample(sent, len(sent))
        plan = plan_for(before, order, LATER, linked=linked)
        shuffled = chance.sample(before, len(before))
        assert summary(plan_for(shuffled, sent, LATER, linked=linked)) == summary(plan)
        found = account.sync(order)

        # Once stored, the same answer writes nothing.
        assert turn in (0, 3, 5) or not found.keys() & WRITTEN
        stored_now = {row.entry_reference for row in account.rows}
        for id_, (row, *data) in list(guarded.items()):
            rivals[id_] |= now[id_]
            if row.entry_reference is None:
                assert [row.amount, row.date, row.status] == data
                continue
            # It was given to the only payment that could be it, now and before. Those
            # that already had their own row when this one was stored are not it. And
            # the bank may have stopped sending another before it had one: no trace.
            assert now[id_] == {row.entry_reference}
            assert not rivals[id_] & stored_now - {row.entry_reference} - older
            without_trace += rivals[id_] != {row.entry_reference}
            del guarded[id_]

        # Every payment has its row, or shares out the ones in dispute with others.
        payments: dict[str, Lot] = {}
        for each in sent:
            if each["entry_reference"]:
                payments.setdefault(each["entry_reference"], []).append(each)
        waiting = [
            copies
            for name, copies in payments.items()
            if name not in stored_now and _is_storable(copies)
        ]
        loose = [[each] for each in sent if not each["entry_reference"]]
        loose = [each for each in loose if each[0]["status"]]
        free = [row for row in account.rows if row.entry_reference is None]
        others = [row for row in account.rows if row.entry_reference not in payments]
        assert found.get("conflicts", 0) >= len(waiting)
        assert _fit(waiting, free) and _fit([*waiting, *loose], others)
    return without_trace


def _is_storable(copies: Lot) -> bool:
    """Whether they agree on how the payment ended, or on how it is now."""
    is_final = any(each["status"] in FINAL for each in copies)
    ends = {None, *FINAL} if is_final else {None, "PDNG"}
    last = [each for each in copies if each["status"] in ends]
    known = {each["status"] for each in last} - {None}
    return len(known) == 1 and len({each["amount"] for each in last}) == 1


def test_any_answer_is_stored_once_and_moves_no_decision() -> None:
    chance = Chance(20261231)
    for _ in range(400):
        check(chance)


SAME_DAY = {"amount": "18", "day": "2026-04-02"}


@pytest.mark.parametrize("text", [None, "Kiosk"])
def test_an_earlier_text_does_not_make_two_bookings_the_same(text: str | None) -> None:
    """The bank renamed one payment when booking it. The other one is not that one."""
    lot = [
        booked("b", **SAME_DAY, text="Supermarket"),
        pending("b", **SAME_DAY, text=text),
    ]
    for each in permutations(lot):
        row = stored("BOOK", "-18", "2026-04-02", None, description=text)
        account = Account(row)

        assert account.sync(list(each)) == {"inserted": 1}
        assert account.sync(list(each)) == {"unchanged": 1}
        assert account.amounts() == {None: [-18], "b": [-18]}


@pytest.mark.parametrize("kind", PROTECTIONS)
def test_a_renamed_payment_is_not_a_rival_only_until_it_is_booked(kind: str) -> None:
    row, linked = protected(kind, "BOOK", "-18", "2026-04-02", description="Kiosk")
    account = Account(row, linked=linked)
    final = [
        booked("a", **SAME_DAY, text="Kiosk"),
        booked("b", **SAME_DAY, text="Supermarket"),
    ]

    # Its only possible owner gets it at once, not when the pending copy disappears.
    first = account.sync([*final, pending("b", **SAME_DAY, text="Kiosk")])
    assert first == {"inserted": 1, "updated": 1}
    assert row.entry_reference == "a"
    assert account.sync(final) == {"unchanged": 2}


@pytest.mark.parametrize("text", [None, "Kiosk"])
def test_a_booking_that_does_not_say_its_text_is_not_another_one(
    text: str | None,
) -> None:
    row = stored("BOOK", "-18", "2026-04-02", None, description=text)
    account = Account(row)
    lot = [
        booked("a", **SAME_DAY, text=None),
        pending("a", **SAME_DAY, text="Kiosk"),
    ]

    assert account.sync(lot) == {"updated": 1}
    assert account.sync(lot) == {"unchanged": 1}
    assert account.amounts() == {"a": [-18]}
