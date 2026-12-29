"""What the user decides about a series survives the next synchronisation.

Every test does the same: the bank brings payments, the user corrects something, more
payments arrive and it is synchronised again, sometimes several times.
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator, Iterable
from datetime import date, timedelta
from decimal import Decimal

import pytest
from fastapi import HTTPException
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.auth.models import User
from app.banking.models import BankAccount, BankConnection
from app.recurring_charges import service as svc
from app.recurring_charges.models import RecurringCharge, RecurringOccurrence
from app.recurring_charges.schemas import (
    RecurringCreateRequest,
    RecurringSummaryResponse,
    RecurringUpdateRequest,
)
from app.transactions.models import Transaction
from tests.conftest import engine_test


class Clock(date):
    """``date`` for the service, with the day that the test says."""

    now = date(2026, 1, 1)

    @classmethod
    def today(cls) -> date:  # type: ignore[override]
        return cls.now


class World:
    """A user with a bank, and what happens to them."""

    def __init__(self, db: AsyncSession, user_id: uuid.UUID) -> None:
        self.db = db
        self.user_id = user_id
        self.bank: BankConnection
        self.account: uuid.UUID

    async def add_bank(self) -> tuple[BankConnection, uuid.UUID]:
        bank = BankConnection(
            user_id=self.user_id,
            bank_name="Banco Inventado",
            bank_country="ES",
            session_id=str(uuid.uuid4()),
            status="active",
        )
        self.db.add(bank)
        await self.db.flush()
        account = BankAccount(
            connection_id=bank.id,
            user_id=self.user_id,
            external_uid=str(uuid.uuid4()),
            name="Cuenta",
            currency="EUR",
        )
        self.db.add(account)
        await self.db.flush()
        return bank, account.id

    async def pay(
        self,
        name: str,
        amount: str,
        days: Iterable[date],
        *,
        account: uuid.UUID | None = None,
        code: str | None = None,
    ) -> list[uuid.UUID]:
        """Movements of the bank. A positive amount is an income."""
        value = Decimal(amount)
        movements = [
            Transaction(
                account_id=account or self.account,
                user_id=self.user_id,
                amount=value,
                currency="EUR",
                date=day,
                credit_debit_indicator="DBIT" if value < 0 else "CRDT",
                description=name,
                creditor_name=name if value < 0 else None,
                debtor_name=name if value > 0 else None,
                bank_transaction_code=code,
                status="BOOK",
            )
            for day in days
        ]
        self.db.add_all(movements)
        await self.db.flush()
        return [movement.id for movement in movements]

    async def sync(self, day: date, times: int = 1) -> None:
        Clock.now = day
        for _ in range(times):
            await svc.detect_and_upsert(self.db, self.user_id, as_of=day)

    async def series(self, **filters: object) -> list[RecurringCharge]:
        rows = await self.db.scalars(
            select(RecurringCharge)
            .filter_by(user_id=self.user_id, **filters)
            .order_by(RecurringCharge.amount)
            .execution_options(populate_existing=True)
        )
        return list(rows.all())

    async def only(self) -> RecurringCharge:
        [series] = await self.series()
        return series

    async def movements(self, series: RecurringCharge) -> set[uuid.UUID]:
        rows = await self.db.scalars(
            select(RecurringOccurrence.transaction_id).where(
                RecurringOccurrence.charge_id == series.id
            )
        )
        return set(rows.all())

    async def summary(self) -> RecurringSummaryResponse:
        listing = await svc.list_recurring(self.db, self.user_id, as_of=Clock.now)
        return listing.summary

    async def monthly(self) -> Decimal:
        return (await self.summary()).monthly_expenses


@pytest.fixture
async def world(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[World]:
    monkeypatch.setattr(svc, "date", Clock)
    # Without autoflush, as in production.
    maker = async_sessionmaker(engine_test, expire_on_commit=False, autoflush=False)
    async with maker() as db:
        user = User(
            email=f"decisions-{uuid.uuid4()}@example.com",
            name="Persona Inventada",
            hashed_password="hashed",  # noqa: S106
        )
        db.add(user)
        await db.flush()
        value = World(db, user.id)
        value.bank, value.account = await value.add_bank()
        yield value


def monthly(year: int, month: int, count: int, day: int) -> list[date]:
    """``count`` months in a row, always on the same day."""
    months = range(month - 1, month - 1 + count)
    return [date(year + m // 12, m % 12 + 1, day) for m in months]


def create(name: str, amount: str, following: date, **more: object):  # type: ignore[no-untyped-def]
    return RecurringCreateRequest.model_validate(
        {
            "display_name": name,
            "amount": amount,
            "next_predicted_date": following,
            **more,
        }
    )


STREAM = "CINE EN CASA FICTICIO"


# ---------------------------------------------------------------------------
# Merging
# ---------------------------------------------------------------------------


async def test_merged_series_keeps_receiving_the_payments_of_both(world: World) -> None:
    """The gym changed its name, and the user merged the new series into the old one."""
    await world.pay("GIMNASIO VIEJO", "-30.00", monthly(2026, 1, 4, 5))
    await world.pay("FITCLUB NUEVO", "-30.00", monthly(2026, 5, 3, 5))
    await world.sync(date(2026, 7, 8))
    old, new = sorted(await world.series(), key=lambda s: s.first_seen_date)
    await svc.merge_series(world.db, world.user_id, new.id, old.id)
    assert (old.status, old.next_predicted_date) == ("active", date(2026, 8, 5))

    for month in (8, 9):
        await world.pay("FITCLUB NUEVO", "-30.00", [date(2026, month, 5)])
        await world.sync(date(2026, month, 8), times=2)

        assert (old.status, old.occurrence_count) == ("active", month)
        assert old.next_predicted_date == date(2026, month + 1, 5)
        assert (new.status, new.end_reason, new.occurrence_count) == (
            "ended",
            "merged",
            0,
        )
        assert await world.monthly() == Decimal("30.00")
        assert len(await world.series()) == 2


async def test_a_payment_is_not_linked_to_a_series_merged_into_another(
    world: World,
) -> None:
    """It would be hidden there: a merged series counts for nothing."""
    await world.pay("GIMNASIO VIEJO", "-30.00", monthly(2026, 1, 4, 5))
    await world.pay("FITCLUB NUEVO", "-30.00", monthly(2026, 5, 3, 5))
    await world.sync(date(2026, 7, 8))
    old, new = sorted(await world.series(), key=lambda s: s.first_seen_date)
    await svc.merge_series(world.db, world.user_id, new.id, old.id)
    [payment] = await world.pay("OTRO TEXTO DEL BANCO", "-30.00", [date(2026, 8, 5)])

    with pytest.raises(HTTPException) as error:
        await svc.link_transaction(world.db, world.user_id, new.id, payment)
    assert error.value.status_code == 409
    assert (new.status, new.end_reason, new.occurrence_count) == ("ended", "merged", 0)

    await svc.link_transaction(world.db, world.user_id, old.id, payment)
    assert (old.status, old.occurrence_count) == ("active", 8)


async def test_merging_two_prices_of_the_same_merchant(world: World) -> None:
    await world.pay("PAYPAL EUROPE", "-10.00", monthly(2026, 1, 4, 5))
    await world.pay("PAYPAL EUROPE", "-25.00", monthly(2026, 5, 3, 5))
    await world.sync(date(2026, 7, 8))
    cheap, dear = await world.series()
    await svc.merge_series(world.db, world.user_id, cheap.id, dear.id)

    for month in (8, 9):
        await world.pay("PAYPAL EUROPE", "-25.00", [date(2026, month, 5)])
        await world.sync(date(2026, month, 20))

    assert (dear.status, dear.amount, dear.occurrence_count) == (
        "active",
        Decimal("25.00"),
        9,
    )
    assert await world.monthly() == Decimal("25.00")


@pytest.mark.parametrize("keep", ["manual", "detected"])
async def test_merging_with_a_manual_series(world: World, keep: str) -> None:
    [seed] = await world.pay("SEGUROS UNO", "-20.00", [date(2026, 4, 5)])
    await world.pay("COBERTURA DOS", "-20.00", monthly(2026, 1, 3, 5))
    await world.sync(date(2026, 4, 8))
    [detected] = await world.series(source="auto")
    created = await svc.create_manual(
        world.db,
        world.user_id,
        create("Mi seguro", "20", date(2026, 5, 5), seed_transaction_id=seed),
    )
    source, target = (
        (detected.id, created.id) if keep == "manual" else (created.id, detected.id)
    )
    await svc.merge_series(world.db, world.user_id, source, target)

    # The bank uses the name of the series that is no longer there.
    gone = "COBERTURA DOS" if keep == "manual" else "SEGUROS UNO"
    for month in (5, 6, 7):
        await world.pay(gone, "-20.00", [date(2026, month, 5)])
        await world.sync(date(2026, month, 8))

    kept = await svc.get_by_id(world.db, world.user_id, target)
    assert kept is not None
    assert (kept.status, kept.occurrence_count) == ("active", 7)
    assert await world.monthly() == Decimal("20.00")


async def test_an_expense_does_not_merge_with_an_income(world: World) -> None:
    await world.pay(STREAM, "-30.00", monthly(2026, 1, 4, 5))
    await world.pay("NOMINA EMPRESA FICTICIA", "1500.00", monthly(2026, 1, 4, 6))
    await world.sync(date(2026, 4, 8))
    expense, income = await world.series()

    for source, target in ((expense, income), (income, expense)):
        with pytest.raises(HTTPException) as error:
            await svc.merge_series(world.db, world.user_id, source.id, target.id)
        assert error.value.status_code == 409

    assert await world.monthly() == Decimal("30.00")


async def test_a_series_does_not_merge_into_one_out_of_use(world: World) -> None:
    await world.pay("UNO", "-30.00", monthly(2026, 1, 4, 5))
    await world.pay("DOS", "-31.00", monthly(2026, 1, 4, 5))
    await world.sync(date(2026, 4, 8))
    one, two = await world.series()
    await svc.dismiss(world.db, world.user_id, two.id)

    with pytest.raises(HTTPException) as error:
        await svc.merge_series(world.db, world.user_id, one.id, two.id)
    assert error.value.status_code == 409


async def test_a_reactivated_series_is_no_longer_merged(world: World) -> None:
    await world.pay("NUBE FICTICIA", "-5.00", monthly(2026, 1, 3, 3))
    await world.pay(STREAM, "-12.00", monthly(2026, 1, 3, 12))
    await world.sync(date(2026, 3, 20))
    cloud, stream = await world.series()
    await svc.merge_series(world.db, world.user_id, cloud.id, stream.id)
    await svc.resume(world.db, world.user_id, cloud.id)

    [payment] = await world.pay("OTRO TEXTO DEL BANCO", "-5.00", [date(2026, 4, 3)])
    await svc.link_transaction(world.db, world.user_id, cloud.id, payment)
    assert await world.movements(cloud) == {payment}


# ---------------------------------------------------------------------------
# Creating by hand
# ---------------------------------------------------------------------------


async def test_marking_a_payment_with_another_name_does_not_duplicate_it(
    world: World,
) -> None:
    """The name is for the user. The bank goes on using its own."""
    landlord = "TRANSFERENCIA A FAVOR DE CASERO FICTICIO"
    [seed] = await world.pay(landlord, "-650.00", [date(2026, 6, 5)])
    Clock.now = date(2026, 6, 10)
    await svc.create_manual(
        world.db,
        world.user_id,
        create("Alquiler piso", "650", date(2026, 7, 5), seed_transaction_id=seed),
    )
    for month in (7, 8, 9):
        await world.pay(landlord, "-650.00", [date(2026, month, 5)])
        await world.sync(date(2026, month, 8))

    rent = await world.only()
    assert (rent.display_name, rent.status, rent.occurrence_count) == (
        "Alquiler piso",
        "active",
        4,
    )
    assert rent.next_predicted_date == date(2026, 10, 5)
    assert await world.monthly() == Decimal("650.00")


async def test_a_manual_series_without_movement_takes_the_detected_one(
    world: World,
) -> None:
    Clock.now = date(2026, 1, 2)
    await svc.create_manual(
        world.db, world.user_id, create(STREAM, "30", date(2026, 1, 5))
    )
    await world.pay(STREAM, "-30.00", monthly(2026, 1, 4, 5))
    await world.sync(date(2026, 4, 8), times=2)

    series = await world.only()
    assert (series.source, series.occurrence_count) == ("manual", 4)
    assert await world.monthly() == Decimal("30.00")


@pytest.mark.parametrize(
    ("paid_on", "following"),
    [
        (date(2026, 1, 30), date(2026, 3, 1)),
        (date(2026, 2, 1), date(2026, 3, 1)),
        (date(2026, 2, 3), date(2026, 3, 1)),
    ],
    ids=["early", "on its date", "late"],
)
@pytest.mark.parametrize("how", ["sync", "by hand"])
async def test_a_paid_manual_series_waits_for_the_next_month(
    world: World, paid_on: date, following: date, how: str
) -> None:
    Clock.now = date(2026, 1, 20)
    created = await svc.create_manual(
        world.db, world.user_id, create(STREAM, "30", date(2026, 2, 1))
    )
    name = STREAM if how == "sync" else "OTRO TEXTO DEL BANCO"
    [payment] = await world.pay(name, "-30.00", [paid_on])
    if how == "by hand":
        Clock.now = paid_on
        await svc.link_transaction(world.db, world.user_id, created.id, payment)
    await world.sync(date(2026, 2, 10))

    series = await world.only()
    assert (series.status, series.occurrence_count) == ("active", 1)
    assert series.next_predicted_date == following
    summary = await world.summary()
    assert summary.overdue_count == 0
    assert summary.remaining_this_month_expenses == 0


async def test_an_old_payment_does_not_move_the_date_that_the_user_wrote(
    world: World,
) -> None:
    [seed] = await world.pay(STREAM, "-30.00", [date(2026, 1, 5)])
    Clock.now = date(2026, 1, 8)
    created = await svc.create_manual(
        world.db,
        world.user_id,
        create("Trimestre", "30", date(2026, 4, 5), seed_transaction_id=seed),
    )
    assert created.next_predicted_date == date(2026, 4, 5)
    assert (created.first_seen_date, created.last_seen_date) == (
        date(2026, 1, 5),
        date(2026, 1, 5),
    )


async def test_an_overdue_manual_series_is_active_again_once_paid(world: World) -> None:
    Clock.now = date(2026, 1, 2)
    await svc.create_manual(
        world.db, world.user_id, create(STREAM, "30", date(2026, 1, 5))
    )
    await world.sync(date(2026, 1, 13))
    series = await world.only()
    assert series.status == "overdue"

    await world.pay(STREAM, "-30.00", [date(2026, 1, 14)])
    await world.sync(date(2026, 1, 15))
    assert (series.status, series.next_predicted_date) == ("active", date(2026, 2, 5))

    await world.pay(STREAM, "-30.00", [date(2026, 2, 5)])
    await world.sync(date(2026, 2, 6))
    assert (series.status, series.next_predicted_date) == ("active", date(2026, 3, 5))


async def test_an_overdue_series_is_active_as_soon_as_its_payment_is_linked(
    world: World,
) -> None:
    await world.pay(STREAM, "-30.00", monthly(2026, 1, 4, 5))
    await world.sync(date(2026, 5, 14))
    series = await world.only()
    assert series.status == "overdue"
    [payment] = await world.pay("OTRO TEXTO DEL BANCO", "-30.00", [date(2026, 5, 13)])

    detail = await svc.link_transaction(world.db, world.user_id, series.id, payment)
    assert (detail.status, detail.next_predicted_date) == ("active", date(2026, 6, 5))

    await world.sync(date(2026, 5, 15), times=2)
    assert (series.status, series.occurrence_count) == ("active", 5)
    assert series.next_predicted_date == date(2026, 6, 5)


async def test_a_payment_linked_by_hand_does_not_turn_the_series_into_its_merchant(
    world: World,
) -> None:
    """That merchant is detected with two payments, and one of them was already here."""
    telecom, cloud = "TELECOM FICTICIA", "NUBE FICTICIA"
    [unlinked, *_] = await world.pay(telecom, "-60.00", monthly(2026, 3, 2, 6))
    await world.pay(telecom, "-72.00", [date(2026, 5, 6)])
    [linked] = await world.pay(cloud, "-77.00", [date(2026, 2, 11)])
    await world.sync(date(2026, 5, 10))
    series = await world.only()
    await svc.confirm(world.db, world.user_id, series.id)
    await svc.link_transaction(world.db, world.user_id, series.id, linked)
    await svc.unlink_transaction(world.db, world.user_id, series.id, unlinked)

    await world.pay(cloud, "-77.00", [date(2026, 5, 11)])
    await world.sync(date(2026, 6, 2), times=2)

    rows = await world.series()
    [same] = [row for row in rows if row.id == series.id]
    assert (same.merchant_key, same.status) == (telecom, "active")
    assert linked in await world.movements(same)
    for row in rows:
        assert unlinked not in await world.movements(row)


async def test_the_rest_of_a_series_is_not_another_one(world: World) -> None:
    """The user linked most of the payments of a school to the series of the radio."""
    await world.pay("RADIO FICTICIA", "-9.00", monthly(2026, 1, 3, 3))
    await world.sync(date(2026, 3, 10))
    radio = await world.only()
    for payment in await world.pay(
        "COLEGIO INVENTADO", "-15.00", monthly(2026, 1, 3, 18)
    ):
        await svc.link_transaction(world.db, world.user_id, radio.id, payment)

    await world.pay("RADIO FICTICIA", "-9.00", monthly(2026, 4, 3, 3))
    await world.pay("COLEGIO INVENTADO", "-15.00", monthly(2026, 4, 2, 18))
    await world.sync(date(2026, 6, 5), times=2)

    assert (await world.only()).id == radio.id


async def test_payments_renamed_by_the_bank_do_not_take_their_series_along(
    world: World,
) -> None:
    """Two payments in common out of five are not enough to be the same series."""
    telecom, cloud = "TELECOM FICTICIA", "NUBE FICTICIA"
    [_, *renamed] = await world.pay(telecom, "-60.00", monthly(2026, 1, 3, 6))
    await world.sync(date(2026, 3, 10))
    series = await world.only()
    await svc.confirm(world.db, world.user_id, series.id)

    for payment in renamed:
        movement = await world.db.get_one(Transaction, payment)
        movement.description = movement.creditor_name = cloud
    await world.pay(cloud, "-60.00", monthly(2026, 4, 3, 6))
    await world.sync(date(2026, 6, 10), times=2)

    [same] = [row for row in await world.series() if row.id == series.id]
    assert (same.merchant_key, same.display_name) == (telecom, series.display_name)
    [other] = [row for row in await world.series() if row.id != series.id]
    assert (other.merchant_key, other.occurrence_count) == (cloud, 3)


# ---------------------------------------------------------------------------
# Unlinking
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("position", [0, 2, 4])
async def test_an_unlinked_payment_does_not_come_back(
    world: World, position: int
) -> None:
    payments = await world.pay(STREAM, "-9.99", monthly(2026, 1, 5, 5))
    await world.sync(date(2026, 5, 8))
    series = await world.only()
    wrong = payments[position]
    assert await svc.unlink_transaction(world.db, world.user_id, series.id, wrong)
    assert series.occurrence_count == 4

    await world.sync(date(2026, 5, 9), times=2)
    [june] = await world.pay(STREAM, "-9.99", [date(2026, 6, 5)])
    await world.sync(date(2026, 6, 8))

    assert await world.movements(series) == {*payments, june} - {wrong}
    assert len(await world.series()) == 1

    # Linking it by hand is the way back.
    await svc.link_transaction(world.db, world.user_id, series.id, wrong)
    await world.sync(date(2026, 6, 9), times=2)
    assert await world.movements(series) == {*payments, june}


async def test_unlinking_the_only_payment_expects_it_again(world: World) -> None:
    [seed] = await world.pay(STREAM, "-30.00", [date(2026, 2, 1)])
    Clock.now = date(2026, 2, 3)
    created = await svc.create_manual(
        world.db,
        world.user_id,
        create("Curso", "30", date(2026, 3, 1), seed_transaction_id=seed),
    )
    await svc.unlink_transaction(world.db, world.user_id, created.id, seed)
    await world.sync(date(2026, 2, 4), times=2)

    series = await world.only()
    assert (series.occurrence_count, series.next_predicted_date, series.status) == (
        0,
        date(2026, 2, 1),
        "active",
    )


# ---------------------------------------------------------------------------
# Editing
# ---------------------------------------------------------------------------


async def test_changing_the_name_does_not_freeze_the_amount(world: World) -> None:
    await world.pay(STREAM, "-9.99", monthly(2026, 1, 4, 5))
    await world.sync(date(2026, 4, 8))
    series = await world.only()
    await svc.update_charge(
        world.db,
        world.user_id,
        series.id,
        RecurringUpdateRequest(display_name="Mi tele"),
    )
    await world.pay(STREAM, "-14.99", monthly(2026, 5, 3, 5))
    await world.sync(date(2026, 7, 8), times=2)

    assert (series.display_name, series.amount) == ("Mi tele", Decimal("14.99"))
    assert (series.previous_amount, series.price_changed_at) == (
        Decimal("9.99"),
        date(2026, 5, 5),
    )
    assert series.occurrence_count == 7


async def test_an_edited_amount_stays_and_the_name_follows_the_bank(
    world: World,
) -> None:
    await world.pay(STREAM, "-9.99", monthly(2026, 1, 4, 5))
    await world.sync(date(2026, 4, 8))
    series = await world.only()
    name = series.display_name
    await svc.update_charge(
        world.db,
        world.user_id,
        series.id,
        # A page that sends every field, although only the amount is different.
        RecurringUpdateRequest(
            display_name=name,
            amount=Decimal("12.00"),
            periodicity="MONTHLY",
            next_predicted_date=series.next_predicted_date,
        ),
    )
    assert series.edited_fields == ["amount"]

    series.display_name = "Nombre antiguo"
    await world.pay(STREAM, "-9.99", [date(2026, 5, 5)])
    await world.sync(date(2026, 5, 8))
    assert (series.amount, series.display_name) == (Decimal("12.00"), name)


async def test_saving_without_changes_does_not_fix_anything(world: World) -> None:
    await world.pay(STREAM, "-9.99", monthly(2026, 1, 4, 5))
    await world.sync(date(2026, 4, 8))
    series = await world.only()
    await svc.update_charge(
        world.db,
        world.user_id,
        series.id,
        RecurringUpdateRequest(
            display_name=series.display_name, amount=series.amount, notes=None
        ),
    )
    assert (series.is_user_modified, series.edited_fields) == (False, None)


@pytest.mark.parametrize(
    ("changes", "anchor", "following"),
    [
        (
            {"next_predicted_date": date(2026, 4, 20)},
            ("FIXED_DOM", 20),
            date(2026, 5, 20),
        ),
        (
            {"periodicity": "ANNUAL"},
            ("FIXED_MONTH_DAY", 305),
            date(2027, 3, 5),
        ),
        (
            {"periodicity": "WEEKLY", "next_predicted_date": date(2026, 4, 6)},
            ("FIXED_DOW", 0),
            date(2026, 4, 13),
        ),
        ({"anchor_type": "END_OF_MONTH"}, ("END_OF_MONTH", 31), date(2026, 3, 31)),
        ({"anchor_value": 12}, ("FIXED_DOM", 12), date(2026, 4, 12)),
    ],
    ids=["date", "periodicity", "both", "kind of day", "day"],
)
async def test_editing_the_date_moves_the_day_of_the_charge(
    world: World, changes: dict[str, object], anchor: tuple[str, int], following: date
) -> None:
    await world.pay(STREAM, "-30.00", monthly(2025, 12, 4, 5))
    await world.sync(date(2026, 3, 8))
    series = await world.only()
    await svc.update_charge(
        world.db,
        world.user_id,
        series.id,
        # The day that the page had loaded, which the user has not touched.
        RecurringUpdateRequest.model_validate({"anchor_value": 5, **changes}),
    )
    assert (series.anchor_type, series.anchor_value) == anchor

    if "next_predicted_date" in changes:
        assert series.next_predicted_date == changes["next_predicted_date"]
        [payment] = await world.pay(STREAM, "-30.00", [series.next_predicted_date])
        await svc.link_transaction(world.db, world.user_id, series.id, payment)
    assert series.next_predicted_date == following

    await world.sync(date(2026, 3, 9), times=2)
    assert series.next_predicted_date == following


@pytest.mark.parametrize("told", [True, False], ids=["user says so", "only renamed"])
async def test_an_edited_series_follows_a_charge_that_changes_its_day(
    world: World, told: bool
) -> None:
    await world.pay(STREAM, "-30.00", monthly(2026, 1, 4, 15))
    await world.sync(date(2026, 4, 16))
    series = await world.only()
    changes = {"next_predicted_date": date(2026, 5, 3)} if told else {}
    await svc.update_charge(
        world.db,
        world.user_id,
        series.id,
        RecurringUpdateRequest.model_validate({"display_name": "Mi cuota", **changes}),
    )
    for month in (5, 6, 7):
        await world.pay(STREAM, "-30.00", [date(2026, month, 3)])
        await world.sync(date(2026, month, 12), times=2)
        assert (series.status, series.occurrence_count) == ("active", month)
        assert series.next_predicted_date > date(2026, month, 12)

    assert len(await world.series()) == 1
    assert await world.monthly() == Decimal("30.00")


async def test_a_payment_on_the_date_that_the_user_wrote_is_linked(
    world: World,
) -> None:
    """Even with another payment a few days before."""
    [seed] = await world.pay("ACADEMIA INVENTADA", "-50.00", [date(2026, 5, 20)])
    Clock.now = date(2026, 5, 21)
    academy = await svc.create_manual(
        world.db,
        world.user_id,
        create("Academia", "50", date(2026, 6, 20), seed_transaction_id=seed),
    )
    await svc.update_charge(
        world.db,
        world.user_id,
        academy.id,
        RecurringUpdateRequest(next_predicted_date=date(2026, 5, 29)),
    )
    [payment] = await world.pay("ACADEMIA INVENTADA", "-50.00", [date(2026, 5, 29)])
    await world.sync(date(2026, 5, 30), times=2)

    assert await world.movements(await world.only()) == {seed, payment}


@pytest.mark.parametrize("periodicity", ["BIMONTHLY", "QUARTERLY"])
async def test_an_edited_periodicity_stays(world: World, periodicity: str) -> None:
    await world.pay(STREAM, "-40.00", monthly(2026, 1, 4, 5))
    await world.sync(date(2026, 4, 10))
    series = await world.only()
    await svc.update_charge(
        world.db,
        world.user_id,
        series.id,
        RecurringUpdateRequest.model_validate({"periodicity": periodicity}),
    )
    await world.pay(STREAM, "-40.00", [date(2026, 5, 5)])
    await world.sync(date(2026, 5, 10), times=2)

    assert (await world.only()).periodicity == periodicity


# ---------------------------------------------------------------------------
# Rejecting
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("rejected", ["4.99", "5.99"])
async def test_rejecting_a_series_leaves_its_neighbour(
    world: World, rejected: str
) -> None:
    await world.pay("PAYPAL EUROPE", "-4.99", monthly(2026, 1, 4, 5))
    await world.pay("PAYPAL EUROPE", "-5.99", monthly(2026, 1, 4, 18))
    await world.sync(date(2026, 4, 20))
    [no] = await world.series(amount=Decimal(rejected))
    await svc.dismiss(world.db, world.user_id, no.id)

    for month in (5, 6, 7):
        await world.pay("PAYPAL EUROPE", "-4.99", [date(2026, month, 5)])
        await world.pay("PAYPAL EUROPE", "-5.99", [date(2026, month, 18)])
        await world.sync(date(2026, month, 20), times=2)

    [yes] = [s for s in await world.series() if s.id != no.id]
    assert (yes.status, yes.occurrence_count, no.status) == ("active", 7, "rejected")
    assert await world.monthly() == yes.amount


async def test_a_new_neighbour_of_a_rejected_series_is_shown(world: World) -> None:
    await world.pay("PAYPAL EUROPE", "-4.99", monthly(2026, 1, 4, 5))
    await world.sync(date(2026, 4, 20))
    rejected = await world.only()
    await svc.dismiss(world.db, world.user_id, rejected.id)

    await world.pay("PAYPAL EUROPE", "-4.99", monthly(2026, 5, 4, 5))
    await world.pay("PAYPAL EUROPE", "-5.99", monthly(2026, 6, 3, 18))
    await world.sync(date(2026, 8, 20), times=2)

    [new] = [s for s in await world.series() if s.id != rejected.id]
    assert (new.amount, new.status) == (Decimal("5.99"), "active")


@pytest.mark.parametrize(("amount", "shown"), [("-12.00", False), ("-60.00", True)])
async def test_a_rejection_without_its_payments_is_about_that_amount(
    world: World, amount: str, shown: bool
) -> None:
    """The bank was disconnected without keeping its movements, and connected again."""
    old = await world.pay(STREAM, "-12.00", monthly(2026, 1, 4, 8))
    await world.sync(date(2026, 4, 10))
    await svc.dismiss(world.db, world.user_id, (await world.only()).id)
    for table in (RecurringOccurrence, Transaction):
        key = Transaction.id if table is Transaction else table.transaction_id
        await world.db.execute(delete(table).where(key.in_(old)))

    await world.pay(STREAM, amount, monthly(2026, 1, 5, 8))
    await world.sync(date(2026, 5, 10), times=2)

    assert bool(await world.series(status="active")) is shown


async def test_a_movement_of_a_rejected_series_can_be_used_again(world: World) -> None:
    payments = await world.pay(STREAM, "-9.99", monthly(2026, 1, 4, 5))
    await world.sync(date(2026, 4, 8))
    rejected = await world.only()
    await svc.dismiss(world.db, world.user_id, rejected.id)

    created = await svc.create_manual(
        world.db,
        world.user_id,
        create("Mi cine", "9.99", date(2026, 5, 5), seed_transaction_id=payments[3]),
    )
    await svc.link_transaction(world.db, world.user_id, created.id, payments[2])
    await world.pay(STREAM, "-9.99", [date(2026, 5, 5)])
    await world.sync(date(2026, 5, 8), times=2)

    [mine] = await world.series(source="manual")
    assert (mine.status, mine.occurrence_count) == ("active", 5)
    assert rejected.status == "rejected"
    assert await world.monthly() == Decimal("9.99")


async def test_a_movement_of_a_series_in_use_is_not_taken(world: World) -> None:
    payments = await world.pay(STREAM, "-9.99", monthly(2026, 1, 4, 5))
    await world.sync(date(2026, 4, 8))
    with pytest.raises(HTTPException) as error:
        await svc.create_manual(
            world.db,
            world.user_id,
            create("Otra", "9.99", date(2026, 5, 5), seed_transaction_id=payments[3]),
        )
    assert error.value.status_code == 409


async def test_ignoring_a_hint_does_not_hide_the_series(world: World) -> None:
    insurance = "RECIBO SEGURO FICTICIO"
    [first] = await world.pay(insurance, "-25.00", [date(2026, 1, 5)])
    Clock.now = date(2026, 1, 8)
    assert [h.txn_id for h in await svc.get_cold_start_hints(world.db, world.user_id)]
    for _ in range(2):
        assert await svc.dismiss_cold_start_hint(world.db, world.user_id, first)
    assert await svc.get_cold_start_hints(world.db, world.user_id) == []
    assert await world.series() == []

    # A second movement does not bring the hint back, but a series is something else.
    await world.pay(insurance, "-25.00", [date(2026, 3, 20)])
    assert await svc.get_cold_start_hints(world.db, world.user_id) == []
    await world.pay(insurance, "-25.00", monthly(2026, 2, 5, 5))
    await world.sync(date(2026, 6, 8))
    [series] = [s for s in await world.series() if s.status != "ended"]
    assert (series.status, series.occurrence_count) == ("active", 6)


# ---------------------------------------------------------------------------
# Pausing, ending and reactivating
# ---------------------------------------------------------------------------


async def test_a_pause_survives_disconnecting_and_connecting_the_bank(
    world: World,
) -> None:
    await world.pay(STREAM, "-30.00", monthly(2026, 1, 4, 5))
    await world.sync(date(2026, 4, 8))
    series = await world.only()
    Clock.now = date(2026, 4, 9)
    await svc.pause(world.db, world.user_id, series.id)

    world.bank.status = "disconnected"
    await world.db.flush()
    await svc.reconcile_after_disconnect(world.db, world.user_id)
    assert (await world.only()).status == "suspended"
    world.bank.status = "active"
    await world.db.flush()
    await world.sync(date(2026, 4, 10), times=2)

    assert (await world.only()).status == "paused"
    assert await world.monthly() == 0


@pytest.mark.parametrize("stop", [svc.pause, svc.end_series, svc.dismiss])
async def test_a_reactivated_series_stays_active(world: World, stop) -> None:  # type: ignore[no-untyped-def]
    await world.pay(STREAM, "-30.00", monthly(2026, 1, 4, 5))
    await world.sync(date(2026, 4, 8))
    series = await world.only()
    Clock.now = date(2026, 4, 9)
    await stop(world.db, world.user_id, series.id)
    await world.sync(date(2026, 8, 1))

    Clock.now = date(2026, 8, 9)
    answer = await svc.resume(world.db, world.user_id, series.id)
    assert (answer.status, answer.next_predicted_date) == ("active", date(2026, 9, 5))
    await world.sync(date(2026, 8, 10), times=2)
    assert (series.status, series.next_predicted_date) == ("active", date(2026, 9, 5))

    # From then on it is like any other: if it is not paid, it is late, and it ends.
    await world.sync(date(2026, 9, 20))
    assert series.status == "overdue"
    await world.sync(date(2026, 10, 20))
    assert (series.status, series.end_reason) == ("ended", "auto_lapsed")


async def test_a_reactivated_plan_that_was_paid_is_no_longer_a_plan(
    world: World,
) -> None:
    await world.pay(STREAM, "-30.00", monthly(2026, 1, 4, 5))
    await world.sync(date(2026, 4, 8))
    series = await world.only()
    done = await svc.set_installment(world.db, world.user_id, series.id, 4)
    assert (done.status, done.end_reason) == ("ended", "installment_completed")

    await svc.resume(world.db, world.user_id, series.id)
    await world.sync(date(2026, 4, 9), times=2)
    assert (series.status, series.is_installment) == ("active", False)


async def test_s13_a_plan_counts_its_payments_and_is_not_created_again(
    world: World,
) -> None:
    """Two purchases before the plan, and its three payments."""
    await world.pay("TECHSTORE", "-100.00", monthly(2026, 1, 5, 10))
    await world.sync(date(2026, 5, 15))
    await svc.set_installment(
        world.db,
        world.user_id,
        (await world.only()).id,
        3,
        start_date=date(2026, 3, 10),
    )
    for _ in range(2):
        plan = await world.only()
        assert (plan.installment_paid, plan.installment_total) == (3, 3)
        assert (plan.status, plan.end_reason) == ("ended", "installment_completed")
        await world.sync(date(2026, 5, 16))


async def test_s14_paused_reactivated_and_rejected(world: World) -> None:
    await world.pay("APP INVENTADA", "-12.40", monthly(2026, 1, 4, 5))
    await world.sync(date(2026, 4, 10))
    await svc.pause(world.db, world.user_id, (await world.only()).id)
    await world.sync(date(2026, 5, 4))
    assert (await world.only()).status == "paused"

    await world.pay("APP INVENTADA", "-12.40", [date(2026, 5, 5)])
    await world.sync(date(2026, 5, 8))
    assert (await world.only()).status == "active"

    await svc.dismiss(world.db, world.user_id, (await world.only()).id)
    await world.pay("APP INVENTADA", "-12.40", [date(2026, 6, 5)])
    await world.sync(date(2026, 6, 8), times=2)
    assert (await world.only()).status == "rejected"


async def test_correcting_the_number_of_payments_reopens_the_plan(world: World) -> None:
    """Four payments of a plan that had 12 and was written down as 4."""
    movements = await world.pay("TIENDA DE SOFAS", "-50.00", monthly(2026, 1, 4, 10))
    await world.sync(date(2026, 4, 12))
    plan = await world.only()
    await svc.set_installment(world.db, world.user_id, plan.id, 4)
    await world.sync(date(2026, 4, 13))
    plan = await world.only()
    assert (plan.status, plan.end_reason) == ("ended", "installment_completed")

    # Neither saving it again nor synchronising opens it
    await svc.set_installment(world.db, world.user_id, plan.id, 4)
    assert (await world.only()).status == "ended"

    await svc.set_installment(world.db, world.user_id, plan.id, 12)
    await world.sync(date(2026, 4, 14), times=2)
    plan = await world.only()
    assert (plan.status, plan.end_reason, plan.ended_at) == ("active", None, None)
    assert (plan.installment_paid, plan.installment_total) == (4, 12)
    assert plan.next_predicted_date == date(2026, 5, 10)

    # The same from the other side: a payment that was not of the plan
    await svc.set_installment(world.db, world.user_id, plan.id, 4)
    await svc.unlink_transaction(world.db, world.user_id, plan.id, movements[0])
    plan = await world.only()
    assert (plan.status, plan.installment_paid) == ("active", 3)


async def test_other_purchases_do_not_pay_a_plan_of_the_same_shop(
    world: World,
) -> None:
    [first] = await world.pay("ELECTRO FICTICIA", "-100.00", [date(2026, 1, 5)])
    Clock.now = date(2026, 1, 8)
    await svc.create_manual(
        world.db,
        world.user_id,
        create(
            "Lavadora",
            "100.00",
            date(2026, 2, 5),
            seed_transaction_id=first,
            is_installment=True,
            installment_total=4,
        ),
    )
    await world.pay("ELECTRO FICTICIA", "-119.00", [date(2026, 1, 20)])
    await world.pay("ELECTRO FICTICIA", "-85.00", [date(2026, 2, 4)])
    await world.sync(date(2026, 2, 4))
    [second] = await world.pay("ELECTRO FICTICIA", "-100.00", [date(2026, 2, 6)])
    await world.pay("ELECTRO FICTICIA", "-85.00", [date(2026, 2, 14)])
    await world.sync(date(2026, 2, 16), times=2)

    [plan] = await world.series(source="manual")
    assert (plan.installment_paid, plan.status) == (2, "active")
    assert await world.movements(plan) == {first, second}


@pytest.mark.parametrize(
    ("written", "bank", "paid"),
    [("Luz", "LUZERNA CAFE", 0), ("Luz", "COMERCIAL LUZ", 1), ("Luz", "LUZ", 1)],
)
async def test_a_name_inside_another_word_is_another_merchant(
    world: World, written: str, bank: str, paid: int
) -> None:
    Clock.now = date(2026, 1, 2)
    await svc.create_manual(
        world.db, world.user_id, create(written, "20.00", date(2026, 1, 10))
    )
    await world.pay(bank, "-20.00", [date(2026, 1, 10)])
    await world.sync(date(2026, 1, 11))
    assert (await world.only()).occurrence_count == paid


async def test_purchases_of_other_shops_do_not_pay_a_plan(world: World) -> None:
    """Nor do several payments of the same month, or with another amount."""
    Clock.now = date(2026, 1, 2)
    await svc.create_manual(
        world.db,
        world.user_id,
        create(
            "Tienda de sofás",
            "50.00",
            date(2026, 1, 10),
            is_installment=True,
            installment_total=4,
        ),
    )
    await world.pay("TIENDA DE SOFAS", "-50.00", [date(2026, 1, 10)])
    await world.pay("TIENDA DE SOFAS", "-50.00", [date(2026, 1, 12)])
    await world.pay("TIENDA DE SOFAS", "-19.00", [date(2026, 2, 9)])
    await world.pay("TIENDA DE DISCOS", "-50.00", monthly(2026, 2, 2, 10))
    await world.pay("LIBRERIA INVENTADA", "-50.00", monthly(2026, 2, 2, 11))
    await world.sync(date(2026, 3, 12), times=2)

    [plan] = await world.series(source="manual")
    assert (plan.installment_paid, plan.status) == (1, "overdue")


@pytest.mark.parametrize("confirmed", [True, False])
async def test_a_charge_after_cancelling_waits_for_the_user(
    world: World, confirmed: bool
) -> None:
    await world.pay(STREAM, "-12.99", monthly(2026, 1, 4, 5))
    await world.sync(date(2026, 4, 8))
    series = await world.only()
    if confirmed:
        await svc.confirm(world.db, world.user_id, series.id)
    Clock.now = date(2026, 4, 20)
    await svc.end_series(world.db, world.user_id, series.id)
    await world.sync(date(2026, 4, 21))
    assert series.status == "ended"

    for month in (5, 6, 7):
        await world.pay(STREAM, "-12.99", [date(2026, month, 5)])
        await world.sync(date(2026, month, 8), times=2)
        assert series.status == "suggested"
        assert await world.monthly() == 0

    await svc.confirm(world.db, world.user_id, series.id)
    await world.sync(date(2026, 7, 9), times=2)
    assert series.status == "active"


@pytest.mark.parametrize("confirmed", [True, False])
async def test_late_payments_bring_back_a_series_that_seemed_over(
    world: World, confirmed: bool
) -> None:
    """The consent of the bank expired, and its payments arrived all at once."""
    await world.pay(STREAM, "-9.99", monthly(2026, 1, 4, 5))
    await world.sync(date(2026, 4, 8))
    series = await world.only()
    if confirmed:
        await svc.confirm(world.db, world.user_id, series.id)
    await world.sync(date(2026, 6, 20))
    assert (series.status, series.end_reason) == ("ended", "auto_lapsed")

    await world.pay(STREAM, "-9.99", monthly(2026, 5, 2, 5))
    await world.sync(date(2026, 6, 21), times=2)
    assert (series.status, series.occurrence_count) == ("active", 6)
    assert (series.end_reason, series.ended_at) == (None, None)


async def test_a_payment_of_the_day_of_the_pause_does_not_end_it(world: World) -> None:
    await world.pay(STREAM, "-30.00", monthly(2026, 1, 3, 10))
    await world.sync(date(2026, 4, 10))
    series = await world.only()
    await svc.pause(world.db, world.user_id, series.id)

    await world.pay(STREAM, "-30.00", [date(2026, 4, 10)])
    await world.sync(date(2026, 4, 11))
    assert (await world.only()).status == "paused"


async def test_a_rejected_series_comes_back_when_another_one_has_its_key(
    world: World,
) -> None:
    gone = await world.pay(STREAM, "-9.00", monthly(2026, 1, 3, 5))
    await world.sync(date(2026, 3, 10))
    old = await world.only()
    await svc.dismiss(world.db, world.user_id, old.id)
    # The bank no longer sends the old payments.
    await world.db.execute(
        delete(RecurringOccurrence).where(RecurringOccurrence.transaction_id.in_(gone))
    )
    await world.db.execute(delete(Transaction).where(Transaction.id.in_(gone)))
    await world.pay(STREAM, "-60.00", monthly(2026, 4, 6, 17))
    await world.sync(date(2026, 9, 20))
    [first, second] = await world.series()
    assert first.series_key == second.series_key

    await svc.resume(world.db, world.user_id, old.id)
    [first, second] = await world.series()
    assert first.series_key != second.series_key


@pytest.mark.parametrize("payments", [2, 4])
async def test_undoing_a_rejection_is_not_confirming(
    world: World, payments: int
) -> None:
    """A suggestion goes back to where it was, also some months later."""
    await world.pay(STREAM, "-30.00", monthly(2026, 1, payments, 5))
    await world.sync(date(2026, payments, 8))
    series = await world.only()
    if payments == 4:
        # Charged again after cancelling it: only the user can confirm it.
        await svc.end_series(world.db, world.user_id, series.id)
        await world.pay(STREAM, "-30.00", [date(2026, 5, 5)])
        await world.sync(date(2026, 5, 8))
    assert series.status == "suggested"
    await svc.dismiss(world.db, world.user_id, series.id)

    Clock.now = date(2026, 9, 1)
    answer = await svc.resume(world.db, world.user_id, series.id)
    assert (answer.status, answer.user_confirmed) == ("suggested", False)
    assert answer.next_predicted_date == date(2026, 9, 5)
    await world.sync(date(2026, 9, 2), times=2)
    assert series.status == "suggested"
    assert await world.monthly() == 0

    await svc.confirm(world.db, world.user_id, series.id)
    assert (series.status, await world.monthly()) == ("active", Decimal("30.00"))


# ---------------------------------------------------------------------------
# Suggestions
# ---------------------------------------------------------------------------


async def test_a_suggestion_never_counts(world: World) -> None:
    await world.pay(STREAM, "-49.99", monthly(2026, 1, 2, 5))
    for day in (date(2026, 2, 10), date(2026, 3, 14), date(2026, 3, 20)):
        await world.sync(day, times=2)
        series = await world.only()
        summary = await world.summary()
        assert series.status == "suggested"
        assert (summary.suggested_count, summary.active_count) == (1, 0)
        assert summary.monthly_expenses == 0
        assert summary.remaining_this_month_expenses == 0

    await world.sync(date(2026, 3, 30))
    assert series.status == "ended"


async def test_a_confirmed_pair_has_the_time_of_any_other_series(world: World) -> None:
    await world.pay(STREAM, "-49.99", monthly(2026, 1, 2, 5))
    await world.sync(date(2026, 2, 10))
    series = await world.only()
    await svc.confirm(world.db, world.user_id, series.id)

    await world.sync(date(2026, 3, 30), times=2)
    assert series.status == "overdue"
    await world.sync(date(2026, 4, 12))
    assert series.status == "ended"


async def test_two_payments_left_after_unlinking_are_a_suggestion(world: World) -> None:
    payments = await world.pay(STREAM, "-9.99", monthly(2026, 1, 3, 5))
    await world.sync(date(2026, 3, 8))
    series = await world.only()
    assert series.status == "active"

    await svc.unlink_transaction(world.db, world.user_id, series.id, payments[0])
    assert series.status == "suggested"
    await world.sync(date(2026, 3, 9), times=2)
    assert series.status == "suggested"


# ---------------------------------------------------------------------------
# Banks
# ---------------------------------------------------------------------------


async def test_disconnecting_a_bank_leaves_the_other_one_as_it_was(
    world: World,
) -> None:
    """The same company is paid from two banks: two contracts, not one."""
    telecom = "TELECOM FICTICIA"
    _bank, other = await world.add_bank()
    await world.pay(telecom, "-15.00", monthly(2026, 1, 6, 3))
    await world.pay(telecom, "-40.00", monthly(2026, 1, 6, 17), account=other)
    await world.sync(date(2026, 6, 20))
    small, big = await world.series()
    before = (big.id, big.next_predicted_date, big.occurrence_count)

    world.bank.status = "disconnected"
    await world.db.flush()
    await svc.reconcile_after_disconnect(world.db, world.user_id)
    await world.sync(date(2026, 6, 21), times=2)

    small, big = await world.series()
    assert (small.status, small.amount) == ("suspended", Decimal("15.00"))
    assert (big.status, big.amount) == ("active", Decimal("40.00"))
    assert (big.id, big.next_predicted_date, big.occurrence_count) == before
    assert await world.monthly() == Decimal("40.00")

    world.bank.status = "active"
    await world.db.flush()
    await world.sync(date(2026, 6, 22), times=2)
    assert [s.status for s in await world.series()] == ["active", "active"]
    assert await world.monthly() == Decimal("55.00")


async def test_the_same_charge_on_the_same_day_from_two_banks(world: World) -> None:
    """Same company, price and day. Each series has the payments of one bank."""
    telecom = "TELECOM FICTICIA"
    _bank, other = await world.add_bank()
    ours = await world.pay(telecom, "-9.99", monthly(2026, 1, 6, 3))
    theirs = await world.pay(telecom, "-9.99", monthly(2026, 1, 6, 3), account=other)
    await world.sync(date(2026, 6, 20))
    assert await world.monthly() == Decimal("19.98")
    first, second = await world.series()
    if await world.movements(first) != set(ours):
        first, second = second, first
    assert await world.movements(first) == set(ours)
    assert await world.movements(second) == set(theirs)

    world.bank.status = "disconnected"
    await world.db.flush()
    await svc.reconcile_after_disconnect(world.db, world.user_id)
    await world.sync(date(2026, 6, 21), times=2)

    await world.series()
    assert (first.status, second.status) == ("suspended", "active")
    assert await world.monthly() == Decimal("9.99")


async def test_a_manual_series_does_not_leave_with_its_bank(world: World) -> None:
    """The user wrote it: it may go on being paid from somewhere else."""
    [paid] = await world.pay("GIMNASIO INVENTADO", "-30.00", [date(2026, 6, 5)])
    Clock.now = date(2026, 6, 6)
    await svc.create_manual(
        world.db,
        world.user_id,
        create("Gimnasio", "30.00", date(2026, 7, 5), seed_transaction_id=paid),
    )
    world.bank.status = "disconnected"
    await world.db.flush()
    await svc.reconcile_after_disconnect(world.db, world.user_id)
    await world.sync(date(2026, 6, 20))

    assert (await world.only()).status == "active"
    assert await world.monthly() == Decimal("30.00")


async def test_a_series_of_another_bank_does_not_take_a_suspended_one(
    world: World,
) -> None:
    """Both were charged during the same months, so they are two contracts."""
    insurance = "SEGUROS INVENTADOS"
    await world.pay(insurance, "-40.00", monthly(2026, 1, 4, 5))
    await world.sync(date(2026, 4, 10))
    old = await world.only()
    _bank, other = await world.add_bank()
    world.bank.status = "disconnected"
    await world.db.flush()
    await world.pay(insurance, "-42.00", monthly(2026, 1, 4, 20), account=other)
    await world.sync(date(2026, 4, 25), times=2)

    suspended, active = await world.series()
    assert (suspended.id, suspended.status) == (old.id, "suspended")
    assert (suspended.amount, active.amount) == (Decimal("40.00"), Decimal("42.00"))


# ---------------------------------------------------------------------------
# Rows of the first version
# ---------------------------------------------------------------------------


def _legacy(world: World, amount: str, **more: object) -> RecurringCharge:
    values: dict[str, object] = {
        "user_id": world.user_id,
        "merchant_key": "PAYPAL EUROPE",
        "display_name": "Paypal Europe",
        "amount": Decimal(amount),
        "currency": "EUR",
        "periodicity": "MONTHLY",
        "status": "active",
        "user_confirmed": True,
        "occurrence_count": 3,
        "last_seen_date": date(2026, 5, 10),
        "next_predicted_date": date(2026, 6, 9),
        "series_key": "DBIT|PAYPAL EUROPE|MONTHLY|legacy",
    }
    return RecurringCharge(**(values | more))


@pytest.mark.parametrize("still_paid", [True, False])
async def test_a_confirmed_legacy_series_is_not_given_to_another_one(
    world: World, still_paid: bool
) -> None:
    if still_paid:
        await world.pay("PAYPAL EUROPE", "-7.49", monthly(2026, 3, 4, 10))
    await world.pay("PAYPAL EUROPE", "-5.00", monthly(2026, 4, 3, 7))
    legacy = _legacy(world, "7.49")
    world.db.add(legacy)
    await world.db.flush()
    await world.sync(date(2026, 6, 12), times=2)

    other, mine = await world.series()
    assert mine.id == legacy.id
    assert (mine.amount, mine.user_confirmed) == (Decimal("7.49"), True)
    assert mine.occurrence_count == (4 if still_paid else 3)
    assert (other.amount, other.user_confirmed) == (Decimal("5.00"), False)


async def test_a_legacy_bill_with_a_variable_amount_is_recognised(world: World) -> None:
    for day, amount in zip(
        monthly(2026, 1, 5, 8), ("60", "45", "38", "52", "20"), strict=True
    ):
        await world.pay("RECIBO ENERGIA INVENTADA", f"-{amount}.00", [day])
    await world.sync(date(2026, 5, 9))
    key = (await world.only()).merchant_key
    await world.db.execute(delete(RecurringOccurrence))
    await world.db.execute(delete(RecurringCharge))
    legacy = _legacy(world, "60.00", merchant_key=key, series_key=f"DBIT|{key}|legacy")
    world.db.add(legacy)
    await world.db.flush()

    await world.sync(date(2026, 5, 9), times=2)
    assert (await world.only()).id == legacy.id


# ---------------------------------------------------------------------------
# Repeating the synchronisation
# ---------------------------------------------------------------------------


async def test_synchronising_again_changes_nothing(world: World) -> None:
    _bank, other = await world.add_bank()
    await world.pay("NOMINA EMPRESA FICTICIA", "2000.00", monthly(2026, 1, 6, 1))
    await world.pay(STREAM, "-9.99", monthly(2026, 1, 6, 5))
    await world.pay("PAYPAL EUROPE", "-4.99", monthly(2026, 2, 5, 12))
    await world.pay("PAYPAL EUROPE", "-7.49", monthly(2026, 1, 6, 20), account=other)
    await world.pay("PELUQUERIA", "-15.00", [date(2026, 5, 2), date(2026, 6, 2)])

    async def state() -> list[tuple[object, ...]]:
        columns = [c.key for c in RecurringCharge.__table__.columns]
        skipped = {"updated_at"}
        return [
            (
                *(getattr(s, c) for c in columns if c not in skipped),
                frozenset(await world.movements(s)),
            )
            for s in await world.series()
        ]

    await world.sync(date(2026, 6, 21))
    first = await state()
    assert len(first) == 5
    await world.sync(date(2026, 6, 21), times=2)
    assert await state() == first


async def test_every_payment_knows_when_it_was_expected(world: World) -> None:
    """It used to be the day of the payment, so that no payment was ever late."""
    paid = [date(2026, 1, 5), date(2026, 2, 5), date(2026, 3, 5), date(2026, 4, 7)]
    movements = await world.pay(STREAM, "-12.00", paid)
    await world.sync(date(2026, 4, 8))
    movements += await world.pay(STREAM, "-12.00", [date(2026, 5, 4)])
    await world.sync(date(2026, 5, 6))

    detail = await svc.get_detail(world.db, world.user_id, (await world.only()).id)
    expected = {o.transaction_id: o.expected_date for o in detail.occurrences}
    # 5 April was a Sunday
    assert [expected[movement] for movement in movements] == [
        *paid[:3],
        date(2026, 4, 6),
        date(2026, 5, 5),
    ]


async def test_a_weekly_payment_is_expected_a_week_after_the_one_before(
    world: World,
) -> None:
    mondays = [date(2026, 3, 2) + timedelta(days=7 * n) for n in range(5)]
    movements = await world.pay(STREAM, "-12.00", [*mondays[:4], date(2026, 3, 31)])
    await world.sync(date(2026, 4, 1))

    detail = await svc.get_detail(world.db, world.user_id, (await world.only()).id)
    expected = {o.transaction_id: o.expected_date for o in detail.occurrences}
    assert [expected[movement] for movement in movements] == [None, *mondays[1:]]


async def test_a_weekly_series_keeps_its_monday(world: World) -> None:
    monday = date(2026, 1, 5)
    await world.pay(
        STREAM, "-12.00", [monday + timedelta(days=7 * i) for i in range(8)]
    )
    await world.sync(date(2026, 2, 25))
    series = await world.only()
    assert (series.periodicity, series.anchor_value) == ("WEEKLY", 0)
    assert series.next_predicted_date.weekday() == 0
