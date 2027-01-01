"""Look at a statement, save it and take it back. Every name and amount is made up."""

from __future__ import annotations

import asyncio
import json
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

from app.auth.models import User
from app.banking import recovery
from app.banking.models import BankAccount, BankConnection
from app.banking.recovery import Measurement
from app.banking.statement import StatementError
from app.categories import merchant_profiles
from app.categories.merchant_profiles import find_shops, run_round
from app.categories.models import (
    Category,
    CategoryCorrection,
    CategoryRun,
    CategoryRunChange,
    Merchant,
)
from app.categories.service import correct_category, read_merchants
from app.categories.unconfirmed import list_unconfirmed
from app.recurring_charges.models import RecurringCharge, RecurringOccurrence
from app.refunds.models import Refund
from app.refunds.service import match_refunds
from app.transactions.models import Transaction
from app.transfers.models import Transfer
from app.transfers.service import is_transfer, match_transfers
from tests.banking.recovery_support import (
    ACTIVE,
    FIRST,
    IBAN,
    KIOSK,
    LONG_AGO,
    MEASURED,
    PAYMENTS,
    REVOLUT,
    SECOND,
    TO_MYSELF,
    TOP_UP,
    USER,
    Sessions,
    World,
    arguments,
    make_world,
    numbered,
    shop,
    stored,
)
from tests.banking.test_dashboard_cache import FakeRedis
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


async def test_created_ones_belong_to_the_last_account_that_was_read(
    world: World,
) -> None:
    """It is where undo sends them. One that was never read is not the last."""
    never = {"last_synced_at": None, "created_at": MEASURED}
    await world.change(BankAccount, FIRST, **never)
    await world.apply()
    created = await world.one(world.created(KIOSK))
    assert created.original_account_id == SECOND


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


async def test_the_list_must_have_the_same_later_movements(world: World) -> None:
    """Another one with the same data is not the one that was looked at."""
    codes = set()
    for number in (30, 31):
        later = stored(number, ACTIVE, ("2026-12-30", "Nuevo", "-1.11"))
        later.created_at = MEASURED + timedelta(days=1)
        later.entry_reference = None
        await world.add(later)
        codes.add((await world.run("preview")).code)
        async with world.sessions() as db:
            await db.delete(await db.get_one(Transaction, numbered(number)))
            await db.commit()
    assert len(codes) == 2 and None not in codes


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


@pytest.mark.parametrize(
    ("reference", "expected"), [("ref-5", "review"), ("ref-11", "review"), ("x", None)]
)
async def test_a_later_one_with_a_known_reference_has_to_be_looked_at(
    world: World, reference: str, expected: str | None
) -> None:
    """The bank can have sent it again, far from its day and with another price."""
    later = stored(50, ACTIVE, ("2026-11-20", "Algo distinto", "-5.50"))
    later.entry_reference, later.created_at = reference, MEASURED + timedelta(days=1)
    await world.add(later)
    answer = await world.run("preview")
    assert answer.stopped == expected
    shown = section(answer.html, "Guardados después de medir")
    assert ("Farmacia Sol" in shown) == (reference == "ref-5")
    assert ("Bar Luna" in shown) == (reference == "ref-11")
    assert (await world.run("preview", reviewed=int(bool(expected)))).code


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


@pytest.mark.parametrize("action", ["preview", "undo"])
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
    world: World, change: tuple[Any, uuid.UUID, dict[str, Any]], action: Any
) -> None:
    if action == "undo":
        await world.apply()
    model, id_, values = change
    await world.change(model, id_, **values)
    before = await world.dump()
    assert (await world.run(action)).stopped == "accounts"
    assert await world.dump() == before


OTHER, THEIRS = uuid.UUID(int=77), uuid.UUID(int=(0xB << 124) + 1)


