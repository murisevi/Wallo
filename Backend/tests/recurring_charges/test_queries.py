"""Figures of the recurring series, and what a request may read or change."""

from __future__ import annotations

import uuid
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import select

from app.categories.models import Category
from app.exchange_rates.models import ExchangeRate
from app.recurring_charges import service as svc
from app.recurring_charges.models import RecurringCharge
from app.transactions.models import Transaction
from app.transfers.models import Transfer
from tests.banking.test_dashboard_cache import BankUser, Sessions, _create_bank_user
from tests.recurring_charges import test_router, test_user_decisions
from tests.recurring_charges.test_router import _add_charge, _seed_bank_and_txns
from tests.recurring_charges.test_user_decisions import World

sessions = test_router.sessions
redis = test_router.redis
bank = test_router.bank
user = test_router.user
api = test_router.api
world = test_user_decisions.world

URL = "/api/v1/recurring-charges"
TODAY = date(2026, 6, 10)


async def add(world: World, name: str, due: date, **values: Any) -> RecurringCharge:
    """A series of the user as it would be stored, without payments."""
    amount = Decimal(values.pop("amount", "120.00"))
    series = RecurringCharge(
        user_id=world.user_id,
        series_key=f"{name}|{uuid.uuid4().hex[:6]}",
        merchant_key=name,
        display_name=name,
        amount=amount,
        amount_min=amount,
        amount_max=amount,
        currency="EUR",
        next_predicted_date=due,
        last_seen_date=due - timedelta(days=30),
        **{
            "direction": "DBIT",
            "source": "auto",
            "periodicity": "MONTHLY",
            "anchor_type": "FIXED_DOM",
            "anchor_value": due.day,
            "status": "active",
            "user_confirmed": True,
            "occurrence_count": 3,
            **values,
        },
    )
    world.db.add(series)
    await world.db.flush()
    return series


# ---------------------------------------------------------------------------
# Figures
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("periodicity", "month", "year"),
    [
        ("WEEKLY", "520.00", "6240.00"),
        ("BIWEEKLY", "260.00", "3120.00"),
        ("SEMI_MONTHLY", "240.00", "2880.00"),
        ("MONTHLY", "120.00", "1440.00"),
        ("BIMONTHLY", "60.00", "720.00"),
        ("QUARTERLY", "40.00", "480.00"),
        ("SEMIANNUAL", "20.00", "240.00"),
        ("ANNUAL", "10.00", "120.00"),
    ],
)
async def test_cost_per_month_and_per_year(
    world: World, periodicity: str, month: str, year: str
) -> None:
    await add(world, "CUOTA", TODAY + timedelta(days=3), periodicity=periodicity)

    listing = await svc.list_recurring(world.db, world.user_id, as_of=TODAY)

    assert listing.summary.monthly_expenses == Decimal(month)
    assert listing.summary.annual_expenses == Decimal(year)
    assert listing.items[0].monthly_equivalent == Decimal(month)


@pytest.mark.parametrize(
    ("due", "values", "expected"),
    [
        (date(2026, 6, 20), {}, "120.00"),
        (date(2026, 6, 10), {}, "120.00"),
        (date(2026, 7, 1), {}, "0.00"),
        (date(2026, 6, 4), {"status": "overdue"}, "120.00"),
        # 12, 19 and 26 June
        (
            date(2026, 6, 12),
            {"periodicity": "WEEKLY", "anchor_type": "FIXED_DOW", "anchor_value": 4},
            "360.00",
        ),
    ],
    ids=["later", "today", "next month", "overdue", "weekly"],
)
@pytest.mark.parametrize("direction", ["DBIT", "CRDT"])
async def test_what_is_left_to_pay_this_month(
    world: World, due: date, values: dict[str, Any], expected: str, direction: str
) -> None:
    await add(world, "CUOTA", due, direction=direction, **values)

    listing = await svc.list_recurring(world.db, world.user_id, as_of=TODAY)
    feed = await svc.get_upcoming_feed(world.db, world.user_id, as_of=TODAY)

    for figures in (listing.summary, feed):
        left = (
            figures.remaining_this_month_expenses,
            figures.remaining_this_month_income,
        )
        wanted = (Decimal(expected), Decimal("0.00"))
        assert left == (wanted if direction == "DBIT" else wanted[::-1])


