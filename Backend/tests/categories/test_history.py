"""Deciding again the categories of what is already stored, and going back."""

import uuid
from collections.abc import AsyncGenerator
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import delete, func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.models import User
from app.banking.models import BankAccount
from app.categories import history
from app.categories.history import apply, parse_arguments, preview, undo
from app.categories.merchant_model import Answer, ModelUnavailableError
from app.categories.merchant_profiles import ROUND_SIZE, run_round
from app.categories.models import Category, CategoryRun, Merchant
from app.categories.seed import seed_default_categories
from app.categories.service import correct_category
from app.exchange_rates.models import ExchangeRate
from app.reports.schemas import PeriodEnum
from app.reports.service import get_income_vs_expenses, get_spending_by_category
from app.transactions.models import Transaction
from app.transactions.schemas import TransactionCategoryUpdate
from app.transactions.service import update_transaction_category
from app.transfers.models import Transfer
from tests.banking.test_dashboard_cache import FakeRedis
from tests.categories.test_cascade import movement
from tests.categories.test_merchant_profiles import FakeModel, raw, sync
from tests.conftest import TestSessionLocal
from tests.transfers.factories import add_account, add_user

TODAY = date.today()
FIELDS = (
    "category_id",
    "categorization_method",
    "confidence_score",
    "suggested_category_id",
    "suggested_confidence_score",
    "suggested_categorization_method",
    "is_manually_corrected",
    "merchant_key",
)
FUN = FakeModel(Answer("Ocio", 0.9, None))


@pytest.fixture
async def db() -> AsyncGenerator[AsyncSession, None]:
    async with TestSessionLocal() as session:
        await seed_default_categories(session)
        yield session


async def category(db: AsyncSession, name: str) -> uuid.UUID:
    id_ = await db.scalar(select(Category.id).where(Category.name == name))
    assert id_ is not None
    return id_


@dataclass
class Books:
    """Movements as the previous versions left them: without the key of their shop."""

    user_id: uuid.UUID
    spain: BankAccount
    denmark: BankAccount
    movements: dict[str, uuid.UUID]


async def add_old(
    db: AsyncSession,
    account: BankAccount,
    description: str,
    amount: str = "-10.00",
    *,
    has: str | None = None,
    method: str | None = None,
    code: str = "CARD_PAYMENT",
    status: str = "BOOK",
    by_hand: bool = False,
) -> uuid.UUID:
    old = movement(account, description, amount, code=code)
    old.date = TODAY
    old.status = status
    old.category_id = await category(db, has) if has else None
    old.categorization_method = method
    old.confidence_score = 0.9 if has else None
    old.is_manually_corrected = by_hand
    db.add(old)
    await db.flush()
    return old.id


@pytest.fixture
async def books(db: AsyncSession) -> Books:
    user_id = await add_user(db)
    spain = await add_account(db, user_id, "Banco Uno")
    denmark = await add_account(db, user_id, "Banco Dos", currency="DKK")
    gone = await add_account(db, user_id, "Banco Tres", status="disconnected")
    db.add(ExchangeRate(currency="DKK", rate_date=TODAY, rate=Decimal("7.5")))
    old = {
        "gap": await add_old(db, spain, "Kiosk Zurbax"),
        "same shop": await add_old(db, denmark, "KIOSK ZURBAX", "-75.00"),
        "wrong": await add_old(
            db, spain, "To Ana Netflix", has="Suscripciones", method="global_dict",
            code="TRANSFER",
        ),
        "no longer known": await add_old(
            db, spain, "PAYPAL EUROPE", has="Otros gastos", method="global_dict",
            code="DIRECT_DEBIT",
        ),
        "income": await add_old(db, spain, "De Ana", "300.00", code="TRANSFER"),
        # The user decided these.
        "learned": await add_old(
            db, spain, "Tiendex Sabida", has="Regalos", method="merchant_map"
        ),
        "corrected": await add_old(
            db, spain, "Tiendex Otra", has="Salud", method="manual", by_hand=True
        ),
        "left blank": await add_old(db, spain, "Kiosk Zurbax", by_hand=True),
        # And these are not of the history.
        "pending": await add_old(db, spain, "Kiosk Zurbax", status="PDNG"),
        "disconnected": await add_old(db, gone, "Kiosk Zurbax"),
        "transfer": await add_old(db, spain, "Kiosk Zurbax", "-500.00"),
    }  # fmt: skip
    db.add(Transfer(user_id=user_id, outflow_id=old["transfer"], reason="manual"))
    await db.commit()
    return Books(user_id, spain, denmark, old)


