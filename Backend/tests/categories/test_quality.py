"""The numbers that tell whether the categories are getting worse."""

import asyncio
import logging
import random
import string
import uuid
from collections.abc import AsyncGenerator
from datetime import date, datetime, timedelta, timezone

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.banking.models import BankAccount
from app.categories import quality
from app.categories.models import Category, Merchant
from app.categories.quality import Quality, measure, run_quality_checks
from app.categories.seed import seed_default_categories
from app.categories.service import correct_category
from app.transactions.models import Transaction
from app.transactions.schemas import TransactionCategoryUpdate
from app.transactions.service import update_transaction_category
from app.transfers.models import Transfer
from tests.categories.test_cascade import movement
from tests.conftest import TestSessionLocal
from tests.transfers.factories import add_account, add_user

FINE = Quality(
    assigned=100,
    changed=5,
    expenses=40,
    with_category=32,
    expenses_before=100,
    with_category_before=89,
    profiles_failed=0,
    profiles_waiting=0,
)


@pytest.fixture
async def db() -> AsyncGenerator[AsyncSession, None]:
    async with TestSessionLocal() as session:
        await seed_default_categories(session)
        yield session


@pytest.fixture
async def account(db: AsyncSession) -> BankAccount:
    return await add_account(db, await add_user(db), "Banco Inventado")


async def category(db: AsyncSession, name: str) -> uuid.UUID:
    id_ = await db.scalar(select(Category.id).where(Category.name == name))
    assert id_ is not None
    return id_


async def spend(
    db: AsyncSession,
    account: BankAccount,
    days_ago: int,
    *,
    has: str | None = None,
    method: str = "global_dict",
    status: str = "BOOK",
) -> Transaction:
    # Each one in its own shop, so that a correction does not reach the others.
    shop = "".join(random.choices(string.ascii_uppercase, k=12))  # noqa: S311
    expense = movement(account, f"Kiosk {shop}", code="CARD_PAYMENT")
    expense.date = date.today() - timedelta(days=days_ago)
    expense.status = status
    if has:
        expense.category_id = await category(db, has)
        expense.categorization_method = method
    db.add(expense)
    await db.flush()
    return expense


async def test_what_the_user_changed(db: AsyncSession, account: BankAccount) -> None:
    user = account.user_id
    movements = [await spend(db, account, 10, has="Ocio") for _ in range(4)]
    wrong, right, blank, _ = movements
    gap = await spend(db, account, 10)
    old = await spend(db, account, 91, has="Ocio")
    # Neither confirming a category nor filling a gap says that Wallo was wrong.
    for corrected, name in ((wrong, "Salud"), (right, "Ocio"), (gap, "Salud")):
        await correct_category(db, user, corrected.id, await category(db, name))
    await correct_category(db, user, old.id, await category(db, "Salud"))
    # The second time, what changes is what the user said.
    await correct_category(db, user, wrong.id, await category(db, "Ropa"))
    await update_transaction_category(
        db, user, blank.id, TransactionCategoryUpdate(category_id=None)
    )
    await db.commit()

    measured = await measure(db)

    # The one that nobody touched, the one that was right and the two that were wrong.
    assert (measured.assigned, measured.changed) == (4, 2)


async def test_the_expenses_with_a_category(
    db: AsyncSession, account: BankAccount
) -> None:
    gone = await add_account(db, account.user_id, "Otro", status="disconnected")
    for days_ago, has in ((0, "Ocio"), (29, None), (30, "Ocio"), (119, None)):
        await spend(db, account, days_ago, has=has)
    await spend(db, account, 60, has="Ocio")
    # None of these counts.
    await spend(db, account, 120)
    await spend(db, account, 5, status="PDNG")
    await spend(db, gone, 5)
    db.add(movement(account, "Nomina", "900.00"))
    transfer = await spend(db, account, 5)
    db.add(Transfer(user_id=account.user_id, outflow_id=transfer.id, reason="manual"))
    await db.commit()

    measured = await measure(db)

    assert (measured.with_category, measured.expenses) == (1, 2)
    assert (measured.with_category_before, measured.expenses_before) == (2, 3)


