"""What happens to a stored movement when the bank confirms or cancels it."""

from __future__ import annotations

import uuid
from datetime import date
from decimal import Decimal
from typing import Any
from unittest.mock import patch

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import make_transient

from app.budgets.models import Budget
from app.budgets.service import get_monthly_summary
from app.categories.models import CategoryCorrection
from app.categories.service import categorize_batch
from app.recurring_charges.models import (
    RecurringCharge,
    RecurringExclusion,
    RecurringOccurrence,
)
from app.reports.schemas import PeriodEnum
from app.reports.service import get_spending_by_category
from app.transactions.models import Transaction
from app.transactions.schemas import TransactionCategoryUpdate
from app.transactions.service import StorageResult, update_transaction_category
from app.transfers.models import Transfer
from tests.dashboard.test_dashboard_queries import record_queries
from tests.transactions.support import (
    World,
    answer,
    bank_data,
    booked,
    everything,
    pending,
)

BOOKED = date(2026, 4, 2)


async def decide(world: World, id_: uuid.UUID, category_id: uuid.UUID | None) -> None:
    """The user says what this movement is, or that it has no category."""
    async with world.sessions() as db:
        await update_transaction_category(
            db,
            world.main.user_id,
            id_,
            TransactionCategoryUpdate(category_id=category_id),
        )
        await db.commit()


# ── With a reference ─────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("indicator", "amount"), [("DBIT", "-18.00"), ("CRDT", "18.00")]
)
async def test_a_confirmation_corrects_the_pending_movement(
    world: World, indicator: str, amount: str
) -> None:
    await world.store([pending(indicator=indicator)])
    before = await world.one()

    result = await world.store([booked(indicator=indicator)])

    after = await world.one()
    assert after.id == before.id
    assert bank_data([after]) == [("BOOK", Decimal(amount), BOOKED)]
    assert after.credit_debit_indicator == indicator
    assert result.inserted == 0
    assert result.complete


async def test_repeating_the_answer_writes_nothing(world: World) -> None:
    others = [booked("ref-2", amount="5.00"), booked("ref-3", amount="7.50")]
    lot = [pending(), booked(), *others]
    await world.store([pending()])
    first = await world.one()
    await world.store(lot)
    once = everything(await world.rows())
    assert len(once) == 3
    assert first.id in {row["id"] for row in once}

    with record_queries(world.sessions.kw["bind"]) as log:
        for turn in range(10):
            result = await world.store(lot[::-1] if turn % 2 else lot)
            assert (result.inserted, result.complete) == (0, True)

    assert everything(await world.rows()) == once
    written = ("INSERT INTO transactions", "UPDATE transactions", "DELETE")
    assert not [sql for sql in log.statements if sql.startswith(written)]


@pytest.mark.parametrize("reverse", [False, True], ids=["in-order", "reversed"])
async def test_both_versions_in_one_answer_are_one_movement(
    world: World, reverse: bool
) -> None:
    lot = [pending(creditor_name="Tienda Ficticia"), booked()]
    result = await world.store(lot[::-1] if reverse else lot)

    row = await world.one()
    assert bank_data([row]) == [("BOOK", Decimal("-18.00"), BOOKED)]
    assert row.creditor_name == "Tienda Ficticia"  # Only the first version had it
    assert result.inserted == 1


@pytest.mark.parametrize("status", ["RJCT", "CNCL"])
@pytest.mark.parametrize(
    ("amount", "expected"), [("20.00", "-20.00"), ("0", "0"), (None, "-20.00")]
)
async def test_a_pending_movement_can_end_without_being_charged(
    world: World, status: str, amount: str | None, expected: str
) -> None:
    await world.store([pending()])
    before = await world.one()

    end = answer(status=status, amount=amount, day=None, indicator=None, text=None)
    if amount is not None:
        end["credit_debit_indicator"] = "DBIT"
    results = [await world.store([end]) for _ in range(2)]

    after = await world.one()
    assert after.id == before.id
    assert bank_data([after]) == [(status, Decimal(expected), date(2026, 3, 30))]
    assert after.description == before.description
    assert [(result.inserted, result.complete) for result in results] == [(0, True)] * 2


@pytest.mark.parametrize("status", ["BOOK", "RJCT", "CNCL"])
async def test_a_late_pending_answer_does_not_open_a_final_movement(
    world: World, status: str
) -> None:
    await world.store([booked() | {"status": status}])
    before = everything(await world.rows())

    await world.store([pending()])

    assert everything(await world.rows()) == before


# ── What the user decided ────────────────────────────────────────────────────


