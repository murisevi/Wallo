"""What identifies a category, what the user reads, and which can be chosen."""

import csv
import uuid
from collections.abc import AsyncGenerator
from decimal import Decimal

import pytest
from fastapi import HTTPException
from httpx import AsyncClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.models import User
from app.banking.models import BankAccount
from app.budgets.models import Budget
from app.budgets.schemas import BudgetCreate
from app.budgets.service import (
    copy_previous_month,
    create_budget,
    find_copy_source,
    get_monthly_summary,
)
from app.categories.catalog import CATALOG
from app.categories.models import Category, is_budgetable, is_special
from app.categories.seed import DEFAULT_CATEGORIES, seed_default_categories
from app.config import settings
from app.dependencies import get_current_user
from app.main import app
from app.recurring_charges.models import RecurringCharge
from app.recurring_charges.schemas import RecurringUpdateRequest
from app.recurring_charges.service import update_charge
from app.reports import service as reports
from app.reports.schemas import PeriodEnum
from tests.conftest import TestSessionLocal
from tests.transfers.factories import DAY, add_account, add_user, movement

FORMER = ("Ocio y Cenas", "Hogar y Servicios")
ADDED = {
    "Muebles y hogar",
    "Cuidado personal",
    "Comisiones bancarias",
    "Efectivo retirado",
}


@pytest.fixture
async def db() -> AsyncGenerator[AsyncSession, None]:
    async with TestSessionLocal() as session:
        yield session


@pytest.fixture
async def ids(db: AsyncSession) -> dict[str, uuid.UUID]:
    """An installation with the categories of former versions."""
    db.add_all(Category(name=name, icon="x", type="expense") for name in FORMER)
    await db.flush()
    return await seed_default_categories(db)


@pytest.fixture
async def account(db: AsyncSession, ids: dict[str, uuid.UUID]) -> BankAccount:
    return await add_account(db, await add_user(db), "Banco Inventado")


@pytest.fixture
async def owner(
    db: AsyncSession, account: BankAccount, client: AsyncClient
) -> AsyncGenerator[AsyncClient, None]:
    user = await db.get(User, account.user_id)
    app.dependency_overrides[get_current_user] = lambda: user
    yield client
    app.dependency_overrides.pop(get_current_user, None)


def custom(account: BankAccount, name: str, kind: str = "expense") -> Category:
    return Category(
        name=name,
        icon="star",
        color="#123456",
        type=kind,
        user_id=account.user_id,
        is_custom=True,
    )


# ── Identity ──────────────────────────────────────────────────────────────────


async def test_an_installation_keeps_its_categories(db: AsyncSession) -> None:
    """The four new ones arrive, and nothing that was there changes."""
    old = [Category(**each) for each in DEFAULT_CATEGORIES if each["name"] not in ADDED]
    db.add_all(old)
    await db.commit()
    before = {category.name: category.id for category in old}
    assert len(before) == 23

    first = await seed_default_categories(db)
    second = await seed_default_categories(db)

    assert first == second
    assert first.keys() - before.keys() == ADDED
    assert {name: first[name] for name in before} == before
    assert await db.scalar(select(func.count(Category.id))) == 27


async def test_the_own_ones_do_not_replace_those_of_the_system(
    db: AsyncSession,
) -> None:
    account = await add_account(db, await add_user(db), "Banco Inventado")
    mine = custom(account, "Efectivo retirado")
    db.add(mine)
    await db.flush()

    ids = await seed_default_categories(db)

    assert ids["Efectivo retirado"] != mine.id
    assert (mine.display_name, mine.color) == ("Efectivo retirado", "#123456")


