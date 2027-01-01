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
    row.description = SHOP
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
    lot = [booked("first", text="Otro texto"), booked("second", text=SHOP[:9])]
    assert await world.store(lot) == StorageResult(0, complete=True, unchanged=2)
    for more in (booked(None), booked("third", text="Otro comercio")):
        assert await world.store([*lot, more]) == StorageResult(
            0, complete=False, unchanged=2, conflicts=1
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
        booked("later", day="2026-04-10"),
        booked("earlier", day="2025-12-02"),
    ]
    assert await world.store(lot, world.foreign) == StorageResult(6, complete=True)
    assert await world.store(lot) == StorageResult(
        2, complete=False, unchanged=1, conflicts=3
    )
    assert [row.date.isoformat() for row in await world.rows()] == [
        "2025-12-02",
        BOOKED_DAY,
        "2026-04-04",
        "2026-04-10",
    ]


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
    # It was not charged, so it is never the import, nor is anything missing.
    for amount in ("18.00", "5.00"):
        lot = [pending(day=BOOKED_DAY, amount=amount), bare]
        assert await world.store(lot) == StorageResult(0, complete=True, conflicts=1)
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
# Each end of the statement, and the day just out of it.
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
    charged = [each for each in lot if each["status"] != "CNCL"]
    assert result.complete == (not result.conflicts or not charged)
    return result.inserted, result.unchanged, result.conflicts


@pytest.mark.parametrize(("day", "moved"), ENDS)
@pytest.mark.parametrize("reference", ["same", "other", None])
@pytest.mark.parametrize(
    "changes",
    [
        {},
        {"value_date": None},
        {"text": "Otro comercio mas"},
        {"text": None},
        {"amount": "17.00"},
        {"indicator": "CRDT"},
        {"currency": "DKK"},
        {"status": "PDNG"},
        {"status": "CNCL"},
    ],
)
def test_nothing_next_to_the_statement_is_added(
    day: str, moved: str, reference: str | None, changes: dict[str, Any]
) -> None:
    fields = {"day": moved, "value_date": moved, "status": "BOOK", "amount": "18.00"}
    lot = answer(reference, **{**fields, **changes})
    for stored in ("same", None):
        assert decide_about(statement(day, entry_reference=stored), lot) == (0, 0, 1)


@pytest.mark.parametrize("day", [FIRST_DAY, LAST_DAY])
def test_further_away_it_still_can_be_one_of_them(day: str) -> None:
    """Because of its reference, or because it was settled in those days."""
    rows = statement(day, entry_reference="same")
    far = {"day": "2026-08-01", "value_date": "2026-08-01"}
    for lot in (booked("same", **far), booked("new", **{**far, "value_date": day})):
        assert decide_about(rows, lot) == (0, 0, 1)
    for reference in ("new", None):
        assert decide_about(rows, booked(reference, **far)) == (1, 0, 0)
    no_value_dates = [imported(day, value_date=None)]
    assert decide_about(no_value_dates, booked("new", **far)) == (1, 0, 0)


@pytest.mark.parametrize("days", [5, 6])
def test_how_far_it_can_move(days: int) -> None:
    for end, sign in ((FIRST_DAY, -1), (LAST_DAY, 1)):
        day = date.fromisoformat(end) + timedelta(days=sign * days)
        lot = booked(None, day=day.isoformat())
        assert decide_about(statement(end), lot) == ((0, 0, 1), (1, 0, 0))[days > 5]


@pytest.mark.parametrize("order", [1, -1])
def test_each_one_uses_its_own_import(order: int) -> None:
    """First by reference, then by the whole text and then by a part of it."""
    rows = [
        imported(LAST_DAY, "Cafe"),
        imported(LAST_DAY, "Cafe Prado"),
        imported(LAST_DAY, "Cafe", entry_reference="known"),
    ][::order]
    lot = [
        booked("known", day=LAST_DAY, text="Algo que no se parece"),
        booked("a", day=LAST_DAY, text="CAFE PRADO"),
        booked("b", day=LAST_DAY, text="Cafeteria"),
    ]
    assert decide_about(rows, *lot[::order]) == (0, 3, 0)
    assert decide_about(rows, *lot, booked(None, day=LAST_DAY, text="Cafe")) == (
        0,
        3,
        1,
    )


@pytest.mark.parametrize("text", [None, "Otra tienda"])
def test_the_same_price_is_not_enough_to_be_an_import(text: str | None) -> None:
    rows = statement(LAST_DAY, entry_reference="same")
    assert decide_about(rows, booked("new", day=LAST_DAY, text=text)) == (0, 0, 1)


@pytest.mark.parametrize(("day", "moved"), ENDS)
async def test_the_simulation_says_what_is_stored(
    world: World, day: str, moved: str
) -> None:
    for each in (FIRST_DAY, LAST_DAY):
        await add_import(world, each, each)
    before = everything(await world.rows())
    own, near = booked(day, day=moved), booked("new", day=moved)
    for lot, expected in (
        ([own], StorageResult(0, complete=False, conflicts=1)),
        ([near, own], StorageResult(0, complete=False, conflicts=2)),
        (
            [booked(day, day=day), near],
            StorageResult(0, complete=False, unchanged=1, conflicts=1),
        ),
        # Nobody has decided yet about the others.
        ([booked(day, day=day)], StorageResult(0, complete=False, unchanged=1)),
    ):
        async with world.sessions() as db:
            found = await diagnose(
                db, world.main.user_id, account_id=world.main.id, answer=lot
            )
        assert found.simulation is not None
        simulated = {n: getattr(found.simulation, n) for n in asdict(expected)}
        assert simulated == asdict(expected)
        assert await world.store(lot) == expected
        assert everything(await world.rows()) == before


async def test_a_visible_payment_moved_into_the_statement_is_not_missing(
    world: World,
) -> None:
    seen = booked("seen", day="2026-04-22")
    await world.store([seen, pending("open", day="2026-04-22")])
    for each in (FIRST_DAY, LAST_DAY):
        await add_import(world, each, each)
    before = everything(await world.rows())
    moved = [
        booked("seen", day="2026-04-19"),
        booked("open", day="2026-04-19", amount="21.00"),
    ]
    assert await world.store(moved) == StorageResult(0, complete=True, conflicts=2)
    # With another price, its reference does not say that it is the same one.
    moved[0]["amount"] = Decimal("7.00")
    assert await world.store(moved) == StorageResult(0, complete=False, conflicts=2)
    assert everything(await world.rows()) == before


async def test_find_stored_never_offers_an_import_by_fingerprint(world: World) -> None:
    await add_import(world)
    incoming = prepare([read_movement(booked(None))], "EUR")
    async with world.sessions() as db:
        stored = await find_stored(db, world.main, incoming)
    assert not stored.alike
