"""Applying the statement never makes Wallo ask about a shop that is not in the list."""

from __future__ import annotations

import uuid

import pytest

from app.auth.models import User
from app.banking.models import BankAccount, BankConnection
from app.categories.merchant_profiles import find_shops
from app.categories.models import Merchant
from app.transfers.models import Transfer
from tests.banking.recovery_support import (
    REVOLUT,
    Payment,
    Sessions,
    World,
    made_up,
    make_world,
    shop,
    stored,
)
from tests.banking.test_recovery import ask_until_the_end, key_of, listed
from tests.categories.test_merchant_profiles import FakeModel

GARDEN = "POS Jardin Claro, Madrid, Tarjeta 555555******4444"
# The same identifier in the two halves of a transfer. Nobody has that account.
CODE = "ES9121000418450200051332"
RECEIVED: Payment = (
    "2026-07-14",
    f"Transferencia De Ana Perez Gomez Concepto: {CODE}",
    "57.00",
)
SPENT: Payment = ("2026-07-14", f"{GARDEN} {CODE}", "-57.00")
STRANGER = made_up(50)


@pytest.fixture
async def world(committed: Sessions) -> World:
    return await make_world(committed)


async def add_shop(
    world: World, number: int, payment: Payment, **fields: object
) -> str:
    row = stored(number, REVOLUT, payment, **fields)
    row.merchant_key = "JARDIN CLARO"
    await world.add(row)
    return row.merchant_key


async def becomes_a_transfer(world: World) -> None:
    async with world.sessions() as db:
        found = (await db.scalars(Transfer.__table__.select())).all()
    assert found


async def check(world: World, monkeypatch: pytest.MonkeyPatch, *more: str) -> None:
    """Ask for everything that applying allows, and compare it with the list."""
    async with world.sessions() as db:
        assert await find_shops(db, None) == {}
    preview = await world.run("preview")
    assert set(more) <= set(listed(preview.html))
    await world.run("apply", code=preview.code)
    await becomes_a_transfer(world)
    names = await ask_until_the_end(world, FakeModel(), monkeypatch)
    assert sorted(names) == listed(preview.html)


async def test_a_transfer_lets_an_earlier_payment_be_the_one_that_is_asked(
    committed: Sessions, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = await make_world(committed, RECEIVED)
    await add_shop(world, 40, ("2026-04-04", GARDEN, "-4.40"))
    await add_shop(world, 41, SPENT)
    await check(world, monkeypatch, "JARDIN CLARO")


async def test_it_can_also_be_the_payment_of_another_user(
    committed: Sessions, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The list has the name of the shop, which both know, and nothing of the other."""
    world = await make_world(committed, RECEIVED)
    await add_shop(world, 41, SPENT)
    await world.add(
        User(id=STRANGER, email="eva@example.com", name="Eva", hashed_password="x")  # noqa: S106
    )
    connection, account = made_up(51), made_up(52)
    await world.add(
        BankConnection(
            id=connection,
            user_id=STRANGER,
            bank_name="Revolut",
            bank_country="ES",
            status="active",
        )
    )
    await world.add(
        BankAccount(
            id=account,
            user_id=STRANGER,
            connection_id=connection,
            external_uid=uuid.uuid4().hex,
            currency="EUR",
        )
    )
    theirs = stored(42, account, ("2026-04-04", f"{GARDEN} Secreto", "-4.44"))
    theirs.user_id, theirs.merchant_key = STRANGER, "JARDIN CLARO"
    await world.add(theirs)
    # Something that only the other one has is not of this statement.
    other = stored(43, account, ("2026-04-04", shop("Xilofon Azul"), "-4.44"))
    other.user_id, other.merchant_key = STRANGER, await key_of(other)
    await world.add(other)
    await world.add(
        Merchant(key=other.merchant_key, name="x", payment_type="card", status="failed")
    )
    preview = await world.run("preview")
    for private in ("4,44", "Secreto", "XILOFON", "Xilofon"):
        assert private not in preview.html
    await check(world, monkeypatch, "JARDIN CLARO")


async def test_what_does_not_change_is_not_announced(committed: Sessions) -> None:
    """It would be asked about anyway."""
    world = await make_world(committed, RECEIVED)
    row = stored(40, REVOLUT, ("2026-04-04", shop("Otro Jardin"), "-4.40"))
    row.merchant_key = await key_of(row)
    await world.add(row)
    async with world.sessions() as db:
        assert set(await find_shops(db, None)) == {"OTRO JARDIN"}
    assert "OTRO JARDIN" not in listed((await world.run("preview")).html)


async def test_the_list_says_that_it_is_the_most_that_can_be_asked(
    world: World,
) -> None:
    assert "Son los que se preguntarían como mucho" in (await world.run("preview")).html