async def test_two_equal_ones_are_reported_and_left_alone(
    db: AsyncSession, caplog: pytest.LogCaptureFixture
) -> None:
    ids = await seed_default_categories(db)
    # The type is part of the identity, so this one is not the same.
    db.add(Category(name="Nómina", icon="x", type="expense"))
    db.add(Category(id=uuid.UUID(int=2**128 - 1), name="Ropa", icon="x"))
    await db.commit()

    assert (await seed_default_categories(db))["Ropa"] == ids["Ropa"]
    assert await db.scalar(select(func.count()).where(Category.name == "Ropa")) == 2
    assert [
        record.getMessage().split()[0]
        for record in caplog.records
        if record.name == "app.categories.seed"
    ] == ["category_duplicated"]


def test_the_catalogue_is_consistent() -> None:
    identities = [(each.name, each.type) for each in CATALOG]
    assert len(set(identities)) == len(identities)
    for kind in ("expense", "income"):
        shown = [each for each in CATALOG if each.type == kind and not each.is_former]
        assert len({each.display_name for each in shown}) == len(shown)
        order = sorted(each.quick_order for each in shown if each.quick_order)
        assert order == list(range(1, len(order) + 1))
    # It fits the columns.
    assert all(len(each.name) <= 100 and len(each.icon) <= 50 for each in CATALOG)
    assert all(each.description and len(each.color) == 7 for each in CATALOG)


