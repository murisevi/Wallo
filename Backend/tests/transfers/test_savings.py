"""Revolut savings: which movements they are, and how much there is each day."""

import time
import uuid
from collections.abc import AsyncGenerator, Iterator
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
import yaml
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.service import create_user_session
from app.banking.models import BankAccount
from app.banking.service import BankingService
from app.dashboard.schemas import DashboardResponse
from app.dashboard.service import DashboardService
from app.exchange_rates.models import ExchangeRate
from app.goals.service import list_goals
from app.reports import service as reports
from app.reports.schemas import PeriodEnum
from app.transactions.models import Transaction
from app.transfers import backfill
from app.transfers.models import SavingsBalance, Transfer
from app.transfers.savings import Savings, correct_savings
from app.transfers.service import link_transfer, match_transfers, reject_transfer
from tests.banking import test_consent_renewal as renewal
from tests.conftest import TestSessionLocal
from tests.transfers.factories import FUND, add_account, add_user, movement, savings

TODAY = date.today()
YESTERDAY = TODAY - timedelta(days=1)

bank = renewal.bank


@pytest.fixture
async def db() -> AsyncGenerator[AsyncSession, None]:
    async with TestSessionLocal() as session:
        yield session


@pytest.fixture
async def revolut(db: AsyncSession) -> BankAccount:
    """An account with 1000 euros."""
    return await add_account(db, await add_user(db), "Revolut")


async def dashboard(db: AsyncSession, user_id: uuid.UUID) -> DashboardResponse:
    return await DashboardService(db).get_dashboard(user_id, "EUR")


async def saved(db: AsyncSession, user_id: uuid.UUID) -> dict[str, Decimal]:
    """What the dashboard shows of each product."""
    shown = (await dashboard(db, user_id)).savings
    return {product.product: product.balance for product in shown}


async def add(db: AsyncSession, *movements: Transaction) -> None:
    """Store some movements and look for transfers, as a sync does."""
    db.add_all(movements)
    await match_transfers(db, movements[0].user_id)


async def linked(db: AsyncSession) -> set[uuid.UUID | None]:
    rows = await db.execute(select(Transfer).where(Transfer.status == "active"))
    return {id_ for t in rows.scalars() for id_ in (t.outflow_id, t.inflow_id)} - {None}


# ── Which movements they are ──────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("amount", "text", "values", "expected"),
    [
        ("-20", "To Cuenta Remunerada", {}, True),
        ("-20", "To Cuenta\u00a0Remunerada", {}, True),
        ("-20", "to  cuenta remunerada ", {}, True),
        ("20", "From Cuenta\u00a0Remunerada", {}, True),
        ("-20", "To Fondos monetarios flexibles", {}, True),
        ("20", "From Fondos monetarios flexibles", {}, True),
        # Backwards, or something else that looks like it.
        ("20", "To Cuenta Remunerada", {}, False),
        ("-20", "From Cuenta Remunerada", {}, False),
        ("-20", "To Cuenta Remunerada Inventada SL", {}, False),
        ("-20", "Pago To Cuenta Remunerada", {}, False),
        ("-20", "To Remunerada", {}, False),
        ("-20", "Cuenta Remunerada", {}, False),
        ("-20", None, {}, False),
        # Someone with that name, or another kind of operation.
        ("-20", "To Cuenta Remunerada", {"creditor_name": "Cuenta Remunerada"}, False),
        ("-20", "To Cuenta Remunerada", {"debtor_name": "Ana Perez Gomez"}, False),
        ("0", "From Cuenta Remunerada", {}, False),
        ("-20", "To Cuenta Remunerada", {"bank_transaction_code": "CARD"}, False),
        ("-20", "To Cuenta Remunerada", {"bank_transaction_code": None}, False),
        ("-20", "To Cuenta Remunerada", {"creditor_name": " "}, True),
    ],
)
async def test_text(
    db: AsyncSession,
    revolut: BankAccount,
    amount: str,
    text: str | None,
    values: dict[str, Any],
    expected: bool,
) -> None:
    moved = savings(revolut, amount)
    moved.description = text
    for name, value in values.items():
        setattr(moved, name, value)

    await add(db, moved)

    transfers = (await db.scalars(select(Transfer))).all()
    assert [t.reason for t in transfers] == ["product"] * expected
    if expected:
        halves = (transfers[0].outflow_id, transfers[0].inflow_id)
        assert halves == ((moved.id, None) if amount < "0" else (None, moved.id))
        # And it is linked only once.
        assert await match_transfers(db, revolut.user_id) == []
        assert len((await db.scalars(select(Transfer))).all()) == 1


