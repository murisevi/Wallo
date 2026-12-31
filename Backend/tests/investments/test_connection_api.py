"""Tests for the endpoints that manage the broker connection."""

import asyncio
import uuid
from datetime import date, timedelta
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import delete, func, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.core.crypto import decrypt_secret
from app.dependencies import get_redis
from app.investments import service, sync
from app.investments.exceptions import error_for_code
from app.investments.models import (
    BrokerConnection,
    InvestmentAccount,
    InvestmentNavSnapshot,
    InvestmentTrade,
)
from app.investments.sync import claim_sync
from app.main import app
from tests.conftest import TestSessionLocal
from tests.investments.conftest import NOW, ScriptedFlex, auth_headers
from tests.investments.factories import TEST_TOKEN, add_connection, add_user
from tests.servers import isolated_postgres

NEW_TOKEN = "999888777666555444333222"  # noqa: S105
CREDENTIALS = {"token": TEST_TOKEN, "query_id": "42"}


async def _count(table: Any) -> int | None:
    async with TestSessionLocal() as db:
        return await db.scalar(select(func.count()).select_from(table))


async def _stored() -> BrokerConnection:
    async with TestSessionLocal() as db:
        return (await db.scalars(select(BrokerConnection))).one()


async def _set(**values: Any) -> None:
    async with TestSessionLocal() as db:
        await db.execute(update(BrokerConnection).values(**values))
        await db.commit()


async def test_no_connection_is_null(user_client: AsyncClient) -> None:
    response = await user_client.get("/connection")
    assert (response.status_code, response.json()) == (200, None)


async def test_connect_validates_and_starts_sync(user_client: AsyncClient) -> None:
    response = await user_client.post(
        "/connection", json={**CREDENTIALS, "token_expires_at": "2027-12-26"}
    )

    assert response.status_code == 201
    body = response.json()
    assert body["sync_status"] == "running"
    assert body["broker"] == "ibkr"
    assert body["query_id"] == "42"
    assert body["token_expires_at"] == "2027-12-26"  # noqa: S105
    assert body["is_demo"] is True
    assert body["needs_sync"] is False

    assert (await _count(InvestmentNavSnapshot) or 0) > 500
    synced = (await user_client.get("/connection")).json()
    assert synced["sync_status"] == "idle"
    assert synced["last_report_date"] == "2026-12-25"
    assert synced["history_complete"] is True
    assert synced["empty_sections"] == []


async def test_response_never_contains_the_token(user_client: AsyncClient) -> None:
    responses = [
        await user_client.post("/connection", json=CREDENTIALS),
        await user_client.get("/connection"),
        await user_client.patch("/connection", json={"token": NEW_TOKEN}),
        await user_client.post("/sync"),
        # Errors that FastAPI would answer with a copy of what was sent.
        await user_client.post("/connection", json={"token": TEST_TOKEN}),
        await user_client.post("/connection", json={**CREDENTIALS, "query_id": "x"}),
        await user_client.patch("/connection", json={"token": f"{NEW_TOKEN}x"}),
    ]

    assert [r.status_code for r in responses] == [201, 200, 200, 202, 422, 422, 422]
    for response in responses:
        assert TEST_TOKEN not in response.text
        assert NEW_TOKEN not in response.text
        assert "encrypted" not in response.text


async def test_token_is_stored_encrypted(investor: AsyncClient) -> None:
    stored = (await _stored()).token_encrypted
    assert TEST_TOKEN not in stored
    assert decrypt_secret(stored) == TEST_TOKEN


@pytest.mark.parametrize(
    ("code", "text"),
    [(1012, "caducado"), (1014, "ID de consulta"), (1015, "no es válido")],
)
async def test_rejected_credentials_are_not_saved(
    user_client: AsyncClient, flex: ScriptedFlex, code: int, text: str
) -> None:
    flex.error = error_for_code(code)
    response = await user_client.post("/connection", json=CREDENTIALS)

    assert response.status_code == 422
    assert text in response.json()["detail"]
    assert len(flex.requested) == 1
    assert (await user_client.get("/connection")).json() is None


async def test_first_sync_uses_the_statement_that_checked_the_credentials(
    user_client: AsyncClient, flex: ScriptedFlex, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "ibkr_backfill_max_years", 0)

    await user_client.post("/connection", json=CREDENTIALS)
    assert (await user_client.get("/overview")).status_code == 200
    assert len(flex.requested) == 1

    await user_client.post("/sync")
    assert len(flex.requested) == 2


@pytest.mark.parametrize("code", [1009, 1003])
async def test_ibkr_down_still_saves_the_connection(
    user_client: AsyncClient, flex: ScriptedFlex, code: int
) -> None:
    flex.error = error_for_code(code)
    response = await user_client.post("/connection", json=CREDENTIALS)

    assert response.status_code == 201
    assert (await user_client.get("/connection")).json()["status"] == "active"


