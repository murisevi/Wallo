"""A statement covers its dates, without influencing other bank movements."""

import uuid
from dataclasses import asdict
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from typing import Any

import pytest

from app.transactions.diagnostics import diagnose
from app.transactions.models import Transaction
from app.transactions.reconciliation import (
    Imports,
    Stored,
    make_plan,
    prepare,
    read_movement,
)
from app.transactions.service import StorageResult, count_result, find_stored
from tests.transactions.support import (
    BOOKED_DAY,
    SHOP,
    World,
    answer,
    booked,
    everything,
    pending,
)
from tests.transactions.test_pending_to_booked import decide
from tests.transfers.factories import movement


async def add_import(
    world: World, reference: str | None = None, day: str = BOOKED_DAY
) -> None:
    row = movement(world.main, "-18.00", date.fromisoformat(day))
    row.original_account_id = world.second.id
    row.entry_reference = reference
    if reference:
        row.original_status = "PDNG"
    # More recent than any correction, even on SQLite with its one-second resolution.
    row.updated_at = datetime.now(timezone.utc) + timedelta(days=1)
    async with world.sessions() as db:
        db.add(row)
        await db.commit()


@pytest.mark.parametrize("reference", ["first", "changed", None])
async def test_resending_one_purchase_never_adds_a_row(
    world: World, reference: str | None
) -> None:
    await add_import(world, "first")
    before = everything(await world.rows())
    for _ in range(2):
        result = await world.store([booked(reference)])
        assert result == StorageResult(0, complete=True, unchanged=1)
    assert everything(await world.rows()) == before


async def test_distinct_equal_purchases_each_use_one_import(world: World) -> None:
    await add_import(world, "first")
    await add_import(world)
    before = everything(await world.rows())
    lot = [booked("first"), booked("second", text="Otro comercio")]
    assert await world.store(lot) == StorageResult(0, complete=True, unchanged=2)
    assert await world.store([*lot, booked(None)]) == StorageResult(
        0, complete=True, unchanged=2, conflicts=1
    )
    assert everything(await world.rows()) == before


async def test_only_the_imported_dates_of_this_account_are_covered(
    world: World,
) -> None:
    await add_import(world, "first")
    await add_import(world, day="2026-04-04")
    lot = [
        booked("first", day="2025-12-01"),  # The bank reused the old reference.
        booked(None, day="2026-04-03"),  # Inside the interval, but no imports that day.
        booked("income", indicator="CRDT"),
        booked("last", day="2026-04-04"),
        booked("later", day="2026-04-05"),
    ]
    assert await world.store(lot) == StorageResult(
        2, complete=True, unchanged=1, conflicts=2
    )
    assert [row.date.isoformat() for row in await world.rows()] == [
        "2025-12-01",
        BOOKED_DAY,
        "2026-04-04",
        "2026-04-05",
    ]
    assert await world.store(lot, world.second) == StorageResult(5, complete=True)


async def test_old_cancellation_cannot_change_a_pending_row(world: World) -> None:
    await world.store([pending()])
    await add_import(world)
    before = everything(await world.rows())
    old = answer(status="CNCL", day=BOOKED_DAY, amount=None)
    assert await world.store([old]) == StorageResult(0, complete=True, conflicts=1)
    assert everything(await world.rows()) == before


async def test_pending_and_booked_use_only_the_final_day_and_price(
    world: World,
) -> None:
    await add_import(world)
    before = everything(await world.rows())
    for lot in ([pending(), booked()], [booked(), pending(), booked()]):
        assert await world.store(lot) == StorageResult(0, complete=True, unchanged=1)
    assert everything(await world.rows()) == before


async def test_a_bare_cancellation_takes_the_day_of_its_pending_version(
    world: World,
) -> None:
    await add_import(world)
    before = everything(await world.rows())
    bare = answer(status="CNCL", day=None, amount=None, indicator=None)
    # Same day and amount as the import, which it uses, and another amount.
    for amount, counted in (("18.00", "unchanged"), ("5.00", "conflicts")):
        lot = [pending(day=BOOKED_DAY, amount=amount), bare]
        assert await world.store(lot) == StorageResult(0, complete=True, **{counted: 1})
    assert everything(await world.rows()) == before


