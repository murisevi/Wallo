"""Look at a statement, save it and take it back. Every name and amount is made up."""

from __future__ import annotations

import asyncio
import re
import subprocess
import sys
import uuid
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.banking import recovery
from app.banking.models import BankAccount, BankConnection
from app.banking.recovery import Measurement
from app.categories.merchant_profiles import run_round
from app.categories.models import (
    CategoryCorrection,
    CategoryRun,
    CategoryRunChange,
    Merchant,
)
from app.recurring_charges.models import RecurringCharge, RecurringOccurrence
from app.refunds.service import match_refunds
from app.transactions.models import Transaction
from app.transfers.models import Transfer
from app.transfers.service import match_transfers
from tests.banking.recovery_support import (
    ACTIVE,
    FIRST,
    KIOSK,
    LONG_AGO,
    MEASURED,
    PAYMENTS,
    REVOLUT,
    SECOND,
    TO_MYSELF,
    USER,
    Sessions,
    World,
    arguments,
    make_world,
    numbered,
    shop,
    stored,
)
from tests.categories.test_merchant_profiles import FakeModel

SCRIPT = Path(__file__).parents[3] / "tools" / "extracto" / "santander.sh"
RECOVERED = (1, 3, 4, 5, 7)
NEW_SHOP = ("2026-07-02", shop("Papeleria Nube"), "-3.33")
# More than the limit of a round and of the list of unconfirmed shops.
MANY = [
    (f"2026-07-{i % 28 + 1:02}", shop(f"Taller {a}{b}{c}o"), "-2.00")
    for i, (a, b, c) in enumerate(
        (a, b, c) for a in "BCDFGL" for b in "aeiou" for c in "lmnr"
    )
]


@pytest.fixture
async def world(committed: Sessions) -> World:
    return await make_world(committed)


async def count(world: World, *conditions: Any) -> int:
    async with world.sessions() as db:
        found = select(func.count()).select_from(Transaction).where(*conditions)
        return await db.scalar(found) or 0


def section(html: str, title: str) -> str:
    """From the heading that begins like that to the next one."""
    found = re.search(rf"<h2>{re.escape(title)}.*?(?=<h2>|</body>)", html, re.S)
    assert found
    return found[0]


# ── Preview and apply ─────────────────────────────────────────────────────────


async def test_preview_changes_nothing_and_apply_saves_what_it_showed(
    world: World,
) -> None:
    before = await world.dump()
    first, second = await world.run("preview"), await world.run("preview")
    assert await world.dump() == before
    assert first == second
    assert first.code and (first.stopped, first.state) == (None, None)
    assert first.counts == {
        "originals": 2,
        "booked": 4,
        "pending": 1,
        "created": 6,
        "hidden": 4,
        "later": 0,
        "review": 0,
        "shops": 4,
    }

    answer = await world.run("apply", code=first.code)
    assert (answer.state, answer.counts) == ("applied", first.counts)
    assert answer.html.replace("Aplicado.", "") == first.html.replace(
        "Vista previa. No se ha guardado nada.", ""
    )
    rows = await world.rows(ACTIVE)
    assert [(str(r.date), r.description, r.amount) for r in rows] == [
        (day, text, Decimal(amount)) for day, text, amount in PAYMENTS
    ]
    assert {r.status for r in rows} == {"BOOK"}


async def test_what_is_written_in_each_movement(world: World) -> None:
    before = {row.id: row for row in await world.rows(FIRST)}
    before |= {row.id: row for row in await world.rows(SECOND)}
    await world.apply()

    for number in RECOVERED:
        old, new = before[numbered(number)], await world.one(numbered(number))
        assert new.original_account_id == old.account_id
        assert new.original_status == old.status
        assert new.entry_reference == old.entry_reference
        assert new.is_manually_corrected == old.is_manually_corrected
        if old.category_id:  # Moving it is not changing it.
            assert new.category_id == old.category_id
            assert new.updated_at == old.updated_at
    # The ones without a category get it the usual way, and now they have their shop.
    pharmacy = await world.one(numbered(5))
    assert pharmacy.category_id == world.categories["Salud"]
    assert pharmacy.merchant_key == "FARMACIA SOL"

    created = await world.one(world.created(KIOSK))
    assert created.original_account_id == SECOND  # The most recent one
    assert (created.original_status, created.entry_reference) == (None, None)
    assert created.value_date == date(2026, 1, 2)
    assert (created.creditor_name, created.bank_transaction_code) == (None, None)
    assert created.credit_debit_indicator == "DBIT"
    assert {r.id for r in await world.rows(SECOND)} == {numbered(n) for n in (2, 6, 8)}
    assert {r.id for r in await world.rows(FIRST)} == {numbered(9)}