@pytest.mark.parametrize(
    ("paid", "expected"), [(10, "100.00"), (9, "200.00"), (2, "300.00"), (11, "0.00")]
)
async def test_a_plan_does_not_charge_more_than_what_is_left(
    world: World, paid: int, expected: str
) -> None:
    """12, 19 and 26 June, but the plan has 11 payments."""
    await add(
        world,
        "SOFA A PLAZOS",
        date(2026, 6, 12),
        amount="100.00",
        periodicity="WEEKLY",
        anchor_type="FIXED_DOW",
        anchor_value=4,
        is_installment=True,
        installment_total=11,
        installment_paid=paid,
    )
    listing = await svc.list_recurring(world.db, world.user_id, as_of=TODAY)
    assert listing.summary.remaining_this_month_expenses == Decimal(expected)


async def test_the_feed_only_has_what_is_coming_soon(world: World) -> None:
    soon = TODAY + timedelta(days=10)
    await add(world, "PRONTO", soon)
    await add(world, "TARDE", TODAY - timedelta(days=5), status="overdue")
    await add(world, "ULTIMO DIA", TODAY + timedelta(days=35))
    await add(world, "LEJOS", TODAY + timedelta(days=36), periodicity="ANNUAL")
    for state in ("suggested", "suspended", "paused", "ended", "rejected"):
        await add(world, state.upper(), soon, status=state)

    feed = await svc.get_upcoming_feed(world.db, world.user_id, as_of=TODAY)

    assert [s.display_name for s in feed.items] == ["TARDE", "PRONTO", "ULTIMO DIA"]
    assert feed.suggested_count == 1


async def test_filters_of_the_list(world: World) -> None:
    soon = TODAY + timedelta(days=10)
    states = ("active", "suggested", "paused", "ended", "rejected", "suspended")
    for state in states:
        await add(world, state, soon, status=state)
    await add(world, "nómina", soon, direction="CRDT")

    async def names(**filters: Any) -> set[str]:
        listing = await svc.list_recurring(
            world.db, world.user_id, as_of=TODAY, **filters
        )
        return {s.display_name for s in listing.items}

    assert await names() == {"active", "suggested", "paused", "nómina"}
    assert await names(include_ended=True) == {*states, "nómina"}
    assert await names(statuses=["ended", "paused"]) == {"ended", "paused"}
    assert await names(direction="CRDT") == {"nómina"}


async def test_payments_of_a_month(
    api: AsyncClient, sessions: Sessions, user: BankUser
) -> None:
    days = (date(2026, 1, 31), date(2026, 2, 1), date(2026, 2, 28), date(2026, 3, 1))
    owners = [user, await _create_bank_user(sessions)]
    movements = {}
    for owner in owners:
        _, movements[owner.id] = await _seed_bank_and_txns(
            sessions, owner, [(day, "-30.00", "GIMNASIO", "DBIT") for day in days]
        )
        async with sessions() as db:
            foreign = await db.get(Transaction, movements[owner.id][2])
            assert foreign is not None
            foreign.currency = "DKK"
            db.add(ExchangeRate(currency="DKK", rate_date=days[1], rate=Decimal("7.5")))
            if owner is user:
                await db.commit()
        series = await _add_charge(sessions, owner, status_val="active")
        for movement in movements[owner.id]:
            linked = await api.post(
                f"{URL}/{series}/occurrences",
                json={"transaction_id": str(movement)},
                headers=owner.headers,
            )
            assert linked.status_code in (200, 201)

    response = await api.get(
        f"{URL}/payments", params={"year": 2026, "month": 2}, headers=user.headers
    )

    first, second = response.json()
    mine = movements[user.id]
    assert [first["transaction_id"], second["transaction_id"]] == [
        str(mine[1]),
        str(mine[2]),
    ]
    assert (first["date"], first["amount"]) == ("2026-02-01", "30.00")
    assert Decimal(first["converted_amount"]) == Decimal("30.00")
    assert Decimal(second["converted_amount"]) == Decimal("4.00")


# ---------------------------------------------------------------------------
# What a request may read or change
# ---------------------------------------------------------------------------


def _series(**more: Any) -> dict[str, Any]:
    return {
        "display_name": "Gimnasio inventado",
        "amount": "30.00",
        "next_predicted_date": str(date.today() + timedelta(days=10)),
        **more,
    }