@pytest.fixture
async def account_of_nobody_else(db: AsyncSession) -> BankAccount:
    return await add_account(db, await add_user(db), "Banco Uno")


async def state(db: AsyncSession) -> dict[uuid.UUID, tuple[object, ...]]:
    columns = [getattr(Transaction, field) for field in FIELDS]
    return {
        id_: tuple(values)
        for id_, *values in await db.execute(select(Transaction.id, *columns))
    }


async def categories(db: AsyncSession, books: Books) -> dict[str, str | None]:
    rows = await db.execute(
        select(Transaction.id, Category.name).outerjoin(
            Category, Category.id == Transaction.category_id
        )
    )
    names = {id_: name for id_, name in rows}
    return {what: names[id_] for what, id_ in books.movements.items()}


async def spending(db: AsyncSession, books: Books) -> dict[str, object]:
    report = await get_income_vs_expenses(db, books.user_id, PeriodEnum.year, None)
    return report.model_dump()


async def last_run(db: AsyncSession) -> int:
    id_ = await db.scalar(select(func.max(CategoryRun.id)))
    assert id_ is not None
    return id_


BEFORE = {
    "gap": None,
    "same shop": None,
    "wrong": "Suscripciones",
    "no longer known": "Otros gastos",
    "income": None,
    "learned": "Regalos",
    "corrected": "Salud",
    "left blank": None,
    "pending": None,
    "disconnected": None,
    "transfer": None,
}
AFTER = BEFORE | {
    "gap": "Ocio",
    "same shop": "Ocio",
    "wrong": "Pagos a personas",
    "income": "Transferencias recibidas",
}


async def test_apply_and_undo(db: AsyncSession, books: Books) -> None:
    before, spent = await state(db), await spending(db, books)
    assert await categories(db, books) == BEFORE

    await apply(TestSessionLocal, FUN)

    assert await categories(db, books) == AFTER
    # Another category does not change how much was spent.
    assert await spending(db, books) == spent

    await undo(TestSessionLocal, await last_run(db))

    assert await state(db) == before
    assert await spending(db, books) == spent


async def test_only_the_shops_of_the_history_get_a_key(
    db: AsyncSession, books: Books
) -> None:
    """What the user decided is not even read again."""
    await apply(TestSessionLocal, FUN)

    keys = {id_: values[-1] for id_, values in (await state(db)).items()}
    assert {what: keys[id_] for what, id_ in books.movements.items() if keys[id_]} == {
        "gap": "KIOSK ZURBAX",
        "same shop": "KIOSK ZURBAX",
    }
    assert set(await db.scalars(select(Merchant.key))) == {"KIOSK ZURBAX"}