async def test_the_list_shows_what_has_to_be_looked_at(world: World) -> None:
    await world.change(Transaction, numbered(7), description="Compra Bar L")
    html = (await world.run("preview")).html
    assert "500,00 €" in html and "1.264,50 €" in html
    copies = section(html, "Copias con otra categoría")
    assert "Otros gastos" in copies and "Las dos eran automáticas" in copies
    assert "REVOLUT" in section(html, "Posibles traspasos propios")
    assert TO_MYSELF not in section(html, "Posibles traspasos propios")
    assert TO_MYSELF in section(html, "Traspasos que cambian")
    hidden = section(html, "Siguen ocultos")
    assert all(each in hidden for each in ("lo anuló", "otra conexión", "Pendiente"))
    everything = section(html, "Todos los movimientos")
    assert everything.count("<tr>") == len(PAYMENTS) + 1
    # Both texts, if only the day and the amount join them.
    assert "En Wallo: Compra Bar L<" in everything
    assert "Estaba sin confirmar" in everything and "Traspaso<" in everything


async def test_both_decisions_of_the_user_are_shown(world: World) -> None:
    await world.change(
        Transaction, numbered(1), is_manually_corrected=True, updated_at=LONG_AGO
    )
    await world.change(Transaction, numbered(2), is_manually_corrected=True)
    for number, day in ((1, 2), (2, 1)):
        await world.add(correction(number, LONG_AGO + timedelta(days=day)))
    html = section((await world.run("preview")).html, "Copias con otra categoría")
    assert "Las dos las pusiste tú" in html


def correction(number: int, at: datetime) -> Any:
    return CategoryCorrection(
        user_id=USER,
        transaction_id=numbered(number),
        original_description="x",
        amount=Decimal(-1),
        is_one_off=True,
        created_at=at,
    )


async def test_nothing_of_the_bank_can_run_in_the_list(committed: Sessions) -> None:
    text = '<script>alert(1)</script> & "x"'
    world = await make_world(committed, ("2026-07-03", text, "-1.00"))
    html = (await world.run("preview")).html
    assert "<script" not in html and "&lt;script&gt;" in html
    world.source = world.source.replace("-1.00", "1.001")
    stopped = await world.run("preview")
    assert stopped.stopped == "statement"
    assert "<script" not in stopped.html and "&lt;script&gt;" in stopped.html


async def test_applying_twice_changes_nothing(world: World) -> None:
    code = (await world.run("preview")).code
    await world.run("apply", code=code)
    before = await world.dump()
    again = await world.run("apply", code=code)
    assert (again.state, again.stopped, again.counts) == ("unchanged", None, {})
    assert (await world.run("preview")).state == "applied"
    assert await world.dump() == before


async def test_the_list_must_still_be_the_same(world: World) -> None:
    """Also if the change is not one of the statement, or cannot be seen in it."""
    original = await world.run("preview")
    seen = {original.code}
    after = MEASURED + timedelta(days=1)
    for change in (
        world.add(
            stored(30, ACTIVE, ("2026-12-30", "Nuevo", "-1.11"), created_at=after)
        ),
        world.change(
            Transaction, numbered(5), category_id=world.categories["Otros gastos"]
        ),
        world.change(Transaction, numbered(3), creditor_name="Otro"),
        # Somebody else has already asked about it
        world.add(
            Merchant(key="BAR LUNA", name="X", payment_type="card", status="unknown")
        ),
        # Another movement that could be the other half of the transfer
        world.change(Transaction, numbered(20), date=date(2026, 10, 20)),
    ):
        await change
        before = await world.dump()
        stale = await world.run("apply", code=original.code)
        assert (stale.stopped, stale.code, stale.state) == ("code", None, None)
        assert "repite la vista previa" in stale.html
        assert await world.dump() == before
        seen.add((await world.run("preview")).code)
    assert len(seen) == 6


