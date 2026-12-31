"""When the links of the refunds are made, kept and removed."""

import uuid
from collections.abc import AsyncGenerator
from unittest.mock import AsyncMock, patch

import pytest
from fastapi import HTTPException
from sqlalchemy import event, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.banking.models import BankAccount
from app.categories.history import commit_for
from app.categories.models import Category
from app.refunds import backfill, service
from app.refunds.models import Refund
from app.refunds.service import match_refunds, reject_refund, restore_refund
from app.transactions.models import Transaction
from app.transactions.service import _find_linked
from app.transfers.models import Transfer
from app.transfers.service import link_transfer, reject_transfer
from tests.conftest import engine_test
from tests.refunds.factories import answer, links, movement, sync
from tests.transfers.factories import add_account, add_user


@pytest.fixture
async def db() -> AsyncGenerator[AsyncSession, None]:
    # Without autoflush, as in production.
    maker = async_sessionmaker(engine_test, expire_on_commit=False, autoflush=False)
    async with maker() as session:
        await session.execute(text("PRAGMA foreign_keys = ON"))
        yield session


@pytest.fixture
async def account(db: AsyncSession) -> BankAccount:
    account = await add_account(db, await add_user(db), "Uno")
    await db.commit()
    return account


async def add_pair(
    db: AsyncSession, account: BankAccount
) -> tuple[Transaction, Transaction]:
    charge, refund = movement(account, "-20.00"), movement(account, "20.00", 2)
    db.add_all([charge, refund])
    await db.flush()
    return charge, refund


# ── What is stored ────────────────────────────────────────────────────────────


async def test_each_refund_is_stored_with_its_charge(
    db: AsyncSession, account: BankAccount
) -> None:
    charge, refund = await add_pair(db, account)
    bill = movement(account, "-500.00", text="RECIBO CASA", code="PMDD")
    returned = movement(account, "500.00", 2, "RECIBO CASA", "UPDD")
    unknown = movement(account, "7.00", 3)
    income = movement(account, "900.00", 3, "NOMINA", "SALA")
    db.add_all([bill, returned, unknown, income])
    await db.flush()

    await match_refunds(db, account.user_id)

    assert await links(db, account.user_id) == {
        (refund.id, charge.id, "refund"),
        (returned.id, bill.id, "returned"),
        (unknown.id, None, "refund"),
    }


async def test_doing_it_again_writes_nothing(
    db: AsyncSession, account: BankAccount
) -> None:
    await add_pair(db, account)
    db.add(movement(account, "7.00", 3))
    await db.flush()
    await match_refunds(db, account.user_id)
    await db.commit()
    written: list[str] = []

    def note(_c: object, _cursor: object, statement: str, *_: object) -> None:
        if not statement.lstrip().upper().startswith(("SELECT", "BEGIN")):
            written.append(statement)

    event.listen(engine_test.sync_engine, "before_cursor_execute", note)
    try:
        await match_refunds(db, account.user_id)
    finally:
        event.remove(engine_test.sync_engine, "before_cursor_execute", note)

    assert written == []


async def test_only_what_counts_is_linked(
    db: AsyncSession, account: BankAccount
) -> None:
    """Neither a disconnected bank, nor an investment, nor what is still pending."""
    old = await add_account(db, account.user_id, "Dos", status="disconnected")
    await add_pair(db, old)
    investment = Category(name="Inversión", type="expense", icon="x")
    db.add(investment)
    await db.flush()
    refund = movement(account, "30.00", 2)
    pending = movement(account, "40.00", 2, status="PDNG")
    db.add_all(
        [
            movement(account, "-30.00", category_id=investment.id),
            refund,
            movement(account, "-40.00"),
            pending,
        ]
    )
    await db.flush()

    await match_refunds(db, account.user_id)

    assert await links(db, account.user_id) == {(refund.id, None, "refund")}


