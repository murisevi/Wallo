"""See the transfers, link two movements by hand and undo it."""

import uuid
from collections.abc import AsyncGenerator
from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.service import create_user_session
from app.banking.models import BankAccount
from app.categories.models import Category
from app.exchange_rates.models import ExchangeRate
from app.transactions.models import Transaction
from app.transactions.service import get_transactions
from app.transfers.models import Transfer
from app.transfers.service import match_transfers
from tests.conftest import TestSessionLocal, engine_test
from tests.dashboard.test_dashboard_queries import record_queries
from tests.transfers.factories import DAY, add_account, add_user, movement

URL = "/api/v1/transfers"


@dataclass
class Books:
    user_id: uuid.UUID
    category_id: uuid.UUID
    one: BankAccount
    other: BankAccount
    sent: Transaction
    received: Transaction


@pytest.fixture
async def db() -> AsyncGenerator[AsyncSession, None]:
    async with TestSessionLocal() as session:
        yield session


@pytest.fixture
async def books(db: AsyncSession) -> Books:
    """500 moved between two banks, with a category that is wrong for it."""
    user_id = await add_user(db)
    one, other = [await add_account(db, user_id, bank) for bank in ("Uno", "Dos")]
    category = Category(name="Varios", icon="x", type="expense")
    db.add(category)
    await db.flush()
    sent = movement(one, "-500.00", category_id=category.id)
    received = movement(other, "500.00", DAY + timedelta(days=1))
    db.add_all([sent, received])
    await db.commit()
    return Books(user_id, category.id, one, other, sent, received)


class Api:
    def __init__(self, client: AsyncClient, token: str) -> None:
        self._client = client
        self._headers = {"Authorization": f"Bearer {token}"}

    @classmethod
    async def for_user(
        cls, client: AsyncClient, db: AsyncSession, user_id: uuid.UUID
    ) -> "Api":
        token, _ = await create_user_session(db, user_id)
        await db.commit()
        return cls(client, token)

    async def call(self, method: str, url: str, status: int, **options: Any) -> Any:
        response = await self._client.request(
            method, url, headers=self._headers, **options
        )
        assert response.status_code == status, response.text
        return response.json() if response.content else None

    async def link(self, one: Any, other: Any = None, status: int = 201) -> Any:
        body = {"transaction_id": str(one), "other_id": other and str(other)}
        return await self.call("POST", URL, status, json=body)

    async def reject(self, transfer_id: Any, status: int = 204) -> Any:
        return await self.call("POST", f"{URL}/{transfer_id}/reject", status)

    async def movements(self, **filters: Any) -> dict[str, Any]:
        body = await self.call("GET", "/api/v1/transactions/", 200, params=filters)
        assert body["total"] == len(body["transactions"])
        return {row["id"]: row for row in body["transactions"]}


@pytest.fixture
async def api(client: AsyncClient, db: AsyncSession, books: Books) -> Api:
    return await Api.for_user(client, db, books.user_id)


# ── What is shown ─────────────────────────────────────────────────────────────


async def test_every_list_tells_the_other_half(
    db: AsyncSession, api: Api, books: Books
) -> None:
    plain = movement(books.one, "-20.00", other="Tienda Inventada")
    db.add(plain)
    await match_transfers(db, books.user_id)
    await db.commit()
    sent, received, other = (str(m.id) for m in (books.sent, books.received, plain))

    listed = await api.movements()
    dashboard = await api.call("GET", "/api/v1/dashboard/", 200)
    changed = await api.call(
        "PATCH", f"/api/v1/transactions/{sent}", 200, json={"category_id": None}
    )

    transfer = listed[sent]["transfer"]
    assert (transfer["status"], transfer["reason"]) == ("active", "own_name")
    assert transfer["outflow"] == {
        "transaction_id": sent,
        "bank_name": "Uno",
        "currency": "EUR",
        "amount": "-500.00",
        "date": "2025-03-05",
        "description": "Movimiento inventado",
    }
    assert transfer["inflow"]["transaction_id"] == received
    assert transfer["inflow"]["bank_name"] == "Dos"
    assert listed[received]["transfer"] == transfer
    assert listed[other]["transfer"] is None
    recent = {row["id"]: row["transfer"] for row in dashboard["recent_transactions"]}
    assert recent == {sent: transfer, received: transfer, other: None}
    assert changed["transfer"] == transfer


async def test_the_list_costs_the_same_however_many_transfers_it_has(
    db: AsyncSession, books: Books
) -> None:
    async def cost() -> int:
        with record_queries(engine_test) as log:
            await get_transactions(db, books.user_id, page_size=100)
        return len(log.statements)

    # The total, the movements, their transfers and their refunds.
    assert await cost() == 4
    for days in range(20):
        day = DAY + timedelta(days=10 * days)
        db.add_all(
            [movement(books.one, "-5.00", day), movement(books.other, "5.00", day)]
        )
    assert len(await match_transfers(db, books.user_id)) == 21
    await db.commit()
    assert await cost() == 4