@pytest.mark.parametrize(
    ("change", "code"),
    [
        ({"rows": 12}, "statement"),
        ({"closing": Decimal(1)}, "statement"),
        ({"originals": 3}, "baseline"),
        ({"originals_sha256": "0" * 64}, "baseline"),
        ({"booked": 5}, "baseline"),
        ({"pending": 0}, "baseline"),
        ({"created": 5}, "baseline"),
        ({"other_text": 0}, "baseline"),
        ({"visible_from": date(2026, 10, 3)}, "baseline"),
        ({"hidden_ids": frozenset({SECOND})}, "accounts"),
        ({"active_id": REVOLUT}, "accounts"),
        ({"user_id": uuid.UUID(int=999)}, "accounts"),
    ],
)
async def test_what_was_measured_must_still_be_true(
    world: World, change: dict[str, Any], code: str
) -> None:
    before = await world.dump()
    world.measured(**change)
    for action in ("preview", "apply"):
        answer = await world.run(action, code="0" * 64)
        assert (answer.stopped, answer.code) == (code, None)
    assert await world.dump() == before


async def test_replacing_an_original_is_noticed(world: World) -> None:
    """There are as many as before and with the same data, but it is another one."""
    async with world.sessions() as db:
        await db.delete(await db.get_one(Transaction, numbered(12)))
        db.add(stored(13, ACTIVE, PAYMENTS[12]))
        await db.commit()
    assert (await world.run("preview")).stopped == "baseline"


async def test_later_movements_have_to_be_looked_at(world: World) -> None:
    after = MEASURED + timedelta(hours=1)
    await world.add(
        stored(30, ACTIVE, ("2026-12-11", "Otro comercio", "-40.00"), created_at=after),
        stored(31, ACTIVE, ("2026-12-28", "Sin parecido", "-1.23"), created_at=after),
    )
    before = await world.dump()
    for reviewed in (0, 2):
        answer = await world.run("preview", reviewed=reviewed)
        assert (answer.stopped, answer.code) == ("review", None)
        assert (answer.counts["later"], answer.counts["review"]) == (2, 1)
        later = section(answer.html, "Guardados después de medir")
        assert "Otro comercio" in later and "Super Norte" in later
    assert (await world.run("apply", code="0" * 64)).stopped == "review"
    assert await world.dump() == before
    await world.apply(reviewed=1)
    assert len(await world.rows(ACTIVE)) == len(PAYMENTS) + 2