async def test_the_category_decides_if_an_income_may_be_a_refund(
    db: AsyncSession, account: BankAccount
) -> None:
    """The one of the system, and not one of the user with the same name."""
    system = Category(name="Devoluciones", type="income", icon="x")
    own = Category(
        name="Devoluciones",
        type="income",
        icon="x",
        is_custom=True,
        user_id=account.user_id,
    )
    expense = Category(name="Alimentación", type="expense", icon="x")
    db.add_all([system, own, expense])
    await db.flush()
    refunds = [
        movement(account, f"{amount}.00", category_id=category.id)
        for amount, category in ((1, system), (2, own), (3, expense))
    ]
    db.add_all(refunds)
    await db.flush()

    await match_refunds(db, account.user_id)

    assert {refund for refund, *_ in await links(db, account.user_id)} == {
        refunds[0].id
    }


async def test_new_categories_in_bulk_are_stored_with_their_links(
    db: AsyncSession, account: BankAccount
) -> None:
    """What the commands that change the categories of the history do."""
    clothes, food = [
        Category(name=name, type="expense", icon="x")
        for name in ("Ropa", "Alimentación")
    ]
    db.add_all([clothes, food])
    await db.flush()
    one = movement(account, "-20.00", 0, "Uno", category_id=clothes.id)
    other = movement(account, "-20.00", 1, "Dos", category_id=food.id)
    refund = movement(account, "20.00", 2, "Movimiento")
    db.add_all([one, other, refund])
    await db.flush()
    await match_refunds(db, account.user_id)
    assert await links(db, account.user_id) == {(refund.id, None, "refund")}

    one.category_id = food.id
    await commit_for(db, None, {account.user_id})

    assert await links(db, account.user_id) == {(refund.id, other.id, "refund")}


async def test_another_user_is_not_touched(
    db: AsyncSession, account: BankAccount
) -> None:
    other = await add_account(db, await add_user(db), "Uno")
    # Neither their charge is of this refund, nor their refund is linked now.
    db.add_all([movement(other, "-20.00"), movement(account, "20.00", 2)])
    await add_pair(db, other)

    await match_refunds(db, account.user_id)

    assert [charge for _, charge, _ in await links(db, account.user_id)] == [None]
    assert await links(db, other.user_id) == set()


# ── What changes later ────────────────────────────────────────────────────────


@pytest.mark.parametrize("which", ["charge", "refund"])
@pytest.mark.parametrize("change", ["cancelled", "transfer"])
async def test_the_link_goes_when_one_of_them_no_longer_counts(
    db: AsyncSession, account: BankAccount, which: str, change: str
) -> None:
    charge, refund = await add_pair(db, account)
    await match_refunds(db, account.user_id)
    changed = charge if which == "charge" else refund

    if change == "cancelled":
        changed.status = "CNCL"
        await db.flush()
        await match_refunds(db, account.user_id)
    else:
        await link_transfer(db, account.user_id, changed.id, None)

    # The bank still says that it is a refund, although its charge is not one now.
    left = {(refund.id, None, "refund")} if which == "charge" else set()
    assert await links(db, account.user_id) == left

    if change == "transfer":
        transfer_id = await db.scalar(select(Transfer.id))
        assert transfer_id
        await reject_transfer(db, account.user_id, transfer_id)
        assert await links(db, account.user_id) == {(refund.id, charge.id, "refund")}


async def test_a_better_charge_takes_the_place_of_the_other(
    db: AsyncSession, account: BankAccount
) -> None:
    """Two refunds exchange their charges, and nothing is repeated meanwhile."""
    first = movement(account, "-20.00")
    late, early = movement(account, "20.00", 9), movement(account, "20.00", 8)
    db.add_all([first, late])
    await db.flush()
    await match_refunds(db, account.user_id)
    assert await links(db, account.user_id) == {(late.id, first.id, "refund")}

    second = movement(account, "-20.00", 9)
    db.add_all([early, second])
    await db.flush()
    await match_refunds(db, account.user_id)

    assert await links(db, account.user_id) == {
        (early.id, first.id, "refund"),
        (late.id, second.id, "refund"),
    }


