"""What each user teaches stays theirs, and goes away with them."""

import subprocess
import sys
import uuid
from datetime import date
from decimal import Decimal

from httpx import AsyncClient
from sqlalchemy import delete, func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.models import User
from app.banking.models import BankAccount, BankConnection
from app.categories.models import CategoryCorrection, LearnedCategory
from app.categories.seed import seed_default_categories
from app.categories.service import categorize_batch, correct_category
from app.transactions.models import Transaction
from tests.conftest import TestSessionLocal


async def add_account(db: AsyncSession) -> BankAccount:
    user = User(email=f"{uuid.uuid4()}@example.com", name="T", hashed_password="x")  # noqa: S106
    db.add(user)
    await db.flush()
    connection = BankConnection(user_id=user.id, bank_name="B", bank_country="ES")
    db.add(connection)
    await db.flush()
    account = BankAccount(
        user_id=user.id,
        connection_id=connection.id,
        external_uid=uuid.uuid4().hex,
        currency="EUR",
    )
    db.add(account)
    await db.flush()
    return account


def purchase(account: BankAccount, description: str) -> Transaction:
    return Transaction(
        user_id=account.user_id,
        account_id=account.id,
        amount=Decimal("-9.99"),
        currency="EUR",
        date=date(2026, 1, 1),
        description=description,
        credit_debit_indicator="DBIT",
        status="BOOK",
    )


async def test_there_is_no_model_to_train(client: AsyncClient) -> None:
    response = await client.post("/api/v1/categories/admin/retrain")

    assert response.status_code == 404


def test_the_application_loads_no_machine_learning_library() -> None:
    """In a clean interpreter: another test may have imported them."""
    script = (
        "import sys, app.main; "
        "print({'sklearn', 'pandas', 'joblib', 'numpy', 'scipy'} & set(sys.modules))"
    )
    result = subprocess.run(  # noqa: S603 - fixed command
        [sys.executable, "-c", script], capture_output=True, text=True, check=True
    )

    assert result.stdout.strip() == "set()"


async def test_a_correction_changes_nothing_for_others() -> None:
    async with TestSessionLocal() as db:
        categories = await seed_default_categories(db)
        teacher, other = await add_account(db), await add_account(db)
        corrected, stored = (
            purchase(account, "ZURBARAN INVENTADO") for account in (teacher, other)
        )
        db.add_all([corrected, stored])
        await db.flush()

        await correct_category(
            db,
            teacher.user_id,
            corrected.id,
            categories["Educación"],
            apply_to_similar=True,
        )
        await db.commit()

        await db.refresh(stored)
        assert stored.category_id is None
        for account, expected in ((teacher, categories["Educación"]), (other, None)):
            later = purchase(account, "ZURBARAN INVENTADO")
            await categorize_batch(db, [later], account.user_id)
            assert later.category_id == expected
            assert later.suggested_category_id is None


async def test_deleting_a_user_leaves_nothing_of_what_they_taught() -> None:
    async with TestSessionLocal() as db:
        # SQLite ignores ON DELETE CASCADE unless it is asked to enforce it.
        await db.execute(text("PRAGMA foreign_keys=ON"))
        categories = await seed_default_categories(db)
        account = await add_account(db)
        movement = purchase(account, "ZURBARAN INVENTADO")
        db.add(movement)
        await db.flush()
        await correct_category(
            db,
            account.user_id,
            movement.id,
            categories["Educación"],
            apply_to_similar=True,
        )
        await db.commit()

        async def rows() -> list[int | None]:
            return [
                await db.scalar(select(func.count()).select_from(table))
                for table in (Transaction, CategoryCorrection, LearnedCategory)
            ]

        assert await rows() == [1, 1, 1]
        await db.execute(delete(User).where(User.id == account.user_id))
        await db.commit()
        assert await rows() == [0, 0, 0]
