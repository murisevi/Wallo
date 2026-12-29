"""API tests for recurring charges v2: cache invalidation, FX, CRUD, merge, IDOR."""

from __future__ import annotations

import asyncio
import uuid
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient, Response
from sqlalchemy import event

from app.banking.models import BankAccount, BankConnection
from app.core import cache
from app.dependencies import get_redis
from app.exchange_rates.models import ExchangeRate
from app.main import app
from app.recurring_charges import service as svc
from app.recurring_charges.models import RecurringCharge, RecurringOccurrence
from app.transactions.models import Transaction
from tests.banking import test_dashboard_cache as shared
from tests.banking.test_dashboard_cache import BankUser, FakeRedis, Sessions

sessions = shared.sessions
redis = shared.redis
bank = shared.bank
user = shared.user
api = shared.api

# Dashboard view: (upcoming_charge_tuple_or_None, suggested_count)
ChargeView = tuple[str, int | None] | None
DashView = tuple[ChargeView, int]
INITIAL_STORED: ChargeView = ("suggested", None)
INITIAL_DASH: DashView = (None, 1)


async def _add_charge(
    sessions: Sessions,
    owner: BankUser,
    *,
    status_val: str = "suggested",
    source: str = "auto",
    merchant_key: str = "NETFLIX",
    display_name: str = "Netflix",
    amount: str = "9.99",
    currency: str = "EUR",
    direction: str = "DBIT",
    periodicity: str = "MONTHLY",
    next_days: int = 15,
) -> uuid.UUID:
    today = date.today()
    charge = RecurringCharge(
        id=uuid.uuid4(),
        user_id=owner.id,
        series_key=f"{direction}|{merchant_key}|{periodicity}|{uuid.uuid4().hex[:6]}",
        merchant_key=merchant_key,
        display_name=display_name,
        direction=direction,
        source=source,
        amount=Decimal(amount),
        amount_min=Decimal(amount),
        amount_max=Decimal(amount),
        currency=currency,
        periodicity=periodicity,
        status=status_val,
        user_confirmed=status_val == "active",
        occurrence_count=3,
        first_seen_date=today - timedelta(days=75),
        next_predicted_date=today + timedelta(days=next_days),
        last_seen_date=today - timedelta(days=15),
    )
    async with sessions() as db:
        db.add(charge)
        await db.commit()
    return charge.id


async def _seed_bank_and_txns(
    sessions: Sessions, owner: BankUser, items: list[tuple[date, str, str, str]]
) -> tuple[uuid.UUID, list[uuid.UUID]]:
    """Create bank connection, EUR account, and transactions."""
    async with sessions() as db:
        conn = BankConnection(
            user_id=owner.id,
            bank_name="Bank ES",
            bank_country="ES",
            session_id=str(uuid.uuid4()),
            status="active",
        )
        db.add(conn)
        await db.flush()
        acc = BankAccount(
            connection_id=conn.id,
            user_id=owner.id,
            external_uid=str(uuid.uuid4()),
            iban="ES1234567890123456789012",
            name="Cuenta",
            currency="EUR",
            balance_amount=Decimal("1000.00"),
        )
        db.add(acc)
        await db.flush()
        txn_ids: list[uuid.UUID] = []
        for d, amt, desc, direction in items:
            t = Transaction(
                account_id=acc.id,
                user_id=owner.id,
                amount=Decimal(amt),
                currency="EUR",
                date=d,
                credit_debit_indicator=direction,
                description=desc,
                creditor_name=desc if direction == "DBIT" else None,
                debtor_name=desc if direction == "CRDT" else None,
                status="BOOK",
            )
            db.add(t)
            await db.flush()
            txn_ids.append(t.id)
        await db.commit()
        return acc.id, txn_ids


@pytest.fixture
async def charge_id(sessions: Sessions, user: BankUser) -> uuid.UUID:
    return await _add_charge(sessions, user)


async def _dashboard(api: AsyncClient, owner: BankUser) -> DashView:
    resp = await api.get("/api/v1/dashboard/", headers=owner.headers)
    assert resp.status_code == 200
    body = resp.json()
    charges = body["upcoming_charges"]
    assert len(charges) <= 1
    first = (charges[0]["status"], charges[0]["installment_total"]) if charges else None
    return first, body["recurring_suggested_count"]