async def test_what_the_user_reads(
    db: AsyncSession, account: BankAccount, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = await db.scalar(select(Category).where(Category.name == "Vivienda"))
    food = await db.scalar(select(Category).where(Category.name == "Alimentación"))
    assert home
    assert food

    assert food.display_name == "Supermercado y alimentación"
    # It can still be found by its former name.
    assert "Alimentación" in food.aliases
    # Until no furniture is left in it.
    assert home.display_name == "Vivienda"
    monkeypatch.setattr(settings, "category_housing_split", True)
    assert home.display_name == "Alquiler e hipoteca"
    assert home.name == "Vivienda"
    # One of the user is called as they want.
    assert custom(account, "Vivienda").display_name == "Vivienda"
    assert custom(account, "Alimentación").aliases == []


async def test_both_lists_say_the_same(
    db: AsyncSession, account: BankAccount, owner: AsyncClient
) -> None:
    db.add_all([custom(account, "Ocio y Cenas"), custom(account, "Vivienda")])
    stranger = await add_account(db, await add_user(db), "Banco Inventado")
    db.add(custom(stranger, "Ajena"))
    await db.commit()

    listed = (await owner.get("/api/v1/categories/")).json()

    assert (await owner.get("/api/v1/budgets/categories")).json() == listed
    assert "Ajena" not in {each["name"] for each in listed}
    assert [
        each["display_name"]
        for each in sorted(
            (each for each in listed if each["quick_order"]),
            key=lambda each: (each["type"], each["quick_order"]),
        )
    ] == [
        "Supermercado y alimentación",
        "Bares y restaurantes",
        "Transporte",
        "Vivienda",
        "Ocio y deporte",
        "Suscripciones",
        "Salud y farmacia",
        "Otros gastos",
        "Sueldo",
        "Trabajo por cuenta propia",
        "Transferencias recibidas",
        "Otros ingresos",
    ]
    left_out = {
        (each["name"], each["is_custom"]) for each in listed if not each["selectable"]
    }
    # The own one with a former name is still theirs.
    assert left_out == {(name, False) for name in FORMER}


async def test_the_queries_agree_with_the_model(
    db: AsyncSession, account: BankAccount
) -> None:
    db.add_all(
        custom(account, name) for name in ("Inversión", "Ocio y Cenas", "Mascotas")
    )
    await db.flush()
    categories = (await db.scalars(select(Category))).all()

    async def matching(condition: object) -> set[uuid.UUID]:
        return set(await db.scalars(select(Category.id).where(condition)))  # type: ignore[arg-type]

    assert await matching(is_budgetable()) == {
        each.id for each in categories if each.budgetable
    }
    assert await matching(is_special()) == {
        each.id for each in categories if each.is_special
    }
    assert sum(each.is_special for each in categories) == 2


# ── Reports ───────────────────────────────────────────────────────────────────


async def test_two_with_the_same_name_are_not_added_up(
    db: AsyncSession, account: BankAccount, ids: dict[str, uuid.UUID]
) -> None:
    mine, broker = custom(account, "Transporte"), custom(account, "Inversión")
    db.add_all([mine, broker])
    await db.flush()
    db.add_all(
        [
            movement(account, "-1.00", category_id=ids["Transporte"]),
            movement(account, "-2.00", category_id=mine.id),
            movement(account, "-4.00"),
            # Only the one of the system is not spent.
            movement(account, "-8.00", category_id=broker.id),
            movement(account, "-16.00", category_id=ids["Inversión"]),
            movement(account, "32.00", other="Pagador"),
        ]
    )
    await db.commit()
    args = (db, account.user_id, PeriodEnum.month, DAY)

    overview = await reports.get_overview(*args)
    assert {
        each.category_id: (each.display_name, each.amount, each.color)
        for each in overview.spending.categories
    } == {
        ids["Transporte"]: ("Transporte", Decimal("1.00"), "#3B82F6"),
        mine.id: ("Transporte", Decimal("2.00"), "#123456"),
        None: ("Sin categoría", Decimal("4.00"), "#9CA3AF"),
        broker.id: ("Inversión", Decimal("8.00"), "#123456"),
    }
    points = overview.income_vs_expenses.data_points
    assert sum(point.expenses for point in points) == Decimal("15.00")

    cashflow = await reports.get_cashflow(*args)
    assert {each.category_id: each.amount for each in cashflow.expenses} == {
        ids["Transporte"]: Decimal("1.00"),
        mine.id: Decimal("2.00"),
        None: Decimal("4.00"),
        broker.id: Decimal("8.00"),
        ids["Inversión"]: Decimal("16.00"),
    }
    sankey = await reports.get_cashflow_sankey(*args)
    assert {node.id for node in sankey.nodes if node.id.startswith("cat_")} == {
        f"cat_{id_ or 'uncategorized'}"
        for id_ in (each.category_id for each in cashflow.expenses)
    }
    assert sum(link.value for link in sankey.links) == Decimal("32.00")

    _, *lines = csv.reader(await reports.export_transactions_csv(*args))
    assert sorted(line[2] for line in lines) == [
        "Inversión",
        "Inversión",
        "Sin categoría",
        "Sin categoría",
        "Transporte",
        "Transporte",
    ]


async def test_the_files_have_the_name_that_the_user_reads(
    db: AsyncSession,
    account: BankAccount,
    owner: AsyncClient,
    ids: dict[str, uuid.UUID],
) -> None:
    formula = custom(account, "=1+1")
    db.add(formula)
    await db.flush()
    db.add_all(
        movement(account, "-1.00", category_id=id_)
        for id_ in (ids["Alimentación"], formula.id)
    )
    await db.commit()

    for path in (
        f"/api/v1/reports/export-csv?period=month&date={DAY}",
        f"/api/v1/banking/connections/{account.connection_id}/export-csv",
    ):
        response = await owner.get(path)
        assert response.status_code == 200, response.text
        assert "Supermercado y alimentación" in response.text
        assert "'=1+1" in response.text


# ── Budgets ───────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("name", "status"),
    [
        ("Muebles y hogar", 201),
        ("Efectivo retirado", 201),
        ("Inversión", 422),
        ("Ocio y Cenas", 422),
        ("Nómina", 422),
    ],
)
async def test_what_can_have_a_new_budget(
    owner: AsyncClient, ids: dict[str, uuid.UUID], name: str, status: int
) -> None:
    response = await owner.post(
        "/api/v1/budgets/",
        json={
            "category_id": str(ids[name]),
            "amount_limit": "50.00",
            "month": 3,
            "year": 2025,
        },
    )
    assert response.status_code == status, response.text