async def test_the_preview_changes_no_movement(
    db: AsyncSession, books: Books, capsys: pytest.CaptureFixture[str]
) -> None:
    before = await state(db)

    await preview(TestSessionLocal, FUN)

    assert await state(db) == before
    assert await db.scalar(select(func.count(CategoryRun.id))) == 0
    output = capsys.readouterr().out
    # What an account, a category and a month have in both cases.
    lines = [" ".join(line.split()) for line in output.splitlines()]
    assert "Banco Dos DKK 1 -10.00 € 1 -10.00 € 0 0.00 €" in lines
    assert "Ocio 0 0.00 € 2 -20.00 €" in lines
    assert f"{TODAY:%Y-%m} 7 -70.00 € 3 -30.00 € 1 -10.00 €" in lines
    assert "Suscripciones → Pagos a personas" in lines
    assert "TO ANA NETFLIX 1 -10.00 €" in lines
    # Wallo would not give it now, but it does not take it away.
    assert "Otros gastos 1 -10.00 €" in lines
    assert "KIOSK ZURBAX" not in output
    # The answers are ready for when it is applied.
    await apply(TestSessionLocal, None)
    assert await categories(db, books) == AFTER


async def test_applying_again_changes_nothing(db: AsyncSession, books: Books) -> None:
    await apply(TestSessionLocal, FUN)
    applied, run = await state(db), await last_run(db)

    await apply(TestSessionLocal, FUN)

    assert await state(db) == applied
    assert await last_run(db) == run


async def test_what_the_user_says_later_survives(
    db: AsyncSession, books: Books, capsys: pytest.CaptureFixture[str]
) -> None:
    ids = books.movements
    ids["third"] = await add_old(db, books.spain, "Kiosk Zurbax")
    ids["other"] = await add_old(db, books.spain, "Barex")
    ids["another"] = await add_old(db, books.spain, "Barex")
    await db.commit()
    await apply(TestSessionLocal, FUN)
    assert "Cambian de categoría 7 movimientos" in capsys.readouterr().out
    async with TestSessionLocal() as other:
        await correct_category(
            other,
            books.user_id,
            ids["gap"],
            await category(db, "Regalos"),
            apply_to_similar=True,
        )
        blank = (ids["other"], ids["no longer known"])
        for id_, name in (*((id_, None) for id_ in blank), (ids["wrong"], "Salud")):
            chosen = await category(db, name) if name else None
            await update_transaction_category(
                other, books.user_id, id_, TransactionCategoryUpdate(category_id=chosen)
            )
        await other.commit()

    await undo(TestSessionLocal, await last_run(db))

    assert await categories(db, books) == BEFORE | {
        "gap": "Regalos",
        "same shop": "Regalos",
        "third": "Regalos",
        # A correction reaches every movement of the shop, also out of the history.
        "pending": "Regalos",
        "disconnected": "Regalos",
        "transfer": "Regalos",
        "other": None,
        "no longer known": None,
        "wrong": "Salud",
        # Nobody said anything about this one.
        "another": None,
    }
    by_hand = {id_ for id_, values in (await state(db)).items() if values[-2]}
    assert {ids["gap"], *blank, ids["wrong"]} < by_hand
    # Four by hand and the other shop, but not the one that had never changed.
    assert "después: 5" in capsys.readouterr().out


async def test_the_background_task_leaves_the_history_alone(
    db: AsyncSession, books: Books
) -> None:
    before = await state(db)
    await preview(TestSessionLocal, FUN)
    await run_round(TestSessionLocal, FUN)
    assert await state(db) == before

    # A shop without an answer yet, that the task fills in after applying.
    late = await add_old(db, books.spain, "Barex")
    await db.commit()
    before = await state(db)
    await apply(TestSessionLocal, None)
    await run_round(TestSessionLocal, FUN)
    assert (await state(db))[late][0] == await category(db, "Ocio")

    await undo(TestSessionLocal, await last_run(db))
    await run_round(TestSessionLocal, FUN)

    assert await state(db) == before


async def test_every_shop_is_asked_for(db: AsyncSession, books: Books) -> None:
    letters = [f"Kiosk {a}{b}ex" for a in "ABCDEFGHIJK" for b in "ABCDEFGHIJK"]
    assert len(letters) > ROUND_SIZE
    for name in letters:
        await add_old(db, books.spain, name)
    await db.commit()
    model = FakeModel(FUN.answer)

    await preview(TestSessionLocal, model)

    asked = [name for batch in model.asked for name in batch]
    assert len(asked) == len(set(asked)) == len(letters) + 1


