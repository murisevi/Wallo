"""The decisions, without a database. The table is the one of the plan, row by row."""

from __future__ import annotations

import random
import uuid
from collections.abc import Collection, Sequence
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from itertools import permutations
from typing import Any

import pytest

from app.transactions.models import Transaction
from app.transactions.reconciliation import (
    Plan,
    Stored,
    make_plan,
    prepare,
    read_movement,
)
from tests.transactions.support import SHOP, answer, booked, pending

STORED_AT = datetime(2026, 4, 1, 12, tzinfo=timezone.utc)
LATER = STORED_AT + timedelta(hours=1)
EARLIER = STORED_AT - timedelta(hours=1)


def stored(
    status: str = "PDNG",
    amount: str = "-20.00",
    day: str = "2026-03-30",
    reference: str | None = "ref-1",
    **fields: Any,
) -> Transaction:
    values: dict[str, Any] = {
        "id": uuid.uuid4(),
        "entry_reference": reference,
        "status": status,
        "amount": Decimal(amount),
        "currency": "EUR",
        "credit_debit_indicator": "CRDT" if Decimal(amount) > 0 else "DBIT",
        "date": date.fromisoformat(day),
        "description": SHOP,
        "bank_transaction_code": "CARD_PAYMENT",
        "created_at": STORED_AT,
        "updated_at": STORED_AT,
        **fields,
    }
    return Transaction(**values)


def plan_for(
    rows: Sequence[Transaction],
    lot: Sequence[dict[str, Any]],
    downloaded_at: datetime | None = None,
    linked: Collection[uuid.UUID] = (),
) -> Plan:
    by_reference: dict[str, list[Transaction]] = {}
    sent = {each["entry_reference"] for each in lot if each["entry_reference"]}
    for row in rows:
        if row.entry_reference in sent and row.entry_reference:
            by_reference.setdefault(row.entry_reference, []).append(row)
    incoming = prepare(map(read_movement, lot), "EUR")
    latest = sorted(((row.updated_at, row.id) for row in rows), reverse=True)[:2]
    return make_plan(
        incoming,
        Stored(
            by_reference,
            rows,
            linked,
            [(id_, moment) for moment, id_ in latest],
            sum(row.entry_reference is None for row in rows),
        ),
        downloaded_at,
    )


def summary(plan: Plan) -> tuple[Any, ...]:
    """What the plan does, to compare two of them."""
    return (
        sorted(map(repr, plan.inserts)),
        sorted((str(row.id), sorted(new.items())) for row, new in plan.updates),
        (plan.unchanged, plan.incomplete, plan.conflicts, plan.complete),
    )


def counts(plan: Plan) -> dict[str, int]:
    found = {
        "inserted": len(plan.inserts),
        "updated": len(plan.updates),
        "unchanged": plan.unchanged,
        "incomplete": plan.incomplete,
        "conflicts": plan.conflicts,
    }
    return {name: count for name, count in found.items() if count}


# ── One stored row, one version ──────────────────────────────────────────────

KEEP = "unchanged"
UPDATE = "updated"
CONFLICT = "conflicts"
INCOMPLETE = "incomplete"