async def test_other_bank_with_same_text_is_not_revolut_savings(
    db: AsyncSession,
) -> None:
    other_bank = await add_account(db, await add_user(db), "Santander")
    await add(db, savings(other_bank, "-200.00", YESTERDAY))

    assert (await db.scalars(select(Transfer))).all() == []
    assert await saved(db, other_bank.user_id) == {}


# ── The balance of each day ───────────────────────────────────────────────────


def product(moved: dict[int, int], corrected: tuple[int, int] | None = None) -> Savings:
    """What was put aside each day of January, and the balance typed one day."""
    correction = None
    if corrected:
        day, amount = corrected
        correction = SavingsBalance(as_of=date(2027, 1, day), amount=Decimal(amount))
    return Savings(
        account_id=uuid.uuid4(),
        product="savings_account",
        bank_name="Revolut",
        bank_logo=None,
        currency="EUR",
        moved={date(2027, 1, day): Decimal(net) for day, net in moved.items()},
        correction=correction,
    )


@pytest.mark.parametrize(
    ("moved", "corrected", "expected"),
    [
        ({5: 2000}, None, {4: 0, 5: 2000, 9: 2000}),
        ({5: 200, 7: -50}, None, {4: 0, 5: 200, 6: 200, 7: 150}),
        # More came out than went in: it was already there.
        ({5: -300}, None, {4: 300, 5: 0, 9: 0}),
        ({5: 100, 7: -300, 8: 40}, None, {4: 200, 5: 300, 7: 0, 8: 40}),
        # From the day it was corrected on, only what moved later counts.
        ({5: 2000}, (8, 2010), {5: 2000, 7: 2000, 8: 2010, 9: 2010}),
        ({5: 2000, 9: -100}, (8, 2010), {7: 2000, 8: 2010, 9: 1910}),
        ({5: 2000, 8: -100}, (8, 2010), {7: 2000, 8: 1910}),
        # Interests that were taken out were there since the correction.
        ({5: 2000, 9: -2015}, (8, 2010), {7: 2000, 8: 2015, 9: 0}),
        # What was typed already had what moved that day.
        ({8: 100}, (8, -100), {7: 0, 8: 0, 9: 0}),
        ({}, (8, -100), {7: 0, 8: 0, 9: 0}),
    ],
)
def test_balance_of_each_day(
    moved: dict[int, int], corrected: tuple[int, int] | None, expected: dict[int, int]
) -> None:
    result = product(moved, corrected)

    assert {
        day: int(result.balance_on(date(2027, 1, day))) for day in expected
    } == expected


# ── The dashboard and the reports ─────────────────────────────────────────────


async def test_moving_money_to_savings_changes_no_total(
    db: AsyncSession, revolut: BankAccount
) -> None:
    before = await dashboard(db, revolut.user_id)
    assert before.savings == []

    revolut.balance_amount = Decimal("400.00")
    await add(db, savings(revolut, "-600.00", YESTERDAY))
    after = await dashboard(db, revolut.user_id)

    assert before.total_balance == after.total_balance == Decimal("1000.00")
    assert after.available_balance == after.net_worth == Decimal("1000.00")
    [shown] = after.savings
    assert (shown.product, shown.bank_name) == ("savings_account", "Revolut")
    assert (shown.balance, shown.currency) == (Decimal("600.00"), "EUR")
    assert (shown.account_id, shown.corrected_on) == (revolut.id, None)
    # It is not an account: a sync would try to download it.
    assert len(after.accounts) == 1
    assert len((await db.scalars(select(BankAccount))).all()) == 1
    # Goals share out the same money.
    goals = await list_goals(db, revolut.user_id)
    assert goals.total_balance == after.total_balance


