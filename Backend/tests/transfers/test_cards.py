"""Card top-ups: what Wallo learns of each card as the movements arrive."""

import random
import uuid
from collections.abc import AsyncGenerator
from datetime import timedelta

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.banking.models import BankAccount, BankConnection
from app.transactions.models import Transaction
from app.transfers.models import Transfer
from app.transfers.service import link_transfer, match_transfers, reject_transfer
from tests.conftest import TestSessionLocal
from tests.transfers.factories import (
    DAY,
    add_account,
    add_user,
    card_payment,
    movement,
    top_up,
)

Links = set[tuple[uuid.UUID | None, uuid.UUID | None]]


@pytest.fixture
async def db() -> AsyncGenerator[AsyncSession, None]:
    async with TestSessionLocal() as session:
        yield session


async def linked(db: AsyncSession, user_id: uuid.UUID) -> Links:
    rows = await db.execute(
        select(Transfer.outflow_id, Transfer.inflow_id).where(
            Transfer.user_id == user_id, Transfer.status == "active"
        )
    )
    return {(outflow, inflow) for outflow, inflow in rows}


async def use_card(
    db: AsyncSession, bank: BankAccount, revolut: BankAccount, amount: str, day: int
) -> tuple[uuid.UUID, uuid.UUID]:
    """Top up Revolut from the bank and let Wallo look for transfers."""
    when = DAY + timedelta(days=day)
    halves = card_payment(bank, amount, when), top_up(revolut, amount, when)
    db.add_all(halves)
    await match_transfers(db, bank.user_id)
    return halves[0].id, halves[1].id


async def test_the_second_top_up_links_both(db: AsyncSession) -> None:
    user_id = await add_user(db)
    bank = await add_account(db, user_id, "Uno")
    revolut = await add_account(db, user_id, "Revolut")

    first = await use_card(db, bank, revolut, "80.00", 0)
    assert await linked(db, user_id) == set()
    second = await use_card(db, bank, revolut, "50.00", 20)
    assert await linked(db, user_id) == {first, second}

    # From then on, each one is linked as soon as it arrives.
    third = await use_card(db, bank, revolut, "30.00", 40)
    assert await linked(db, user_id) == {first, second, third}
    reasons = await db.scalars(select(Transfer.reason))
    assert set(reasons) == {"card"}


async def test_a_friend_paid_by_link_still_counts(db: AsyncSession) -> None:
    user_id = await add_user(db)
    bank = await add_account(db, user_id, "Uno")
    revolut = await add_account(db, user_id, "Revolut")
    known = {
        await use_card(db, bank, revolut, "80.00", 0),
        await use_card(db, bank, revolut, "50.00", 9),
    }
    db.add_all(
        [
            card_payment(bank, "50.00", DAY + timedelta(days=30)),
            top_up(revolut, "50.00", DAY + timedelta(days=30), card="9999"),
        ]
    )

    assert await match_transfers(db, user_id) == []
    assert await linked(db, user_id) == known


async def test_a_rejection_takes_away_from_the_card(db: AsyncSession) -> None:
    user_id = await add_user(db)
    bank = await add_account(db, user_id, "Uno")
    revolut = await add_account(db, user_id, "Revolut")
    first = await use_card(db, bank, revolut, "80.00", 0)
    second = await use_card(db, bank, revolut, "50.00", 9)

    wrong = await db.scalar(select(Transfer.id).where(Transfer.outflow_id == first[0]))
    assert wrong is not None
    await reject_transfer(db, user_id, wrong)
    await match_transfers(db, user_id)
    # Only one is left for the card, so it proves nothing any more.
    assert await linked(db, user_id) == set()

    third = await use_card(db, bank, revolut, "30.00", 18)
    assert await linked(db, user_id) == set()
    fourth = await use_card(db, bank, revolut, "20.00", 27)
    assert await linked(db, user_id) == {second, third, fourth}