@pytest.mark.parametrize(
    ("row", "version", "outcome", "complete"),
    [
        (stored(), booked(), UPDATE, True),
        (stored(), pending(), KEEP, True),
        (stored(), answer(status="RJCT"), UPDATE, True),
        (stored(), answer(status="CNCL", amount=None, day=None), UPDATE, True),
        (stored(), answer(status="rjct ", indicator=None), UPDATE, True),
        # The state that Wallo does not know is not a confirmation, nor final.
        (stored("HOLD"), booked(), UPDATE, True),
        (stored("ZZZZ"), booked(), UPDATE, True),
        # Late
        (stored("BOOK", "-18.00"), pending(), KEEP, True),
        (stored("RJCT"), pending(amount="19.00"), KEEP, True),
        (stored("CNCL"), answer(status="HOLD"), KEEP, True),
        (stored("BOOK", "-18.00"), pending(amount=None, day=None), KEEP, True),
        # The same version, also if its text differs or it does not say something.
        (stored("BOOK", "-18.00", "2026-04-02"), booked(), KEEP, True),
        (stored("BOOK", "-18.00", "2026-04-02"), booked(text="Otro"), KEEP, True),
        (stored("BOOK", "-18.00", "2026-04-02"), booked(currency=None), KEEP, True),
        (stored("RJCT"), answer(status="RJCT", amount=None, day=None), KEEP, True),
        # Two final versions that do not agree
        (stored("BOOK", "-18.00", "2026-04-02"), booked(amount="17"), CONFLICT, True),
        (stored("BOOK", "-18.00", "2026-04-01"), booked(), CONFLICT, True),
        (stored("BOOK"), answer(status="CNCL"), CONFLICT, True),
        (stored("BOOK"), answer(status="RJCT", amount=None), CONFLICT, True),
        (stored("RJCT"), answer(status="BOOK"), CONFLICT, True),
        (stored("RJCT"), answer(status="CNCL"), CONFLICT, True),
        # Neither the currency nor the direction change.
        (stored(), booked(currency="DKK"), CONFLICT, True),
        (stored(), booked(indicator="CRDT"), CONFLICT, True),
        (stored("BOOK"), pending(currency="DKK"), CONFLICT, True),
        # What is missing may come another time...
        (stored(), booked(amount=None), INCOMPLETE, False),
        (stored(), booked(day=None), INCOMPLETE, False),
        (stored(), booked(indicator=None), INCOMPLETE, False),
        (stored(), answer(status=None), INCOMPLETE, False),
        (stored(), answer(status="NOT A STATUS"), INCOMPLETE, False),
        # ... but there is nothing to wait for if the movement is already final.
        (stored("BOOK"), answer(status="BOOK", amount=None), INCOMPLETE, True),
        (stored("BOOK"), answer(status=None), INCOMPLETE, True),
    ],
)
def test_each_version_against_a_stored_row(
    row: Transaction, version: dict[str, Any], outcome: str, complete: bool
) -> None:
    plan = plan_for([row], [version])

    assert counts(plan) == {outcome: 1}
    assert plan.complete is complete


@pytest.mark.parametrize(
    ("version", "changes"),
    [
        (
            booked(value_date="2026-04-03", creditor_name="Tienda"),
            {
                "status": "BOOK",
                "amount": Decimal("-18.00"),
                "date": date(2026, 4, 2),
                "value_date": date(2026, 4, 3),
                "creditor_name": "Tienda",
            },
        ),
        # What it does not say stays as it was.
        (
            booked(text=None, bank_transaction_code=" ", currency=None),
            {"status": "BOOK", "amount": Decimal("-18.00"), "date": date(2026, 4, 2)},
        ),
        (answer(status="CNCL", amount=None, day=None, text=None), {"status": "CNCL"}),
        (
            answer(status="RJCT", amount="0.00"),
            {"status": "RJCT", "amount": Decimal("0.00")},
        ),
        # Without a direction, the amount could be of either sign: the old one stays.
        (answer(status="RJCT", amount="5", indicator=None), {"status": "RJCT"}),
    ],
)
def test_only_what_changed_is_written(
    version: dict[str, Any], changes: dict[str, Any]
) -> None:
    row = stored()

    assert plan_for([row], [version]).updates == [(row, changes)]


@pytest.mark.parametrize(
    ("downloaded_at", "changes"),
    [
        (LATER, [{"amount": Decimal("-21.00")}]),
        (STORED_AT, [{"amount": Decimal("-21.00")}]),
        # It may be older than what is stored, so nobody knows which one is right.
        (EARLIER, []),
        (None, []),
    ],
)
def test_a_provisional_version_needs_to_be_newer(
    downloaded_at: datetime | None, changes: list[dict[str, Any]]
) -> None:
    lot = [pending(amount="21.00")]

    plan = plan_for([stored()], lot, downloaded_at)

    assert [new for _, new in plan.updates] == changes
    assert plan.unchanged == (not changes)
    # A confirmation does not: there is nothing after it.
    assert len(plan_for([stored()], [booked()], downloaded_at).updates) == 1