async def test_the_copy_does_what_it_said(
    db: AsyncSession, account: BankAccount, ids: dict[str, uuid.UUID]
) -> None:
    mine = custom(account, "Ocio y Cenas")
    db.add(mine)
    await db.flush()

    def budget(category_id: uuid.UUID, limit: str, month: int) -> Budget:
        return Budget(
            user_id=account.user_id,
            category_id=category_id,
            amount_limit=Decimal(limit),
            month=month,
            year=2025,
        )

    db.add_all(
        [
            budget(ids["Ocio y Cenas"], "10.00", 3),
            budget(ids["Inversión"], "20.00", 3),
            budget(ids["Alimentación"], "40.00", 3),
            budget(mine.id, "80.00", 3),
            # It was already there, so it stays.
            budget(ids["Alimentación"], "160.00", 4),
        ]
    )
    await db.flush()

    source = await find_copy_source(db, account.user_id, 4, 2025)
    assert source is not None
    assert (source.budget_count, source.total_limit) == (2, Decimal("120.00"))
    assert source.omitted_categories == ["Inversión", "Ocio y Cenas"]

    copied = await copy_previous_month(db, account.user_id, 4, 2025)
    assert {each.category_id: each.amount_limit for each in copied.budgets} == {
        ids["Alimentación"]: Decimal("160.00"),
        mine.id: Decimal("80.00"),
    }
    # And those of the month before are as they were.
    before = await get_monthly_summary(db, account.user_id, 3, 2025)
    assert before.total_limit == Decimal("150.00")

    created = await create_budget(
        db,
        account.user_id,
        BudgetCreate(
            category_id=ids["Ropa"], amount_limit=Decimal("5.00"), month=4, year=2025
        ),
    )
    assert created.category_display_name == "Ropa y calzado"
    assert created.category_color == "#A855F7"


# ── Former categories ─────────────────────────────────────────────────────────


async def test_a_former_one_is_read_but_not_chosen(
    db: AsyncSession,
    account: BankAccount,
    owner: AsyncClient,
    ids: dict[str, uuid.UUID],
) -> None:
    old = ids["Ocio y Cenas"]
    has_it = movement(account, "-1.00", category_id=old)
    other = movement(account, "-2.00")
    db.add_all([has_it, other])
    await db.commit()

    for path in ("categories/transactions/{}/category", "transactions/{}"):
        for payment, status in ((has_it, 200), (other, 422)):
            response = await owner.patch(
                f"/api/v1/{path.format(payment.id)}", json={"category_id": str(old)}
            )
            assert response.status_code == status, response.text
    found = await owner.post(
        "/api/v1/transactions/search", json={"category_id": str(old)}
    )
    [row] = found.json()["transactions"]
    assert row["id"] == str(has_it.id)
    assert row["category"]["selectable"] is False
    assert row["category_display_name"] == "Ocio y Cenas"
    await db.refresh(other)
    assert other.category_id is None


async def test_a_recurring_charge_keeps_its_former_category(
    db: AsyncSession, account: BankAccount, ids: dict[str, uuid.UUID]
) -> None:
    charge = RecurringCharge(
        user_id=account.user_id,
        merchant_key="club inventado",
        display_name="Club Inventado",
        amount=Decimal("9.00"),
        periodicity="MONTHLY",
        next_predicted_date=DAY,
        last_seen_date=DAY,
        category_id=ids["Ocio y Cenas"],
    )
    db.add(charge)
    await db.flush()
    same = RecurringUpdateRequest(category_id=ids["Ocio y Cenas"])
    kept = await update_charge(db, account.user_id, charge.id, same)
    assert kept.category_display_name == "Ocio y Cenas"

    new = RecurringUpdateRequest(category_id=ids["Alimentación"])
    changed = await update_charge(db, account.user_id, charge.id, new)
    assert changed.category_name == "Alimentación"
    assert changed.category_display_name == "Supermercado y alimentación"
    with pytest.raises(HTTPException) as refused:
        await update_charge(db, account.user_id, charge.id, same)
    assert refused.value.status_code == 422
