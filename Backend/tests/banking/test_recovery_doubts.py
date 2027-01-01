"""What the bank sends next to the statement and nobody can tell apart by itself."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

import pytest

from tests.banking.recovery_support import (
    FIRST,
    PAYMENTS,
    Payment,
    Sessions,
    make_world,
    shop,
    stored,
)
from tests.banking.test_recovery_cycle import Life, sent, visible

CAFE, OTHER = shop("Cafe Prado"), shop("Otra Tienda")
# A coffee at each end of the statement, and the day next to it that is out of it.
ENDS = [("2026-09-28", "2026-09-29"), ("2026-01-01", "2025-12-31")]


def coffee(day: str, text: str = CAFE) -> Payment:
    return day, text, "-2.40"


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
    committed: Sessions,
    day: str,
    moved: str,
    kind: str,
    reference: str | None,
    changes: dict[str, Any],
) -> None:
    life = await start(committed, day, kind)
    before = await visible(life)
    again = sent("", coffee(day), booking_date=moved, entry_reference=reference)
    life.santander.append({**again, **changes})
    for _ in range(2):
        await life.sync()
        assert await visible(life) == before