# ── Reading ──────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "missing",
    [
        {"status": None},
        {"status": "  "},
        {"indicator": None},
        {"indicator": "DEBIT"},
        {"day": None},
        {"day": "2026-02-30"},
        {"amount": None},
        {"amount": "NaN"},
        {"amount": "Infinity"},
    ],
)
@pytest.mark.parametrize("reference", ["ref-1", None])
def test_what_is_missing_is_not_made_up(
    missing: dict[str, Any], reference: str | None
) -> None:
    """Neither a confirmation, nor an income, nor a movement of today."""
    fields = {"status": "BOOK", **missing}
    plan = plan_for([], [answer(reference, **fields), booked("ref-2")])

    assert counts(plan) == {"inserted": 1, "incomplete": 1}
    assert not plan.complete


def test_the_answer_is_read_as_the_columns_store_it() -> None:
    movement = read_movement(
        answer(
            "  ref-1 ",
            "-12.965",
            " book",
            None,
            indicator="dbit",
            transaction_date="2026-03-04T23:30:00+01:00",
            value_date="2026-03-05",
            currency="eur",
            creditor_name=" ",
            remittance_information=["Kiosk", None, "Inventado"],
        )
    )

    assert movement.entry_reference == "ref-1"
    assert movement.amount == Decimal("-12.97")
    assert (movement.status, movement.currency) == ("BOOK", "EUR")
    assert movement.credit_debit_indicator == "DBIT"
    assert movement.date == date(2026, 3, 4)
    assert movement.creditor_name is None
    assert movement.description == "Kiosk Inventado"


# ── The whole answer ─────────────────────────────────────────────────────────

LOTS = {
    "pending and booked": (
        [pending(creditor_name="Tienda"), booked(), booked(text=None)],
        {"inserted": 1},
    ),
    "two amounts": ([booked(), booked(amount="17.00"), pending()], {"conflicts": 1}),
    "booked and cancelled": ([booked(), answer(status="CNCL")], {"conflicts": 1}),
    "two currencies": ([pending(currency="DKK"), booked()], {"conflicts": 1}),
    "two directions": ([pending(indicator="CRDT"), booked()], {"conflicts": 1}),
    "two pending amounts": ([pending(), pending(amount="19.00")], {"conflicts": 1}),
    # Any of them may be the previous one.
    "two pending amounts and the final one": (
        [pending(), pending(amount="19.00"), booked()],
        {"inserted": 1},
    ),
    "cancelled without an amount": (
        [pending(), answer(status="CNCL", amount=None, day=None, indicator=None)],
        {"inserted": 1},
    ),
    "complete between them": (
        [booked(day=None), booked(amount=None)],
        {"inserted": 1},
    ),
    "a conflict next to others": (
        [booked(), booked(amount="17.00"), booked("ref-2"), booked(None)],
        {"inserted": 2, "conflicts": 1},
    ),
}


@pytest.mark.parametrize("name", LOTS)
def test_the_order_of_the_answer_does_not_matter(name: str) -> None:
    lot, expected = LOTS[name]
    plans = [plan_for([], each) for each in permutations(lot)]

    assert counts(plans[0]) == expected
    assert plans[0].complete
    assert len({str(summary(plan)) for plan in plans}) == 1


def test_a_cancelled_movement_keeps_the_amount_of_its_pending_version() -> None:
    lot, _ = LOTS["cancelled without an amount"]

    [new] = plan_for([], lot).inserts

    assert (new.status, new.amount, new.date) == (
        "CNCL",
        Decimal("-20.00"),
        date(2026, 3, 30),
    )


def test_repeated_references_are_not_touched_nor_added() -> None:
    rows = [stored(), stored("BOOK", "-18.00")]
    other = stored(reference="ref-2")

    plan = plan_for([*rows, other], [booked(), booked("ref-2")])

    assert counts(plan) == {"updated": 1, "conflicts": 1}
    assert plan.updates[0][0] is other
    assert plan.complete


# ── Rows stored without a reference ──────────────────────────────────────────


@pytest.mark.parametrize("reverse", [False, True])
def test_a_late_reference_brings_the_new_state(reverse: bool) -> None:
    """The same as if the bank had sent both versions one after the other."""
    row = stored(reference=None)
    lot = [pending(), booked()]

    plan = plan_for([row], lot[::-1] if reverse else lot)

    assert counts(plan) == {"updated": 1}
    [(updated, changes)] = plan.updates
    assert updated is row
    assert changes["entry_reference"] == "ref-1"
    assert (changes["status"], changes["amount"]) == ("BOOK", Decimal("-18.00"))


