"""T3.4 & T3.5 — Bank OAuth state binding, disconnect, closures & late-write safety."""

from __future__ import annotations

import asyncio
import csv
import io
import os
import uuid
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from typing import Any
from unittest.mock import MagicMock, create_autospec

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.auth.models import User
from app.auth.service import create_user_session
from app.banking.client import EnableBankingClient
from app.banking.exceptions import EnableBankingAPIError, EnableBankingSessionError
from app.banking.models import (
    BankAccount,
    BankConnection,
    BankOAuthState,
    BankSessionClosure,
)
from app.banking.router import get_eb_client, get_eb_client_or_none
from app.banking.service import (
    BankingService,
    cleanup_abandoned_authorizations,
    process_pending_session_closures,
)
from app.core.cache import cached_response, invalidate_key
from app.dependencies import get_db, get_redis
from app.main import app
from app.recurring_charges.models import RecurringCharge
from app.recurring_charges.service import detect_and_upsert, get_upcoming_feed
from app.transactions.models import Transaction
from tests.conftest import TestSessionLocal

TEST_PASS = "Seguridad-Banca-2026!"  # noqa: S105


def _make_eb() -> MagicMock:
    mock = create_autospec(EnableBankingClient, instance=True)
    mock.list_aspsps.return_value = []
    mock.start_authorization.side_effect = lambda **kw: {
        "url": f"https://connect.mock/auth?state={kw.get('state', '')}",
        "authorization_id": f"auth-{uuid.uuid4().hex[:8]}",
    }
    mock.get_account_balances.return_value = [
        {"balance_type": "ITAV", "amount": Decimal("100.00"), "currency": "EUR"}
    ]
    mock.get_all_transactions.return_value = []
    mock.delete_session.return_value = None
    return mock


async def _register(client: AsyncClient, email: str) -> tuple[str, dict[str, str]]:
    r = await client.post(
        "/api/v1/auth/register",
        json={"email": email, "name": email.split("@")[0], "password": TEST_PASS},
    )
    assert r.status_code == 201
    token = r.json()["access_token"]
    return token, {"Authorization": f"Bearer {token}"}


# ── T3.4 Tests ───────────────────────────────────────────────────────────────