@pytest.mark.parametrize("with_category", [True, False])
async def test_a_confirmation_keeps_the_decision_of_the_user(
    world: World, with_category: bool
) -> None:
    await world.store([pending()])
    before = await world.one()
    chosen = world.category_id if with_category else None
    await decide(world, before.id, chosen)

    # Its text would give it another category.
    await world.store([booked(text="MERCADONA")])

    after = await world.one()
    assert after.id == before.id
    assert bank_data([after]) == [("BOOK", Decimal("-18.00"), BOOKED)]
    assert after.description == "MERCADONA"
    assert after.is_manually_corrected
    assert after.category_id == chosen
    assert after.categorization_method == ("manual" if with_category else None)
    assert after.suggested_category_id is None


async def test_a_confirmation_keeps_what_was_linked_to_the_movement(
    world: World,
) -> None:
    await world.store([pending()])
    before = await world.one()
    await decide(world, before.id, world.category_id)
    async with world.sessions() as db:
        charge = RecurringCharge(
            user_id=world.main.user_id,
            merchant_key="kiosk inventado",
            display_name="Kiosk Inventado",
            amount=Decimal("20.00"),
            periodicity="monthly",
            next_predicted_date=date(2026, 4, 30),
            last_seen_date=before.date,
        )
        db.add(charge)
        await db.flush()
        db.add_all(
            [
                RecurringOccurrence(
                    user_id=world.main.user_id,
                    charge_id=charge.id,
                    transaction_id=before.id,
                    match_method="manual",
                ),
                Transfer(
                    user_id=world.main.user_id, outflow_id=before.id, reason="manual"
                ),
            ]
        )
        await db.commit()

    await world.store([booked()])

    after = await world.one()
    assert after.id == before.id
    assert after.amount == Decimal("-18.00")
    async with world.sessions() as db:
        for column in (
            CategoryCorrection.transaction_id,
            RecurringOccurrence.transaction_id,
            Transfer.outflow_id,
        ):
            assert list(await db.scalars(select(column))) == [before.id]


@pytest.mark.parametrize("text", ["MERCADONA", None, "FARMACIA CENTRAL"])
async def test_an_automatic_category_follows_the_text(
    world: World, text: str | None
) -> None:
    await world.store([pending(text="MERCADONA")])
    before = await world.one()
    assert before.categorization_method == "global_dict"
    decided: list[list[Transaction]] = []

    async def spy(db: AsyncSession, rows: list[Transaction], user: uuid.UUID) -> Any:
        decided.append(list(rows))
        return await categorize_batch(db, rows, user)

    with patch("app.transactions.service.categorize_batch", spy):
        await world.store([booked(text=text)])

    after = await world.one()
    assert (after.id, after.status) == (before.id, "BOOK")
    is_other = text == "FARMACIA CENTRAL"
    # A new amount is not a reason to decide it again.
    assert [len(rows) for rows in decided] == [int(is_other)]
    assert (after.category_id != before.category_id) == is_other
    assert not after.is_manually_corrected


# ── What cannot be decided ───────────────────────────────────────────────────


async def test_what_is_wrong_does_not_stop_the_rest(world: World) -> None:
    await world.store([pending("ref-1"), pending("ref-2"), booked("ref-3")])
    async with world.sessions() as db:
        # Nothing in the database prevents it.
        copy = await db.scalar(
            select(Transaction).where(
                Transaction.entry_reference == "ref-1",
                Transaction.account_id == world.main.id,
            )
        )
        assert copy is not None
        db.expunge(copy)
        make_transient(copy)
        copy.id = uuid.uuid4()
        db.add(copy)
        await db.commit()
    lot = [
        booked("ref-1"),  # Stored twice
        booked("ref-2"),
        booked("ref-3", amount="99.00"),  # It was 18.00
        booked("ref-4", currency="DKK"),
        booked("ref-5", amount=None),
        booked("ref-6"),
        booked("ref-6", day="2026-04-03"),
        booked(None),
    ]
    before = {row["id"]: row for row in everything(await world.rows())}

    result = await world.store(lot)

    assert result == StorageResult(
        inserted=2, complete=False, updated=1, incomplete=1, conflicts=3
    )
    after = {row["id"]: row for row in everything(await world.rows())}
    changed = [id_ for id_, row in before.items() if after[id_] != row]
    assert [before[id_]["entry_reference"] for id_ in changed] == ["ref-2"]
    new = [row for id_, row in after.items() if id_ not in before]
    assert {row["entry_reference"] for row in new} == {"ref-4", None}

    again = await world.store(lot)
    assert again == StorageResult(
        inserted=0, complete=False, unchanged=3, incomplete=1, conflicts=3
    )