@pytest.fixture
async def shared_bank(world: World) -> World:
    """Somebody else has the same account in the same Wallo."""
    await world.add(
        User(id=OTHER, email="b@example.com", name="B", hashed_password="x")  # noqa: S106
    )
    values = {"user_id": OTHER, "bank_name": "Banco ajeno", "bank_country": "ES"}
    await world.add(BankConnection(id=THEIRS, status="active", **values))
    account = {"external_uid": "b", "iban": IBAN, "name": "B", "currency": "EUR"}
    await world.add(
        BankAccount(id=THEIRS, user_id=OTHER, connection_id=THEIRS, **account),
        Category(id=THEIRS, user_id=OTHER, name="Secreto ajeno", icon="x"),
    )
    payment = ("2026-04-16", "Secreto ajeno", "-5.00")
    await world.add(stored(77, THEIRS, payment, user_id=OTHER))
    return world


async def test_the_data_of_somebody_else_is_never_looked_at(
    shared_bank: World,
) -> None:
    for action in ("preview", "undo"):
        answer = await shared_bank.run(action)
        assert answer.stopped is None and "ajeno" not in answer.html
        await shared_bank.apply()


@pytest.mark.parametrize(
    ("model", "id_", "values"),
    [
        (Transaction, numbered(9), {"user_id": OTHER}),  # Hidden
        (Transaction, numbered(5), {"user_id": OTHER}),  # Recovered
        (Transaction, numbered(12), {"user_id": OTHER}),  # Visible
        (Transaction, numbered(21), {"user_id": OTHER}),  # In another bank
        (Transaction, numbered(77), {"account_id": SECOND}),
        (Transaction, numbered(77), {"user_id": USER}),
        (Transaction, numbered(77), {"original_account_id": FIRST}),
        (Transaction, numbered(12), {"category_id": THEIRS}),
        (Transaction, numbered(12), {"suggested_category_id": THEIRS}),
        (BankAccount, FIRST, {"connection_id": THEIRS}),
        (BankAccount, REVOLUT, {"connection_id": THEIRS}),
        (BankConnection, THEIRS, {"user_id": USER}),
        (Transfer, THEIRS, {"outflow_id": numbered(77)}),
        (Refund, THEIRS, {"charge_id": numbered(77)}),
    ],
)
async def test_mixed_holders_stop_it_before_any_list(
    shared_bank: World, model: Any, id_: uuid.UUID, values: dict[str, Any]
) -> None:
    world = shared_bank
    if model is Transfer:
        await world.add(Transfer(id=THEIRS, user_id=USER, reason="manual", **values))
    elif model is Refund:
        await world.add(
            Refund(
                id=THEIRS,
                user_id=USER,
                refund_id=numbered(20),
                status="returned",
                **values,
            )
        )
    else:
        if model is Transaction:
            values = {**values, "description": "Secreto de otra persona"}
        await world.change(model, id_, **values)
    before = await world.dump()
    answer = await world.run("preview")
    assert answer.stopped == "holders"
    assert answer.counts == {} and answer.code is None
    for private in ("Secreto", "ajeno", "Kiosk", "Farmacia"):
        assert private not in answer.html
    assert await world.dump() == before


@pytest.mark.parametrize("id_", [numbered(5), numbered(21)])
async def test_mixed_holders_also_stop_the_undo(
    shared_bank: World, id_: uuid.UUID
) -> None:
    await shared_bank.apply()
    await shared_bank.change(Transaction, id_, user_id=OTHER)
    before = await shared_bank.dump()
    assert (await shared_bank.run("undo")).stopped == "holders"
    assert await shared_bank.dump() == before


async def test_another_user_cannot_have_it_too(world: World) -> None:
    await world.apply()
    other = uuid.UUID(int=77)
    user = User(id=other, email="b@example.com", name="B", hashed_password="x")  # noqa: S106
    await world.add(user)
    for account in (ACTIVE, FIRST, SECOND, REVOLUT):
        await world.change(BankAccount, account, user_id=other)
    world.measured(user_id=other)
    assert (await world.run("status")).stopped == "state"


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