async def test_an_unidentified_movement_without_amount_is_incomplete(
    world: World,
) -> None:
    await add_import(world)
    before = everything(await world.rows())
    lot = [booked("first"), booked(None, amount=None)]
    assert await world.store(lot) == StorageResult(
        0, complete=False, unchanged=1, incomplete=1
    )
    assert everything(await world.rows()) == before


@pytest.mark.parametrize("with_imports", [False, True])
async def test_imports_do_not_challenge_a_corrected_pending_row(
    world: World, with_imports: bool
) -> None:
    await world.store([pending(None)])
    row = await world.one()
    await decide(world, row.id, world.category_id)
    if with_imports:
        await add_import(world, day="2026-01-01")
        await add_import(world, "reused", day="2026-01-01")

    # A second newcomer makes both the last updates and the orphan count matter.
    lot = [pending("reused"), booked("reused"), booked("other", amount="7")]
    assert await world.store(lot) == StorageResult(1, complete=True, updated=1)
    after = next(each for each in await world.rows() if each.id == row.id)
    assert after.status == "BOOK"
    assert after.entry_reference == "reused"
    assert after.is_manually_corrected and after.category_id == world.category_id


# ── Sent again with another date, out of the imported days ────────────────────

FIRST_DAY, LAST_DAY = "2026-04-02", "2026-04-20"
# Each end of the statement, and a day just out of it.
ENDS = [(FIRST_DAY, "2026-04-01"), (LAST_DAY, "2026-04-21")]


def imported(day: str, text: str = SHOP, **values: Any) -> Transaction:
    when = date.fromisoformat(day)
    fields = {
        "id": uuid.uuid4(),
        "amount": Decimal("-18.00"),
        "currency": "EUR",
        "credit_debit_indicator": "DBIT",
        "status": "BOOK",
        "date": when,
        "value_date": when,
        "description": text,
    }
    return Transaction(**{**fields, **values})


def statement(day: str, **values: Any) -> list[Transaction]:
    """Both ends are imported. ``values`` are of the one of that day."""
    other = next(each for each, _ in ENDS if each != day)
    return [imported(day, **values), imported(other, "Otro comercio")]


def decide_about(rows: list[Transaction], *lot: dict[str, Any]) -> tuple[int, ...]:
    """How many are added, already there and doubtful."""
    imports = Imports(rows)
    answer = imports.set_aside(prepare(map(read_movement, lot), "EUR"))
    plan = make_plan(answer, Stored({}, []))
    imports.hold_back(plan)
    result = count_result(plan, imports)
    assert result.complete
    return result.inserted, result.unchanged, result.conflicts


@pytest.mark.parametrize(("day", "moved"), ENDS)
@pytest.mark.parametrize(
    ("stored", "sent", "keeps_value_date"),
    [
        ("same", "same", True),
        ("same", "same", False),
        ("same", "other", True),
        ("same", None, True),
        ("same", None, False),
        (None, "same", True),
        (None, "same", False),
        (None, None, True),
        (None, None, False),
    ],
)
def test_an_import_sent_with_another_date_is_not_added(
    day: str,
    moved: str,
    stored: str | None,
    sent: str | None,
    keeps_value_date: bool,
) -> None:
    rows = statement(day, entry_reference=stored)
    value_date = day if keeps_value_date else moved
    lot = booked(sent, day=moved, value_date=value_date)
    assert decide_about(rows, lot) == (0, 0, 1)


@pytest.mark.parametrize(("day", "moved"), ENDS)
@pytest.mark.parametrize(
    "changes",
    [
        {"text": "Otro texto"},
        {"amount": "17.00"},
        {"amount": "17.00", "text": "Otro texto"},
        {"text": " kiosk INVENTADO, Madrid", "value_date": None},
        {"text": None, "amount": "17.00", "value_date": None},
        {"status": "PDNG"},
        {"status": "CNCL"},
        {"day": "2026-08-01"},
    ],
)
def test_with_its_reference_it_can_also_change_in_something_else(
    day: str, moved: str, changes: dict[str, Any]
) -> None:
    fields = {"day": moved, "value_date": day, "status": "BOOK", "amount": "18.00"}
    lot = answer("same", **{**fields, **changes})
    assert decide_about(statement(day, entry_reference="same"), lot) == (0, 0, 1)