async def test_the_profiles_without_an_answer(db: AsyncSession) -> None:
    now = datetime.now(timezone.utc)
    for number, (status, hours) in enumerate(
        [("failed", 1), ("pending", 47), ("pending", 49), ("done", 90), ("unknown", 90)]
    ):
        db.add(
            Merchant(
                key=f"KIOSK {number}",
                name="Kiosk",
                payment_type="card",
                status=status,
                created_at=now - timedelta(hours=hours),
            )
        )
    await db.commit()

    measured = await measure(db)

    assert (measured.profiles_failed, measured.profiles_waiting) == (1, 1)


@pytest.mark.parametrize(
    ("changes", "expected"),
    [
        ({}, []),
        ({"changed": 6}, ["changed"]),
        ({"assigned": 50, "changed": 3}, ["changed"]),
        # Too few to tell.
        ({"assigned": 49, "changed": 49}, []),
        # From 89 % to 78 %.
        ({"with_category": 31}, ["coverage"]),
        # From 90 % to 80 %, which is the limit.
        (
            {
                "expenses": 10,
                "with_category": 8,
                "expenses_before": 10,
                "with_category_before": 9,
            },
            ["coverage"],
        ),
        ({"expenses": 0, "with_category": 0}, []),
        ({"expenses_before": 0, "with_category_before": 0}, []),
        ({"profiles_failed": 1}, ["profiles"]),
        ({"profiles_waiting": 1}, ["profiles"]),
    ],
)
def test_when_it_warns(changes: dict[str, int], expected: list[str]) -> None:
    assert Quality(**{**vars(FINE), **changes}).warnings == expected


async def test_the_log_has_only_counts(
    db: AsyncSession,
    account: BankAccount,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db.add(Merchant(key="KIOSK", name="Kiosk", payment_type="card", status="failed"))
    await spend(db, account, 1, has="Ocio")
    await db.commit()
    waits = []

    async def sleep(seconds: float) -> None:
        waits.append(seconds)
        if len(waits) == 2:
            raise asyncio.CancelledError

    monkeypatch.setattr(quality.asyncio, "sleep", sleep)
    with caplog.at_level(logging.INFO), pytest.raises(asyncio.CancelledError):
        await run_quality_checks(TestSessionLocal)

    assert waits == [7 * 24 * 60 * 60] * 2
    summary, warning = [each.getMessage() for each in caplog.records][:2]
    assert "assigned=1 changed=0" in summary
    assert warning == "category_quality_warning code=profiles"
    assert "kiosk" not in caplog.text.lower()


async def test_a_failure_does_not_stop_it(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def fail(_: AsyncSession) -> Quality:
        raise ValueError("something private")

    async def sleep(_: float) -> None:
        raise asyncio.CancelledError

    monkeypatch.setattr(quality, "measure", fail)
    monkeypatch.setattr(quality.asyncio, "sleep", sleep)
    with pytest.raises(asyncio.CancelledError):
        await run_quality_checks(TestSessionLocal)

    assert "category_quality_failed code=ValueError" in caplog.text
    assert "private" not in caplog.text


async def test_what_the_categories_say(
    db: AsyncSession, account: BankAccount, capsys: pytest.CaptureFixture[str]
) -> None:
    """Having many is not enough: some say little, and some are of the user."""
    for has, method in (
        ("Ocio", "global_dict"),
        ("Ocio", "merchant_map"),
        ("Efectivo retirado", "rule_based"),
        ("Pagos a personas", "rule_based"),
        ("Otros gastos", "manual"),
        (None, ""),
    ):
        await spend(db, account, 1, has=has, method=method)
    suggested = await spend(db, account, 1)
    suggested.suggested_category_id = await category(db, "Ocio")
    # One of the user says what they wanted, whatever it is called.
    own = Category(
        name="Otros gastos",
        icon="x",
        type="expense",
        is_custom=True,
        user_id=account.user_id,
    )
    db.add(own)
    await db.flush()
    mine = await spend(db, account, 1)
    mine.category_id = own.id
    mine.is_manually_corrected = True
    await spend(db, account, 91, has="Ocio")
    await db.commit()

    coverage = await quality.measure_coverage(db)

    assert coverage == {
        ("para qué fue", "automática"): 1,
        ("para qué fue", "aprendida"): 1,
        ("para qué fue", "a mano"): 1,
        ("tipo de movimiento", "automática"): 2,
        ("otros gastos", "a mano"): 1,
        ("sin categoría", "automática"): 1,
        ("sugerencia", "automática"): 1,
    }
    quality._show_coverage(coverage)
    shown = capsys.readouterr().out
    assert "de los 8 gastos" in shown
    assert "25.0%" in shown
    quality._show_coverage({})