async def test_undo_gives_everything_back_and_it_can_be_applied_again(
    world: World,
) -> None:
    before = {r.id: r for a in (FIRST, SECOND) for r in await world.rows(a)}
    visible = [r.id for r in await world.rows(ACTIVE)]
    assert (await world.run("status")).state == "absent"
    assert (await world.run("undo")).state == "unchanged"

    await world.apply()
    assert (await world.run("status")).state == "applied"
    applied = {r.id: (r.category_id, r.description) for r in await world.rows(ACTIVE)}
    answer = await world.run("undo")
    assert (answer.state, answer.counts) == (
        "undone",
        {"booked": 4, "pending": 1, "created": 6},
    )
    assert [r.id for r in await world.rows(ACTIVE)] == visible
    for id_, old in before.items():
        new = await world.one(id_)
        assert (new.account_id, new.status) == (old.account_id, old.status)
        assert new.original_account_id is None and new.original_status is None
        if old.category_id:
            assert (new.category_id, new.updated_at) == (
                old.category_id,
                old.updated_at,
            )
    created = await world.one(world.created(KIOSK))
    assert created.account_id == created.original_account_id == SECOND

    assert (await world.run("status")).state == "undone"
    after = await world.dump()
    assert (await world.run("undo")).state == "unchanged"
    assert await world.dump() == after

    # Downgrading and upgrading the schema loses the mark of the created ones.
    async with world.sessions() as db:
        await db.execute(update(Transaction).values(original_account_id=None))
        await db.commit()
    assert (await world.run("status")).state == "undone"
    await world.apply()
    assert {
        r.id: (r.category_id, r.description) for r in await world.rows(ACTIVE)
    } == applied
    assert (await world.one(world.created(KIOSK))).original_account_id == SECOND


async def test_only_what_is_saved_renews_the_stored_dashboard(world: World) -> None:
    redis = FakeRedis()
    code = (await world.run("preview", redis=redis)).code
    await world.run("apply", code="0" * 64, redis=redis)
    await world.run("undo", redis=redis)
    assert redis.deleted == []
    await world.run("apply", code=code, redis=redis)
    assert redis.deleted == [f"dashboard:{USER}"]
    await world.run("status", redis=redis)
    await world.run("undo", redis=redis)
    assert redis.deleted == [f"dashboard:{USER}"] * 2


async def test_half_applied_is_never_taken_for_something_else(world: World) -> None:
    await world.apply()
    code = "0" * 64
    for id_, values in (
        (world.created(KIOSK), {"account_id": SECOND}),
        (numbered(5), {"account_id": SECOND, "original_account_id": None}),
        (world.created(KIOSK), {"account_id": REVOLUT}),
    ):
        old = await world.one(id_)
        saved = {name: getattr(old, name) for name in values}
        if id_ == numbered(5):
            values |= {"original_status": None}
            saved |= {"original_status": "BOOK"}
        await world.change(Transaction, id_, **values)
        for action in ("status", "preview", "undo"):
            assert (await world.run(action)).stopped == "state"
        assert (await world.run("apply", code=code)).stopped == "state"
        await world.change(Transaction, id_, **saved)
    assert (await world.run("status")).state == "applied"


async def test_the_visible_half_of_a_transfer_counts_again(world: World) -> None:
    received = Transaction.id == numbered(20)
    assert await count(world, received, is_transfer()) == 0
    await world.apply()
    assert await count(world, received, is_transfer()) == 1
    answer = await world.run("undo")
    assert TO_MYSELF in section(answer.html, "Traspasos que cambian")
    assert await count(world, received, is_transfer()) == 0


async def test_undo_takes_the_refunds_back_at_once(committed: Sessions) -> None:
    """Without waiting for a sync, which would also do it."""
    world = await make_world(
        committed,
        ("2026-08-05", "Compra Zapateria Norte, Madrid, Tarjeta 5555", "-60.00"),
        ("2026-08-12", "Devolucion Compra Zapateria Norte, Madrid", "60.00"),
    )
    answer = await world.apply()
    assert "Zapateria" in section(answer.html, "Devoluciones que cambian")
    async with world.sessions() as db:
        assert await db.scalar(select(func.count()).select_from(Refund)) == 1
    await world.run("undo")
    async with world.sessions() as db:
        assert await db.scalar(select(func.count()).select_from(Refund)) == 0