async def test_spaces_around_values_are_removed(
    user_client: AsyncClient, flex: ScriptedFlex
) -> None:
    response = await user_client.post(
        "/connection", json={"token": f" {TEST_TOKEN}\n", "query_id": " 42 "}
    )

    assert response.status_code == 201
    assert set(flex.requested) == {(TEST_TOKEN, "42")}


@pytest.mark.parametrize(
    "values",
    [
        {"token": "1234567890" + "1234567890abcd"},
        {"token": "123"},
        {"token": ""},
        {"query_id": "Wallo"},
        {"query_id": ""},
    ],
)
async def test_non_numeric_token_is_422(
    user_client: AsyncClient, flex: ScriptedFlex, values: dict[str, str]
) -> None:
    response = await user_client.post("/connection", json={**CREDENTIALS, **values})

    assert response.status_code == 422
    assert flex.requested == []


async def test_second_connection_is_409(
    investor: AsyncClient, flex: ScriptedFlex
) -> None:
    flex.requested.clear()
    response = await investor.post("/connection", json=CREDENTIALS)

    assert response.status_code == 409
    assert flex.requested == []


async def test_missing_encryption_key_is_503(
    user_client: AsyncClient, flex: ScriptedFlex, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "investments_encryption_key", "")
    response = await user_client.post("/connection", json=CREDENTIALS)

    assert response.status_code == 503
    assert flex.requested == []


async def test_sync_brings_new_data(investor: AsyncClient) -> None:
    async with TestSessionLocal() as db:
        await db.execute(text("DELETE FROM investment_trades"))
        await db.commit()

    response = await investor.post("/sync")

    assert response.status_code == 202
    assert response.json()["sync_status"] == "running"
    assert (await _count(InvestmentTrade) or 0) > 0
    assert (await _stored()).sync_status == "idle"


async def test_sync_while_running_is_409(
    investor: AsyncClient, flex: ScriptedFlex
) -> None:
    flex.requested.clear()
    async with TestSessionLocal() as db:
        assert await claim_sync(db, (await _stored()).id, NOW - timedelta(minutes=1))
        await db.commit()

    response = await investor.post("/sync")

    assert response.status_code == 409
    assert flex.requested == []


OLD_REPORT = {
    "last_report_date": date(2026, 12, 24),
    "last_synced_at": NOW - timedelta(days=1),
    "sync_started_at": NOW - timedelta(days=1),
}


async def test_automatic_sync_without_a_broker_is_null(
    user_client: AsyncClient, flex: ScriptedFlex
) -> None:
    response = await user_client.post("/sync/automatic")
    assert (response.status_code, response.json()) == (200, None)
    assert flex.requested == []


async def test_automatic_sync_brings_what_is_missing_once(
    investor: AsyncClient, flex: ScriptedFlex
) -> None:
    await _set(**OLD_REPORT)
    flex.requested.clear()

    response = await investor.post("/sync/automatic")

    assert response.status_code == 200
    assert response.json()["sync_status"] == "running"
    synced = (await investor.get("/connection")).json()
    assert (synced["sync_status"], synced["last_report_date"]) == ("idle", "2026-12-25")
    assert len(flex.requested) == 1

    again = await investor.post("/sync/automatic")
    assert (again.status_code, again.json()["sync_status"]) == (200, "idle")
    assert len(flex.requested) == 1


@pytest.mark.parametrize(
    ("values", "status", "sync_status"),
    [
        # Repeating rejected credentials makes IBKR block the user.
        ({**OLD_REPORT, "status": "error"}, "error", "idle"),
        # The report of a holiday never arrives: it waits before asking again.
        (
            {**OLD_REPORT, "sync_started_at": NOW - timedelta(hours=5)},
            "active",
            "idle",
        ),
        (
            {
                **OLD_REPORT,
                "sync_status": "running",
                "sync_started_at": NOW - timedelta(minutes=1),
            },
            "active",
            "running",
        ),
    ],
)
async def test_automatic_sync_does_not_ask_ibkr_when_it_must_not(
    investor: AsyncClient,
    flex: ScriptedFlex,
    values: dict[str, Any],
    status: str,
    sync_status: str,
) -> None:
    await _set(**values)
    flex.requested.clear()

    response = await investor.post("/sync/automatic")

    assert response.status_code == 200
    body = response.json()
    assert (body["status"], body["sync_status"]) == (status, sync_status)
    assert flex.requested == []


REJECTED = {"status": "error", "last_error_code": 1012}