def test_a_late_reference_cannot_choose_between_booked_and_pending_rows() -> None:
    rows = [stored(state, reference=None) for state in ("PDNG", "BOOK", "PDNG")]

    plan = plan_for(rows, [answer(status="BOOK")])

    assert counts(plan) == {"conflicts": 1}


def test_two_late_references_for_one_row_do_not_depend_on_the_order() -> None:
    row = stored(reference=None)
    plans = [
        plan_for([row], [pending(reference) for reference in order])
        for order in permutations(("ref-1", "ref-2"))
    ]

    # There are two payments, so one of them is new. The row says the same of both.
    assert counts(plans[0]) == {"inserted": 1, "updated": 1}
    assert summary(plans[0]) == summary(plans[1])


@pytest.mark.parametrize("state", ["RJCT", "CNCL"])
def test_a_late_reference_does_not_take_another_payment(state: str) -> None:
    """The one that was cancelled is not the one that was charged."""
    plan = plan_for([stored(state, reference=None)], [answer(status="BOOK")])

    assert counts(plan) == {"inserted": 1}


def test_a_conflict_does_not_take_the_row_of_another_payment() -> None:
    row = stored("BOOK", "-18.00", "2026-04-02", reference=None)
    lot = [booked(), booked(amount="17.00")]

    assert counts(plan_for([row], lot)) == {"conflicts": 1}
    # The row is still there for its own payment.
    assert counts(plan_for([row], [*lot, booked(None)])) == {
        "unchanged": 1,
        "conflicts": 1,
    }


def test_currencies_are_not_mixed_up_without_a_reference() -> None:
    row = stored("BOOK", reference=None)
    same = answer(None, status="BOOK")

    assert counts(plan_for([row], [same | {"currency": None}])) == {"unchanged": 1}
    assert counts(plan_for([row], [same | {"currency": "DKK"}])) == {"inserted": 1}


def test_a_stored_movement_does_not_need_its_state_again() -> None:
    """Some banks never send it: that must not ask for everything in each sync."""
    without_state = answer(None, status=None)

    plan = plan_for([stored("BOOK", reference=None)], [without_state])
    assert (counts(plan), plan.complete) == ({"unchanged": 1}, True)
    plan = plan_for([], [without_state])
    assert (counts(plan), plan.complete) == ({"incomplete": 1}, False)


def test_all_versions_must_point_to_one_identity() -> None:
    rows = [
        stored(reference=None, is_manually_corrected=True),
        stored(reference=None, amount="-19.00"),
    ]
    lot = [pending(), pending(amount="19.00"), booked()]
    for order in permutations(lot):
        for candidates in (rows, rows[::-1]):
            plan = plan_for(candidates, [*order, booked("other")])
            assert counts(plan) == {"conflicts": 1, "inserted": 1}
            assert plan.inserts[0].entry_reference == "other"


def test_identical_pending_rows_do_not_choose_a_uuid_to_confirm() -> None:
    rows = [
        stored(reference=None, is_manually_corrected=manual) for manual in (True, False)
    ]
    for candidates in (rows, rows[::-1]):
        assert counts(plan_for(candidates, [pending(), booked()])) == {"conflicts": 1}


def test_two_confirmations_cannot_claim_one_pending_payment() -> None:
    row = stored(reference=None, is_manually_corrected=True)
    lot = [pending("a"), booked("a"), pending("b"), booked("b", amount="17")]
    for order in permutations(lot):
        plan = plan_for([row], order)
        assert counts(plan) == {"inserted": 1, "conflicts": 1}
        assert plan.inserts[0].amount == Decimal("-17")


@pytest.mark.parametrize("state", ["RJCT", "CNCL"])
def test_a_stale_pending_copy_cannot_fill_in_a_cancellation(state: str) -> None:
    row = stored(
        amount="-22", day="2026-03-31", description="Actual", creditor_name="Nuevo"
    )
    lot = [
        pending(creditor_name="Antiguo", value_date="2026-03-30"),
        answer(status=state, amount=None, indicator=None, day=None, text=None),
    ]
    for order in permutations(lot):
        assert plan_for([row], order).updates == [(row, {"status": state})]
        assert counts(plan_for([stored(state, "-22", "2026-03-31")], order)) == {
            "unchanged": 1
        }