async def test_t34_connect_settings_renew_two_tabs_reverse_order(
    client: AsyncClient,
) -> None:
    """Two tabs initiated (connect & settings/renew) returning in reverse order."""
    eb = _make_eb()
    sessions = [
        {
            "session_id": "sess-tab-2",
            "accounts": [
                {
                    "uid": "uid-tab-2",
                    "iban": "ES0000000000000000000002",
                    "name": "Cuenta Tab 2",
                    "currency": "EUR",
                }
            ],
            "aspsp": {"name": "CaixaBank", "country": "ES"},
            "access": {},
        },
        {
            "session_id": "sess-tab-1",
            "accounts": [
                {
                    "uid": "uid-tab-1",
                    "iban": "ES0000000000000000000001",
                    "name": "Cuenta Tab 1",
                    "currency": "EUR",
                }
            ],
            "aspsp": {"name": "BBVA", "country": "ES"},
            "access": {},
        },
    ]
    eb.create_session.side_effect = sessions
    app.dependency_overrides[get_eb_client] = lambda: eb
    try:
        _, headers = await _register(client, "t34-tabs@example.com")
        me = await client.get("/api/v1/auth/me", headers=headers)
        # The consent that the second tab renews, with the same account.
        async with TestSessionLocal() as db:
            expired = BankConnection(
                user_id=uuid.UUID(me.json()["id"]),
                bank_name="CaixaBank",
                bank_country="ES",
                status="expired",
            )
            db.add(expired)
            await db.flush()
            db.add(
                BankAccount(
                    connection_id=expired.id,
                    user_id=expired.user_id,
                    external_uid="uid-before",
                    iban="ES0000000000000000000002",
                    name="Cuenta Tab 2",
                    currency="EUR",
                )
            )
            await db.commit()

        # Tab 1: from /banking/connect
        init1 = await client.post(
            "/api/v1/banking/connect",
            json={
                "bank_name": "BBVA",
                "bank_country": "ES",
                "operation": "connect",
            },
            headers=headers,
        )
        assert init1.status_code == 200
        state1 = init1.json()["state"]

        # Tab 2: from /settings with /settings/callback & renew operation
        from urllib.parse import urlsplit

        from app.config import settings

        base = urlsplit(settings.enable_banking_redirect_url)
        settings_cb = f"{base.scheme}://{base.netloc}/settings/callback"
        init2 = await client.post(
            "/api/v1/banking/connect",
            json={
                "bank_name": "CaixaBank",
                "bank_country": "ES",
                "redirect_url": settings_cb,
                "operation": "renew",
                "source_connection_id": str(expired.id),
            },
            headers=headers,
        )
        assert init2.status_code == 200
        state2 = init2.json()["state"]
        assert state1 != state2

        # Unauthorized external redirect_url must be rejected (422)
        bad_redir = await client.post(
            "/api/v1/banking/connect",
            json={
                "bank_name": "BBVA",
                "bank_country": "ES",
                "redirect_url": "https://evil.example/banking/callback",
            },
            headers=headers,
        )
        assert bad_redir.status_code == 422

        # Return in REVERSE order: tab 2 first, then tab 1
        cb2 = await client.post(
            "/api/v1/banking/callback",
            json={"code": "code-2", "state": state2},
            headers=headers,
        )
        assert cb2.status_code == 200
        assert cb2.json()[0]["name"] == "Cuenta Tab 2"

        cb1 = await client.post(
            "/api/v1/banking/callback",
            json={"code": "code-1", "state": state1},
            headers=headers,
        )
        assert cb1.status_code == 200
        assert cb1.json()[0]["name"] == "Cuenta Tab 1"

        conns = (
            await client.get("/api/v1/banking/connections", headers=headers)
        ).json()
        # The renewed bank is listed once.
        assert sorted(c["bank_name"] for c in conns) == ["BBVA", "CaixaBank"]
        assert {c["status"] for c in conns} == {"active"}
    finally:
        app.dependency_overrides.pop(get_eb_client, None)