@pytest.mark.parametrize(
    ("method", "path"), [("GET", "/connection"), ("POST", "/sync/automatic")]
)
@pytest.mark.parametrize("age", [None, 15, 16, 1440])
async def test_interrupted_manual_retry_never_repeats_rejected_credentials(
    investor: AsyncClient, flex: ScriptedFlex, method: str, path: str, age: int | None
) -> None:
    claim = uuid.uuid4()
    await _set(
        **REJECTED,
        sync_status="running",
        sync_claim_id=claim,
        sync_started_at=NOW - timedelta(minutes=age) if age else None,
    )
    flex.requested.clear()
    body = (await investor.request(method, path)).json()
    expired = age is None or age > 15
    expected = "idle" if expired else "running"
    assert (body["status"], body["last_error_code"]) == ("error", 1012)
    assert body["needs_sync"] is False
    assert body["sync_status"] == expected
    stored = await _stored()
    assert stored.sync_status == expected
    assert stored.sync_claim_id == (None if expired else claim)
    assert flex.requested == []


async def test_expiring_an_error_waits_for_a_new_manual_claim(
    flex: ScriptedFlex,
) -> None:
    async with isolated_postgres() as sessions:
        async with sessions() as db:
            user = await add_user(db)
            conn = await add_connection(db, user, **REJECTED)
            assert await claim_sync(db, conn.id, NOW - timedelta(days=1))
            await db.commit()

        async with sessions() as manual, sessions() as reader:
            new_claim = await claim_sync(manual, conn.id, NOW)
            assert new_claim
            read = asyncio.create_task(service.get_connection(reader, user.id))
            await asyncio.wait({read}, timeout=0.5)
            assert not read.done()
            await manual.commit()
            result = await read
            await reader.commit()
            assert result and result.sync_status == "running" and not result.needs_sync
            assert (
                await reader.scalar(select(BrokerConnection.sync_claim_id)) == new_claim
            )


async def test_rejection_releases_the_claim_in_the_same_commit(
    investor: AsyncClient, flex: ScriptedFlex, monkeypatch: pytest.MonkeyPatch
) -> None:
    update_connection = sync._Sync.update_connection
    writes = []

    async def observe(worker: sync._Sync, **values: Any) -> None:
        await update_connection(worker, **values)
        stored = await _stored()
        writes.append((stored.status, stored.sync_status, stored.sync_claim_id))

    monkeypatch.setattr(sync._Sync, "update_connection", observe)
    flex.error = error_for_code(1012)
    await investor.post("/sync")
    assert writes[0] == ("error", "idle", None)


@pytest.mark.parametrize(
    ("meanwhile", "expected"),
    [
        ({"sync_status": "running", "sync_started_at": NOW}, ("active", "running")),
        ({"last_report_date": date(2026, 12, 25)}, ("active", "idle")),
        (REJECTED, ("error", "idle")),
        (None, None),
    ],
    ids=["started", "ended", "rejected", "disconnected"],
)
async def test_automatic_sync_that_arrives_second_does_not_ask_ibkr(
    investor: AsyncClient,
    flex: ScriptedFlex,
    monkeypatch: pytest.MonkeyPatch,
    meanwhile: dict[str, Any] | None,
    expected: tuple[str, str] | None,
) -> None:
    """Another request changes the connection between looking at it and claiming it."""
    await _set(**OLD_REPORT)
    flex.requested.clear()
    find = service._find

    async def find_and_lose(
        db: AsyncSession, user_id: uuid.UUID
    ) -> BrokerConnection | None:
        conn = await find(db, user_id)
        change = (
            delete(BrokerConnection)
            if meanwhile is None
            else update(BrokerConnection).values(**meanwhile)
        )
        await db.execute(change, execution_options={"synchronize_session": False})
        return conn

    monkeypatch.setattr(service, "_find", find_and_lose)
    response = await investor.post("/sync/automatic")

    assert response.status_code == 200
    body = response.json()
    assert (body and (body["status"], body["sync_status"])) == expected
    assert flex.requested == []


async def test_automatic_sync_waits_for_the_one_that_is_ending() -> None:
    """Run on PostgreSQL. SQLite ignores SELECT FOR UPDATE."""
    async with isolated_postgres() as sessions:
        async with sessions() as db:
            user = await add_user(db)
            await add_connection(db, user)
            await db.commit()

        async def visit() -> uuid.UUID | None:
            async with sessions() as db:
                _, claim_id = await service.start_automatic_sync(db, user.id)
                return claim_id

        async with sessions() as db:
            await db.execute(update(BrokerConnection).values(**REJECTED))
            second = asyncio.create_task(visit())
            # It has read the connection as it was, and waits to look at it again.
            await asyncio.wait({second}, timeout=0.5)
            assert not second.done()
            await db.commit()
        assert await second is None


async def test_expired_token_is_reported(
    investor: AsyncClient, flex: ScriptedFlex
) -> None:
    flex.error = error_for_code(1012)
    assert (await investor.post("/sync")).status_code == 202

    body = (await investor.get("/connection")).json()
    assert (body["status"], body["last_error_code"]) == ("error", 1012)
    assert "ha caducado" in body["last_error_message"]
    assert body["needs_sync"] is False