async def _committed(sessions: Sessions, charge_id: uuid.UUID) -> ChargeView:
    """The stored charge, read through an independent connection."""
    async with sessions() as db:
        charge = await db.get(RecurringCharge, charge_id)
    return charge and (charge.status, charge.installment_total)


async def _run(
    api: AsyncClient, owner: BankUser, charge_id: uuid.UUID, operation: str
) -> Response:
    url, headers = f"/api/v1/recurring-charges/{charge_id}", owner.headers
    if operation == "delete":
        return await api.delete(url, headers=headers)
    body = {"installment_total": 12} if operation == "installment" else None
    return await api.patch(f"{url}/{operation}", json=body, headers=headers)


# stored: charge in DB. shown: (upcoming_charges[0], recurring_suggested_count).
OPERATIONS = pytest.mark.parametrize(
    ("operation", "status_code", "stored", "shown"),
    [
        ("confirm", 200, ("active", None), (("active", None), 0)),
        ("reject", 204, ("rejected", None), (None, 0)),
        ("dismiss", 204, ("rejected", None), (None, 0)),
        ("pause", 200, ("paused", None), (None, 0)),
        ("end", 200, ("ended", None), (None, 0)),
        ("installment", 200, ("suggested", 12), (None, 1)),
        ("delete", 204, ("rejected", None), (None, 0)),
    ],
)


@OPERATIONS
async def test_dashboard_is_fresh_as_soon_as_the_response_arrives(
    api: AsyncClient,
    sessions: Sessions,
    redis: FakeRedis,
    user: BankUser,
    charge_id: uuid.UUID,
    operation: str,
    status_code: int,
    stored: ChargeView,
    shown: DashView,
) -> None:
    other = await shared._create_bank_user(sessions)
    await _add_charge(sessions, other)
    assert await _dashboard(api, user) == INITIAL_DASH
    assert await _dashboard(api, other) == INITIAL_DASH
    other_entry = redis.store[other.cache_key]
    at_delete: list[ChargeView] = []
    refetched: list[DashView] = []

    async def read_committed() -> None:
        at_delete.append(await _committed(sessions, charge_id))

    async def app_with_eager_client(scope: Any, receive: Any, send: Any) -> None:
        async def send_then_refetch(message: Any) -> None:
            await send(message)
            if message["type"] == "http.response.start":
                refetched.append(await _dashboard(api, user))

        await app(scope, receive, send_then_refetch)

    redis.on_delete = read_committed
    transport = ASGITransport(app=app_with_eager_client)
    async with AsyncClient(transport=transport, base_url="http://test") as eager:
        resp = await _run(eager, user, charge_id, operation)

    assert resp.status_code == status_code
    assert at_delete == [stored]
    assert refetched == [shown]
    assert await _dashboard(api, user) == shown
    assert await _committed(sessions, charge_id) == stored
    assert redis.deleted == [user.cache_key]
    assert redis.store[other.cache_key] == other_entry


@OPERATIONS
async def test_failed_commit_rolls_back_and_keeps_the_cache(
    api: AsyncClient,
    sessions: Sessions,
    redis: FakeRedis,
    user: BankUser,
    charge_id: uuid.UUID,
    operation: str,
    status_code: int,
    stored: ChargeView,
    shown: DashView,
) -> None:
    await _dashboard(api, user)

    def fail(_: Any) -> None:
        raise RuntimeError("commit failed")

    event.listen(shared.IsolatedSession, "before_commit", fail)
    try:
        resp = await _run(api, user, charge_id, operation)
    finally:
        event.remove(shared.IsolatedSession, "before_commit", fail)

    assert resp.status_code == 500
    assert await _committed(sessions, charge_id) == INITIAL_STORED
    assert redis.deleted == []
    assert user.cache_key in redis.store


@OPERATIONS
async def test_foreign_charge_and_its_owners_cache_are_untouched(
    api: AsyncClient,
    sessions: Sessions,
    redis: FakeRedis,
    user: BankUser,
    charge_id: uuid.UUID,
    operation: str,
    status_code: int,
    stored: ChargeView,
    shown: DashView,
) -> None:
    other = await shared._create_bank_user(sessions)
    await _dashboard(api, user)

    resp = await _run(api, other, charge_id, operation)

    assert resp.status_code == (404 if status_code == 200 else 204)
    assert await _committed(sessions, charge_id) == INITIAL_STORED
    assert user.cache_key not in redis.deleted
    assert other.cache_key not in redis.deleted
    assert user.cache_key in redis.store