# ── What the user says ────────────────────────────────────────────────────────


async def test_a_rejection_stays_until_the_user_takes_it_back(
    db: AsyncSession, account: BankAccount
) -> None:
    charge, refund = await add_pair(db, account)
    user_id = account.user_id
    await match_refunds(db, user_id)
    rejected = {(refund.id, None, "rejected")}

    for _ in range(2):
        await reject_refund(db, user_id, refund.id)
        assert await links(db, user_id) == rejected
    await match_refunds(db, user_id)
    assert await links(db, user_id) == rejected

    for _ in range(2):
        await restore_refund(db, user_id, refund.id)
        assert await links(db, user_id) == {(refund.id, charge.id, "refund")}


async def test_a_rejection_survives_the_deletion_of_its_charge(
    db: AsyncSession, account: BankAccount
) -> None:
    charge, refund = await add_pair(db, account)
    await match_refunds(db, account.user_id)
    await reject_refund(db, account.user_id, refund.id)

    await db.delete(charge)
    await db.flush()

    assert await links(db, account.user_id) == {(refund.id, None, "rejected")}


async def test_the_charge_of_a_rejection_is_free_for_another_refund(
    db: AsyncSession, account: BankAccount
) -> None:
    charge, refund = await add_pair(db, account)
    other = movement(account, "20.00", 4)
    db.add(other)
    await db.flush()
    await match_refunds(db, account.user_id)

    await reject_refund(db, account.user_id, refund.id)

    assert await links(db, account.user_id) == {
        (refund.id, None, "rejected"),
        (other.id, charge.id, "refund"),
    }
    await restore_refund(db, account.user_id, refund.id)
    assert await links(db, account.user_id) == {
        (refund.id, charge.id, "refund"),
        (other.id, None, "refund"),
    }


@pytest.mark.parametrize("decide", [reject_refund, restore_refund])
async def test_only_an_income_of_the_user_is_rejected(
    db: AsyncSession, account: BankAccount, decide: object
) -> None:
    charge, refund = await add_pair(db, account)
    stranger = await add_user(db)
    await match_refunds(db, account.user_id)
    before = await links(db, account.user_id)

    for user_id, id_ in (
        (stranger, refund.id),
        (account.user_id, charge.id),
        (account.user_id, uuid.uuid4()),
    ):
        with pytest.raises(HTTPException) as error:
            await decide(db, user_id, id_)  # type: ignore[operator]
        assert error.value.status_code == 404
    assert await links(db, account.user_id) == before


async def test_only_a_rejection_protects_a_movement_from_the_bank(
    db: AsyncSession, account: BankAccount
) -> None:
    """Wallo links the others again, so the bank can still change their movements."""
    charge, refund = await add_pair(db, account)
    ids = {charge.id, refund.id}
    await match_refunds(db, account.user_id)
    assert await _find_linked(db, ids) == set()

    await reject_refund(db, account.user_id, refund.id)
    assert await _find_linked(db, ids) == {refund.id}


# ── After each sync ───────────────────────────────────────────────────────────


@pytest.mark.parametrize("amounts", [("-20.00", "20.00"), ("20.00", "-20.00")])
async def test_it_is_linked_when_both_have_come(
    db: AsyncSession, account: BankAccount, amounts: tuple[str, str]
) -> None:
    async def statuses() -> list[tuple[bool, str]]:
        found = await links(db, account.user_id)
        return [(charge is not None, status) for _, charge, status in found]

    def bill(amount: str) -> dict[str, object]:
        text = "RECIBO CASA" if amount[0] == "-" else "DEVOLUCION RECIBO CASA"
        return answer(
            amount,
            days=0 if amount[0] == "-" else 2,
            reference=amount,
            remittance_information=text,
            bank_transaction_code=None,
        )

    await sync(db, account, bill(amounts[0]))
    # Without its charge, it is already known that it gives something back.
    is_first = amounts[0] == "20.00"
    assert await statuses() == ([(False, "refund")] if is_first else [])

    for _ in range(2):
        await sync(db, account, *map(bill, amounts))
        assert await statuses() == [(True, "returned")]