async def test_the_filter_of_transfers(
    db: AsyncSession, api: Api, books: Books
) -> None:
    plain = movement(books.one, "-20.00", other="Tienda Inventada")
    shopping = movement(books.one, "-30.00", other="Tienda Inventada")
    shopping.category_id = books.category_id
    db.add_all([plain, shopping])
    await db.commit()
    sent, received = str(books.sent.id), str(books.received.id)
    in_category = {"category_id": str(books.category_id)}

    assert set(await api.movements(category_id="uncategorized")) == {
        received,
        str(plain.id),
    }
    assert set(await api.movements(**in_category)) == {sent, str(shopping.id)}
    assert await api.movements(category_id="transfers") == {}

    await match_transfers(db, books.user_id)
    await db.commit()

    # Each movement is in one option only, and they add up to what the reports say.
    assert set(await api.movements(category_id="uncategorized")) == {str(plain.id)}
    assert set(await api.movements(**in_category)) == {str(shopping.id)}
    assert set(await api.movements(category_id="transfers")) == {sent, received}


async def test_reports_say_what_they_leave_out(
    db: AsyncSession, api: Api, books: Books
) -> None:
    async def note(day: str, period: str = "month") -> Any:
        params = {"period": period, "date": day}
        overview = await api.call("GET", "/api/v1/reports/overview", 200, params=params)
        return overview["transfers"]

    # Each half in one month, and one of them alone.
    last = DAY.replace(day=31)
    crossing = [
        movement(books.one, "-40.00", last),
        movement(books.other, "40.00", last + timedelta(days=1)),
    ]
    alone = movement(books.one, "-7.00", other="Banco Inventado")
    db.add_all([*crossing, alone])
    await db.commit()
    assert await note("2025-03-05") == {"count": 0, "amount": "0"}

    await match_transfers(db, books.user_id)
    await db.commit()
    transfer = await api.link(alone.id)

    assert await note("2025-03-05") == {"count": 3, "amount": "547.00"}
    assert await note("2025-04-05") == {"count": 1, "amount": "40.00"}
    assert await note("2025-04-05", "year") == {"count": 3, "amount": "547.00"}
    await api.reject(transfer["id"])
    assert await note("2025-03-05") == {"count": 2, "amount": "540.00"}


# ── Undo ──────────────────────────────────────────────────────────────────────


async def test_rejecting_brings_both_halves_back_for_good(
    db: AsyncSession, api: Api, books: Books
) -> None:
    before = await api.movements()
    await match_transfers(db, books.user_id)
    await db.commit()
    transfer_id = (await api.movements())[str(books.sent.id)]["transfer"]["id"]

    await api.reject(transfer_id)
    await api.reject(transfer_id)  # Twice is the same as once

    after = await api.movements()
    for id_, row in after.items():
        transfer = row.pop("transfer")
        assert (transfer["id"], transfer["status"]) == (transfer_id, "rejected")
        # Its category too.
        assert row == {k: v for k, v in before[id_].items() if k != "transfer"}
    assert await match_transfers(db, books.user_id) == []


async def test_a_transfer_of_someone_else_cannot_be_rejected(
    db: AsyncSession, client: AsyncClient, books: Books
) -> None:
    await match_transfers(db, books.user_id)
    transfer_id = await db.scalar(select(Transfer.id))
    stranger = await add_user(db)
    await db.commit()

    await (await Api.for_user(client, db, stranger)).reject(transfer_id, 404)
    await (await Api.for_user(client, db, books.user_id)).reject(uuid.uuid4(), 404)

    assert await db.scalar(select(Transfer.status)) == "active"


# ── Link by hand ──────────────────────────────────────────────────────────────


async def test_link_two_movements_with_different_amounts(
    db: AsyncSession, api: Api, books: Books
) -> None:
    fee = movement(books.other, "497.00", DAY + timedelta(days=20))
    db.add(fee)
    await db.commit()

    # In any order: the sign says which one goes out.
    transfer = await api.link(fee.id, books.sent.id)

    assert (transfer["status"], transfer["reason"]) == ("active", "manual")
    assert transfer["outflow"]["transaction_id"] == str(books.sent.id)
    assert transfer["inflow"]["transaction_id"] == str(fee.id)
    stored = (await db.scalars(select(Transfer))).one()
    assert (stored.outflow_id, stored.inflow_id) == (books.sent.id, fee.id)
    assert stored.user_id == books.user_id


@pytest.mark.parametrize("half", ["outflow", "inflow"])
async def test_mark_only_one(api: Api, books: Books, half: str) -> None:
    """The other account is not in Wallo."""
    chosen = books.sent if half == "outflow" else books.received
    missing = {"outflow": "inflow", "inflow": "outflow"}[half]

    transfer = await api.link(chosen.id)

    assert transfer[half]["transaction_id"] == str(chosen.id)
    assert transfer[missing] is None
    assert (await api.movements())[str(chosen.id)]["transfer"] == transfer