async def test_renewing_token_clears_the_error(
    investor: AsyncClient, flex: ScriptedFlex
) -> None:
    await _set(status="error", last_error_code=1012, last_error_message="Caducado")
    flex.requested.clear()

    response = await investor.patch(
        "/connection", json={"token": NEW_TOKEN, "token_expires_at": "2028-01-01"}
    )

    assert response.status_code == 200
    body = response.json()
    assert (body["status"], body["last_error_code"]) == ("active", None)
    assert body["last_error_message"] is None
    assert body["token_expires_at"] == "2028-01-01"  # noqa: S105
    assert flex.requested == [(NEW_TOKEN, "42")]
    assert decrypt_secret((await _stored()).token_encrypted) == NEW_TOKEN


async def test_changing_the_query_keeps_the_token(
    investor: AsyncClient, flex: ScriptedFlex
) -> None:
    await _set(token_expires_at=NOW.date())
    flex.requested.clear()

    response = await investor.patch("/connection", json={"query_id": "77"})

    body = response.json()
    assert body["query_id"] == "77"
    assert body["token_expires_at"] == "2026-12-26"  # noqa: S105
    assert flex.requested == [(TEST_TOKEN, "77")]


@pytest.mark.parametrize(("query_id", "windows"), [("77", 3), ("42", 1)])
async def test_only_another_query_downloads_the_history_again(
    investor: AsyncClient, flex: ScriptedFlex, query_id: str, windows: int
) -> None:
    await investor.patch("/connection", json={"query_id": query_id})
    flex.requested.clear()

    await investor.post("/sync")

    assert len(flex.requested) == windows


async def test_new_token_forgets_the_old_expiry(investor: AsyncClient) -> None:
    await _set(token_expires_at=NOW.date())
    response = await investor.patch("/connection", json={"token": NEW_TOKEN})
    assert response.json()["token_expires_at"] is None


async def test_expiry_alone_does_not_ask_ibkr(
    investor: AsyncClient, flex: ScriptedFlex
) -> None:
    await _set(status="error", last_error_code=1012)
    flex.requested.clear()

    response = await investor.patch(
        "/connection", json={"token_expires_at": "2028-01-01"}
    )

    assert response.json()["token_expires_at"] == "2028-01-01"  # noqa: S105
    assert response.json()["status"] == "error"
    assert flex.requested == []


async def test_rejected_new_token_keeps_the_old_one(
    investor: AsyncClient, flex: ScriptedFlex
) -> None:
    flex.error = error_for_code(1015)
    response = await investor.patch("/connection", json={"token": NEW_TOKEN})

    assert response.status_code == 422
    assert decrypt_secret((await _stored()).token_encrypted) == TEST_TOKEN


class FakeRedis:
    def __init__(self) -> None:
        self.deleted: list[str] = []

    async def delete(self, key: str) -> None:
        self.deleted.append(key)


async def test_delete_removes_everything(investor: AsyncClient) -> None:
    async with TestSessionLocal() as db:
        # SQLite ignores ON DELETE CASCADE unless it is asked to enforce it.
        await db.execute(text("PRAGMA foreign_keys=ON"))
    redis = FakeRedis()
    user_id = (await _stored()).user_id
    app.dependency_overrides[get_redis] = lambda: redis
    try:
        response = await investor.delete("/connection")
    finally:
        del app.dependency_overrides[get_redis]

    assert response.status_code == 204
    for table in (BrokerConnection, InvestmentAccount, InvestmentNavSnapshot):
        assert await _count(table) == 0
    assert (await investor.get("/connection")).json() is None
    assert redis.deleted == [f"dashboard:{user_id}"]


async def test_users_cannot_see_each_other(investor: AsyncClient) -> None:
    async with TestSessionLocal() as db:
        other = await add_user(db, "luis@example.com")
        await db.commit()
    headers = await auth_headers(other.id)

    assert (await investor.get("/connection", headers=headers)).json() is None
    for response in (
        await investor.patch("/connection", json={"query_id": "1"}, headers=headers),
        await investor.post("/sync", headers=headers),
        await investor.delete("/connection", headers=headers),
    ):
        assert response.status_code == 404
    assert (await _stored()).query_id == "42"


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", "/connection"),
        ("POST", "/connection"),
        ("PATCH", "/connection"),
        ("DELETE", "/connection"),
        ("POST", "/sync"),
        ("POST", "/sync/automatic"),
    ],
)
async def test_requires_login(user_client: AsyncClient, method: str, path: str) -> None:
    del user_client.headers["Authorization"]
    assert (await user_client.request(method, path)).status_code == 401