async def test_t34_rejects_wrong_user_changed_session_expired_reused_missing_state(
    client: AsyncClient,
) -> None:
    """Invalid states perform ZERO exchanges, ZERO accounts, ZERO syncs."""
    eb = _make_eb()
    eb.create_session.return_value = {
        "session_id": "sess-ok",
        "accounts": [
            {
                "uid": "uid-ok",
                "iban": "ES1111111111111111111111",
                "name": "Cuenta OK",
                "currency": "EUR",
            }
        ],
        "aspsp": {"name": "BBVA", "country": "ES"},
        "access": {},
    }
    app.dependency_overrides[get_eb_client] = lambda: eb
    try:
        _, h_user1 = await _register(client, "t34-u1@example.com")
        _, h_user2 = await _register(client, "t34-u2@example.com")

        # Another session of user 1
        login_other = await client.post(
            "/api/v1/auth/login",
            json={"email": "t34-u1@example.com", "password": TEST_PASS},
        )
        h_user1_sess2 = {
            "Authorization": f"Bearer {login_other.json()['access_token']}"
        }

        init = await client.post(
            "/api/v1/banking/connect",
            json={"bank_name": "BBVA", "bank_country": "ES"},
            headers=h_user1,
        )
        state = init.json()["state"]

        # 1. Missing state -> 422
        r_missing = await client.post(
            "/api/v1/banking/callback", json={"code": "c"}, headers=h_user1
        )
        assert r_missing.status_code == 422

        # 2. Wrong user -> 400
        r_wrong_user = await client.post(
            "/api/v1/banking/callback",
            json={"code": "c", "state": state},
            headers=h_user2,
        )
        assert r_wrong_user.status_code == 400

        # 3. Same user, different Wallo session -> 400
        r_wrong_sess = await client.post(
            "/api/v1/banking/callback",
            json={"code": "c", "state": state},
            headers=h_user1_sess2,
        )
        assert r_wrong_sess.status_code == 400

        # 4. Non-existent state -> 400
        r_unknown = await client.post(
            "/api/v1/banking/callback",
            json={"code": "c", "state": "unknown-state-0000000000"},
            headers=h_user1,
        )
        assert r_unknown.status_code == 400

        assert eb.create_session.await_count == 0
        assert eb.get_account_balances.await_count == 0

        # 5. Valid callback works once
        r_ok = await client.post(
            "/api/v1/banking/callback",
            json={"code": "c-good", "state": state},
            headers=h_user1,
        )
        assert r_ok.status_code == 200
        assert eb.create_session.await_count == 1

        # 6. Reused state -> 400, zero extra exchanges
        r_reuse = await client.post(
            "/api/v1/banking/callback",
            json={"code": "c-good", "state": state},
            headers=h_user1,
        )
        assert r_reuse.status_code == 400
        assert eb.create_session.await_count == 1

        # 7. Expired state -> 400 + real DB cleanup removes abandoned rows
        init_exp = await client.post(
            "/api/v1/banking/connect",
            json={"bank_name": "BBVA", "bank_country": "ES"},
            headers=h_user1,
        )
        exp_state = init_exp.json()["state"]
        async with TestSessionLocal() as db:
            await db.execute(
                update(BankOAuthState)
                .where(BankOAuthState.status == "pending")
                .values(expires_at=datetime.now(timezone.utc) - timedelta(minutes=1))
            )
            await db.commit()

        r_exp = await client.post(
            "/api/v1/banking/callback",
            json={"code": "c-exp", "state": exp_state},
            headers=h_user1,
        )
        assert r_exp.status_code == 400
        assert eb.create_session.await_count == 1

        # Verify abandoned pending connection & state are really cleaned in DB
        async with TestSessionLocal() as db:
            cleaned = await cleanup_abandoned_authorizations(db)
            await db.commit()
            assert cleaned >= 1
            pending_conns = (
                await db.scalars(
                    select(BankConnection).where(BankConnection.status == "pending")
                )
            ).all()
            pending_states = (
                await db.scalars(
                    select(BankOAuthState).where(BankOAuthState.status == "pending")
                )
            ).all()
            assert pending_conns == []
            assert pending_states == []
    finally:
        app.dependency_overrides.pop(get_eb_client, None)