async def test_without_an_answer_it_goes_on_with_what_it_knows(
    db: AsyncSession, books: Books, capsys: pytest.CaptureFixture[str]
) -> None:
    await apply(TestSessionLocal, FakeModel(error=ModelUnavailableError("sin saldo")))

    assert await categories(db, books) == AFTER | {"gap": None, "same shop": None}
    output = capsys.readouterr().out
    assert "sin saldo" in output
    assert "Comercios sin respuesta: 1" in output


async def test_it_undoes_the_last_one_first(db: AsyncSession, books: Books) -> None:
    before = await state(db)
    await apply(TestSessionLocal, FUN)
    first = await last_run(db)
    await add_old(db, books.spain, "Barex")
    await db.commit()
    await apply(TestSessionLocal, FUN)
    second = await last_run(db)

    with pytest.raises(SystemExit, match=str(second)):
        await undo(TestSessionLocal, first)
    await undo(TestSessionLocal, second)
    await undo(TestSessionLocal, first)

    after = await state(db)
    assert {id_: after[id_] for id_ in before} == before
    with pytest.raises(SystemExit, match="No hay"):
        await undo(TestSessionLocal, first)


async def test_an_old_choice_without_its_mark_stays(
    db: AsyncSession, books: Books
) -> None:
    """Some versions wrote only the method."""
    chosen = {"has": "Salud", "method": "manual", "by_hand": False}
    alone = await add_old(db, books.spain, "Barex", **chosen)
    same_shop = await add_old(db, books.spain, "Kiosk Zurbax", **chosen)
    await db.commit()
    before = await state(db)

    await apply(TestSessionLocal, FUN)
    await correct_category(
        db,
        books.user_id,
        books.movements["gap"],
        await category(db, "Regalos"),
        apply_to_similar=True,
    )
    await db.commit()

    after = await state(db)
    assert after[alone] == before[alone]
    assert after[same_shop] == before[same_shop]
    assert (await categories(db, books))["same shop"] == "Regalos"


async def test_what_is_undone_stays_undone_until_somebody_applies(
    db: AsyncSession, books: Books
) -> None:
    """Also what arrived in this version, that already has its key."""
    # SQLite ignores ON DELETE CASCADE unless it is asked to enforce it.
    await db.execute(text("PRAGMA foreign_keys=ON"))
    [new] = await sync(db, books.spain, raw("Barex"))
    await preview(TestSessionLocal, FUN)
    before = await state(db)
    await apply(TestSessionLocal, None)
    applied = await state(db)
    assert applied[new] != before[new]
    await undo(TestSessionLocal, await last_run(db))

    for model in (None, FUN):
        await run_round(TestSessionLocal, model)
        assert await state(db) == before
    # The next ones do get it, and it was not a decision of the user.
    [later] = await sync(db, books.spain, raw("Barex"))
    await run_round(TestSessionLocal, FUN)
    assert (await state(db))[later] == applied[new]
    await apply(TestSessionLocal, FUN)
    assert (await state(db))[new] == applied[new]


async def test_it_can_be_undone_without_anybody_left(
    db: AsyncSession, account_of_nobody_else: BankAccount
) -> None:
    await add_old(db, account_of_nobody_else, "Barex")
    await db.commit()
    await apply(TestSessionLocal, FUN)
    run = await last_run(db)
    await db.execute(delete(Transaction))
    await db.execute(delete(User))
    await db.commit()

    await undo(TestSessionLocal, run)

    with pytest.raises(SystemExit, match="No hay"):
        await undo(TestSessionLocal, run)