async def test_link_what_was_rejected(db: AsyncSession, api: Api, books: Books) -> None:
    await match_transfers(db, books.user_id)
    await db.commit()
    transfer_id = await db.scalar(select(Transfer.id))
    await api.reject(transfer_id)

    transfer = await api.link(books.sent.id, books.received.id)

    # The same pair is no longer rejected.
    assert (transfer["id"], transfer["reason"]) == (str(transfer_id), "manual")
    assert transfer["status"] == "active"
    await api.reject(transfer_id)
    # With another half, that rejection is still true.
    other = movement(books.other, "500.00", DAY + timedelta(days=2))
    db.add(other)
    await db.commit()
    await api.link(books.sent.id, other.id)
    listed = await api.movements()
    assert listed[str(books.sent.id)]["transfer"]["status"] == "active"
    assert listed[str(books.received.id)]["transfer"]["status"] == "rejected"


async def test_what_cannot_be_linked(db: AsyncSession, api: Api, books: Books) -> None:
    stranger = await add_account(db, await add_user(db), "Ajeno")
    old = await add_account(db, books.user_id, "Viejo", status="disconnected")
    foreign = movement(stranger, "500.00")
    disconnected = movement(old, "500.00")
    refund = movement(books.one, "500.00", other="Tienda Inventada")
    empty = movement(books.other, "0.00")
    out = movement(books.other, "-500.00", other="Tienda Inventada")
    db.add_all([foreign, disconnected, refund, empty, out])
    await db.commit()
    sent, received = books.sent.id, books.received.id

    await api.link(sent, foreign.id, 404)
    await api.link(foreign.id, None, 404)
    await api.link(sent, disconnected.id, 404)
    await api.link(disconnected.id, None, 404)
    await api.link(sent, uuid.uuid4(), 404)
    for one, other in (
        (sent, sent),
        (sent, out.id),  # Two that go out
        (received, refund.id),  # Two that come in
        (sent, refund.id),  # Same account: that is a refund
        (sent, empty.id),
        (empty.id, None),
    ):
        await api.link(one, other, 422)
    assert (await db.scalars(select(Transfer))).all() == []

    await api.link(sent, received)
    third = await add_account(db, books.user_id, "Tres")
    spare = [movement(third, "500.00"), movement(third, "-500.00")]
    db.add_all(spare)
    await db.commit()
    for one, other in (
        (sent, spare[0].id),
        (received, spare[1].id),
        (sent, None),
        (sent, received),
    ):
        await api.link(one, other, 409)
    assert len((await db.scalars(select(Transfer))).all()) == 1


async def test_a_movement_cannot_play_both_parts(
    db: AsyncSession, api: Api, books: Books
) -> None:
    """The indexes allow it: only the service looks at the other half too."""
    db.add(Transfer(user_id=books.user_id, inflow_id=books.sent.id, reason="own_name"))
    await db.commit()

    await api.link(books.sent.id, books.received.id, 409)


# ── Candidates ────────────────────────────────────────────────────────────────


async def test_candidates_start_with_the_same_amount(
    db: AsyncSession, api: Api, books: Books
) -> None:
    db.add(ExchangeRate(currency="DKK", rate_date=DAY, rate=Decimal("7.5000")))
    kroner = await add_account(db, books.user_id, "Tres", currency="DKK")
    old = await add_account(db, books.user_id, "Cuatro", status="disconnected")
    foreign = await add_account(db, await add_user(db), "Ajeno")
    after = DAY + timedelta(days=9)
    wanted = [
        books.received,
        movement(books.other, "500.00", after),
        movement(kroner, "3742.50", after),  # 499 euros
        movement(books.other, "480.00"),
        # The same figure in another currency is another amount.
        movement(kroner, "500.00"),
    ]
    linked = movement(books.other, "500.00")
    db.add_all(
        [
            *wanted[1:],
            linked,
            Transfer(user_id=books.user_id, inflow_id=linked.id, reason="manual"),
            movement(books.one, "500.00"),
            movement(books.other, "-500.00"),
            movement(old, "500.00"),
            movement(foreign, "500.00"),
            movement(books.other, "500.00", DAY + timedelta(days=60)),
        ]
    )
    await db.commit()

    found = await api.call("GET", f"{URL}/candidates/{books.sent.id}", 200)

    assert [row["transaction_id"] for row in found] == [str(m.id) for m in wanted]
    await api.call("GET", f"{URL}/candidates/{uuid.uuid4()}", 404)

    empty = movement(books.one, "0.00")
    db.add(empty)
    await db.commit()
    assert await api.call("GET", f"{URL}/candidates/{empty.id}", 200) == []