@pytest.mark.parametrize(("day", "moved"), ENDS)
@pytest.mark.parametrize(
    ("reference", "changes"),
    [
        ("new", {}),  # Another reference and another value date
        (None, {"text": "Otro comercio mas"}),
        (None, {"amount": "17.00"}),
        (None, {"indicator": "CRDT"}),
        (None, {"currency": "DKK"}),
        (None, {"status": "CNCL"}),
        (None, {"day": "2026-05-20"}),
        # The bank uses the reference again, but it is something else.
        ("same", {"indicator": "CRDT"}),
        ("same", {"amount": "17.00", "text": "Otro comercio mas"}),
        ("same", {"day": "2026-05-20"}),
    ],
)
def test_another_payment_near_the_end_is_added(
    day: str, moved: str, reference: str | None, changes: dict[str, Any]
) -> None:
    fields = {"day": moved, "value_date": moved, "status": "BOOK", "amount": "18.00"}
    lot = answer(reference, **{**fields, **changes})
    assert decide_about(statement(day, entry_reference="same"), lot) == (1, 0, 0)


@pytest.mark.parametrize("days", [5, 6])
def test_how_far_it_can_move(days: int) -> None:
    for end, sign in ((FIRST_DAY, -1), (LAST_DAY, 1)):
        day = date.fromisoformat(end) + timedelta(days=sign * days)
        lot = booked(None, day=day.isoformat())
        assert decide_about(statement(end), lot) == ((0, 0, 1), (1, 0, 0))[days > 5]


def test_it_is_known_which_of_the_equal_ones_the_bank_sends() -> None:
    """The one that it does not send at its day is the one that can have moved."""
    for reference, text in (("stays", "Otro"), ("changed", "Un texto distinto")):
        for order in (1, -1):
            rows = [
                imported(FIRST_DAY),
                imported(LAST_DAY, entry_reference="moved"),
                imported(LAST_DAY, "Un texto distinto", entry_reference="stays"),
            ][::order]
            lot = (
                booked(reference, day=LAST_DAY, text=text),
                booked(None, day="2026-04-21", value_date=LAST_DAY),
            )
            assert decide_about(rows, *lot) == (0, 1, 1)


def test_an_import_found_by_its_reference_does_not_hold_another_back() -> None:
    """Also when it only moves to another day of the statement."""
    near = booked("new", day="2026-04-21", value_date=LAST_DAY)
    for moved in ("2026-04-19", "2026-04-22"):
        own = booked("same", day=moved, value_date=LAST_DAY)
        rows = statement(LAST_DAY, entry_reference="same")
        assert decide_about(rows, own, near) == (1, 0, 1)
        assert decide_about(rows, near) == (0, 0, 1)
    # Two imports can have that reference: nobody knows which one moved.
    rows.append(imported(LAST_DAY, entry_reference="same"))
    assert decide_about(rows, own, near) == (0, 0, 2)


@pytest.mark.parametrize(("day", "moved"), ENDS)
async def test_it_is_never_stored_twice_and_the_simulation_says_it(
    world: World, day: str, moved: str
) -> None:
    for each in (FIRST_DAY, LAST_DAY):
        await add_import(world, each, each)
    text = "Movimiento inventado"
    own = booked(day, day=moved, text=text)
    near = booked("new", day=moved, text=text)
    before = everything(await world.rows())
    for lot, expected in (
        ([own], StorageResult(0, complete=True, conflicts=1)),
        ([near], StorageResult(0, complete=True, conflicts=1)),
        # The bank also sends the imported one, so there are two payments.
        ([booked(day, day=day), near], StorageResult(1, complete=True, unchanged=1)),
        # Once it is stored, it is known without the other.
        ([near], StorageResult(0, complete=True, unchanged=1)),
        ([near, own], StorageResult(0, complete=True, unchanged=1, conflicts=1)),
    ):
        async with world.sessions() as db:
            found = await diagnose(
                db, world.main.user_id, account_id=world.main.id, answer=lot
            )
        assert found.simulation is not None
        simulated = {n: getattr(found.simulation, n) for n in asdict(expected)}
        assert simulated == asdict(expected)
        assert await world.store(lot) == expected
        if not expected.inserted and lot[0] is own:
            assert everything(await world.rows()) == before
    assert len(await world.rows()) == 3


async def test_find_stored_never_offers_an_import_by_fingerprint(world: World) -> None:
    await add_import(world)
    incoming = prepare([read_movement(booked(None))], "EUR")
    async with world.sessions() as db:
        stored = await find_stored(db, world.main, incoming)
    assert not stored.alike