async def test_t34_concurrent_callbacks_postgres_allow_at_most_one_exchange() -> None:
    """Two simultaneous callbacks for the same state allow at most ONE exchange."""
    pg_url = os.getenv("WALLO_TEST_POSTGRES_URL")
    if not pg_url:
        pytest.skip("Set WALLO_TEST_POSTGRES_URL for PostgreSQL concurrency test")

    eng = create_async_engine(pg_url)
    maker = async_sessionmaker(eng, expire_on_commit=False, autoflush=False)
    eb = _make_eb()

    async def slow_create_session(code: str) -> dict[str, Any]:
        await asyncio.sleep(0.05)
        return {
            "session_id": f"pg-sess-{uuid.uuid4().hex[:8]}",
            "accounts": [
                {
                    "uid": f"pg-uid-{uuid.uuid4().hex[:8]}",
                    "iban": "ES2222222222222222222222",
                    "name": "PG Cuenta",
                    "currency": "EUR",
                }
            ],
            "aspsp": {"name": "BBVA", "country": "ES"},
            "access": {},
        }

    eb.create_session.side_effect = slow_create_session

    uid = uuid.uuid4()
    async with maker() as db:
        db.add(
            User(
                id=uid,
                email=f"t34-race-{uid.hex[:8]}@example.com",
                name="Race",
                hashed_password="x",  # noqa: S106
            )
        )
        await db.flush()
        token, _ = await create_user_session(db, uid, label="race")
        await db.commit()

    headers = {"Authorization": f"Bearer {token}"}

    async def override_pg_db():
        async with maker() as s:
            try:
                yield s
                await s.commit()
            except Exception:
                await s.rollback()
                raise

    prev_db = app.dependency_overrides.get(get_db)
    prev_eb = app.dependency_overrides.get(get_eb_client)
    prev_redis = app.dependency_overrides.get(get_redis)
    app.dependency_overrides[get_db] = override_pg_db
    app.dependency_overrides[get_eb_client] = lambda: eb
    app.dependency_overrides[get_redis] = lambda: None
    try:
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as c:
            init = await c.post(
                "/api/v1/banking/connect",
                json={"bank_name": "BBVA", "bank_country": "ES"},
                headers=headers,
            )
            assert init.status_code == 200
            state = init.json()["state"]

            r1, r2 = await asyncio.gather(
                c.post(
                    "/api/v1/banking/callback",
                    json={"code": "race-code", "state": state},
                    headers=headers,
                ),
                c.post(
                    "/api/v1/banking/callback",
                    json={"code": "race-code", "state": state},
                    headers=headers,
                ),
            )
            statuses = sorted([r1.status_code, r2.status_code])
            assert statuses == [200, 400]
            assert eb.create_session.await_count == 1
    finally:
        if prev_db is not None:
            app.dependency_overrides[get_db] = prev_db
        else:
            app.dependency_overrides.pop(get_db, None)
        if prev_eb is not None:
            app.dependency_overrides[get_eb_client] = prev_eb
        else:
            app.dependency_overrides.pop(get_eb_client, None)
        if prev_redis is not None:
            app.dependency_overrides[get_redis] = prev_redis
        else:
            app.dependency_overrides.pop(get_redis, None)
        async with maker.begin() as cleanup:
            await cleanup.execute(delete(User).where(User.id == uid))
        await eng.dispose()


# ── T3.5 Tests ───────────────────────────────────────────────────────────────


