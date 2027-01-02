"""See the refunds, reject them and take it back. Every amount is made up."""

import csv
import io
import uuid
from collections.abc import AsyncGenerator
from dataclasses import dataclass
from datetime import date
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.banking.models import BankAccount
from app.categories.models import Category
from app.refunds.models import Refund
from app.refunds.service import match_refunds
from app.reports import service as reports
from app.reports.schemas import PeriodEnum
from app.transactions.models import Transaction
from tests.conftest import TestSessionLocal
from tests.refunds.factories import movement
from tests.transfers.factories import add_account, add_user
from tests.transfers.test_api import Api

REPORT = "/api/v1/reports/overview?period=month&date=2025-11-01"


@dataclass
class Books:
    account: BankAccount
    house: Category
    clothes: Category
    bill: Transaction
    money: Transaction
    charge: Transaction
    refund: Transaction


@pytest.fixture
async def db() -> AsyncGenerator[AsyncSession, None]:
    async with TestSessionLocal() as session:
        yield session


@pytest.fixture
async def books(db: AsyncSession) -> Books:
    """A bill sent back, and a purchase of 80 with its refund."""
    account = await add_account(db, await add_user(db), "Uno")
    house, clothes = [
        Category(name=name, icon="x", type="expense") for name in ("Vivienda", "Ropa")
    ]
    db.add_all([house, clothes])
    await db.flush()
    bill = movement(account, "-500.00", 0, "RECIBO CASA", "PMDD", category_id=house.id)
    money = movement(account, "500.00", 2, "RECIBO CASA", "UPDD")
    charge = movement(account, "-80.00", 3, category_id=clothes.id)
    refund = movement(account, "80.00", 5)
    db.add_all([bill, money, charge, refund])
    await db.flush()
    await match_refunds(db, account.user_id)
    await db.commit()
    return Books(account, house, clothes, bill, money, charge, refund)


@pytest.fixture
async def api(client: AsyncClient, db: AsyncSession, books: Books) -> Api:
    return await Api.for_user(client, db, books.account.user_id)


async def reject(
    api: Api, id_: uuid.UUID, rejected: bool = True, status: int = 204
) -> Any:
    return await api.call(
        "PATCH", f"/api/v1/refunds/{id_}", status, json={"rejected": rejected}
    )


async def figures(api: Api) -> tuple[str, str]:
    """Spent and earned."""
    report = await api.call("GET", REPORT, 200)
    return report["spending"]["total_spending"], report["income"]["total_income"]


async def test_every_list_tells_the_other_half(
    db: AsyncSession, api: Api, books: Books
) -> None:
    cancelled = movement(books.account, "-7.00", 6, status="RJCT")
    db.add(cancelled)
    await db.commit()

    listed = await api.movements()
    dashboard = await api.call("GET", "/api/v1/dashboard/", 200)
    changed = await api.call(
        "PATCH",
        f"/api/v1/transactions/{books.refund.id}",
        200,
        json={"category_id": None},
    )

    def mark(row: Transaction) -> Any:
        return listed[str(row.id)]["refund"]

    returned = {
        "kind": "returned",
        "refund_id": str(books.money.id),
        "can_reject": True,
        "category": None,
        "is_unassigned": False,
        "is_bonus": False,
    }
    assert mark(books.bill) == {
        **returned,
        "other": {
            "transaction_id": str(books.money.id),
            "amount": "500.00",
            "currency": "EUR",
            "date": "2025-11-07",
        },
    }
    assert mark(books.money) == {
        **returned,
        "other": {
            "transaction_id": str(books.bill.id),
            "amount": "-500.00",
            "currency": "EUR",
            "date": "2025-11-05",
        },
    }
    refund = mark(books.refund)
    assert (refund["kind"], refund["can_reject"]) == ("refund", True)
    assert refund["category"]["name"] == "Ropa"
    assert refund["other"]["transaction_id"] == str(books.charge.id)
    assert mark(books.charge) is None  # It still counts as spent
    assert changed["refund"] == refund
    assert {id_ for id_, row in listed.items() if row["is_cancelled"]} == {
        str(cancelled.id)
    }
    assert mark(cancelled) is None
    recent = {row["id"]: row for row in dashboard["recent_transactions"]}
    assert len(recent) == 5
    for id_, row in recent.items():
        for field in ("refund", "is_cancelled"):
            assert row[field] == listed[id_][field]