async def test_rejecting_one_card_pair_never_hands_the_card_to_another_bank(
    db: AsyncSession,
) -> None:
    """If bank A has 3 matches and rival B has 2, rejecting 1 on A ties them."""
    user_id = await add_user(db)
    bank_a = await add_account(db, user_id, "Uno")
    bank_b = await add_account(db, user_id, "Dos")
    revolut = await add_account(db, user_id, "Revolut")
    p1 = await use_card(db, bank_a, revolut, "80.00", 0)
    p2 = await use_card(db, bank_a, revolut, "50.00", 9)
    p3 = await use_card(db, bank_a, revolut, "30.00", 18)
    # Coincidental friend link payments from bank B on the same days/amounts as p1, p2.
    db.add_all(
        [
            card_payment(bank_b, "80.00", DAY),
            card_payment(bank_b, "50.00", DAY + timedelta(days=9)),
        ]
    )
    await match_transfers(db, user_id)
    assert await linked(db, user_id) == {p1, p2, p3}

    wrong = await db.scalar(select(Transfer.id).where(Transfer.outflow_id == p3[0]))
    assert wrong is not None
    await reject_transfer(db, user_id, wrong)
    await match_transfers(db, user_id)

    # Bank A and bank B tie at 2 unrejected matches each: B must NOT steal the card.
    assert await linked(db, user_id) == set()


async def test_what_the_user_links_counts_for_the_card(db: AsyncSession) -> None:
    user_id = await add_user(db)
    bank = await add_account(db, user_id, "Uno")
    revolut = await add_account(db, user_id, "Revolut")
    first = await use_card(db, bank, revolut, "80.00", 0)
    await link_transfer(db, user_id, *first)

    second = await use_card(db, bank, revolut, "50.00", 9)

    assert await linked(db, user_id) == {first, second}


async def test_what_a_disconnected_bank_proved_stays(db: AsyncSession) -> None:
    user_id = await add_user(db)
    bank = await add_account(db, user_id, "Uno")
    revolut = await add_account(db, user_id, "Revolut")
    first = await use_card(db, bank, revolut, "80.00", 0)
    second = await use_card(db, bank, revolut, "50.00", 9)

    connection = await db.get_one(BankConnection, bank.connection_id)
    connection.status = "disconnected"
    await match_transfers(db, user_id)
    assert await linked(db, user_id) == {first, second}

    connection.status = "active"
    third = await use_card(db, bank, revolut, "30.00", 18)
    assert await linked(db, user_id) == {first, second, third}


@pytest.mark.parametrize("seed", range(25))
async def test_day_by_day_ends_like_all_at_once(db: AsyncSession, seed: int) -> None:
    """With two cards, friends paid by link, transfers by name and few amounts."""
    rng = random.Random(seed)  # noqa: S311 - repeatable test data
    user_id = await add_user(db)
    banks = [await add_account(db, user_id, bank) for bank in ("Uno", "Dos")]
    revolut = await add_account(db, user_id, "Revolut")

    movements: list[Transaction] = []
    for _ in range(rng.randint(4, 24)):
        amount = rng.choice(["50.00", "80.00"])
        when = DAY + timedelta(days=rng.randint(0, 25))
        later = when + timedelta(days=rng.randint(0, 6))
        bank, card = rng.choice([(banks[0], "2222"), (banks[1], "3333")])
        kind = rng.choice(["card", "card", "card", "friend", "other card", "name"])
        if kind == "name":
            sent = movement(bank, f"-{amount}", when)
            movements += [sent, movement(revolut, amount, later)]
            continue
        if kind != "other card":
            movements.append(card_payment(bank, amount, later))
        if kind != "friend":
            movements.append(top_up(revolut, amount, when, card))
    movements.sort(key=lambda m: m.date)

    for day in sorted({m.date for m in movements}):
        db.add_all(m for m in movements if m.date == day)
        await match_transfers(db, user_id)
    day_by_day = await linked(db, user_id)

    for transfer in await db.scalars(select(Transfer)):
        await db.delete(transfer)
    await db.flush()
    await match_transfers(db, user_id)
    at_once = await linked(db, user_id)

    cards = {m.id for m in movements if "REVOLUT**" in (m.description or "")}
    assert {pair for pair in day_by_day if pair[0] in cards} == {
        pair for pair in at_once if pair[0] in cards
    }
    # Between equal transfers by name the pairs may be others, but not the totals.
    amounts = {m.id: m.amount for m in movements}
    assert sorted(amounts[o] for o, _ in day_by_day if o) == sorted(
        amounts[o] for o, _ in at_once if o
    )