async def test_nothing_of_another_user_can_be_used(
    api: AsyncClient, sessions: Sessions, user: BankUser
) -> None:
    other = await _create_bank_user(sessions)
    account, [movement] = await _seed_bank_and_txns(
        sessions, other, [(date.today(), "-30.00", "GIMNASIO INVENTADO", "DBIT")]
    )
    async with sessions() as db:
        category = Category(name="Suya", icon="tag", user_id=other.id)
        db.add(category)
        await db.commit()
    mine = await _add_charge(sessions, user, status_val="active")

    for reference in (
        {"category_id": str(category.id)},
        {"account_id": str(account)},
        {"seed_transaction_id": str(movement)},
    ):
        response = await api.post(
            f"{URL}/", json=_series(**reference), headers=user.headers
        )
        assert response.status_code == 404, reference
        if "seed_transaction_id" not in reference:
            response = await api.patch(
                f"{URL}/{mine}", json=reference, headers=user.headers
            )
            assert response.status_code == 404, reference

    response = await api.post(
        f"{URL}/{mine}/occurrences",
        json={"transaction_id": str(movement)},
        headers=user.headers,
    )
    assert response.status_code == 404
    async with sessions() as db:
        [stored] = (await db.scalars(select(RecurringCharge))).all()
    assert (stored.category_id, stored.account_id) == (None, None)


async def test_a_transfer_is_not_a_recurring_payment(
    api: AsyncClient, sessions: Sessions, user: BankUser
) -> None:
    _, [movement] = await _seed_bank_and_txns(
        sessions, user, [(date.today(), "-30.00", "A MI OTRA CUENTA", "DBIT")]
    )
    async with sessions() as db:
        db.add(Transfer(user_id=user.id, outflow_id=movement, reason="manual"))
        await db.commit()
    series = await _add_charge(sessions, user, status_val="active")

    created = await api.post(
        f"{URL}/",
        json=_series(seed_transaction_id=str(movement)),
        headers=user.headers,
    )
    linked = await api.post(
        f"{URL}/{series}/occurrences",
        json={"transaction_id": str(movement)},
        headers=user.headers,
    )

    assert (created.status_code, linked.status_code) == (409, 409)
    listing = await api.get(f"{URL}/", headers=user.headers)
    assert len(listing.json()["items"]) == 1


async def test_a_series_of_a_disconnected_bank_is_not_reactivated(
    api: AsyncClient, sessions: Sessions, user: BankUser
) -> None:
    series = await _add_charge(sessions, user, status_val="suspended")
    response = await api.patch(f"{URL}/{series}/resume", headers=user.headers)
    assert response.status_code == 409
    detail = await api.get(f"{URL}/{series}", headers=user.headers)
    assert detail.json()["status"] == "suspended"


async def test_at_most_five_hints(
    api: AsyncClient, sessions: Sessions, user: BankUser
) -> None:
    names = ("ALFA", "BRAVO", "CHARLIE", "DELTA", "ECO", "FOXTROT", "GOLF")
    _, movements = await _seed_bank_and_txns(
        sessions,
        user,
        [
            (date.today() - timedelta(days=day), "-50.00", f"CASERO {name}", "DBIT")
            for day, name in enumerate(names)
        ],
    )
    async with sessions() as db:
        for movement in movements:
            stored = await db.get(Transaction, movement)
            assert stored is not None
            stored.bank_transaction_code = "PMNT-ICDT-STDO"
        await db.commit()

    hints = await api.get(f"{URL}/cold-start-hints", headers=user.headers)

    assert len(hints.json()) == 5


async def test_a_movement_says_whether_its_series_is_only_a_suggestion(
    api: AsyncClient, sessions: Sessions, user: BankUser
) -> None:
    _, [movement] = await _seed_bank_and_txns(
        sessions, user, [(date.today(), "-30.00", "GIMNASIO INVENTADO", "DBIT")]
    )
    series = await _add_charge(sessions, user)
    await api.post(
        f"{URL}/{series}/occurrences",
        json={"transaction_id": str(movement)},
        headers=user.headers,
    )

    async def shown() -> set[tuple[str | None, str | None]]:
        """The same in the dashboard, in the list and when changing the category."""
        headers = user.headers
        recent = await api.get("/api/v1/dashboard/", headers=headers)
        listed = await api.get("/api/v1/transactions/", headers=headers)
        changed = await api.patch(
            f"/api/v1/transactions/{movement}",
            json={"category_id": None},
            headers=headers,
        )
        return {
            (answer["recurring_charge_id"], answer["recurring_status"])
            for answer in (
                recent.json()["recent_transactions"][0],
                listed.json()["transactions"][0],
                changed.json(),
            )
        }

    assert await shown() == {(str(series), "suggested")}
    await api.patch(f"{URL}/{series}/confirm", headers=user.headers)
    assert await shown() == {(str(series), "active")}
    await api.patch(f"{URL}/{series}/reject", headers=user.headers)
    assert await shown() == {(None, None)}