async def test_an_unknown_state_is_kept_as_the_bank_says_it(world: World) -> None:
    await world.store([answer(status="HOLD"), answer("ref-2", status="OTHR")])

    assert {row.status for row in await world.rows()} == {"HOLD", "OTHR"}


async def test_a_reference_is_only_of_its_account(world: World) -> None:
    for account in (world.second, world.foreign):
        await world.store([pending()], account)

    result = await world.store([booked()])

    assert result == StorageResult(inserted=1, complete=True)
    for account in (world.second, world.foreign):
        assert [row.status for row in await world.rows(account)] == ["PDNG"]


@pytest.mark.parametrize("reference", ["ref-1", None])
async def test_a_row_of_another_holder_is_never_changed(
    world: World, reference: str | None
) -> None:
    """The application never leaves one in the account of somebody else."""
    async with world.sessions() as db:
        db.add(
            Transaction(
                account_id=world.main.id,
                user_id=world.foreign.user_id,
                entry_reference=reference,
                status="PDNG",
                amount=Decimal("-20.00"),
                credit_debit_indicator="DBIT",
                date=date(2026, 3, 30),
                description="Kiosk Inventado",
            )
        )
        await db.commit()
    before = everything(await world.rows())

    result = await world.store([pending(), booked()])

    assert result == StorageResult(inserted=1, complete=True)
    after = everything(await world.rows())
    assert before[0] in after


# ── In bulk ──────────────────────────────────────────────────────────────────


async def test_many_confirmations_take_few_queries(world: World) -> None:
    days = [f"2026-03-{1 + i // 50:02d}" for i in range(1200)]
    amounts = [f"{1 + i % 50}.00" for i in range(1200)]
    first = [pending(f"r{i}", amount=amounts[i], day=days[i]) for i in range(1200)]
    final = [booked(f"r{i}", amount=amounts[i], text="Otra") for i in range(1200)]
    assert (await world.store(first)).inserted == 1200

    with record_queries(world.sessions.kw["bind"]) as log:
        assert (await world.store(final)).updated == 1200

    # Three batches to read, three to lock, those of the categories and the writing.
    assert len(log.statements) < 20
    assert {row.status for row in await world.rows()} == {"BOOK"}
    assert await world.store(final) == StorageResult(
        inserted=0, complete=True, unchanged=1200
    )


# ── What reports and budgets add up ──────────────────────────────────────────


async def spent(world: World, month: int) -> tuple[Decimal, Decimal]:
    """In a category, according to the reports and to the budget of the month."""
    async with world.sessions() as db:
        user_id = world.main.user_id
        report = await get_spending_by_category(
            db, user_id, PeriodEnum.month, date(2026, month, 15)
        )
        budgets = await get_monthly_summary(db, user_id, month, 2026)
        return report.total_spending, budgets.total_spent


async def test_a_payment_at_the_end_of_the_month_counts_once(world: World) -> None:
    """With the reference repeated in another account and for another holder."""
    async with world.sessions() as db:
        db.add_all(
            Budget(
                user_id=world.main.user_id,
                category_id=world.category_id,
                amount_limit=100,
                month=month,
                year=2026,
            )
            for month in (3, 4)
        )
        await db.commit()
    for account in (world.second, world.foreign):
        await world.store([pending(amount="50.00", day="2026-02-27")], account)
    elsewhere = [
        everything(await world.rows(each)) for each in (world.second, world.foreign)
    ]
    await world.store([pending()])
    row = await world.one()
    await decide(world, row.id, world.category_id)
    assert await spent(world, 3) == (Decimal("20.00"), Decimal("20.00"))
    assert await spent(world, 4) == (0, 0)

    for lot in ([pending(), booked()], [booked()], [booked(), pending()]):
        await world.store(lot)

        assert (await world.one()).id == row.id
        assert await spent(world, 3) == (0, 0)
        assert await spent(world, 4) == (Decimal("18.00"), Decimal("18.00"))

    assert elsewhere == [
        everything(await world.rows(each)) for each in (world.second, world.foreign)
    ]


# ── Without an identity: nothing is guessed ──────────────────────────────────