async def test_the_preview_shows_what_changes_in_the_reports(
    db: AsyncSession, books: Books, capsys: pytest.CaptureFixture[str]
) -> None:
    """They leave the investments out, and what has no exchange rate."""
    unknown = await add_account(db, books.user_id, "Banco Uno", currency="ZZZ")
    twin = await add_account(db, books.user_id, "Banco Uno")
    await add_old(db, unknown, "Barex")
    await add_old(db, twin, "Barex", "-20.00")
    # The history does not have the pending ones, and the reports do.
    pending = books.movements["pending"]
    await db.execute(delete(Transaction).where(Transaction.id == pending))
    await db.commit()

    async def spent() -> str:
        report = await get_spending_by_category(
            db, books.user_id, PeriodEnum.year, None
        )
        return f"{-report.total_spending:.2f} €"

    before = await spent()
    await apply(TestSessionLocal, FakeModel(Answer("Inversión", 0.95, None)))

    output = capsys.readouterr().out
    lines = [" ".join(line.split()) for line in output.splitlines()]
    title = "Gasto en los informes, sin pendientes ahora después"
    [report] = [
        line
        for line in lines[lines.index(title) :]
        if line.startswith(f"{TODAY:%Y-%m}")
    ]
    assert before in report
    assert report.endswith(await spent())
    assert await spent() != before
    # Out of the totals, but not in silence.
    assert any(line.startswith("Sin cambio a euros") for line in lines)
    assert "Banco Uno ZZZ 1 -10.00 ZZZ" in lines
    assert any("Revisa estos" in line for line in lines)
    assert "BAREX: Sin categoría → Inversión 2 -20.00 €" in lines
    # Two accounts of the same bank and currency.
    accounts = [line for line in lines if line.startswith("Banco Uno EUR")]
    assert {line.split()[3] for line in accounts} == {"1", "2"}
    assert len(accounts) == 2


async def test_currencies_without_an_exchange_rate_are_not_added_up(
    db: AsyncSession, books: Books, capsys: pytest.CaptureFixture[str]
) -> None:
    """In the same account, whatever the currency of its last movement is."""
    travel = await add_account(db, books.user_id, "Banco Viajero")
    for amount, currency in (("-12", "ZZX"), ("-14", "ZZY"), ("-3", "ZZY")):
        each = movement(travel, "Barex", amount, code="CARD_PAYMENT")
        each.currency = currency
        db.add(each)
    db.add(movement(travel, "Barex", "-10", code="CARD_PAYMENT"))
    await db.commit()

    await preview(TestSessionLocal, None)

    lines = [" ".join(line.split()) for line in capsys.readouterr().out.splitlines()]
    assert [line for line in lines if line.startswith("Banco Viajero")] == [
        "Banco Viajero EUR 4 -10.00 € 4 -10.00 € 4 -10.00 €",
        "Banco Viajero EUR 1 -12.00 ZZX",
        "Banco Viajero EUR 2 -17.00 ZZY",
    ]


async def test_the_dashboard_is_computed_again(db: AsyncSession, books: Books) -> None:
    redis = FakeRedis()
    await preview(TestSessionLocal, FUN)
    assert redis.deleted == []
    for change in (apply(TestSessionLocal, FUN, redis), None):
        if change is None:
            change = undo(TestSessionLocal, await last_run(db), redis)
        await change
        assert redis.deleted == [f"dashboard:{books.user_id}"]
        redis.deleted.clear()


def test_the_options() -> None:
    assert parse_arguments([]) == parse_arguments(["--preview"])
    assert parse_arguments(["--apply"]).apply
    assert parse_arguments(["--undo", "7"]).undo == 7
    with pytest.raises(SystemExit):
        parse_arguments(["--apply", "--undo", "7"])


def test_what_undo_restores() -> None:
    """A new column about the category must be saved too."""
    about = {name for name in Transaction.__table__.c.keys() if "categor" in name}
    # The code of the bank, and a column that nothing uses.
    about -= {"merchant_category_code", "category"}
    assert about < set(history.RESTORED)