async def test_what_comes_back_is_not_income(
    db: AsyncSession, revolut: BankAccount
) -> None:
    await add(db, savings(revolut, "300.00", TODAY, FUND))

    report = await reports.get_overview(db, revolut.user_id, PeriodEnum.month, TODAY)

    assert report.income.total_income == report.spending.total_spending == 0
    # It was in the fund, which is now empty and does not show.
    assert report.balance.start_balance == Decimal("1000.00")
    assert report.balance.end_balance == Decimal("1000.00")
    assert await saved(db, revolut.user_id) == {}


async def test_a_person_with_the_name_of_the_product_still_counts(
    db: AsyncSession, revolut: BankAccount
) -> None:
    payment = movement(revolut, "-80.00", TODAY, other="Remunerada Inventada SL")
    payment.description = "To Remunerada Inventada SL"
    payment.bank_transaction_code = "TRANSFER"
    await add(db, payment)

    report = await reports.get_overview(db, revolut.user_id, PeriodEnum.month, TODAY)

    assert report.spending.total_spending == Decimal("80.00")
    assert await saved(db, revolut.user_id) == {}


@pytest.mark.parametrize("period", list(PeriodEnum))
async def test_the_evolution_ends_in_the_total_of_the_dashboard(
    db: AsyncSession, revolut: BankAccount, period: PeriodEnum
) -> None:
    """With two products in two currencies, one corrected and one with a past."""
    user_id = revolut.user_id
    kroner = await add_account(db, user_id, "Revolut", currency="DKK")
    for days, rate in ((400, "7.4000"), (20, "7.4600"), (1, "7.5000")):
        day = TODAY - timedelta(days=days)
        db.add(ExchangeRate(currency="DKK", rate_date=day, rate=Decimal(rate)))
    await add(
        db,
        savings(revolut, "-250.00", TODAY - timedelta(days=40)),
        savings(revolut, "90.00", TODAY - timedelta(days=3)),
        savings(kroner, "-500.00", TODAY - timedelta(days=9), FUND),
        savings(kroner, "800.00", TODAY - timedelta(days=5), FUND),
        savings(kroner, "-70.10", TODAY, FUND),
        # Booked for later: it has not left the account yet.
        savings(revolut, "-15.00", TODAY + timedelta(days=2)),
    )
    await correct_savings(db, user_id, revolut.id, "savings_account", Decimal("161.23"))

    shown = await dashboard(db, user_id)
    report = await reports.get_overview(db, user_id, period, TODAY)

    assert await saved(db, user_id) == {
        "savings_account": Decimal("161.23"),
        "money_market_fund": Decimal("70.10"),
    }
    # 1000 + 1000/7.5 + 161.23 + 70.10/7.5
    assert shown.total_balance == Decimal("1303.91")
    assert report.balance.end_balance == shown.total_balance


async def test_the_evolution_adds_what_there_was_each_day(
    db: AsyncSession, revolut: BankAccount
) -> None:
    revolut.balance_amount = Decimal("400.00")
    await add(db, savings(revolut, "-600.00", TODAY - timedelta(days=60)))

    report = await reports.get_overview(db, revolut.user_id, PeriodEnum.year, TODAY)

    # The money was always there, in one place or in the other.
    points = {point.balance for point in report.balance.data_points}
    assert points == {report.balance.start_balance} == {Decimal("1000.00")}


async def test_without_a_rate_it_is_shown_but_not_added(db: AsyncSession) -> None:
    kroner = await add_account(db, await add_user(db), "Revolut", currency="DKK")
    await add(db, savings(kroner, "-500.00", TODAY))

    result = await dashboard(db, kroner.user_id)

    assert result.savings[0].balance == Decimal("500.00")
    assert result.savings[0].converted_balance is None
    assert result.total_balance == 0
    assert result.unconverted_currencies == ["DKK"]


# ── What the user decides ─────────────────────────────────────────────────────


async def test_a_rejected_movement_counts_again(
    db: AsyncSession, revolut: BankAccount
) -> None:
    first, second = (savings(revolut, amount, TODAY) for amount in ("-600", "-50"))
    await add(db, first, second)
    transfer = await db.scalar(
        select(Transfer.id).where(Transfer.outflow_id == second.id)
    )
    assert transfer is not None

    await reject_transfer(db, revolut.user_id, transfer)
    await match_transfers(db, revolut.user_id)

    assert await saved(db, revolut.user_id) == {"savings_account": Decimal(600)}
    report = await reports.get_overview(db, revolut.user_id, PeriodEnum.month, TODAY)
    assert report.spending.total_spending == Decimal("50.00")

    # And back, by hand.
    await link_transfer(db, revolut.user_id, second.id, None)
    assert await saved(db, revolut.user_id) == {"savings_account": Decimal(650)}