@pytest.mark.parametrize("step", ["_categorise", "match_refunds", "_check_days"])
async def test_a_failure_halfway_saves_nothing(
    world: World, step: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    code = (await world.run("preview")).code
    before = await world.dump()

    def fail(*_: Any) -> None:
        raise RuntimeError

    with monkeypatch.context() as patch:
        patch.setattr(recovery, step, fail)
        with pytest.raises(RuntimeError):
            await world.run("apply", code=code)
    assert await world.dump() == before
    assert (await world.run("apply", code=code)).state == "applied"


async def other_movement(db: AsyncSession) -> None:
    await db.execute(
        update(Transaction).where(Transaction.id == numbered(21)).values(amount=-4)
    )


async def text_of_a_recovered(db: AsyncSession) -> None:
    await db.execute(
        update(Transaction).where(Transaction.id == numbered(3)).values(description="?")
    )


async def decision_of_the_user(db: AsyncSession) -> None:
    await db.execute(
        update(Transaction)
        .where(Transaction.id == numbered(3))
        .values(category_id=None)
    )


async def day_of_a_recovered(db: AsyncSession) -> None:
    await db.execute(
        update(Transaction)
        .where(Transaction.description == KIOSK)
        .values(date=date(2026, 1, 3))
    )


async def balance(db: AsyncSession) -> None:
    await db.execute(
        update(BankAccount)
        .where(BankAccount.id == REVOLUT)
        .values(balance_amount=Decimal("1264.51"))
        .execution_options(synchronize_session="fetch")
    )


@pytest.mark.parametrize(
    "damage",
    [
        other_movement,
        text_of_a_recovered,
        decision_of_the_user,
        day_of_a_recovered,
        balance,
    ],
)
async def test_any_other_change_stops_it(
    world: World, damage: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """As if some step did more than it has to."""
    before = await world.dump()
    match = match_transfers

    async def damaged(db: AsyncSession, user_id: uuid.UUID) -> Any:
        await damage(db)
        return await match(db, user_id)

    monkeypatch.setattr(recovery, "match_transfers", damaged)
    assert (await world.run("preview")).stopped == "checks"
    assert await world.dump() == before


# ── Accounts and links ────────────────────────────────────────────────────────


def connection_of(account_id: uuid.UUID) -> uuid.UUID:
    return uuid.UUID(int=100 + account_id.int)


@pytest.mark.parametrize(
    "change",
    [
        (BankConnection, connection_of(FIRST), {"status": "active"}),  # It came back
        (BankConnection, connection_of(FIRST), {"status": "expired"}),
        (BankConnection, connection_of(ACTIVE), {"status": "disconnected"}),
        (BankAccount, FIRST, {"currency": "DKK"}),
        (BankAccount, FIRST, {"iban": "ES00"}),
        (BankAccount, ACTIVE, {"iban": None}),
        # Another one that is visible, written in another way
        (BankAccount, REVOLUT, {"iban": "es91 2100 0418 4502 0005 1332"}),
    ],
)
async def test_the_accounts_must_be_as_they_were(
    world: World, change: tuple[Any, uuid.UUID, dict[str, Any]]
) -> None:
    model, id_, values = change
    await world.change(model, id_, **values)
    before = await world.dump()
    assert (await world.run("preview")).stopped == "accounts"
    assert await world.dump() == before


@pytest.mark.parametrize("reason", ["manual", "own_name", "series"])
async def test_what_could_not_be_given_back_stops_it(world: World, reason: str) -> None:
    if reason == "series":
        charge = RecurringCharge(
            user_id=USER,
            merchant_key="x",
            display_name="X",
            periodicity="monthly",
            amount=Decimal(-1),
            anchor_value=1,
            next_predicted_date=date(2026, 5, 1),
            last_seen_date=date(2026, 4, 1),
        )
        await world.add(charge)
        link: Any = RecurringOccurrence(
            user_id=USER, charge_id=charge.id, transaction_id=numbered(5)
        )
    else:
        link = Transfer(user_id=USER, outflow_id=numbered(5), reason=reason)
    await world.add(link)
    answer = await world.run("preview")
    assert answer.stopped == (None if reason == "manual" else "linked")


# ── Undo and status ───────────────────────────────────────────────────────────


async def test_what_was_undone_in_the_categories_stays_undone(world: World) -> None:
    run_ = CategoryRun(undone_at=MEASURED)
    await world.add(run_)
    await world.add(CategoryRunChange(run_id=run_.id, transaction_id=numbered(5)))
    await world.apply()
    assert (await world.one(numbered(5))).category_id is None


# ── What is asked ─────────────────────────────────────────────────────────────


async def test_the_announced_shops_are_the_ones_that_are_asked(
    committed: Sessions,
) -> None:
    world = await make_world(committed, NEW_SHOP, *MANY)
    model = FakeModel()
    await run_round(world.sessions, model)  # Deployed and not applied yet
    preview = await world.run("preview")
    await run_round(world.sessions, model)
    assert model.asked == []
    assert preview.counts["shops"] == len(MANY) + 5 > 100

    await world.run("apply", code=preview.code)
    while await run_round(world.sessions, model):
        pass
    asked = [name for batch in model.asked for name in batch]
    assert len(asked) == len(set(asked)) == preview.counts["shops"]
    shown = section(preview.html, "Comercios que se consultarían")
    assert re.findall("<td>([^<]*)</td></tr>", shown.split("</table>")[0]) == sorted(
        asked
    )
    assert "REVOLUT" not in asked  # Its name cannot leave.
    assert "privacidad</td><td>1</td>" in shown


# ── With others at the same time ──────────────────────────────────────────────


async def is_waiting(task: asyncio.Task[Any]) -> bool:
    done, _ = await asyncio.wait({task}, timeout=0.5)
    return not done


@pytest.fixture
async def shared(postgres: Sessions) -> World:
    return await make_world(postgres)


class Pause:
    """Stops the operation once everything is written, before it ends."""

    def __init__(self, patch: pytest.MonkeyPatch) -> None:
        self.reached, self.go_on = asyncio.Event(), asyncio.Event()
        match = match_refunds

        async def paused(*args: Any) -> Any:
            result = await match(*args)
            self.reached.set()
            await self.go_on.wait()
            return result

        patch.setattr(recovery, "match_refunds", paused)


async def test_nobody_asks_during_a_preview(
    shared: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    pause, model = Pause(monkeypatch), FakeModel()
    async with asyncio.timeout(30):
        preview = asyncio.create_task(shared.run("preview"))
        await pause.reached.wait()
        await run_round(shared.sessions, model)
        pause.go_on.set()
        assert (await preview).counts["shops"] == 4
    await run_round(shared.sessions, model)
    assert model.asked == []


async def test_two_at_once_apply_it_only_once(shared: World) -> None:
    code = (await shared.run("preview")).code
    async with asyncio.timeout(30):
        answers = await asyncio.gather(
            *(shared.run("apply", code=code) for _ in range(3))
        )
    assert sorted(str(a.state) for a in answers) == ["applied", *["unchanged"] * 2]
    assert len(await shared.rows(ACTIVE)) == len(PAYMENTS)


# ── Command ───────────────────────────────────────────────────────────────────


def test_arguments() -> None:
    given = arguments(MEASURED_EXAMPLE)
    options = recovery.parse_arguments(["preview", *given])
    assert recovery.read_measurement(options) == MEASURED_EXAMPLE
    code = f"--codigo={'a' * 64}"
    assert recovery.parse_arguments(["apply", *given, code]).codigo == "a" * 64
    for wrong in (
        ["preview", *given[1:]],
        ["preview", *given, code],
        ["apply", *given],
        ["preview", *given, "--medido=2026-12-31T15:41:00"],  # Without its time zone
        ["preview", *given, "--cierre=x"],
        ["preview", *given, "--cod=" + "a" * 64],
        ["other", *given],
    ):
        with pytest.raises(SystemExit):
            recovery.parse_arguments(wrong)


MEASURED_EXAMPLE = Measurement(
    sha256="a" * 64,
    user_id=USER,
    active_id=ACTIVE,
    hidden_ids=frozenset({FIRST, SECOND}),
    visible_from=date(2026, 9, 29),
    measured_at=datetime(2026, 12, 31, 14, 41, tzinfo=timezone.utc),
    rows=665,
    closing=Decimal("-12.30"),
    originals=72,
    originals_sha256="b" * 64,
    booked=339,
    pending=31,
    created=223,
    other_text=0,
)


def test_an_error_does_not_say_what_it_had() -> None:
    private = "Secreto inventado"
    command = [sys.executable, "-m", "app.banking.recovery", "preview"]
    done = subprocess.run(  # noqa: S603
        [*command, *arguments(MEASURED_EXAMPLE)],
        input=private.encode() + b"\xff",
        capture_output=True,
        cwd=Path(__file__).parents[2],
        timeout=60,
    )
    assert done.returncode == 1 and done.stdout == b""
    assert done.stderr == b"Failed: UnicodeDecodeError\n"