async def test_a_transfer_made_by_hand_stays_and_is_listed(world: World) -> None:
    await world.apply()
    await world.add(
        stored(40, REVOLUT, ("2026-09-26", "Recarga", "25.00")),
    )
    await world.add(
        Transfer(
            user_id=USER,
            outflow_id=world.created(TOP_UP),
            inflow_id=numbered(40),
            reason="manual",
        )
    )
    answer = await world.run("undo")
    assert "Recarga" in section(answer.html, "Traspasos que marcaste tú")
    assert await count(world, Transaction.id == numbered(40), is_transfer()) == 1
    await world.apply()
    assert await count(world, Transaction.id == world.created(TOP_UP), is_transfer())


async def test_what_was_undone_in_the_categories_stays_undone(world: World) -> None:
    run_ = CategoryRun(undone_at=MEASURED)
    await world.add(run_)
    await world.add(CategoryRunChange(run_id=run_.id, transaction_id=numbered(5)))
    await world.apply()
    assert (await world.one(numbered(5))).category_id is None


async def test_no_category_is_also_a_decision_of_the_user(world: World) -> None:
    """Without that decision, this one gets a category."""
    decided = {"is_manually_corrected": True, "categorization_method": "manual"}
    await world.change(Transaction, numbered(5), **decided)
    await world.apply()
    row = await world.one(numbered(5))
    assert (row.account_id, row.category_id) == (ACTIVE, None)
    assert row.categorization_method == "manual" and row.is_manually_corrected