async def test_what_the_category_says_cannot_be_rejected(
    db: AsyncSession, api: Api, books: Books
) -> None:
    """It is enough to change it."""
    friend = movement(books.account, "9.00", 6, category_id=books.clothes.id)
    unknown = movement(books.account, "3.00", 6)
    db.add_all([friend, unknown])
    await db.flush()
    await match_refunds(db, books.account.user_id)
    books.refund.category_id = books.house.id  # Although it has a charge
    db.add(books.refund)
    await db.commit()

    listed = await api.movements()

    for row, category in ((friend, "Ropa"), (books.refund, "Vivienda")):
        mark = listed[str(row.id)]["refund"]
        assert (mark["kind"], mark["can_reject"]) == ("refund", False)
        assert mark["category"]["name"] == category
        assert mark["other"] is None
    mark = listed[str(unknown.id)]["refund"]
    assert (mark["is_unassigned"], mark["can_reject"]) == (True, True)
    assert mark["category"] is mark["other"] is None


async def test_rejecting_and_restoring_change_the_figures(
    api: Api, books: Books
) -> None:
    id_ = str(books.refund.id)
    assert await figures(api) == ("0.00", "0")

    for _ in range(2):  # A double click
        await reject(api, books.refund.id)
        assert await figures(api) == ("80.00", "80.00")
        mark = (await api.movements())[id_]["refund"]
        assert (mark["kind"], mark["can_reject"]) == ("rejected", False)

    for _ in range(2):
        await reject(api, books.refund.id, False)
        assert await figures(api) == ("0.00", "0")
        assert (await api.movements())[id_]["refund"]["kind"] == "refund"

    await reject(api, books.money.id)
    assert await figures(api) == ("500.00", "500.00")
    assert (await api.movements())[str(books.bill.id)]["refund"] is None


async def test_restoring_when_the_charge_is_of_another_refund(
    db: AsyncSession, api: Api, books: Books
) -> None:
    await reject(api, books.refund.id)
    other = movement(books.account, "80.00", 6)
    db.add(other)
    await db.flush()
    await match_refunds(db, books.account.user_id)
    await db.commit()

    await reject(api, books.refund.id, False)

    links = await db.execute(
        select(Refund.refund_id, Refund.charge_id).where(
            Refund.refund_id.in_((other.id, books.refund.id))
        )
    )
    charges = {refund: charge for refund, charge in links}
    assert set(charges) == {other.id, books.refund.id}
    assert set(charges.values()) == {books.charge.id, None}


async def test_only_an_income_of_the_user_can_be_rejected(
    db: AsyncSession, api: Api, client: AsyncClient, books: Books
) -> None:
    stranger = await Api.for_user(client, db, await add_user(db))
    before = await figures(api)

    for rejected in (True, False):
        await reject(stranger, books.refund.id, rejected, 404)
        await reject(api, books.charge.id, rejected, 404)
        await reject(api, uuid.uuid4(), rejected, 404)

    assert await figures(api) == before
    response = await client.patch(
        f"/api/v1/refunds/{books.refund.id}", json={"rejected": True}
    )
    assert response.status_code == 401