async def test_t35_disconnect_isolation_recurring_deferred_delete_and_export(
    client: AsyncClient,
) -> None:
    """Two users, two connections of user 1, exclusive + shared recurring charge."""
    eb = _make_eb()
    app.dependency_overrides[get_eb_client_or_none] = lambda: eb
    try:
        _, h1 = await _register(client, "t35-u1@example.com")
        _, h2 = await _register(client, "t35-u2@example.com")

        # Fetch user IDs
        u1_id = uuid.UUID(
            (await client.get("/api/v1/auth/me", headers=h1)).json()["id"]
        )
        u2_id = uuid.UUID(
            (await client.get("/api/v1/auth/me", headers=h2)).json()["id"]
        )

        async with TestSessionLocal() as db:
            # User 1 — Connection A (will be disconnected) & Connection B (stays)
            c1a = BankConnection(
                user_id=u1_id,
                bank_name="Banco A",
                bank_country="ES",
                session_id="sess-u1-a",
                status="active",
            )
            c1b = BankConnection(
                user_id=u1_id,
                bank_name="Banco B",
                bank_country="ES",
                session_id="sess-u1-b",
                status="active",
            )
            # User 2 — Connection C (must stay completely untouched)
            c2 = BankConnection(
                user_id=u2_id,
                bank_name="Banco U2",
                bank_country="ES",
                session_id="sess-u2",
                status="active",
            )
            db.add_all([c1a, c1b, c2])
            await db.flush()

            acc1a = BankAccount(
                connection_id=c1a.id,
                user_id=u1_id,
                external_uid="u1-a-1",
                iban="ES0000000000000000001001",
                name="Cuenta A",
                currency="EUR",
                balance_amount=Decimal("500.00"),
            )
            acc1b = BankAccount(
                connection_id=c1b.id,
                user_id=u1_id,
                external_uid="u1-b-1",
                iban="ES0000000000000000001002",
                name="Cuenta B",
                currency="EUR",
                balance_amount=Decimal("1200.00"),
            )
            acc2 = BankAccount(
                connection_id=c2.id,
                user_id=u2_id,
                external_uid="u2-c-1",
                iban="ES0000000000000000002001",
                name="Cuenta U2",
                currency="EUR",
                balance_amount=Decimal("900.00"),
            )
            db.add_all([acc1a, acc1b, acc2])
            await db.flush()

            base = date.today() - timedelta(days=120)
            # Exclusive recurring charge ONLY on Connection A (with formula payload!)
            for i in range(4):
                db.add(
                    Transaction(
                        account_id=acc1a.id,
                        user_id=u1_id,
                        amount=Decimal("-15.00"),
                        currency="EUR",
                        date=base + timedelta(days=30 * i),
                        credit_debit_indicator="DBIT",
                        description='=HYPERLINK("http://evil") GYM EXCLUSIVO',
                        creditor_name="GYM EXCLUSIVO",
                        status="BOOK",
                    )
                )
            # Shared recurring charge on BOTH Connection A and Connection B
            for i in range(4):
                db.add(
                    Transaction(
                        account_id=acc1b.id,
                        user_id=u1_id,
                        amount=Decimal("-9.99"),
                        currency="EUR",
                        date=base + timedelta(days=30 * i),
                        credit_debit_indicator="DBIT",
                        description="NETFLIX COMPARTIDO",
                        creditor_name="NETFLIX COMPARTIDO",
                        status="BOOK",
                    )
                )
            db.add(
                Transaction(
                    account_id=acc1a.id,
                    user_id=u1_id,
                    amount=Decimal("-9.99"),
                    currency="EUR",
                    date=base + timedelta(days=120),
                    credit_debit_indicator="DBIT",
                    description="NETFLIX COMPARTIDO",
                    creditor_name="NETFLIX COMPARTIDO",
                    status="BOOK",
                )
            )
            # Rejected charge on User 1 (must stay rejected, not deleted)
            db.add(
                RecurringCharge(
                    user_id=u1_id,
                    merchant_key="DISMISSED_ONE",
                    display_name="Dismissed One",
                    amount=Decimal("5.00"),
                    currency="EUR",
                    periodicity="MONTHLY",
                    status="rejected",
                    occurrence_count=3,
                    next_predicted_date=base + timedelta(days=120),
                    last_seen_date=base + timedelta(days=90),
                )
            )
            # User 2 transaction
            db.add(
                Transaction(
                    account_id=acc2.id,
                    user_id=u2_id,
                    amount=Decimal("-50.00"),
                    currency="EUR",
                    date=base,
                    credit_debit_indicator="DBIT",
                    description="COMPRA U2",
                    status="BOOK",
                )
            )
            await db.flush()
            await detect_and_upsert(db, u1_id)
            await db.commit()
            c1a_id = c1a.id

        # Verify both exclusive & shared recurring charges exist before disconnect
        async with TestSessionLocal() as db:
            upcoming_before = (await get_upcoming_feed(db, u1_id)).items
            names_before = {c.display_name.upper() for c in upcoming_before}
            assert any("GYM" in k for k in names_before)
            assert any("NETFLIX" in k for k in names_before)

        # 1. Destructive delete_history=True MUST be refused with 409 & ZERO changes!
        refused = await client.post(
            f"/api/v1/banking/connections/{c1a_id}/disconnect",
            json={"delete_history": True},
            headers=h1,
        )
        assert refused.status_code == 409
        assert "T3.3" in refused.json()["detail"]
        # Connection A is STILL active and ZERO transactions deleted
        conns_still = (
            await client.get("/api/v1/banking/connections", headers=h1)
        ).json()
        assert len(conns_still) == 2

        # 2. Safe disconnect (local + external closure + history preserved)
        disc = await client.post(
            f"/api/v1/banking/connections/{c1a_id}/disconnect",
            json={"delete_history": False},
            headers=h1,
        )
        assert disc.status_code == 200
        body = disc.json()
        assert body["local_disconnected"] is True
        assert body["external_closure_status"] == "closed"
        assert body["history_preserved"] is True
        assert body["history_deletion_available"] is False
        assert "consentimiento" in body["bank_consent_notice"].lower()
        eb.delete_session.assert_awaited_once_with("sess-u1-a")

        # Repeated disconnect is idempotent & does not call delete_session again
        disc2 = await client.post(
            f"/api/v1/banking/connections/{c1a_id}/disconnect",
            json={"delete_history": False},
            headers=h1,
        )
        assert disc2.status_code == 200
        assert disc2.json()["external_closure_status"] == "closed"
        assert eb.delete_session.await_count == 1

        # 3. Dashboard & transactions exclude Connection A, keep Connection B
        dash1 = (await client.get("/api/v1/dashboard/", headers=h1)).json()
        assert Decimal(dash1["total_balance"]) == Decimal("1200.00")
        assert len(dash1["accounts"]) == 1

        # 4. Exclusive recurring charge removed, shared & dismissed preserved!
        async with TestSessionLocal() as db:
            upcoming_after = (await get_upcoming_feed(db, u1_id)).items
            names_after = {c.display_name.upper() for c in upcoming_after}
            assert not any("GYM" in k for k in names_after)
            assert any("NETFLIX" in k for k in names_after)
            dismissed_row = (
                await db.scalars(
                    select(RecurringCharge).where(
                        RecurringCharge.user_id == u1_id,
                        RecurringCharge.merchant_key == "DISMISSED_ONE",
                    )
                )
            ).one()
            assert dismissed_row.status == "rejected"

        # 5. Private CSV download of preserved disconnected history works & sanitizes
        csv_resp = await client.get(
            f"/api/v1/banking/connections/{c1a_id}/export-csv", headers=h1
        )
        assert csv_resp.status_code == 200
        assert "no-store" in csv_resp.headers.get("cache-control", "")
        rows = list(csv.reader(io.StringIO(csv_resp.text)))
        assert len(rows) == 6  # header + 5 txns from Connection A
        # Formula neutralized with leading apostrophe, negative amount stays numeric!
        assert rows[1][2].startswith("'=HYPERLINK")
        assert rows[1][5] == "-15.00"

        # Other user cannot export User 1's connection
        forbidden_csv = await client.get(
            f"/api/v1/banking/connections/{c1a_id}/export-csv", headers=h2
        )
        assert forbidden_csv.status_code == 404

        # 6. User 2 remains completely intact
        dash2 = (await client.get("/api/v1/dashboard/", headers=h2)).json()
        assert Decimal(dash2["total_balance"]) == Decimal("900.00")
    finally:
        app.dependency_overrides.pop(get_eb_client_or_none, None)


