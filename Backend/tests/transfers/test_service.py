"""Which movements are matched, and the command that does it with the history."""

import uuid
from collections.abc import AsyncGenerator
from datetime import timedelta
from decimal import Decimal
from unittest.mock import AsyncMock, patch

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.banking.service import BankingService
from app.transactions.service import store_transactions
from app.transfers import backfill
from app.transfers.models import Transfer
from app.transfers.service import match_transfers
from tests.conftest import TestSessionLocal
from tests.transfers.factories import DAY, add_account, add_user, movement


@pytest.fixture
async def db() -> AsyncGenerator[AsyncSession, None]:
    async with TestSessionLocal() as session:
        yield session


async def links(db: AsyncSession) -> list[tuple[uuid.UUID | None, uuid.UUID | None]]:
    rows = await db.execute(select(Transfer.outflow_id, Transfer.inflow_id))
    return [(outflow, inflow) for outflow, inflow in rows]


async def test_links_both_halves(db: AsyncSession) -> None:
    user_id = await add_user(db)
    one, other = [await add_account(db, user_id, bank) for bank in ("Uno", "Dos")]
    sent, received = movement(one, "-500.00"), movement(other, "500.00")
    db.add_all([sent, received, movement(one, "-20.00", other="Tienda Inventada")])

    [pair] = await match_transfers(db, user_id)

    transfer = (await db.scalars(select(Transfer))).one()
    assert (transfer.outflow_id, transfer.inflow_id) == (sent.id, received.id)
    assert (transfer.user_id, transfer.status) == (user_id, "active")
    assert transfer.reason == pair.reason == "own_name"
    # And nothing is left to do the next time.
    assert await match_transfers(db, user_id) == []
    assert len(await links(db)) == 1


async def test_only_booked_movements_of_connected_banks_of_the_same_user(
    db: AsyncSession,
) -> None:
    user_id, stranger = await add_user(db), await add_user(db)
    one = await add_account(db, user_id, "Uno")
    other = await add_account(db, user_id, "Dos")
    old = await add_account(db, user_id, "Tres", status="disconnected")
    foreign = await add_account(db, stranger, "Cuatro")
    db.add_all(
        [
            movement(one, "-10.00"),
            movement(other, "10.00", status="PDNG"),
            movement(one, "-20.00"),
            movement(old, "20.00"),
            movement(one, "-30.00"),
            movement(foreign, "30.00"),
        ]
    )

    assert await match_transfers(db, user_id) == []
    assert await match_transfers(db, stranger) == []


@pytest.mark.parametrize("status", ["active", "rejected"])
@pytest.mark.parametrize("half", ["outflow_id", "inflow_id"])
async def test_a_movement_with_a_transfer_or_a_rejection_is_left_alone(
    db: AsyncSession, half: str, status: str
) -> None:
    user_id = await add_user(db)
    one, other = [await add_account(db, user_id, bank) for bank in ("Uno", "Dos")]
    sent, received = movement(one, "-500.00"), movement(other, "500.00")
    db.add_all([sent, received])
    known = sent.id if half == "outflow_id" else received.id
    db.add(Transfer(user_id=user_id, status=status, reason="manual", **{half: known}))

    assert await match_transfers(db, user_id) == []


async def test_syncing_again_and_disconnecting_keep_the_link(db: AsyncSession) -> None:
    user_id = await add_user(db)
    one, other = [await add_account(db, user_id, bank) for bank in ("Uno", "Dos")]

    async def sync() -> None:
        for account, indicator, name in (
            (one, "DBIT", "creditor_name"),
            (other, "CRDT", "debtor_name"),
        ):
            row = {
                "entry_reference": f"ref-{indicator}",
                "amount": Decimal("75.00"),
                "booking_date": DAY.isoformat(),
                "credit_debit_indicator": indicator,
                "status": "BOOK",
                name: account.name,
            }
            await store_transactions(db, account, [row])
        await db.flush()

    with patch("app.transactions.service.categorize_batch", new=AsyncMock()):
        await sync()
        await match_transfers(db, user_id)
        before = await links(db)
        await sync()
    banking = BankingService(db, AsyncMock())
    await banking.disconnect_bank(user_id, other.connection_id)

    assert await match_transfers(db, user_id) == []
    assert len(before) == 1
    assert await links(db) == before


# ── Command ───────────────────────────────────────────────────────────────────


async def test_backfill_shows_applies_and_undoes(
    db: AsyncSession, capsys: pytest.CaptureFixture[str]
) -> None:
    user_id = await add_user(db)
    one, other = [await add_account(db, user_id, bank) for bank in ("Uno", "Dos")]
    marked, rejected = movement(one, "-70.00"), movement(one, "-90.00")
    db.add_all(
        [
            movement(one, "-500.00"),
            movement(other, "500.00", DAY + timedelta(days=1)),
            marked,
            rejected,
            movement(other, "90.00"),
            Transfer(user_id=user_id, outflow_id=marked.id, reason="manual"),
            Transfer(
                user_id=user_id,
                outflow_id=rejected.id,
                reason="own_name",
                status="rejected",
            ),
        ]
    )
    await db.commit()
    kept = {(marked.id, None), (rejected.id, None)}

    await backfill.run(db)
    shown = capsys.readouterr().out
    for text in ("2025-03-05", "Uno", "2025-03-06", "Dos", "500.00 EUR", "own_name"):
        assert text in shown
    assert "Ana" not in shown.title()
    assert set(await links(db)) == kept

    await backfill.run(db, "apply")
    applied = await links(db)
    assert len(applied) == 3
    capsys.readouterr()

    await backfill.run(db, "apply")
    assert "unidos: 0" in capsys.readouterr().out
    assert await links(db) == applied

    await backfill.run(db, "undo")
    assert "deshechos: 1" in capsys.readouterr().out
    # What the user decided stays.
    assert set(await links(db)) == kept


async def test_backfill_covers_every_user(db: AsyncSession) -> None:
    for _ in range(2):
        user_id = await add_user(db)
        db.add(movement(await add_account(db, user_id, "Uno"), "-500.00"))
        db.add(movement(await add_account(db, user_id, "Dos"), "500.00"))
    await db.commit()

    await backfill.run(db, "apply")

    owners = await db.scalars(select(Transfer.user_id))
    assert len(set(owners)) == 2


@pytest.mark.parametrize(
    ("arguments", "expected"),
    [([], None), (["--apply"], "apply"), (["--undo"], "undo")],
)
def test_options(arguments: list[str], expected: str | None) -> None:
    assert backfill.parse_action(arguments) == expected


def test_apply_and_undo_do_not_go_together() -> None:
    with pytest.raises(SystemExit):
        backfill.parse_action(["--apply", "--undo"])
