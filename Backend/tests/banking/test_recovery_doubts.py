"""What the bank sends next to the statement and nobody can tell apart by itself."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from decimal import Decimal
from typing import Any

import pytest

from app.banking import service
from app.banking.models import BankAccount
from app.banking.recovery import Answer
from app.banking.service import BankingService
from tests.banking.recovery_support import (
    ACTIVE,
    FIRST,
    PAYMENTS,
    USER,
    Payment,
    Sessions,
    World,
    make_world,
    shop,
    stored,
)
from tests.banking.test_recovery import Pause, is_waiting
from tests.banking.test_recovery_cycle import Life, sent, visible

CAFE, OTHER = shop("Cafe Prado"), shop("Otra Tienda")
# A coffee at each end of the statement, and the day next to it that is out of it.
ENDS = [("2026-09-28", "2026-09-29"), ("2026-01-01", "2025-12-31")]


def coffee(day: str, text: str = CAFE) -> Payment:
    return day, text, "-2.40"


@pytest.fixture
async def world(committed: Sessions) -> World:
    return await make_world(committed)


@pytest.fixture(params=["created", "recovered"])
def kind(request: pytest.FixtureRequest) -> str:
    """Where the coffee of the statement comes from. Only one has a reference."""
    return str(request.param)


async def start(sessions: Sessions, day: str, kind: str) -> Life:
    life = Life(await make_world(sessions, coffee(day)))
    if kind == "recovered":
        world = life.world
        await world.add(stored(30, FIRST, coffee(day)))
        world.measured(created=world.m.created - 1, booked=world.m.booked + 1)
    await life.world.apply()
    assert len(await visible(life)) == len(PAYMENTS) + 1
    return life


def whole_life(life: Life) -> list[Callable[[], Awaitable[None]]]:
    """All the ways in which Wallo asks the bank again."""
    return [
        life.sync,
        life.sync,
        lambda: life.connect("renewed"),
        life.disconnect,
        lambda: life.connect("linked-again"),
        life.sync,
    ]


@pytest.mark.parametrize(("day", "moved"), ENDS)
@pytest.mark.parametrize("status", ["RJCT", "CNCL", "BOOK"])
async def test_something_else_of_that_price_never_lets_the_payment_in_twice(
    postgres: Sessions, day: str, moved: str, kind: str, status: str
) -> None:
    life = await start(postgres, day, kind)
    before = await visible(life)
    life.santander += [
        sent("ref-30", coffee(day), booking_date=moved),
        sent("ref-31", coffee(day, OTHER), status=status),
    ]
    for step in whole_life(life):
        await step()
        assert await visible(life) == before


@pytest.mark.parametrize(("day", "moved"), ENDS)
@pytest.mark.parametrize("reference", ["ref-30", "ref-31", None])
@pytest.mark.parametrize(
    "changes",
    [
        {"remittance_information": "POS CAFE PRADO"},
        {"remittance_information": None},
        {"value_date": None, "remittance_information": "POS CAFE PRADO"},
    ],
)
async def test_another_text_does_not_make_it_another_payment(
    postgres: Sessions,
    day: str,
    moved: str,
    kind: str,
    reference: str | None,
    changes: dict[str, Any],
) -> None:
    life = await start(postgres, day, kind)
    before = await visible(life)
    again = sent("", coffee(day), booking_date=moved, entry_reference=reference)
    life.santander.append({**again, **changes})
    for _ in range(2):
        await life.sync()
        assert await visible(life) == before


# ── What is left out is known, and somebody decides it ───────────────────────


async def is_up_to_date(life: Life) -> bool:
    """What the app shows, after the day that it waits to ask for everything again."""
    service._gaps.clear()
    async with life.world.sessions() as db:
        errors = await BankingService(db, life.bank).sync_all(USER)
        await db.commit()
        account = await db.get_one(BankAccount, ACTIVE, populate_existing=True)
    error = errors[account.connection_id]
    assert error in (None, "failed")
    assert error or account.history_synced_at
    return error is None


async def doubts(life: Life) -> Answer:
    answer = await life.world.run("doubts")
    assert answer.stopped is None, answer.html
    return answer


async def decide(life: Life, **choice: Any) -> Answer:
    code = (await doubts(life)).code
    return await life.world.run("decide", code=code, **choice)


@pytest.mark.parametrize(("day", "near"), ENDS)
@pytest.mark.parametrize("reference", ["ref-31", None])
async def test_a_second_equal_payment_waits_until_somebody_decides(
    postgres: Sessions, day: str, near: str, kind: str, reference: str | None
) -> None:
    life = await start(postgres, day, kind)
    before = await visible(life)
    assert await is_up_to_date(life)
    assert (await life.world.run("status")).counts == {}
    life.santander.append(sent("", coffee(near), entry_reference=reference))
    for _ in range(2):
        assert not await is_up_to_date(life)
        assert await visible(life) == before
    # Also once the bank no longer sends it: a later answer does not settle it.
    [again] = [life.santander.pop()]
    assert not await is_up_to_date(life)
    assert (await life.world.run("status")).counts == {"doubts": 1}

    shown = await doubts(life)
    assert shown.counts == {"doubts": 1, "copies": 0}
    assert shown.html.count("Cafe Prado") == 2  # And the one that it looks like
    assert await visible(life) == before

    answer = await decide(life, added=[1])
    assert (answer.state, answer.counts) == ("decided", {"doubts": 0, "copies": 0})
    assert await is_up_to_date(life)
    life.santander.append(again)
    assert await is_up_to_date(life)
    after = await visible(life)
    assert len(after) == len(before) + 1
    [new] = after.keys() - before.keys()
    row = await life.world.one(new)
    assert (row.original_account_id, row.original_status) == (None, None)
    assert row.merchant_key == "CAFE PRADO"
    assert (await life.world.run("status")).counts == {}


@pytest.mark.parametrize(("day", "moved"), ENDS)
async def test_a_copy_is_only_decided_once(
    committed: Sessions, day: str, moved: str, kind: str
) -> None:
    life = await start(committed, day, kind)
    before = await visible(life)
    life.santander.append(sent("ref-30", coffee(day), booking_date=moved))
    assert not await is_up_to_date(life)
    answer = await decide(life, copies=[1])
    assert answer.counts == {"doubts": 0, "copies": 1}
    for step in whole_life(life):
        await step()
        assert await visible(life) == before
    # The bank can also move it again, or take it out of those days.
    for day_ in (moved, day, "2026-10-20"):
        life.santander[-1] |= {"booking_date": day_, "value_date": day_}
        assert await is_up_to_date(life)
        assert await visible(life) == before
    # It was a mistake: it can still be added.
    assert (await doubts(life)).counts == {"doubts": 0, "copies": 1}
    assert (await decide(life, added=[1])).state == "decided"
    assert len(await visible(life)) == len(before) + 1


@pytest.mark.parametrize("reference", ["ref-31", None])
async def test_a_payment_of_the_days_of_the_statement_can_be_added(
    committed: Sessions, reference: str | None
) -> None:
    """Nobody knows why the statement does not have it, but it is only once."""
    life = await start(committed, "2026-09-28", "created")
    before = await visible(life)
    other = sent("", coffee("2026-09-28", OTHER), entry_reference=reference)
    life.santander += [other, sent("ref-30", coffee("2026-09-29"))]
    assert not await is_up_to_date(life)
    shown = await doubts(life)
    assert shown.counts == {"doubts": 2, "copies": 0}
    assert shown.html.index("Otra Tienda") < shown.html.index("29/09/2026")
    await decide(life, added=[1], copies=[2])
    for step in whole_life(life):
        await step()
        assert len(await visible(life)) == len(before) + 1
    assert await is_up_to_date(life)


async def test_what_waits_follows_what_the_bank_says(committed: Sessions) -> None:
    life = await start(committed, "2026-09-28", "created")
    before = await visible(life)
    pending = sent("ref-31", coffee("2026-09-29"), status="PDNG")
    life.santander.append(pending)
    assert not await is_up_to_date(life)
    # What is not confirmed can still change, or never be charged.
    answer = await decide(life, added=[1])
    assert answer.stopped == "choice"
    pending |= {"status": "BOOK", "amount": Decimal("2.60")}
    assert not await is_up_to_date(life)
    shown = await doubts(life)
    assert shown.counts["doubts"] == 1 and "2,60" in shown.html
    life.santander.append(sent("ref-32", coffee("2026-09-29"), status="PDNG"))
    assert not await is_up_to_date(life)
    assert (await doubts(life)).counts["doubts"] == 2
    life.santander[-1]["status"] = "CNCL"
    await life.sync()
    assert (await doubts(life)).counts["doubts"] == 1
    await decide(life, added=[1])
    assert await is_up_to_date(life)
    assert len(await visible(life)) == len(before) + 1


@pytest.mark.parametrize(
    "choice",
    [
        {},
        {"added": [3]},
        {"added": [0]},
        {"added": [1], "copies": [1]},
        {"copies": [1, 1]},
    ],
)
async def test_only_what_is_listed_can_be_decided(
    committed: Sessions, choice: dict[str, Any]
) -> None:
    life = await start(committed, "2026-09-28", "created")
    life.santander += [
        sent("ref-31", coffee("2026-09-29")),
        sent("ref-32", coffee("2026-09-30")),
    ]
    await life.sync()
    before = await life.world.dump()
    assert (await decide(life, **choice)).stopped == "choice"
    code = (await doubts(life)).code
    assert await life.world.dump() == before
    # Somebody has decided one meanwhile, so the numbers are others.
    await decide(life, copies=[1])
    answer = await life.world.run("decide", code=code, added=[2])
    assert answer.stopped == "code"
    # One at a time is enough, and the other one still waits.
    assert (await doubts(life)).counts == {"doubts": 1, "copies": 1}


async def test_there_is_nothing_to_decide(world: World) -> None:
    for action in ("doubts", "decide"):
        answer = await world.run(action, code="0" * 64, added=[1])
        assert answer.state == ("absent" if action == "doubts" else "unchanged")
    await world.apply()
    answer = await world.run("doubts")
    assert (answer.counts, answer.code) == ({"doubts": 0, "copies": 0}, None)


async def test_undo_shows_what_was_waiting(committed: Sessions) -> None:
    """As if the statement had never been there. Then it has to be looked at."""
    life = await start(committed, "2026-09-28", "recovered")
    world = life.world
    life.santander += [
        sent("ref-30", coffee("2026-09-28"), booking_date="2026-09-29"),
        sent("ref-31", coffee("2026-09-30")),
    ]
    await life.sync()
    await decide(life, copies=[1])
    assert (await world.run("undo")).state == "undone"
    shown = {row.entry_reference: row for row in await world.rows(ACTIVE)}
    assert shown.keys() == {"ref-11", "ref-12", "ref-30", "ref-31"}
    for row in shown.values():
        assert row.original_account_id is None and row.original_status is None
    assert shown["ref-31"].merchant_key == "CAFE PRADO"
    assert await is_up_to_date(life)
    assert len(await world.rows(ACTIVE)) == 4
    preview = await world.run("preview")
    assert (preview.stopped, preview.counts["review"]) == ("review", 2)
    await world.apply(reviewed=2)
    assert await is_up_to_date(life)


async def test_a_sync_at_once_does_not_change_what_is_being_decided(
    postgres: Sessions, monkeypatch: pytest.MonkeyPatch
) -> None:
    life = await start(postgres, "2026-09-28", "created")
    life.santander.append(sent("ref-31", coffee("2026-09-29")))
    await life.sync()
    code = (await doubts(life)).code
    pause = Pause(monkeypatch)
    async with asyncio.timeout(40):
        deciding = asyncio.create_task(life.world.run("decide", code=code, added=[1]))
        await pause.reached.wait()
        sync = asyncio.create_task(life.sync())
        assert await is_waiting(sync)
        pause.go_on.set()
        assert (await deciding).state == "decided"
        await sync
    assert len(await visible(life)) == len(PAYMENTS) + 2
    assert (await doubts(life)).counts == {"doubts": 0, "copies": 0}