async def test_t35_disconnect_mid_sync_discards_late_writes_and_stale_cache() -> None:
    """Disconnecting while a download is in flight discards late writes & cache."""
    eb = _make_eb()
    started = asyncio.Event()
    release = asyncio.Event()

    async def slow_balances(uid: str, **_: Any) -> list[dict[str, Any]]:
        started.set()
        await release.wait()
        return [
            {"balance_type": "ITAV", "amount": Decimal("9999.00"), "currency": "EUR"}
        ]

    eb.get_account_balances.side_effect = slow_balances
    eb.get_all_transactions.return_value = [
        {
            "entry_reference": "late-ref-1",
            "amount": Decimal("77.00"),
            "booking_date": "2026-04-01",
            "credit_debit_indicator": "DBIT",
            "status": "BOOK",
            "remittance_information": "LATE TXN",
        }
    ]

    async with TestSessionLocal() as db:
        u = User(
            email="t35-midsync@example.com",
            name="MidSync",
            hashed_password="x",  # noqa: S106
        )
        db.add(u)
        await db.flush()
        conn = BankConnection(
            user_id=u.id,
            bank_name="Banco Mid",
            bank_country="ES",
            session_id="sess-mid",
            status="active",
        )
        db.add(conn)
        await db.flush()
        acc = BankAccount(
            connection_id=conn.id,
            user_id=u.id,
            external_uid="uid-mid",
            currency="EUR",
            balance_amount=Decimal("100.00"),
        )
        db.add(acc)
        await db.commit()
        user_id, conn_id, acc_id = u.id, conn.id, acc.id

    async def run_sync() -> None:
        async with TestSessionLocal() as s:
            await BankingService(s, eb).sync_all(user_id)
            await s.commit()

    sync_task = asyncio.create_task(run_sync())
    await started.wait()

    # Disconnect while download is blocked in flight!
    async with TestSessionLocal() as s_disc:
        await BankingService(s_disc, eb).disconnect_bank(user_id, conn_id)
        await s_disc.commit()

    # Now let the slow bank response complete
    release.set()
    await sync_task

    # Verify late writes were completely discarded and connection was NOT reactivated
    async with TestSessionLocal() as check:
        refreshed_conn = await check.get(BankConnection, conn_id)
        refreshed_acc = await check.get(BankAccount, acc_id)
        late_txns = (
            await check.scalars(
                select(Transaction).where(Transaction.account_id == acc_id)
            )
        ).all()
        assert refreshed_conn is not None and refreshed_conn.status == "disconnected"
        assert refreshed_acc is not None
        assert refreshed_acc.balance_amount == Decimal("100.00")
        assert late_txns == []

    # Verify stale cache fetch cannot repopulate Redis after invalidation
    fake_store: dict[str, str] = {}

    class _RedisDouble:
        async def get(self, key: str) -> str | None:
            return fake_store.get(key)

        async def setex(self, key: str, ttl: int, val: str) -> None:
            del ttl
            fake_store[key] = val

        async def delete(self, *keys: str) -> int:
            return sum(fake_store.pop(k, None) is not None for k in keys)

    redis = _RedisDouble()
    key = f"dashboard:{user_id}"
    fetch_started = asyncio.Event()
    fetch_release = asyncio.Event()

    async def stale_fetch() -> dict[str, str]:
        fetch_started.set()
        await fetch_release.wait()
        return {"total_balance": "100.00"}

    read_task = asyncio.create_task(cached_response(redis, key, 120, stale_fetch))
    await fetch_started.wait()
    await invalidate_key(redis, key)
    fetch_release.set()
    await read_task
    assert key not in fake_store