async def test_the_list_filters_by_where_each_movement_counts(
    db: AsyncSession, api: Api, books: Books
) -> None:
    """As in the reports, which link here."""
    plain = movement(books.account, "-5.00", 6)
    unknown = movement(books.account, "3.00", 6)
    cancelled = movement(
        books.account, "-7.00", 6, status="RJCT", category_id=books.clothes.id
    )
    db.add_all([plain, unknown, cancelled])
    await db.flush()
    await match_refunds(db, books.account.user_id)
    await db.commit()

    async def ids(category: object, **filters: str) -> set[str]:
        return set(await api.movements(category_id=str(category), **filters))

    assert await ids(books.house.id) == set()
    assert await ids(books.clothes.id) == {str(books.charge.id), str(books.refund.id)}
    assert await ids(books.clothes.id, date_from="2025-11-09") == {str(books.refund.id)}
    assert await ids("uncategorized") == {str(plain.id)}
    assert len(await api.movements()) == 7


async def test_bonus_is_labelled_as_bonus_in_api_and_csv(
    db: AsyncSession, api: Api, books: Books
) -> None:
    renting = movement(
        books.account,
        "-250.00",
        10,
        text="Cuota renting coche",
        category_id=books.clothes.id,
    )
    bonus = movement(
        books.account,
        "250.00",
        11,
        text="Bonificación renting Santander",
        code="PMNT",
    )
    db.add_all([renting, bonus])
    await db.flush()
    await match_refunds(db, books.account.user_id)
    await db.commit()

    # Figures still subtract the bonus from spending.
    assert await figures(api) == ("0.00", "0")

    listed = await api.movements()
    assert listed[str(renting.id)]["refund"] is None
    mark = listed[str(bonus.id)]["refund"]
    assert (mark["kind"], mark["is_bonus"], mark["can_reject"]) == (
        "refund",
        True,
        True,
    )
    assert mark["other"]["transaction_id"] == str(renting.id)
    assert listed[str(books.refund.id)]["refund"]["is_bonus"] is False

    csv_buf = await reports.export_transactions_csv(
        db, books.account.user_id, PeriodEnum.month, date(2025, 11, 1)
    )
    by_concept = {
        row["Concepto"]: row["Cuenta como"]
        for row in csv.DictReader(
            io.StringIO(csv_buf.getvalue().lstrip("\ufeff")), delimiter=";"
        )
    }
    assert by_concept["Bonificación renting Santander"] == "Bonificación"
    assert by_concept["Cuota renting coche"] == "Gasto"

    await reject(api, bonus.id)
    rejected = (await api.movements())[str(bonus.id)]["refund"]
    assert (rejected["kind"], rejected["is_bonus"]) == ("rejected", True)


async def test_unassigned_bonus_is_marked_as_bonus_in_api_and_csv(
    db: AsyncSession, api: Api, books: Books
) -> None:
    refunds_cat = Category(name="Devoluciones", icon="rotate-ccw", type="income")
    db.add(refunds_cat)
    await db.flush()
    unassigned_bonus = movement(
        books.account,
        "40.00",
        12,
        text="Bonificación campaña sin cobro",
        code="PMNT",
        category_id=refunds_cat.id,
        is_manually_corrected=True,
    )
    db.add(unassigned_bonus)
    await db.flush()
    await match_refunds(db, books.account.user_id)
    await db.commit()

    mark = (await api.movements())[str(unassigned_bonus.id)]["refund"]
    assert (mark["kind"], mark["is_unassigned"], mark["is_bonus"]) == (
        "refund",
        True,
        True,
    )

    csv_buf = await reports.export_transactions_csv(
        db, books.account.user_id, PeriodEnum.month, date(2025, 11, 1)
    )
    rows_by_concept = {
        row["Concepto"]: row
        for row in csv.DictReader(
            io.StringIO(csv_buf.getvalue().lstrip("\ufeff")), delimiter=";"
        )
    }
    row = rows_by_concept["Bonificación campaña sin cobro"]
    assert row["Cuenta como"] == "Bonificación"
    assert row["Categoría"] == "Devoluciones sin asignar"
