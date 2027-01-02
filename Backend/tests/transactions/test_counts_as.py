"""Step 4 (E12): counts_as filter on GET /transactions/ and POST /transactions/search.

Clicking a figure in Reports or Budgets must open exactly the movements that add up
to that figure — including "Sin categoría" and "Devoluciones sin asignar".
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncGenerator, Sequence
from datetime import date
from decimal import Decimal

import pytest
from httpx import AsyncClient
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.auth.service import create_user_session
from app.banking.models import BankAccount
from app.budgets import service as budgets
from app.budgets.models import Budget
from app.categories.models import Category
from app.exchange_rates.models import ExchangeRate
from app.refunds.models import Refund
from app.refunds.service import match_refunds, reject_refund
from app.reports import service as reports
from app.reports.schemas import PeriodEnum
from app.transactions.models import Transaction
from app.transactions.schemas import TransactionResponse
from app.transactions.service import get_transactions
from app.transfers.models import Transfer
from tests.conftest import TestSessionLocal, engine_test
from tests.servers import isolated_postgres
from tests.transfers.factories import add_account, add_user

NOV = date(2025, 11, 1)
NOV_END = date(2025, 11, 30)


@pytest.fixture(params=["sqlite", "postgres"])
async def db(request: pytest.FixtureRequest) -> AsyncGenerator[AsyncSession, None]:
    if request.param == "sqlite":
        maker = async_sessionmaker(engine_test, expire_on_commit=False, autoflush=False)
        async with maker() as session:
            yield session
    else:
        async with isolated_postgres() as maker, maker() as session:
            yield session


def _txn(
    account: BankAccount,
    day: date,
    amount: str,
    *,
    category: Category | None = None,
    description: str = "Movimiento",
    code: str | None = None,
    status: str = "BOOK",
) -> Transaction:
    value = Decimal(amount)
    return Transaction(
        user_id=account.user_id,
        account_id=account.id,
        amount=value,
        currency=account.currency,
        date=day,
        description=description,
        category_id=category.id if category else None,
        credit_debit_indicator="CRDT" if value > 0 else "DBIT",
        bank_transaction_code=code,
        status=status,
    )


async def _seed_november_scenario(
    db: AsyncSession,
) -> tuple[uuid.UUID, Category, Category, Category]:
    """Create a rich November dataset covering every accounting kind."""
    user_id = await add_user(db)
    acc_eur = await add_account(db, user_id, "Banco EUR", currency="EUR")
    acc_dkk = await add_account(db, user_id, "Banco DKK", currency="DKK")

    ocio = Category(name="Ocio", icon="gamepad-2", type="expense")
    nomina = Category(name="Nómina", icon="banknote", type="income")
    inversion = Category(name="Inversión", icon="trending-up", type="expense")
    devoluciones = Category(name="Devoluciones", icon="rotate-ccw", type="income")
    db.add_all([ocio, nomina, inversion, devoluciones])
    await db.flush()

    db.add(
        ExchangeRate(
            currency="DKK", rate_date=date(2025, 11, 1), rate=Decimal("7.5000")
        )
    )
    db.add(
        Budget(
            user_id=user_id,
            category_id=ocio.id,
            amount_limit=Decimal("200.00"),
            month=11,
            year=2025,
        )
    )

    # 1. Spending category "Ocio":
    #    - EUR expense -100.00
    #    - DKK expense -150.00 (=-20.00 EUR)
    #    - Refund in expense category +15.00
    #    - Rejected refund +30.00 put in Ocio (counts as income!)
    #    - Returned direct debit -50.00 + +50.00 (neither counts)
    #    - Cancelled expense -40.00 (does not count)
    #    - Zero-amount movement 0.00 (does not count)
    #    - Transfer outflow -60.00 in Ocio (does not count)
    ocio_charge = _txn(
        acc_eur, date(2025, 11, 3), "-100.00", category=ocio, description="Cine Ocio"
    )
    ocio_dkk = _txn(
        acc_dkk,
        date(2025, 11, 4),
        "-150.00",
        category=ocio,
        description="Bolera DKK",
    )
    ocio_refund = _txn(
        acc_eur,
        date(2025, 11, 5),
        "15.00",
        category=ocio,
        description="Devolucion parcial cine",
    )
    ocio_rejected = _txn(
        acc_eur,
        date(2025, 11, 6),
        "30.00",
        category=ocio,
        description="Devolucion rechazada ocio",
    )
    bill_charge = _txn(
        acc_eur,
        date(2025, 11, 7),
        "-50.00",
        category=ocio,
        description="Recibo club",
        code="PMNT-RDDT",
    )
    bill_return = _txn(
        acc_eur,
        date(2025, 11, 9),
        "50.00",
        description="Devolucion recibo club",
        code="UPDD",
    )
    ocio_cancelled = _txn(
        acc_eur,
        date(2025, 11, 10),
        "-40.00",
        category=ocio,
        status="CNCL",
        description="Cancelado ocio",
    )
    ocio_zero = _txn(
        acc_eur, date(2025, 11, 11), "0.00", category=ocio, description="Cero ocio"
    )
    transfer_out = _txn(
        acc_eur, date(2025, 11, 12), "-60.00", category=ocio, description="Traspaso out"
    )
    transfer_in = _txn(acc_dkk, date(2025, 11, 12), "450.00", description="Traspaso in")

    # 2. Uncategorized ("Sin categoría"):
    #    - Uncategorized expense -25.00
    #    - Uncategorized charge -10.00 + linked refund +10.00
    #    - Uncategorized income +400.00
    uncat_exp = _txn(
        acc_eur, date(2025, 11, 13), "-25.00", description="Tienda sin cat"
    )
    uncat_charge = _txn(
        acc_eur, date(2025, 11, 14), "-10.00", description="Kiosko sin cat"
    )
    uncat_refund = _txn(
        acc_eur,
        date(2025, 11, 15),
        "10.00",
        description="Devolucion compra kiosko",
        code="CARD_REFUND",
    )
    uncat_income = _txn(
        acc_eur, date(2025, 11, 16), "400.00", description="Ingreso sin cat"
    )

    # 3. Unassigned refund ("Devoluciones sin asignar"):
    unassigned = _txn(
        acc_eur,
        date(2025, 11, 17),
        "12.50",
        description="Devolucion compra desconocida",
        code="CARD_REFUND",
    )

    # 4. Income category "Nómina":
    #    - Income +2000.00
    #    - Outflow -5.00 mistakenly placed in Nómina (counts as expense, not income)
    salary = _txn(
        acc_eur, date(2025, 11, 1), "2000.00", category=nomina, description="Nomina nov"
    )
    salary_out = _txn(
        acc_eur,
        date(2025, 11, 18),
        "-5.00",
        category=nomina,
        description="Ajuste nomina",
    )

    # 5. Investment category: excluded from both expense and income counts_as.
    inv_out = _txn(
        acc_eur,
        date(2025, 11, 19),
        "-300.00",
        category=inversion,
        description="Aporte broker",
    )

    db.add_all(
        [
            ocio_charge,
            ocio_dkk,
            ocio_refund,
            ocio_rejected,
            bill_charge,
            bill_return,
            ocio_cancelled,
            ocio_zero,
            transfer_out,
            transfer_in,
            uncat_exp,
            uncat_charge,
            uncat_refund,
            uncat_income,
            unassigned,
            salary,
            salary_out,
            inv_out,
        ]
    )
    await db.flush()

    db.add(
        Transfer(
            user_id=user_id,
            outflow_id=transfer_out.id,
            inflow_id=transfer_in.id,
            status="active",
            reason="manual",
        )
    )
    await db.flush()
    await match_refunds(db, user_id)
    # Link uncat_refund explicitly to uncat_charge (a charge without category)
    # and bill_return to bill_charge if not already linked.
    existing = await db.scalar(
        select(Refund.id).where(Refund.refund_id == uncat_refund.id)
    )
    if existing is not None:
        await db.execute(
            update(Refund)
            .where(Refund.refund_id == uncat_refund.id)
            .values(charge_id=uncat_charge.id, status="refund")
        )
    else:
        db.add(
            Refund(
                user_id=user_id,
                refund_id=uncat_refund.id,
                charge_id=uncat_charge.id,
                status="refund",
            )
        )
    # Mark ocio_rejected as rejected so it counts as income in Ocio
    await reject_refund(db, user_id, ocio_rejected.id)
    await db.commit()
    return user_id, ocio, nomina, inversion


def _sum_eur(items: Sequence[TransactionResponse]) -> Decimal:
    return sum(
        (item.amount_eur for item in items if item.amount_eur is not None), Decimal(0)
    )


async def test_counts_as_matches_reports_and_budgets_in_every_bucket(
    db: AsyncSession,
) -> None:
    user_id, ocio, nomina, inversion = await _seed_november_scenario(db)

    overview = await reports.get_overview(db, user_id, PeriodEnum.month, NOV)
    budget_summary = await budgets.get_monthly_summary(db, user_id, 11, 2025)

    # 1. Spending category "Ocio": -100 (EUR) - 20 (DKK) + 15 (refund) = 105.00 spent
    ocio_report = next(
        c for c in overview.spending.categories if c.category_id == ocio.id
    )
    assert ocio_report.amount == Decimal("105.00")
    assert budget_summary.budgets[0].amount_spent == Decimal("105.00")

    ocio_list = await get_transactions(
        db,
        user_id,
        page_size=100,
        date_from=NOV,
        date_to=NOV_END,
        category_id=str(ocio.id),
        counts_as="expense",
    )
    assert ocio_list.total == 3
    assert -_sum_eur(ocio_list.transactions) == ocio_report.amount

    # 2. Income inside "Ocio" (the rejected refund +30.00):
    ocio_inc_report = next(
        c for c in overview.income.categories if c.category_id == ocio.id
    )
    assert ocio_inc_report.amount == Decimal("30.00")
    ocio_inc_list = await get_transactions(
        db,
        user_id,
        page_size=100,
        date_from=NOV,
        date_to=NOV_END,
        category_id=str(ocio.id),
        counts_as="income",
    )
    assert ocio_inc_list.total == 1
    assert _sum_eur(ocio_inc_list.transactions) == ocio_inc_report.amount

    # 3. "Sin categoría" spending: -25.00 - 10.00 + 10.00 = 25.00
    #    (no +400 income, no +12.50 unassigned)
    uncat_spend_report = next(
        c for c in overview.spending.categories if c.category_id is None
    )
    assert uncat_spend_report.amount == Decimal("25.00")
    uncat_spend_list = await get_transactions(
        db,
        user_id,
        page_size=100,
        date_from=NOV,
        date_to=NOV_END,
        category_id="uncategorized",
        counts_as="expense",
    )
    assert uncat_spend_list.total == 3
    assert -_sum_eur(uncat_spend_list.transactions) == uncat_spend_report.amount

    # 4. "Sin categoría" income: +400.00 only
    uncat_inc_report = next(
        c for c in overview.income.categories if c.category_id is None
    )
    assert uncat_inc_report.amount == Decimal("400.00")
    uncat_inc_list = await get_transactions(
        db,
        user_id,
        page_size=100,
        date_from=NOV,
        date_to=NOV_END,
        category_id="uncategorized",
        counts_as="income",
    )
    assert uncat_inc_list.total == 1
    assert _sum_eur(uncat_inc_list.transactions) == uncat_inc_report.amount

    # 5. "Devoluciones sin asignar": +12.50 only
    assert overview.spending.unassigned_refunds == Decimal("12.50")
    unassigned_list = await get_transactions(
        db,
        user_id,
        page_size=100,
        date_from=NOV,
        date_to=NOV_END,
        counts_as="unassigned_refund",
    )
    assert unassigned_list.total == 1
    assert (
        _sum_eur(unassigned_list.transactions) == overview.spending.unassigned_refunds
    )

    # 6. Income category "Nómina": excludes the -5.00 outflow
    nomina_inc_report = next(
        c for c in overview.income.categories if c.category_id == nomina.id
    )
    assert nomina_inc_report.amount == Decimal("2000.00")
    nomina_inc_list = await get_transactions(
        db,
        user_id,
        page_size=100,
        date_from=NOV,
        date_to=NOV_END,
        category_id=str(nomina.id),
        counts_as="income",
    )
    assert nomina_inc_list.total == 1
    assert _sum_eur(nomina_inc_list.transactions) == nomina_inc_report.amount

    # 7. Investment category counts as neither expense nor income
    for counts_as in ("expense", "income"):
        inv_list = await get_transactions(
            db,
            user_id,
            page_size=100,
            date_from=NOV,
            date_to=NOV_END,
            category_id=str(inversion.id),
            counts_as=counts_as,
        )
        assert inv_list.total == 0


async def test_counts_as_routes_get_post_and_validation(client: AsyncClient) -> None:
    async with TestSessionLocal() as db:
        user_id, ocio, _, _ = await _seed_november_scenario(db)
        token, _ = await create_user_session(db, user_id)
        await db.commit()

    headers = {"Authorization": f"Bearer {token}"}

    # GET /transactions/ with counts_as=expense
    r_get = await client.get(
        f"/api/v1/transactions/?category_id={ocio.id}&date_from=2025-11-01"
        "&date_to=2025-11-30&counts_as=expense",
        headers=headers,
    )
    assert r_get.status_code == 200
    assert r_get.json()["total"] == 3

    # POST /transactions/search with counts_as=expense + search text
    r_post = await client.post(
        "/api/v1/transactions/search",
        json={
            "category_id": str(ocio.id),
            "date_from": "2025-11-01",
            "date_to": "2025-11-30",
            "counts_as": "expense",
            "search": "Cine",
        },
        headers=headers,
    )
    assert r_post.status_code == 200
    # Cine Ocio (-100) + Devolucion parcial cine (+15)
    assert r_post.json()["total"] == 2

    # POST /transactions/search with counts_as=unassigned_refund
    r_unassigned = await client.post(
        "/api/v1/transactions/search",
        json={
            "date_from": "2025-11-01",
            "date_to": "2025-11-30",
            "counts_as": "unassigned_refund",
        },
        headers=headers,
    )
    assert r_unassigned.status_code == 200
    assert r_unassigned.json()["total"] == 1
    assert Decimal(r_unassigned.json()["transactions"][0]["amount_eur"]) == Decimal(
        "12.50"
    )

    # Invalid counts_as returns 422 without echoing the raw value on both routes
    marker = "INVALID_COUNTS_AS_9911"
    r_bad_get = await client.get(
        f"/api/v1/transactions/?counts_as={marker}", headers=headers
    )
    assert r_bad_get.status_code == 422
    assert marker not in r_bad_get.text

    r_bad_post = await client.post(
        "/api/v1/transactions/search",
        json={"counts_as": marker},
        headers=headers,
    )
    assert r_bad_post.status_code == 422
    assert marker not in r_bad_post.text