@pytest.mark.parametrize(
    ("first", "second"),
    [
        (pending(None), booked(None)),
        (pending("ref-1"), booked(None)),
        (pending(None), booked("ref-1")),
        (pending("ref-1"), booked("ref-2")),
        # The same amount, but one day later.
        (pending(None), booked(None, amount="20.00", day="2026-03-31")),
    ],
)
async def test_similar_movements_stay_apart(
    world: World, first: dict[str, Any], second: dict[str, Any]
) -> None:
    """The expense counts twice: it is what the diagnosis reports, not an oversight."""
    await world.store([first])
    before = await world.one()
    await decide(world, before.id, world.category_id)

    for _ in range(2):
        await world.store([second])

    rows = await world.rows()
    assert [row.status for row in rows] == ["PDNG", "BOOK"]
    assert rows[0].id == before.id
    assert rows[0].amount == Decimal("-20.00")
    assert not rows[1].is_manually_corrected
    assert rows[1].category_id != world.category_id


@pytest.mark.parametrize("references", [("ref-1", "ref-2"), (None, None)])
async def test_two_equal_purchases_are_two_movements(
    world: World, references: tuple[str | None, str | None]
) -> None:
    lot = [booked(reference) for reference in references]
    for _ in range(3):
        await world.store(lot)

    rows = await world.rows()
    assert len(rows) == 2
    assert {row.entry_reference for row in rows} == set(references)


async def test_blank_remittance_preserves_the_automatic_decision(world: World) -> None:
    await world.store([pending(text="MERCADONA")])
    before = await world.one()
    assert before.categorization_method == "global_dict"

    await world.store([booked(remittance_information=["  ", None, "\t"])])

    after = await world.one()
    assert after.status == "BOOK"
    assert after.description == before.description
    assert after.category_id == before.category_id
    assert after.categorization_method == "global_dict"


async def test_bad_optional_fields_do_not_undo_other_movements(world: World) -> None:
    await world.store([pending(creditor_name="Previous")])
    before = await world.one()
    bad = {
        "creditor_name": "x" * 201,
        "debtor_name": "y" * 201,
        "bank_transaction_code": "a" * 51,
        "merchant_category_code": "b" * 11,
    }
    result = await world.store([booked(**bad), booked("new", **bad), booked("ok")])

    assert (result.updated, result.inserted) == (1, 2)
    rows = {row.entry_reference: row for row in await world.rows()}
    assert rows["ref-1"].id == before.id
    assert rows["ref-1"].creditor_name == "Previous"
    assert all(row.status == "BOOK" for row in rows.values())
    assert all(getattr(rows["new"], name) is None for name in bad)


async def test_unstorable_identity_and_amount_do_not_poison_a_batch(
    world: World,
) -> None:
    result = await world.store(
        [
            booked("x" * 101),
            booked("r\x00"),
            booked("wrong", currency="EURO"),
            booked("amount", amount="9999999999.995"),
            booked("huge", amount="1e1000"),
            booked("ok"),
        ]
    )
    assert not result.complete and result.incomplete == 5
    assert (await world.one()).entry_reference == "ok"


async def test_heterogeneous_confirmations_are_written_by_column_set(
    world: World,
) -> None:
    await world.store([pending(f"r{i}") for i in range(1200)])
    lot = [
        booked(f"r{i}", value_date="2026-04-03" if i % 2 else None) for i in range(1200)
    ]
    with record_queries(world.sessions.kw["bind"]) as log:
        assert (await world.store(lot)).updated == len(lot)
    assert sum(sql.startswith("UPDATE transactions") for sql in log.statements) <= 2
    assert len(log.statements) < 20
    rows = await world.rows()
    assert sum(row.value_date is not None for row in rows) == 600
    assert {row.status for row in rows} == {"BOOK"}


async def test_earlier_rejection_cannot_block_a_later_booking(world: World) -> None:
    await world.store([answer(None, status="RJCT")])
    before = everything(await world.rows())
    await world.store([pending()])
    for _ in range(2):
        await world.store([booked()])
    rows = await world.rows()
    assert before[0] in everything(rows)
    assert [(row.entry_reference, row.status) for row in rows] == [
        (None, "RJCT"),
        ("ref-1", "BOOK"),
    ]