async def test_status_looks_for_other_processes(
    world: World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for action, expected in (("apply", True), ("undo", True), ("preview", False)):
        with subprocess.Popen(  # noqa: S603, ASYNC220
            [sys.executable, "-c", "input()", "app.banking.recovery", action],
            stdin=subprocess.PIPE,
        ) as process:
            await asyncio.sleep(0.2)
            assert recovery.is_another_running() is expected
            process.communicate(b"\n")
    assert not recovery.is_another_running()
    assert not recovery.is_another_running(tmp_path)
    monkeypatch.setattr(recovery, "is_another_running", lambda: True)
    assert (await world.run("status")).state == "running"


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


def listed(html: str) -> list[str]:
    shown = section(html, "Comercios que se consultarían").split("</table>")[0]
    return re.findall("<td>([^<]*)</td></tr>", shown)


async def ask_until_the_end(
    world: World, model: FakeModel, monkeypatch: pytest.MonkeyPatch
) -> set[str]:
    """Every retry, as time goes by. Returns all the names that have left."""
    now = datetime.now(timezone.utc)
    for hours in range(0, 48, 4):
        later = now + timedelta(hours=hours)
        monkeypatch.setattr(merchant_profiles, "_now", lambda later=later: later)
        while await run_round(world.sessions, model):
            pass
    monkeypatch.undo()
    return {name for batch in model.asked for name in batch}


async def key_of(row: Transaction) -> str:
    [party] = await read_merchants([row])
    return party.key


async def test_a_shop_that_waits_for_another_try_is_announced(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    whole = await world.run("preview")
    soon = datetime.now(timezone.utc) + timedelta(minutes=10)
    key = await key_of(stored(40, ACTIVE, PAYMENTS[0]))
    await world.add(
        Merchant(key=key, name="x", payment_type="card", attempts=1, next_try_at=soon)
    )
    preview = await world.run("preview")
    assert listed(preview.html) == listed(whole.html)
    assert len(listed(whole.html)) == preview.counts["shops"] == 4
    # Time alone never makes the approval expire.
    monkeypatch.setattr(merchant_profiles, "_now", lambda: soon + timedelta(hours=1))
    assert (await world.run("preview")).code == preview.code
    monkeypatch.undo()

    await world.run("apply", code=preview.code)
    names = await ask_until_the_end(world, FakeModel(), monkeypatch)
    assert sorted(names) == listed(preview.html)


async def test_the_second_list_has_what_the_first_one_left_waiting(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    await world.apply()
    await run_round(world.sessions, FakeModel(None))
    await world.run("undo")
    preview = await world.run("preview")
    assert preview.counts["shops"] == 4
    await world.run("apply", code=preview.code)
    model = FakeModel(None)
    names = await ask_until_the_end(world, model, monkeypatch)
    assert sorted(names) == listed(preview.html)
    # After the last try nobody asks again.
    await world.run("undo")
    assert (await world.run("preview")).counts["shops"] == 0


async def test_any_movement_of_a_shop_can_be_the_one_that_is_asked(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Only the last one is looked at, until the user decides it."""
    last = stored(
        40, REVOLUT, ("2026-12-30", KIOSK, "-1.00"), creditor_name="ES9121000418450"
    )
    last.merchant_key = await key_of(stored(41, ACTIVE, PAYMENTS[0]))
    await world.add(last)
    async with world.sessions() as db:
        assert await find_shops(db, None) == {}  # That name cannot leave.
    preview = await world.run("preview")
    await world.run("apply", code=preview.code)
    async with world.sessions() as db:
        assert last.merchant_key not in await find_shops(db, None)
    await world.change(Transaction, last.id, is_manually_corrected=True)
    names = await ask_until_the_end(world, FakeModel(), monkeypatch)
    assert sorted(names) == listed(preview.html)
    assert "KIOSK INVENTADO" in {name.upper() for name in names}


async def test_a_visible_shop_that_is_no_longer_a_transfer_is_announced(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    spent = stored(40, REVOLUT, ("2026-10-08", shop("Jardin Claro"), "-70.00"))
    spent.merchant_key = await key_of(spent)
    other = stored(41, ACTIVE, ("2026-10-08", "Otra cosa", "70.00"))
    other.account_id = REVOLUT
    await world.add(spent, other)
    await world.add(
        Transfer(user_id=USER, outflow_id=spent.id, inflow_id=other.id, reason="own")
    )
    preview = await world.run("preview")
    assert "JARDIN CLARO" in [name.upper() for name in listed(preview.html)]
    await world.run("apply", code=preview.code)
    names = await ask_until_the_end(world, FakeModel(), monkeypatch)
    assert sorted(names) == listed(preview.html)


async def test_shops_to_confirm_with_more_than_one_hundred(
    committed: Sessions,
) -> None:
    world = await make_world(committed, *MANY)

    async def waiting() -> set[str]:
        async with world.sessions() as db:
            return {each.name.upper() for each in await list_unconfirmed(db, USER)}

    before = await waiting()
    await world.apply()
    assert len(await waiting()) == 100
    # While the answer is on its way, and when it is not known what they sell.
    while await run_round(world.sessions, FakeModel(None)):
        pass
    asked_once = await waiting()
    assert not any(name.startswith("TALLER") for name in asked_once)
    async with world.sessions() as db:
        await db.execute(update(Merchant).values(status="unknown"))
        await db.commit()
    assert len(await waiting()) == 100
    async with world.sessions() as db:
        first = (await list_unconfirmed(db, USER))[0]
        await correct_category(
            db, USER, first.transaction_id, world.categories["Otros gastos"]
        )
        await db.commit()
    assert first.name.upper() not in await waiting()
    await world.run("undo")
    assert await waiting() == before


async def test_undo_stops_the_questions(committed: Sessions) -> None:
    world = await make_world(committed, *MANY)
    await world.apply()

    async def undo() -> None:
        if len(model.asked) == 1:
            assert (await world.run("undo")).state == "undone"

    model = FakeModel(meanwhile=undo)  # With a batch on its way
    await run_round(world.sessions, model)
    await run_round(world.sessions, model)
    assert len(model.asked) == 1
    async with world.sessions() as db:
        assert await find_shops(db, None) == {}
        known = await db.scalar(
            select(func.count()).select_from(Merchant).where(Merchant.status == "done")
        )
    assert known == len(model.asked[0])
    # What it answered is kept, so it is not asked again.
    preview = await world.run("preview")
    assert preview.counts["shops"] == len(MANY) + 4 - len(model.asked[0])


async def test_a_model_is_never_built(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(*_: Any, **__: Any) -> None:
        raise AssertionError

    monkeypatch.setattr("app.categories.merchant_model.MerchantModel.__init__", refuse)
    await world.apply()
    await world.run("undo")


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


async def test_status_waits_for_what_is_being_saved(
    shared: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    code = (await shared.run("preview")).code
    pause = Pause(monkeypatch)
    async with asyncio.timeout(30):
        apply = asyncio.create_task(shared.run("apply", code=code))
        await pause.reached.wait()
        status = asyncio.create_task(shared.run("status"))
        assert await is_waiting(status)
        pause.go_on.set()
        assert (await apply).state == (await status).state == "applied"


async def test_if_it_takes_too_long_it_gives_up(
    shared: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(recovery, "_LOCK_TIMEOUT", "100ms")
    async with shared.sessions() as db:
        await db.execute(select(BankConnection).with_for_update())
        assert (await shared.run("preview")).stopped == "busy"
        assert (await shared.run("apply", code="0" * 64)).stopped == "busy"
        assert (await shared.run("status")).state == "running"


# ── Command ───────────────────────────────────────────────────────────────────


CODE = f"--codigo={'a' * 64}"


def test_options() -> None:
    given = arguments(MEASURED_EXAMPLE)
    options = recovery.parse_options("preview", given)
    assert recovery.read_measurement(options) == MEASURED_EXAMPLE
    code = CODE
    assert recovery.parse_options("apply", [*given, code]).codigo == "a" * 64
    decision = recovery.parse_options("decide", [*given, code, "--altas=1,12"])
    assert (decision.altas, decision.copias) == ((1, 12), ())


@pytest.mark.parametrize(
    ("action", "start", "more"),
    [
        ("preview", 1, []),
        ("preview", 0, [f"--codigo={'a' * 64}"]),
        ("apply", 0, []),
        ("preview", 0, ["--medido=2026-12-31T15:41:00"]),  # Without its time zone
        ("preview", 0, ["--cierre=1.264x"]),
        ("preview", 0, ["--cod=" + "a" * 64]),
        ("preview", 0, ["--help"]),
        ("undo", 0, ["--revisados=9"]),
        ("preview", 0, ["--altas=1"]),
        ("apply", 0, [CODE, "--copias=1"]),
        ("apply", 0, [CODE, "--revisados=3", "--revisados=0"]),
        ("apply", 0, [f"--codigo={'0' * 64}", CODE]),
        ("decide", 0, ["--altas=1"]),
        ("decide", 0, [CODE, "--revisados=1"]),
        ("decide", 0, [CODE, "--altas=1,x"]),
    ],
)
def test_a_wrong_option_is_never_repeated(
    capfd: pytest.CaptureFixture[str],
    action: recovery.Action,
    start: int,
    more: list[str],
) -> None:
    given = arguments(MEASURED_EXAMPLE)[start:]
    with pytest.raises(ValueError, match=r"^$"):
        recovery.parse_options(action, [*given, *more])
    assert capfd.readouterr() == ("", "")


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


@pytest.mark.parametrize(
    ("given", "error"),
    [
        (b"Secreto inventado\xff", "UnicodeDecodeError"),
        (b"Secreto inventado", "JSONDecodeError"),
        (b'["--cierre=Secreto inventado"]\n', "ValueError"),
    ],
)
def test_an_error_does_not_say_what_it_had(given: bytes, error: str) -> None:
    done = subprocess.run(
        [sys.executable, "-m", "app.banking.recovery", "preview"],
        input=given,
        capture_output=True,
        cwd=Path(__file__).parents[2],
        timeout=60,
    )
    assert done.returncode == 1 and done.stdout == b""
    assert done.stderr == f"Failed: {error}\n".encode()


async def test_the_script_knows_every_reason_and_state(world: World) -> None:
    script = SCRIPT.read_text(encoding="utf-8")
    known = set(re.findall(r'^    "(\w+)": "', script, re.M))

    def codes(error: type[StatementError]) -> set[str]:
        return {error.code}.union(*map(codes, error.__subclasses__()))

    states = {"unchanged", "running", "decided", *recovery._NOTICES}
    assert codes(StatementError) | states == known
    answer = json.loads((await world.run("preview")).as_json())
    assert answer.keys() == {"html", "counts", "code"}
    allowed = re.search(r"allowed = \{(.*?)\}", script, re.S)
    await world.run("apply", code=answer["code"])
    counts = answer["counts"] | (await world.run("doubts")).counts
    assert allowed and counts.keys() == set(re.findall(r"\w+", allowed[1]))