@OPERATIONS
@pytest.mark.parametrize("failure", ["disabled", "error", "hang"])
async def test_redis_failure_does_not_affect_the_mutation(
    api: AsyncClient,
    sessions: Sessions,
    redis: FakeRedis,
    user: BankUser,
    charge_id: uuid.UUID,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    failure: str,
    operation: str,
    status_code: int,
    stored: ChargeView,
    shown: DashView,
) -> None:
    async def fail() -> None:
        if failure == "error":
            raise ConnectionError("redis://:not-for-logs@redis:6379 is down")
        await asyncio.Event().wait()

    redis.on_delete = fail
    monkeypatch.setattr(cache, "INVALIDATE_TIMEOUT", 0.05)
    if failure == "disabled":
        monkeypatch.setitem(app.dependency_overrides, get_redis, lambda: None)

    resp = await asyncio.wait_for(_run(api, user, charge_id, operation), timeout=5)

    assert resp.status_code == status_code
    assert await _committed(sessions, charge_id) == stored
    assert ("Redis DEL failed" in caplog.text) == (failure != "disabled")
    assert "not-for-logs" not in caplog.text


@pytest.mark.parametrize(("method", "name"), [("get", "GET"), ("setex", "SET")])
async def test_dashboard_works_without_leaking_credentials_if_redis_fails(
    method: str,
    name: str,
    api: AsyncClient,
    redis: FakeRedis,
    user: BankUser,
    charge_id: uuid.UUID,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    async def fail(*args: Any) -> None:
        raise ConnectionError("redis://:not-for-logs@redis:6379 is down")

    monkeypatch.setattr(redis, method, fail)

    assert await _dashboard(api, user) == INITIAL_DASH

    assert f"Redis {name} failed" in caplog.text
    assert "ConnectionError" in caplog.text
    assert "not-for-logs" not in caplog.text


# ── Step 4 API feature tests: FX, CRUD, occurrences, merge, IDOR ──────────────


async def test_list_fx_conversion_and_unconverted_currencies(
    api: AsyncClient, sessions: Sessions, user: BankUser
) -> None:
    today = date.today()
    async with sessions() as db:
        db.add(
            ExchangeRate(
                currency="DKK",
                rate_date=today - timedelta(days=1),
                rate=Decimal("7.4600"),
            )
        )
        await db.commit()

    await _add_charge(
        sessions,
        user,
        status_val="active",
        merchant_key="STREAM_EUR",
        display_name="Stream EUR",
        amount="10.00",
        currency="EUR",
    )
    await _add_charge(
        sessions,
        user,
        status_val="active",
        merchant_key="PHONE_DKK",
        display_name="Phone DKK",
        amount="74.60",
        currency="DKK",
    )
    # Missing FX rate for CHF -> excluded from totals and listed in unconverted
    await _add_charge(
        sessions,
        user,
        status_val="active",
        merchant_key="CLOUD_CHF",
        display_name="Cloud CHF",
        amount="50.00",
        currency="CHF",
    )
    # Active income in EUR
    await _add_charge(
        sessions,
        user,
        status_val="active",
        merchant_key="SALARY",
        display_name="Nómina",
        amount="2500.00",
        currency="EUR",
        direction="CRDT",
    )

    resp = await api.get("/api/v1/recurring-charges/", headers=user.headers)
    assert resp.status_code == 200
    body = resp.json()
    summary = body["summary"]
    assert Decimal(summary["monthly_expenses"]) == Decimal("20.00")
    assert Decimal(summary["annual_expenses"]) == Decimal("240.00")
    assert Decimal(summary["monthly_income"]) == Decimal("2500.00")
    assert Decimal(summary["monthly_net"]) == Decimal("2480.00")
    assert summary["unconverted_currencies"] == ["CHF"]
    assert summary["active_count"] == 4

    by_name = {item["display_name"]: item for item in body["items"]}
    assert Decimal(by_name["Phone DKK"]["converted_amount"]) == Decimal("10.00")
    assert by_name["Cloud CHF"]["converted_amount"] is None


async def test_manual_create_with_seed_survives_detect_and_links_transaction(
    api: AsyncClient, sessions: Sessions, redis: FakeRedis, user: BankUser
) -> None:
    today = date.today()
    _acc_id, [txn_id] = await _seed_bank_and_txns(
        sessions,
        user,
        [(today - timedelta(days=5), "-180.00", "SEGURO HOGAR", "DBIT")],
    )

    resp = await api.post(
        "/api/v1/recurring-charges/",
        headers=user.headers,
        json={
            "display_name": "Seguro de Hogar",
            "amount": "180.00",
            "currency": "EUR",
            "direction": "DBIT",
            "periodicity": "ANNUAL",
            "next_predicted_date": (today + timedelta(days=360)).isoformat(),
            "seed_transaction_id": str(txn_id),
            "contract_end_date": (today + timedelta(days=360)).isoformat(),
            "notes": "Póliza anual",
        },
    )
    assert resp.status_code == 201
    created = resp.json()
    assert created["source"] == "manual"
    assert created["status"] == "active"
    assert created["is_user_modified"] is True
    assert len(created["occurrences"]) == 1
    assert created["occurrences"][0]["transaction_id"] == str(txn_id)
    assert created["occurrences"][0]["account_iban"] == "**** 9012"
    assert user.cache_key in redis.deleted

    # Transaction listing includes recurring_charge_id & recurring_display_name
    tx_resp = await api.get("/api/v1/transactions/", headers=user.headers)
    assert tx_resp.status_code == 200
    tx0 = tx_resp.json()["transactions"][0]
    assert tx0["recurring_charge_id"] == created["id"]
    assert tx0["recurring_display_name"] == "Seguro de Hogar"

    # Manual series survives detect_and_upsert
    async with sessions() as db:
        await svc.detect_and_upsert(db, user.id, as_of=today)
        await db.commit()

    detail_resp = await api.get(
        f"/api/v1/recurring-charges/{created['id']}", headers=user.headers
    )
    assert detail_resp.status_code == 200
    assert detail_resp.json()["display_name"] == "Seguro de Hogar"

    # Deleting a manual series removes it completely
    del_resp = await api.delete(
        f"/api/v1/recurring-charges/{created['id']}", headers=user.headers
    )
    assert del_resp.status_code == 204
    gone_resp = await api.get(
        f"/api/v1/recurring-charges/{created['id']}", headers=user.headers
    )
    assert gone_resp.status_code == 404


async def test_patch_marks_user_modified_and_survives_sync(
    api: AsyncClient, sessions: Sessions, user: BankUser
) -> None:
    today = date.today()
    await _seed_bank_and_txns(
        sessions,
        user,
        [
            (today - timedelta(days=65), "-9.99", "STREAMBOX", "DBIT"),
            (today - timedelta(days=35), "-9.99", "STREAMBOX", "DBIT"),
            (today - timedelta(days=5), "-9.99", "STREAMBOX", "DBIT"),
        ],
    )
    async with sessions() as db:
        await svc.detect_and_upsert(db, user.id, as_of=today)
        await db.commit()

    listing = (await api.get("/api/v1/recurring-charges/", headers=user.headers)).json()
    cid = listing["items"][0]["id"]

    patch_resp = await api.patch(
        f"/api/v1/recurring-charges/{cid}",
        headers=user.headers,
        json={"display_name": "Mi StreamBox", "amount": "11.50", "notes": "Plan duo"},
    )
    assert patch_resp.status_code == 200
    assert patch_resp.json()["is_user_modified"] is True
    assert patch_resp.json()["display_name"] == "Mi StreamBox"

    # Re-run detection -> edited display_name and amount stay untouched
    async with sessions() as db:
        await svc.detect_and_upsert(db, user.id, as_of=today)
        await db.commit()

    after = (
        await api.get(f"/api/v1/recurring-charges/{cid}", headers=user.headers)
    ).json()
    assert after["display_name"] == "Mi StreamBox"
    assert Decimal(after["amount"]) == Decimal("11.50")


@pytest.mark.parametrize(
    ("field", "status_code"),
    [
        ("display_name", 422),
        ("amount", 422),
        ("amount_type", 422),
        ("currency", 422),
        ("direction", 422),
        ("periodicity", 422),
        ("next_predicted_date", 422),
        ("anchor_type", 422),
        ("anchor_value", 422),
        ("weekend_mode", 422),
        ("is_installment", 422),
        ("notes", 200),
        ("category_id", 200),
        ("contract_end_date", 200),
    ],
)
async def test_patch_only_empties_what_can_be_empty(
    api: AsyncClient,
    user: BankUser,
    charge_id: uuid.UUID,
    field: str,
    status_code: int,
) -> None:
    answer = await api.patch(
        f"/api/v1/recurring-charges/{charge_id}",
        headers=user.headers,
        json={field: None},
    )
    assert answer.status_code == status_code


async def test_merge_link_unlink_resume_and_idor(
    api: AsyncClient, sessions: Sessions, user: BankUser
) -> None:
    other = await shared._create_bank_user(sessions)
    today = date.today()
    _acc_id, [t1, t2, t3] = await _seed_bank_and_txns(
        sessions,
        user,
        [
            (today - timedelta(days=40), "-17.50", "OLD DESC", "DBIT"),
            (today - timedelta(days=10), "-17.90", "NEW DESC", "DBIT"),
            (today - timedelta(days=2), "-17.90", "EXTRA DESC", "DBIT"),
        ],
    )

    c_src = await _add_charge(
        sessions, user, status_val="active", merchant_key="OLD", display_name="Old"
    )
    c_tgt = await _add_charge(
        sessions, user, status_val="active", merchant_key="NEW", display_name="New"
    )
    async with sessions() as db:
        db.add_all(
            [
                RecurringOccurrence(
                    user_id=user.id, charge_id=c_src, transaction_id=t1
                ),
                RecurringOccurrence(
                    user_id=user.id, charge_id=c_tgt, transaction_id=t2
                ),
            ]
        )
        await db.commit()

    # Link t3 manually to target
    link_resp = await api.post(
        f"/api/v1/recurring-charges/{c_tgt}/occurrences",
        headers=user.headers,
        json={"transaction_id": str(t3)},
    )
    assert link_resp.status_code == 200
    assert len(link_resp.json()["occurrences"]) == 2

    # Merge source -> target
    merge_resp = await api.post(
        "/api/v1/recurring-charges/merge",
        headers=user.headers,
        json={"source_id": str(c_src), "target_id": str(c_tgt)},
    )
    assert merge_resp.status_code == 200
    merged = merge_resp.json()
    assert len(merged["occurrences"]) == 3
    assert {o["transaction_id"] for o in merged["occurrences"]} == {
        str(t1),
        str(t2),
        str(t3),
    }

    # Source is ended with end_reason='merged'
    src_after = (
        await api.get(f"/api/v1/recurring-charges/{c_src}", headers=user.headers)
    ).json()
    assert src_after["status"] == "ended"
    assert src_after["end_reason"] == "merged"

    # Unlink t3
    unlink_resp = await api.delete(
        f"/api/v1/recurring-charges/{c_tgt}/occurrences/{t3}",
        headers=user.headers,
    )
    assert unlink_resp.status_code == 204

    # Pause -> Resume
    assert (
        await api.patch(
            f"/api/v1/recurring-charges/{c_tgt}/pause", headers=user.headers
        )
    ).json()["status"] == "paused"
    assert (
        await api.patch(
            f"/api/v1/recurring-charges/{c_tgt}/resume", headers=user.headers
        )
    ).json()["status"] == "active"

    # IDOR checks: User B cannot read, update, merge, or link User A's resources
    assert (
        await api.get(f"/api/v1/recurring-charges/{c_tgt}", headers=other.headers)
    ).status_code == 404
    assert (
        await api.patch(
            f"/api/v1/recurring-charges/{c_tgt}",
            headers=other.headers,
            json={"display_name": "Hacked"},
        )
    ).status_code == 404
    assert (
        await api.post(
            "/api/v1/recurring-charges/merge",
            headers=other.headers,
            json={"source_id": str(c_src), "target_id": str(c_tgt)},
        )
    ).status_code == 404
    assert (
        await api.post(
            f"/api/v1/recurring-charges/{c_tgt}/occurrences",
            headers=other.headers,
            json={"transaction_id": str(t3)},
        )
    ).status_code == 404


async def test_cold_start_hints_dismiss_and_manual_link_persistence(
    api: AsyncClient, sessions: Sessions, user: BankUser
) -> None:
    other = await shared._create_bank_user(sessions)
    today = date.today()
    async with sessions() as db:
        conn = BankConnection(
            user_id=user.id,
            bank_name="Danske",
            bank_country="DK",
            session_id=str(uuid.uuid4()),
            status="active",
        )
        db.add(conn)
        await db.flush()
        acc = BankAccount(
            connection_id=conn.id,
            user_id=user.id,
            external_uid=str(uuid.uuid4()),
            iban="DK5000400440116243",
            name="Cuenta DK",
            currency="EUR",
            balance_amount=Decimal("2000.00"),
        )
        db.add(acc)
        await db.flush()

        t_stdo = Transaction(
            account_id=acc.id,
            user_id=user.id,
            amount=Decimal("-650.00"),
            currency="EUR",
            date=today - timedelta(days=4),
            credit_debit_indicator="DBIT",
            description="Monthly Rent",
            creditor_name="Landlord Trust",
            bank_transaction_code="PMNT-ICDT-STDO",
            status="BOOK",
        )
        t_plan = Transaction(
            account_id=acc.id,
            user_id=user.id,
            amount=Decimal("-6.49"),
            currency="EUR",
            date=today - timedelta(days=2),
            credit_debit_indicator="DBIT",
            description="Gold Repricing 2 plan fee",
            bank_transaction_code="CHARGE",
            status="BOOK",
        )
        t_retail = Transaction(
            account_id=acc.id,
            user_id=user.id,
            amount=Decimal("-45.00"),
            currency="EUR",
            date=today - timedelta(days=3),
            credit_debit_indicator="DBIT",
            description="Zara Store",
            creditor_name="Zara Store",
            merchant_category_code="5651",
            bank_transaction_code="CARD_PAYMENT",
            status="BOOK",
        )
        t_weird_desc = Transaction(
            account_id=acc.id,
            user_id=user.id,
            amount=Decimal("-650.00"),
            currency="EUR",
            date=today - timedelta(days=34),
            credit_debit_indicator="DBIT",
            description="TOTALLY DIFFERENT DESCRIPTOR 991",
            status="BOOK",
        )
        db.add_all([t_stdo, t_plan, t_retail, t_weird_desc])
        await db.commit()
        stdo_id, plan_id, weird_id = t_stdo.id, t_plan.id, t_weird_desc.id

    # Cold-start returns STDO and plan fee, never retail
    hints_resp = await api.get(
        "/api/v1/recurring-charges/cold-start-hints", headers=user.headers
    )
    assert hints_resp.status_code == 200
    hint_ids = {h["txn_id"] for h in hints_resp.json()}
    assert str(stdo_id) in hint_ids
    assert str(plan_id) in hint_ids
    assert len(hint_ids) == 2

    # Foreign user cannot dismiss User A's hint (IDOR 404)
    assert (
        await api.post(
            f"/api/v1/recurring-charges/cold-start-hints/{plan_id}/dismiss",
            headers=other.headers,
        )
    ).status_code == 404

    # Dismissing plan fee removes it permanently from cold-start hints
    assert (
        await api.post(
            f"/api/v1/recurring-charges/cold-start-hints/{plan_id}/dismiss",
            headers=user.headers,
        )
    ).status_code == 204
    hints_after = (
        await api.get(
            "/api/v1/recurring-charges/cold-start-hints", headers=user.headers
        )
    ).json()
    assert [h["txn_id"] for h in hints_after] == [str(stdo_id)]

    # Follow STDO as recurring via seed_transaction_id, then link weird_desc manually
    created = (
        await api.post(
            "/api/v1/recurring-charges/",
            headers=user.headers,
            json={
                "display_name": "Alquiler",
                "amount": "650.00",
                "currency": "EUR",
                "direction": "DBIT",
                "periodicity": "MONTHLY",
                "next_predicted_date": (today + timedelta(days=26)).isoformat(),
                "seed_transaction_id": str(stdo_id),
            },
        )
    ).json()
    assert (
        await api.get(
            "/api/v1/recurring-charges/cold-start-hints", headers=user.headers
        )
    ).json() == []

    # Link transaction with totally different descriptor -> survives detect_and_upsert!
    linked = await api.post(
        f"/api/v1/recurring-charges/{created['id']}/occurrences",
        headers=user.headers,
        json={"transaction_id": str(weird_id)},
    )
    assert linked.status_code == 200
    assert len(linked.json()["occurrences"]) == 2

    async with sessions() as db:
        await svc.detect_and_upsert(db, user.id, as_of=today)
        await db.commit()

    after_sync = (
        await api.get(
            f"/api/v1/recurring-charges/{created['id']}", headers=user.headers
        )
    ).json()
    assert {o["transaction_id"] for o in after_sync["occurrences"]} == {
        str(stdo_id),
        str(weird_id),
    }