async def test_failure_after_a_group_reverts_even_flushed_changes(world: World) -> None:
    from sqlalchemy import event

    from app.banking.models import BankAccount
    from app.transactions.service import store_transactions

    await world.store([pending(), pending("second")])
    before = everything(await world.rows())
    engine = world.sessions.kw["bind"].sync_engine
    writes = 0

    def fail(_conn: Any, _cur: Any, sql: str, *_: Any) -> None:
        nonlocal writes
        if sql.startswith("UPDATE transactions"):
            writes += 1
            if writes == 2:
                raise RuntimeError("Failure after writing both groups")

    async with world.sessions() as db:
        account = await db.get_one(BankAccount, world.main.id)
        event.listen(engine, "after_cursor_execute", fail)
        try:
            with pytest.raises(RuntimeError, match="both groups"):
                await store_transactions(
                    db,
                    account,
                    [
                        booked(),
                        booked("second", value_date="2026-04-04"),
                        booked("new"),
                    ],
                )
        finally:
            event.remove(engine, "after_cursor_execute", fail)
        await db.commit()
    assert writes == 2
    assert everything(await world.rows()) == before


async def test_payments_that_compete_for_a_row_are_stored_once_each(
    world: World,
) -> None:
    await world.store([pending(None)])
    row = await world.one()
    lot = [pending("a"), booked("a"), pending("b"), booked("b", amount="17.00")]

    first = await world.store(lot)
    assert (first.inserted, first.updated, first.conflicts) == (1, 1, 0)
    once = everything(await world.rows())
    for order in (lot, lot[::-1]):
        assert await world.store(order) == StorageResult(
            inserted=0, complete=True, unchanged=2
        )
    rows = await world.rows()
    assert everything(rows) == once
    assert row.id in {each.id for each in rows}
    assert {each.entry_reference: each.amount for each in rows} == {
        "a": Decimal("-18.00"),
        "b": Decimal("-17.00"),
    }


async def test_payments_that_compete_for_the_row_of_the_user_never_get_it(
    world: World,
) -> None:
    """Which one the user had seen is not known, and will not be known later."""
    await world.store([pending(None)])
    row = await world.one()
    await decide(world, row.id, world.category_id)
    before = everything(await world.rows())
    lot = [pending("a"), booked("a"), pending("b"), booked("b", amount="17.00")]

    first = await world.store(lot)
    assert (first.inserted, first.updated, first.conflicts) == (1, 0, 1)
    assert before[0] in everything(await world.rows())

    once = everything(await world.rows())
    for order in (lot, lot[::-1]):
        again = await world.store(order)
        assert again == StorageResult(
            inserted=0, complete=True, unchanged=1, conflicts=1
        )
    assert everything(await world.rows()) == once


async def test_a_stored_rival_still_counts_when_only_it_could_be_another_row(
    world: World,
) -> None:
    """a and c have their own rows after the first download, and only they could be the
    booked one. If nobody looked for it again, b would seem to be the pending one."""
    booking = answer(None, "20.00", "BOOK")
    await world.store([pending("a"), pending(None, amount="19.00"), booking])
    lot = [
        *(pending(name, amount="19.00") for name in "abc"),
        answer("a", "20.00", "BOOK"),
        answer("b", "19.00", "BOOK"),
        answer("c", "19.00", "BOOK"),
        pending("c"),
    ]
    first = await world.store(lot)
    assert (first.inserted, first.updated, first.conflicts) == (1, 1, 1)
    once = everything(await world.rows())
    for order in (lot, lot[::-1]):
        assert await world.store(order) == StorageResult(
            inserted=0, complete=True, unchanged=2, conflicts=1
        )
    assert everything(await world.rows()) == once


@pytest.mark.parametrize("link", ["outflow", "inflow", "recurring", "not recurring"])
async def test_what_points_to_a_row_does_not_change_its_payment(
    world: World, link: str
) -> None:
    indicator = "CRDT" if link == "inflow" else "DBIT"
    await world.store([booked(None, indicator=indicator)])
    row = await world.one()
    user_id = world.main.user_id
    async with world.sessions.begin() as db:
        if link in ("outflow", "inflow"):
            half = {f"{link}_id": row.id}
            db.add(Transfer(user_id=user_id, reason="manual", **half))
        else:
            charge = RecurringCharge(
                user_id=user_id,
                merchant_key="kiosk",
                display_name="Kiosk",
                amount=Decimal("18.00"),
                periodicity="monthly",
                next_predicted_date=row.date,
                last_seen_date=row.date,
            )
            db.add(charge)
            await db.flush()
            pointer = RecurringOccurrence if link == "recurring" else RecurringExclusion
            db.add(pointer(user_id=user_id, charge_id=charge.id, transaction_id=row.id))

    lot = [booked(name, indicator=indicator) for name in ("a", "b")]
    for times in range(3):
        result = await world.store(lot)
        assert (result.updated, result.conflicts) == (0, 1)
        assert result.inserted == (not times)
    assert {each.id: each.entry_reference for each in await world.rows()}[
        row.id
    ] is None