async def test_t35_external_closure_partial_failure_restart_retry_and_expiry() -> None:
    """Partial closure persists, retries after restart, and expires cleanly."""
    eb = _make_eb()
    eb.delete_session.side_effect = [
        EnableBankingAPIError(503, "temporary outage"),
        None,  # succeeds on retry after simulated restart
    ]

    async with TestSessionLocal() as db:
        u = User(
            email="t35-retry@example.com",
            name="Retry",
            hashed_password="x",  # noqa: S106
        )
        db.add(u)
        await db.flush()
        conn = BankConnection(
            user_id=u.id,
            bank_name="Banco Retry",
            bank_country="ES",
            session_id="sess-retry-1",
            status="active",
        )
        conn_exp = BankConnection(
            user_id=u.id,
            bank_name="Banco Expire",
            bank_country="ES",
            session_id="sess-expire-1",
            status="active",
        )
        db.add_all([conn, conn_exp])
        await db.commit()
        uid, cid, cid_exp = u.id, conn.id, conn_exp.id

    # First disconnect hits 503 -> local disconnect succeeds, closure is 'pending'
    async with TestSessionLocal() as db:
        resp = await BankingService(db, eb).disconnect_bank(uid, cid)
        await db.commit()
        assert resp.local_disconnected is True
        assert resp.external_closure_status == "pending"

    # Simulate process restart + retry time elapsed -> closure succeeds & clears ref
    future = datetime.now(timezone.utc) + timedelta(minutes=10)
    async with TestSessionLocal() as db:
        processed = await process_pending_session_closures(db, eb, now=future)
        await db.commit()
        assert processed == 1
        row = (
            await db.scalars(
                select(BankSessionClosure).where(
                    BankSessionClosure.connection_id == cid
                )
            )
        ).one()
        assert row.status == "closed"
        assert row.session_id_ref is None

    # Second connection fails and passes expiry -> 'expired' & clears ref
    eb.delete_session.side_effect = EnableBankingAPIError(503, "still down")
    async with TestSessionLocal() as db:
        resp2 = await BankingService(db, eb).disconnect_bank(uid, cid_exp)
        await db.commit()
        assert resp2.external_closure_status == "pending"

    after_expiry = datetime.now(timezone.utc) + timedelta(days=8)
    async with TestSessionLocal() as db:
        processed2 = await process_pending_session_closures(db, eb, now=after_expiry)
        await db.commit()
        assert processed2 == 1
        row2 = (
            await db.scalars(
                select(BankSessionClosure).where(
                    BankSessionClosure.connection_id == cid_exp
                )
            )
        ).one()
        assert row2.status == "expired"
        assert row2.session_id_ref is None


