"""Tests for the endpoints that manage the broker connection."""

from datetime import timedelta
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import func, select, text, update

from app.config import settings
from app.core.crypto import decrypt_secret
from app.dependencies import get_redis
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
from tests.investments.factories import TEST_TOKEN, add_user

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
    ],
)
async def test_requires_login(user_client: AsyncClient, method: str, path: str) -> None:
    del user_client.headers["Authorization"]
    assert (await user_client.request(method, path)).status_code == 401