async def test_a_sync_does_not_link_again_what_was_rejected(
    db: AsyncSession, account: BankAccount
) -> None:
    sent = [answer("-20.00", reference="a"), answer("20.00", 2, reference="b")]
    await sync(db, account, *sent)
    [(refund, *_)] = await links(db, account.user_id)
    await reject_refund(db, account.user_id, refund)

    await sync(db, account, *sent)

    assert await links(db, account.user_id) == {(refund, None, "rejected")}


async def test_a_failure_keeps_the_movements_and_the_links_before(
    db: AsyncSession, account: BankAccount
) -> None:
    await sync(db, account, answer("-20.00"), answer("20.00", 2))
    before = await links(db, account.user_id)
    assert len(before) == 1

    with (
        patch.object(service, "find_refunds", side_effect=RuntimeError),
        patch(
            "app.recurring_charges.service.detect_and_upsert", new=AsyncMock()
        ) as detect,
    ):
        await sync(db, account, answer("-30.00"), answer("30.00", 2))

    detect.assert_awaited_once()
    assert len((await db.scalars(select(Transaction.id))).all()) == 4
    assert await links(db, account.user_id) == before


# ── The command ───────────────────────────────────────────────────────────────


async def test_the_command_only_stores_with_apply(
    db: AsyncSession, account: BankAccount, capsys: pytest.CaptureFixture[str]
) -> None:
    housing = Category(name="Vivienda", type="expense", icon="x")
    own = Category(
        name="Secreta",
        type="expense",
        icon="x",
        is_custom=True,
        user_id=account.user_id,
    )
    db.add_all([housing, own])
    await db.flush()
    db.add_all(
        [
            movement(account, "-512.34", 0, "RECIBO CASA", "PMDD", category_id=c.id)
            for c in (housing, own)
        ]
        + [movement(account, "512.34", 2, "DEVOLUCION RECIBO CASA", "UPDD")]
        + [movement(account, "-20.00", category_id=own.id), movement(account, "20.00")]
        + [movement(account, "33.00", 1, "BIZUM DE ANA, CONCEPTO DEVOLUCION", "x")]
    )
    await db.commit()

    await backfill.run(db)

    shown = capsys.readouterr().out
    assert await links(db, account.user_id) == set()
    assert shown == (
        "Parejas por clase: 1\n"
        "  refund, compra: 1\n"
        "Parejas por mes: 1\n"
        "  2025-11: 1\n"
        "Parejas por categoría del cobro: 1\n"
        "  personalizada: 1\n"
        "Parejas por categoría de la entrada: 1\n"
        "  sin categoría: 1\n"
        "Sin cobro, pero son devoluciones (sin asignar): 1\n"
        "  recibo, varios cobros iguales, de categoría distinta o sin ella: 1\n"
        "Candidatas que siguen siendo un ingreso: 1\n"
        "  compra, es transferencia, persona, nómina, intereses, efectivo o "
        "recarga: 1\n"
        "No se ha guardado nada.\n"
    )

    await backfill.run(db, apply=True)

    again = capsys.readouterr().out
    assert again == shown.replace("No se ha guardado nada.", "Guardado.")
    await db.rollback()
    stored = await db.scalars(select(Refund.status))
    assert stored.all() == ["refund", "refund"]


@pytest.mark.parametrize(("arguments", "apply"), [([], False), (["--apply"], True)])
def test_the_options_of_the_command(arguments: list[str], apply: bool) -> None:
    assert backfill.should_apply(arguments) is apply
