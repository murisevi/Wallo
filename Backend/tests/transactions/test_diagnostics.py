"""The diagnosis counts, simulates and never writes."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import sys
import uuid
from dataclasses import asdict
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError

from app.core.logging_utils import opaque_ref
from app.transactions.diagnostics import (
    Bucket,
    Diagnosis,
    ScopeError,
    Totals,
    diagnose,
    read_only,
)
from app.transactions.models import Transaction
from app.transactions.service import StorageResult
from scripts import diagnose_reconciliation as script
from tests.dashboard.test_dashboard_queries import record_queries
from tests.transactions.support import (
    BOOKED_DAY,
    SHOP,
    World,
    answer,
    booked,
    everything,
    pending,
)
from tests.transfers.factories import movement


async def ask(world: World, **options: Any) -> Diagnosis:
    async with read_only(world.sessions) as db:
        return await diagnose(db, world.main.user_id, **options)


async def add(world: World, *rows: dict[str, Any], by_hand: int = 0) -> None:
    """Store them as they are, also with a reference that is already there.

    The first ones were decided by the user.
    """
    async with world.sessions() as db:
        for position, raw in enumerate(rows):
            db.add(
                Transaction(
                    account_id=world.main.id,
                    user_id=world.main.user_id,
                    entry_reference=raw["entry_reference"],
                    status=raw["status"],
                    amount=raw["amount"]
                    * (-1 if raw["credit_debit_indicator"] == "DBIT" else 1),
                    currency=raw["currency"],
                    credit_debit_indicator=raw["credit_debit_indicator"],
                    date=date.fromisoformat(raw["booking_date"]),
                    description=raw["remittance_information"],
                    is_manually_corrected=position < by_hand,
                )
            )
        await db.commit()


def spent(amount: str, income: str = "0") -> Totals:
    return Totals(income=Decimal(income), expenses=Decimal(amount))


# ── What is stored ───────────────────────────────────────────────────────────


async def test_the_payment_that_counts_twice_is_reported(world: World) -> None:
    """Without a reference, both versions of the payment of 18.00 are stored."""
    await world.store([pending(None)])
    await world.store([booked(None)])

    march, april = (await ask(world)).buckets

    account = opaque_ref(world.main.id)
    assert march == Bucket(
        account=account,
        is_connected=True,
        month="2026-03",
        currency="EUR",
        states={"PDNG": 1},
        without_reference=1,
        repeated_references=0,
        doubtful_groups=1,
        decided_by_hand=0,
        undetermined=1,
        everything=spent("20.00"),
        booked=spent("0"),
    )
    assert march.effect == spent("-20.00")
    assert (april.month, april.states, april.effect) == (
        "2026-04",
        {"BOOK": 1},
        spent("0"),
    )
    assert april.everything == april.booked == spent("18.00")


async def test_everything_is_counted_apart_by_month_and_currency(world: World) -> None:
    day = {"day": "2026-03-10"}
    await add(
        world,
        pending("p", **day, text="Uno"),
        booked("twice", amount="5.00", **day, text="Dos"),
        booked("fine", amount="6.00", **day, text="Tres"),
        booked("twice", amount="5.00", **day, text="Dos"),
        answer("r", "7.00", "RJCT", **day, text="Cuatro"),
        answer("i", "100.00", "BOOK", **day, indicator="CRDT", text="Cinco"),
        answer("h", "9.00", "HOLD", **day, indicator="CRDT", text="Seis"),
        booked("d", amount="1000.00", **day, currency="DKK", text="Siete"),
        by_hand=3,
    )
    await world.store([booked("twice")], world.second)

    found = {(each.account, each.currency): each for each in (await ask(world)).buckets}

    crowns, euros = (found[opaque_ref(world.main.id), code] for code in ("DKK", "EUR"))
    assert euros.states == {"BOOK": 4, "HOLD": 1, "PDNG": 1, "RJCT": 1}
    assert euros.everything == spent("43.00", income="109.00")
    assert euros.booked == spent("16.00", income="100.00")
    assert euros.effect == spent("-27.00", income="-9.00")
    assert euros.repeated_references == 1
    assert euros.undetermined == 2
    assert euros.doubtful_groups == 0
    # The pending one and one of the repeated ones, but not the one that is fine.
    assert euros.decided_by_hand == 2
    assert (crowns.states, crowns.everything) == ({"BOOK": 1}, spent("1000.00"))
    # The same reference in another account is not repeated.
    assert found[opaque_ref(world.second.id), "EUR"].repeated_references == 0


@pytest.mark.parametrize(
    ("other", "is_doubtful"),
    [
        ({}, True),
        ({"text": "  kiosk   INVENTADO "}, True),
        ({"text": "Otro", "amount": "20.00"}, True),
        ({"day": "2026-03-27"}, True),
        ({"day": "2026-04-09"}, True),
        ({"text": "Otro"}, False),
        ({"day": "2026-04-10"}, False),
        ({"day": "2026-03-26"}, False),
        ({"currency": "DKK"}, False),
        ({"indicator": "CRDT"}, False),
    ],
)
async def test_what_makes_two_movements_doubtful(
    world: World, other: dict[str, Any], is_doubtful: bool
) -> None:
    await add(world, pending("a"), booked("b", **other), by_hand=2)

    buckets = (await ask(world)).buckets

    assert sum(each.doubtful_groups for each in buckets) == is_doubtful
    # The pending one always is affected.
    assert sum(each.decided_by_hand for each in buckets) == 1 + is_doubtful


async def test_the_period_includes_both_days_and_still_compares_with_the_rest(
    world: World,
) -> None:
    await add(world, pending("a"), booked("b"), booked("c", day="2026-04-03"))

    async def states(date_from: str, date_to: str) -> list[dict[str, int]]:
        found = await ask(
            world,
            date_from=date.fromisoformat(date_from),
            date_to=date.fromisoformat(date_to),
        )
        return [each.states for each in found.buckets]

    assert await states("2026-03-30", "2026-04-02") == [{"PDNG": 1}, {"BOOK": 1}]
    assert await states("2026-03-31", "2026-04-03") == [{"BOOK": 2}]
    assert await states("2026-05-01", "2026-05-31") == []
    [march] = (await ask(world, date_to=date(2026, 3, 31))).buckets
    assert march.doubtful_groups == 1


# ── Whose it is ──────────────────────────────────────────────────────────────


async def test_another_user_adds_nothing(world: World) -> None:
    await world.store([pending(), booked(None)], world.foreign)

    assert (await ask(world)).buckets == []
    for user_id, account_id in (
        (world.main.user_id, world.foreign.id),
        (world.main.user_id, uuid.uuid4()),
        (uuid.uuid4(), None),
        (uuid.uuid4(), world.main.id),
    ):
        async with read_only(world.sessions) as db:
            with record_queries(world.sessions.kw["bind"]) as log:
                with pytest.raises(ScopeError) as error:
                    await diagnose(db, user_id, account_id=account_id, answer=None)
            assert str(error.value) == ""
            # It does not get to read any movement.
            assert not [sql for sql in log.statements if "FROM transactions" in sql]


# ── What another answer would change ─────────────────────────────────────────


async def test_the_simulation_is_what_storing_it_does(world: World) -> None:
    await add(
        world,
        pending("ref-1"),
        pending("ref-2", amount="30.00"),
        pending(None, amount="40.00"),
        booked("twice"),
        booked("twice"),
        booked("ref-3"),
        pending("ref-4", amount="11.00"),
        by_hand=2,
    )
    lot = [
        booked("ref-1"),
        answer("ref-2", None, "CNCL", None, indicator=None),
        booked("late", amount="40.00", day="2026-03-30"),
        booked("twice", amount="1.00"),
        booked("ref-3", amount="1.00"),
        pending("ref-4", amount="12.00"),
        booked("new", currency=None),
        booked("dkk", currency="DKK"),
        booked(None),
        booked("ref-5", amount=None),
        pending("ref-6"),
        booked("ref-6"),
    ]
    downloaded_at = datetime.now(timezone.utc) + timedelta(seconds=5)
    untouched = everything(await world.rows())

    before = await ask(world, account_id=world.main.id)
    simulated = await ask(
        world, account_id=world.main.id, answer=lot, downloaded_at=downloaded_at
    )

    assert before.simulation is None
    assert simulated.buckets == before.buckets
    assert everything(await world.rows()) == untouched
    result = await world.store(lot, downloaded_at=downloaded_at)
    simulation = simulated.simulation
    assert simulation is not None
    counts = ("inserted", "updated", "unchanged", "incomplete", "conflicts", "complete")
    assert {name: getattr(simulation, name) for name in counts} == {
        name: getattr(result, name) for name in counts
    }
    assert (result.inserted, result.updated, result.conflicts) == (4, 4, 2)
    assert (await ask(world, account_id=world.main.id)).buckets == simulation.buckets
    assert simulation.buckets != before.buckets


async def test_the_simulation_sets_the_imports_aside(world: World) -> None:
    async with world.sessions() as db:
        row = movement(world.main, "-18.00", date.fromisoformat(BOOKED_DAY))
        row.original_account_id = world.second.id
        row.description = SHOP
        db.add(row)
        await db.commit()
    lot = [
        booked("resent"),  # The imported payment, with another reference
        booked("one too many"),
        booked("later", day="2026-04-10"),
    ]

    simulation = (await ask(world, account_id=world.main.id, answer=lot)).simulation

    assert simulation is not None
    result = await world.store(lot)
    assert result == StorageResult(1, complete=False, unchanged=1, conflicts=1)
    assert {name: getattr(simulation, name) for name in asdict(result)} == asdict(
        result
    )
    assert (await ask(world, account_id=world.main.id)).buckets == simulation.buckets


@pytest.mark.parametrize("by_hand", [0, 1])
async def test_the_simulation_also_tells_what_comes_next(
    world: World, by_hand: int
) -> None:
    await add(world, pending(None), by_hand=by_hand)
    lot = [pending("a"), booked("a"), pending("b"), booked("b", amount="17.00")]

    simulation = (await ask(world, account_id=world.main.id, answer=lot)).simulation
    assert simulation is not None and simulation.inserted == 1
    for times in range(3):
        result = await world.store(lot)
        assert result.conflicts == simulation.conflicts == by_hand
        assert result.inserted == (not times)
        assert (await ask(world)).buckets == simulation.buckets


async def test_an_answer_is_of_one_account(world: World) -> None:
    with pytest.raises(ValueError):
        await ask(world, answer=[booked()])


# ── It only reads, and does not tell who ─────────────────────────────────────


async def test_the_database_rejects_any_write(shared_world: World) -> None:
    world = shared_world
    await world.store([pending()])
    before = everything(await world.rows())
    with record_queries(world.sessions.kw["bind"]) as log:
        await ask(world, account_id=world.main.id, answer=[booked(), booked("new")])
    reads = ("SELECT", "BEGIN", "ROLLBACK")
    assert log.statements
    assert all(sql.lstrip().upper().startswith(reads) for sql in log.statements)
    assert not any("FOR UPDATE" in sql or "advisory" in sql for sql in log.statements)

    async with read_only(world.sessions) as db:
        assert await db.scalar(text("SHOW transaction_read_only")) == "on"
        assert await db.scalar(text("SHOW transaction_isolation")) == "repeatable read"
        with pytest.raises(DBAPIError, match="read-only transaction"):
            await db.execute(text("DELETE FROM transactions"))
    # The connection goes back to the pool as it was.
    async with world.sessions() as db:
        assert await db.scalar(text("SHOW transaction_read_only")) == "off"
    assert everything(await world.rows()) == before


async def test_the_script_only_shows_totals(
    world: World,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    await world.store([pending("private-ref"), booked(None)])
    monkeypatch.setattr(script, "AsyncSessionLocal", world.sessions)
    path = tmp_path / "answer.json"
    lot = [booked("private-ref"), booked("other-private-ref", amount="5.00")]
    path.write_text(json.dumps(lot, default=str), encoding="utf-8")
    ids = ["--user", str(world.main.user_id), "--account", str(world.main.id)]
    caplog.set_level(logging.DEBUG)
    capsys.readouterr()

    await script.main(script.parse_arguments(ids))
    without_answer = capsys.readouterr().out
    await script.main(script.parse_arguments([*ids, "--answer", str(path)]))
    with_answer = capsys.readouterr().out

    assert "otra descarga: sin determinar" in without_answer
    assert "Diferencia: ingresos +0.00, gastos -20.00 EUR" in without_answer
    assert "Altas: 1\n  Cambios: 1\n" in with_answer
    async with world.sessions() as db:
        rows = (await db.scalars(select(Transaction))).all()
    private = [
        "private-ref",
        "Inventado",
        "INVENTADO",
        str(world.main.user_id),
        str(world.main.id),
        str(world.main.name),
        *(str(row.id) for row in rows),
    ]
    logs = [each.getMessage() for each in caplog.records if each.name.startswith("app")]
    for output in (without_answer, with_answer, "\n".join(logs)):
        assert not [each for each in private if each in output]


@pytest.mark.parametrize(
    "content", [None, "", "{}", '{"a": 1}', "[1]", '[{"amount": "private"}]', "[[]]"]
)
def test_the_script_does_not_repeat_an_answer_that_is_wrong(
    tmp_path: Path, content: str | None
) -> None:
    path = tmp_path / "answer.json"
    if content is not None:
        path.write_text(content, encoding="utf-8")

    with pytest.raises(SystemExit) as error:
        script.read_answer(path)

    assert "lista de movimientos" in str(error.value)
    assert "private" not in str(error.value)


def test_the_script_needs_a_scope(capsys: pytest.CaptureFixture[str]) -> None:
    for arguments in ([], ["--user", str(uuid.uuid4()), "--answer", "answer.json"]):
        with pytest.raises(SystemExit):
            script.parse_arguments(arguments)


async def test_the_script_runs_on_its_own(shared_world: World) -> None:
    """The other tests import the whole app, which hides a missing model."""
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-m",
        "scripts.diagnose_reconciliation",
        "--user",
        str(uuid.uuid4()),
        env={**os.environ, "DATABASE_URL": os.environ["WALLO_TEST_POSTGRES_URL"]},
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    _, errors = await process.communicate()

    assert process.returncode == 1
    assert errors.decode().strip() == "Ese titular no tiene ninguna cuenta así."


@pytest.mark.parametrize("reverse", [False, True])
async def test_partial_copies_match_the_same_income_before_and_after_storage(
    world: World, reverse: bool
) -> None:
    await add(world, booked(None, indicator="CRDT"), by_hand=1)
    before = await world.one()
    lot = [booked(indicator=None), booked(amount=None, indicator="CRDT")]
    if reverse:
        lot.reverse()

    simulation = (await ask(world, account_id=world.main.id, answer=lot)).simulation
    assert simulation is not None
    assert (simulation.updated, simulation.inserted) == (1, 0)
    assert (await world.one()).entry_reference is None
    result = await world.store(lot)
    assert (result.updated, result.inserted) == (1, 0)
    row = await world.one()
    assert row.id == before.id and row.is_manually_corrected
    assert row.amount == Decimal("18.00") and row.entry_reference == "ref-1"
    assert (await ask(world)).buckets == simulation.buckets


async def test_the_owner_of_the_connection_must_also_match(world: World) -> None:
    from app.banking.models import BankAccount

    await add(world, pending())
    async with world.sessions.begin() as db:
        account = await db.get_one(BankAccount, world.main.id)
        account.connection_id = world.foreign.connection_id

    assert (await ask(world)).buckets == []
    with pytest.raises(ScopeError):
        await ask(world, account_id=world.main.id, answer=[booked()])


async def test_historical_states_in_the_diagnosis_are_normalized(world: World) -> None:
    await add(world, booked() | {"status": " book "})
    [bucket] = (await ask(world)).buckets
    assert bucket.states == {"BOOK": 1}
    assert bucket.booked == spent("18.00")
    assert (await world.one()).status == " book "


async def test_historical_codes_do_not_hide_a_doubtful_payment(world: World) -> None:
    old = pending(None, creditor_name="Tienda") | {
        "status": "pdng ",
        "currency": "eur",
        "credit_debit_indicator": "dbit",
    }
    await add(
        world, old | {"amount": Decimal("-20.00")}, booked(creditor_name="Tienda")
    )

    buckets = (await ask(world)).buckets
    assert {bucket.currency for bucket in buckets} == {"EUR"}
    assert sum(bucket.doubtful_groups for bucket in buckets) == 1
    assert (await world.rows())[0].currency == "eur"


async def test_competing_versions_preserve_manual_decisions_in_both_paths(
    world: World,
) -> None:
    await add(world, pending(None), pending(None, amount="19"), by_hand=1)
    before = everything(await world.rows())
    lot = [pending(), pending(amount="19"), booked()]
    for order in (lot, lot[::-1]):
        report = await ask(world, account_id=world.main.id, answer=order)
        assert report.simulation is not None
        assert report.simulation.conflicts == 1
        assert report.simulation.buckets == report.buckets
        result = await world.store(order)
        assert result.conflicts == 1 and not result.updated and not result.inserted
        assert everything(await world.rows()) == before