async def test_t35_renewal_closes_superseded_session_only_when_no_accounts_left() -> (
    None
):
    """Renewing closes replaced session, keeping sessions still holding accounts."""
    eb = _make_eb()
    eb.delete_session.side_effect = EnableBankingSessionError("CLOSED_SESSION")

    async with TestSessionLocal() as db:
        u = User(
            email="t35-renew@example.com",
            name="Renew",
            hashed_password="x",  # noqa: S106
        )
        db.add(u)
        await db.commit()
        uid = u.id

    async with TestSessionLocal() as db:
        svc = BankingService(db, eb)
        # Initial connection with 1 account
        eb.create_session.return_value = {
            "session_id": "sess-old-1",
            "accounts": [
                {
                    "uid": "a1",
                    "identification_hash": "h1",
                    "iban": "ES11",
                    "currency": "EUR",
                }
            ],
            "aspsp": {"name": "BBVA", "country": "ES"},
            "access": {},
        }
        i1 = await svc.initiate_connection(uid, "BBVA", "ES", session_jti="j1")
        await svc.complete_connection(uid, "c1", state=i1["state"], session_jti="j1")

        # Renew same account -> old connection has 0 accounts left -> closes sess-old-1
        eb.create_session.return_value = {
            "session_id": "sess-new-2",
            "accounts": [
                {
                    "uid": "a1-new",
                    "identification_hash": "h1",
                    "iban": "ES11",
                    "currency": "EUR",
                }
            ],
            "aspsp": {"name": "BBVA", "country": "ES"},
            "access": {},
        }
        (renewed,) = await svc.get_connections(uid)
        i2 = await svc.initiate_connection(
            uid,
            "BBVA",
            "ES",
            session_jti="j1",
            operation="renew",
            source_connection_id=renewed.id,
        )
        await svc.complete_connection(uid, "c2", state=i2["state"], session_jti="j1")
        await db.commit()

        eb.delete_session.assert_awaited_once_with("sess-old-1")
        closures = (
            await db.scalars(
                select(BankSessionClosure).where(BankSessionClosure.user_id == uid)
            )
        ).all()
        assert len(closures) == 1
        assert closures[0].status == "closed"
        assert closures[0].session_id_ref is None
