"""A statement covers its dates, without influencing other bank movements."""

from datetime import date, datetime, timedelta, timezone

import pytest

from app.transactions.reconciliation import prepare, read_movement
from app.transactions.service import StorageResult, find_stored
from tests.transactions.support import (
    BOOKED_DAY,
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


async def test_find_stored_never_offers_an_import_by_fingerprint(world: World) -> None:
    await add_import(world)
    incoming = prepare([read_movement(booked(None))], "EUR")
    async with world.sessions() as db:
        stored = await find_stored(db, world.main, incoming)
    assert not stored.alike