async def test_correct_the_balance_and_take_some_out(
    db: AsyncSession, revolut: BankAccount
) -> None:
    await add(db, savings(revolut, "-2000.00", YESTERDAY))
    user_id = revolut.user_id

    await correct_savings(db, user_id, revolut.id, "savings_account", Decimal(2010))
    [shown] = (await dashboard(db, user_id)).savings
    assert (shown.balance, shown.corrected_on) == (Decimal("2010.00"), TODAY)

    await add(db, savings(revolut, "100.00", TODAY))
    assert await saved(db, user_id) == {"savings_account": Decimal("1910.00")}
    report = await reports.get_overview(db, user_id, PeriodEnum.month, TODAY)
    assert report.income.total_income == 0

    # The last one counts, and it already includes what was taken out.
    await correct_savings(db, user_id, revolut.id, "savings_account", Decimal(1911))
    assert await saved(db, user_id) == {"savings_account": Decimal("1911.00")}
    assert len((await db.scalars(select(SavingsBalance))).all()) == 1


@pytest.fixture(params=["", ".demo", ".prod"])
def server_time_zone(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> Iterator[None]:
    """The time zone that each Compose file gives to the backend, or else UTC."""
    if not hasattr(time, "tzset"):
        pytest.skip("The time zone of the process cannot be changed here")
    file = Path(__file__).resolve().parents[3] / f"docker-compose{request.param}.yml"
    services = yaml.safe_load(file.read_text(encoding="utf-8"))["services"]
    with monkeypatch.context() as patched:
        patched.setenv("TZ", services["backend"]["environment"].get("TZ", "UTC"))
        time.tzset()
        yield
    time.tzset()


@pytest.mark.usefixtures("server_time_zone")
@pytest.mark.parametrize(
    "midnight", ["2027-01-15T00:00+01:00", "2027-07-15T00:00+02:00"]
)
async def test_correct_the_balance_just_after_midnight_in_spain(
    db: AsyncSession,
    revolut: BankAccount,
    monkeypatch: pytest.MonkeyPatch,
    midnight: str,
) -> None:
    """In UTC it is still the day before, for one hour in winter and two in summer."""
    start = datetime.fromisoformat(midnight)

    def set_clock(hours: float) -> None:
        now = (start + timedelta(hours=hours)).timestamp()
        # Where date.today() reads the time.
        monkeypatch.setattr(time, "time", lambda: now)

    set_clock(0.5)
    today = start.date()
    await add(
        db,
        savings(revolut, "-600.00", today - timedelta(days=9)),
        savings(revolut, "-100.00", today),
    )
    await correct_savings(
        db, revolut.user_id, revolut.id, "savings_account", Decimal(700)
    )

    assert await db.scalar(select(SavingsBalance.as_of)) == today
    assert await saved(db, revolut.user_id) == {"savings_account": Decimal(700)}
    # What had already moved that day is not added again when UTC gets there.
    set_clock(12)
    assert await saved(db, revolut.user_id) == {"savings_account": Decimal(700)}


async def _connect_revolut(
    db: AsyncSession, bank: Any, user_id: uuid.UUID, *accounts: dict[str, Any]
) -> None:
    bank.create_session.return_value = {
        "session_id": uuid.uuid4().hex,
        "accounts": list(accounts),
        "aspsp": {"name": "Revolut", "country": "ES"},
        "access": {},
    }
    svc = BankingService(db, bank)
    session_jti = uuid.uuid4().hex
    init = await svc.initiate_connection(
        user_id, "Revolut", "ES", session_jti=session_jti
    )
    await svc.complete_connection(
        user_id, "code", state=init["state"], session_jti=session_jti
    )
    await db.commit()


async def test_disconnecting_hides_it_and_renewing_brings_it_back(
    db: AsyncSession, bank: Any
) -> None:
    """The corrected balance too, although the connection is another one."""
    user_id = await add_user(db)
    bank.get_all_transactions.return_value = [
        {
            "entry_reference": "r1",
            "amount": Decimal("600.00"),
            "booking_date": YESTERDAY.isoformat(),
            "credit_debit_indicator": "DBIT",
            "status": "BOOK",
            "remittance_information": "To Cuenta\u00a0Remunerada",
            "description": "To Cuenta\u00a0Remunerada",
            "bank_transaction_code": "TRANSFER",
        }
    ]
    with patch("app.transactions.service.categorize_batch", new=AsyncMock()):
        await _connect_revolut(db, bank, user_id, renewal.account("old"))
        assert await saved(db, user_id) == {"savings_account": Decimal("600.00")}
        account = (await renewal.stored(db))["old"]
        old_connection = account.connection_id
        await correct_savings(
            db, user_id, account.id, "savings_account", Decimal("601.50")
        )

        await BankingService(db, bank).disconnect_bank(user_id, old_connection)
        await db.commit()
        hidden = await dashboard(db, user_id)
        assert (hidden.savings, hidden.total_balance) == ([], 0)

        await _connect_revolut(db, bank, user_id, renewal.account("new"))

    account = (await renewal.stored(db))["new"]
    assert account.connection_id != old_connection
    assert await saved(db, user_id) == {"savings_account": Decimal("601.50")}


async def test_the_command_links_and_undoes_them(
    db: AsyncSession, revolut: BankAccount, capsys: pytest.CaptureFixture[str]
) -> None:
    await add_account(db, revolut.user_id, "Uno")
    db.add(savings(revolut, "-600.00", YESTERDAY))
    await db.commit()

    await backfill.run(db, "apply")
    output = capsys.readouterr().out
    assert "Traspasos unidos: 0" in output
    assert "Movimientos de ahorro: 1" in output
    assert "600.00 EUR" in output
    assert await saved(db, revolut.user_id) == {"savings_account": Decimal("600.00")}

    await backfill.run(db, "undo")
    assert await linked(db) == set()
    assert await saved(db, revolut.user_id) == {}


# ── API ───────────────────────────────────────────────────────────────────────


async def test_api(client: AsyncClient, db: AsyncSession, revolut: BankAccount) -> None:
    moved = savings(revolut, "-600.00", YESTERDAY)
    await add(db, moved)
    stranger = await add_user(db)
    await db.commit()

    tokens: dict[uuid.UUID, str] = {}
    for uid in (revolut.user_id, stranger):
        tokens[uid], _ = await create_user_session(db, uid)
    await db.commit()

    async def call(
        method: str, url: str, user_id: uuid.UUID = revolut.user_id, **options: Any
    ) -> Any:
        headers = {"Authorization": f"Bearer {tokens[user_id]}"}
        return await client.request(method, f"/api/v1{url}", headers=headers, **options)

    url = f"/transfers/savings/{revolut.id}/savings_account"
    changed = await call("PUT", url, json={"balance": "612.34"})
    assert changed.status_code == 204
    [shown] = (await call("GET", "/dashboard/")).json()["savings"]
    assert (shown["balance"], shown["corrected_on"]) == ("612.34", TODAY.isoformat())

    for bad in ("-1", "1.234", "99999999999", "x", None):
        response = await call("PUT", url, json={"balance": bad})
        assert response.status_code == 422, bad
    for other, user_id in (
        (url, stranger),
        (url.replace(str(revolut.id), str(uuid.uuid4())), revolut.user_id),
        (url.replace("savings_account", "money_market_fund"), revolut.user_id),
    ):
        response = await call("PUT", other, user_id, json={"balance": "1"})
        assert response.status_code == 404
    unknown = await call(
        "PUT", url.replace("savings_account", "x"), json={"balance": "1"}
    )
    assert unknown.status_code == 422

    # The list says which product it is.
    [listed] = (await call("GET", "/transactions/")).json()["transactions"]
    assert listed["transfer"]["product"] == "savings_account"
    assert listed["transfer"]["inflow"] is None

    # A pending movement marked by hand is not shown as a savings product,
    # matching load_savings (which only counts booked movements).
    pending = savings(revolut, "-50.00", TODAY)
    pending.status = "PDNG"
    db.add(pending)
    await db.commit()
    linked_pending = await call(
        "POST",
        "/transfers",
        json={"transaction_id": str(pending.id), "other_id": None},
    )
    assert linked_pending.status_code == 201
    assert linked_pending.json()["product"] is None