@pytest.mark.parametrize("state", ["book ", " rJct", "cncl "])
def test_final_states_are_recognised_in_historical_rows(state: str) -> None:
    row = stored(state, "-18", "2026-04-02")
    assert counts(plan_for([row], [pending()], LATER)) == {"unchanged": 1}
    assert counts(plan_for([row], [booked() | {"status": state.upper().strip()}])) == {
        "unchanged": 1
    }


@pytest.mark.parametrize("state", ["RJCT", "CNCL"])
def test_rejections_cannot_claim_a_new_payment(state: str) -> None:
    row = stored(state, reference=None)
    assert counts(plan_for([row], [pending()])) == {"inserted": 1}
    lot = [answer(None, status=state), answer(None, status="BOOK")]
    for order in permutations(lot):
        plan = plan_for([row], order)
        assert counts(plan) == {"unchanged": 1, "inserted": 1}
        assert plan.inserts[0].status == "BOOK"
    live = stored("BOOK", reference=None)
    for order in permutations(lot):
        assert plan_for([live], order).inserts[0].status == state


def test_repeated_fingerprints_require_bounded_work(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.transactions import reconciliation

    rows = [stored(reference=None) for _ in range(1200)]
    lot = [pending(f"r{i}") for i in range(1200)]
    calls = 0
    compare = reconciliation.compare

    def counted(*args: Any, **kwargs: Any) -> Any:
        nonlocal calls
        calls += 1
        assert calls <= 4 * len(rows)
        return compare(*args, **kwargs)

    monkeypatch.setattr(reconciliation, "compare", counted)
    plan = plan_for(rows, lot)
    assert counts(plan) == {"updated": len(lot)}


def test_unrelated_bookings_at_the_provisional_price_cannot_hide_a_payment() -> None:
    row = stored("BOOK", reference=None)
    plan = plan_for([row], [pending(), booked()])
    assert counts(plan) == {"inserted": 1}
    assert plan.inserts[0].amount == Decimal("-18")


def test_a_partial_copy_cannot_adopt_another_currency() -> None:
    row = stored(reference=None)
    lot = [pending(currency=None), booked(currency="DKK")]
    for order in permutations(lot):
        assert counts(plan_for([row], order)) == {"inserted": 1}


def test_late_references_cannot_choose_between_corrected_bookings() -> None:
    rows = [
        stored("BOOK", reference=None, is_manually_corrected=m) for m in (False, True)
    ]
    for candidates in (rows, rows[::-1]):
        assert counts(plan_for(candidates, [answer(status="BOOK")])) == {"conflicts": 1}


def test_split_provisional_and_final_versions_claim_the_same_row() -> None:
    row = stored(reference=None)
    lot = [pending(amount=None), pending(indicator=None), booked()]
    for order in permutations(lot):
        plan = plan_for([row], order)
        assert counts(plan) == {"updated": 1}
        assert plan.updates[0][1]["amount"] == Decimal("-18")


@pytest.mark.parametrize(
    ("by_hand", "expected"),
    [
        (False, {"inserted": 1, "updated": 1}),
        (True, {"inserted": 1, "conflicts": 1}),
    ],
)
def test_two_equal_bookings_for_one_stored_are_two(
    by_hand: bool, expected: dict[str, int]
) -> None:
    row = stored(
        "BOOK", "-18", "2026-04-02", reference=None, is_manually_corrected=by_hand
    )
    lot = [pending(), booked(), booked("other")]
    plans = [plan_for([row], order) for order in permutations(lot)]

    assert counts(plans[0]) == expected
    assert len({str(summary(plan)) for plan in plans}) == 1


@pytest.mark.parametrize("state", ["PDNG", "BOOK"])
@pytest.mark.parametrize("copies", [0, 1, 2, 3])
def test_every_payment_of_the_answer_has_a_row(state: str, copies: int) -> None:
    """Also those without a reference, whatever the references could not decide."""
    rows = [
        stored(state, reference=None, is_manually_corrected=manual)
        for manual in (True, False)
    ]
    for references in range(5):
        lot = [answer(f"r{i}", status=state) for i in range(references)]
        lot += [answer(None, status=state) for _ in range(copies)]
        for order in (lot, lot[::-1]):
            plan = plan_for(rows, order)
            missing = max(0, references + copies - len(rows))
            assert len(plan.inserts) == missing
            assert not plan.updates


def test_a_payment_is_new_if_others_explain_every_row_that_could_be_its() -> None:
    rows = [stored(reference=None), stored(reference=None, amount="-19.00")]
    versions = [pending(), pending(amount="19.00"), booked()]
    copies = [pending(None), pending(None, amount="19.00")]

    # The other row may be its: nobody knows.
    assert counts(plan_for(rows, [*versions, copies[0]])) == {
        "unchanged": 1,
        "conflicts": 1,
    }
    plan = plan_for(rows, [*versions, *copies])
    assert counts(plan) == {"inserted": 1, "unchanged": 2}
    assert plan.inserts[0].entry_reference == "ref-1"


def test_rows_are_shared_out_before_calling_a_payment_new() -> None:
    """``a`` can only be the first row if ``b`` is the second one."""
    rows = [stored(reference=None), stored(reference=None, amount="-19.00")]
    both = [pending("a"), pending("a", amount="19.00"), booked("a")]
    for one in (pending("b"), pending("b", amount="19.00")):
        assert counts(plan_for(rows, [*both, one])) == {"conflicts": 2}
    lot = [*both, pending("b"), pending("c", amount="19.00")]
    assert counts(plan_for(rows, lot)) == {"inserted": 1, "conflicts": 2}


@pytest.mark.parametrize(
    "fields",
    [
        # Earlier versions kept the blank lines of the bank.
        {"description": f" {SHOP}   "},
        {"currency": "eur", "credit_debit_indicator": "dbit"},
    ],
)
@pytest.mark.parametrize("reference", ["ref-1", None])
def test_historical_spellings_do_not_make_another_movement(
    fields: dict[str, Any], reference: str | None
) -> None:
    row = stored("BOOK", reference=reference, **fields)

    assert counts(plan_for([row], [answer(reference, status="BOOK")])) == {
        "unchanged": 1
    }


def test_any_answer_keeps_every_payment_and_settles() -> None:
    """Small made-up answers, in any order and several times. Always the same ones."""
    chance = random.Random(20261231)  # noqa: S311
    amounts = ["20", "19", "18"]

    def new_id() -> uuid.UUID:
        return uuid.UUID(int=chance.getrandbits(128))

    def versions(reference: str) -> list[dict[str, Any]]:
        before = chance.sample(amounts, chance.randint(1, 2))
        final = [answer(reference, chance.choice(amounts), "BOOK")]
        return [pending(reference, amount=each) for each in before] + final

    for _ in range(300):
        rows = [
            stored(
                chance.choice(["PDNG", "BOOK", "book ", "HOLD", "RJCT"]),
                f"-{chance.choice(amounts)}",
                reference=chance.choice([None, None, "z"]),
                id=new_id(),
            )
            for _ in range(chance.randint(0, 4))
        ]
        references = chance.sample("abcd", chance.randint(0, 4))
        lot = [each for name in references for each in versions(name)]
        loose = [
            answer(None, chance.choice(amounts), chance.choice(["PDNG", "BOOK"]))
            for _ in range(chance.randint(0, 3))
        ]
        lot += loose
        payments = len(references) + len(loose)

        plan = plan_for(rows, lot)

        shuffled = chance.sample(rows, len(rows)), chance.sample(lot, len(lot))
        assert summary(plan_for(*shuffled)) == summary(plan)
        for turn in range(3):
            assert not (turn and plan.inserts)  # The same payments are never new twice.
            for row, changes in plan.updates:
                for name, value in changes.items():
                    setattr(row, name, value)
            rows += [
                stored(
                    str(new.status),
                    str(new.amount),
                    str(new.date),
                    new.entry_reference,
                    id=new_id(),
                )
                for new in plan.inserts
            ]
            plan = plan_for(rows, lot)
        assert not plan.inserts and not plan.updates
        assert sum(row.status != "RJCT" for row in rows) >= payments
