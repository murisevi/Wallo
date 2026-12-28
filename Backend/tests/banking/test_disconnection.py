"""T3.4 / T3.5 — What the API accepts, and what disconnecting a bank leaves behind."""

from __future__ import annotations

import csv
import io
import logging
import uuid
from collections.abc import AsyncIterator
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.service import create_user_session
from app.banking.exceptions import EnableBankingAPIError
from app.banking.models import (
    BankAccount,
    BankConnection,
    BankOAuthState,
    BankSessionClosure,
)
from app.banking.router import get_eb_client, get_eb_client_or_none
from app.banking.service import BankingService
from app.config import settings
from app.main import app
from app.transactions.models import Transaction
from tests.banking.support import (
    Sessions,
    add_connection,
    add_user,
    bank_session,
    make_bank,
)
from tests.conftest import TestSessionLocal

CONNECT = "/api/v1/banking/connect"
CONNECTIONS = "/api/v1/banking/connections"
CALLBACK = "https://example.com/banking/callback"


@pytest.fixture
async def db() -> AsyncIterator[AsyncSession]:
    async with TestSessionLocal() as session:
        yield session


@pytest.fixture
def bank(monkeypatch: pytest.MonkeyPatch) -> Any:
    provider = make_bank()
    for dependency in (get_eb_client, get_eb_client_or_none):
        monkeypatch.setitem(app.dependency_overrides, dependency, lambda: provider)
    return provider


async def sign_in(db: AsyncSession) -> tuple[uuid.UUID, dict[str, str]]:
    user_id = await add_user(db)
    token, _ = await create_user_session(db, user_id, label="test")
    await db.commit()
    return user_id, {"Authorization": f"Bearer {token}"}


async def contents(db: AsyncSession) -> list[Any]:
    """Everything that disconnecting could change."""
    rows: list[Any] = []
    for query in (
        select(BankConnection.id, BankConnection.status, BankConnection.session_id),
        select(BankAccount.id, BankAccount.connection_id, BankAccount.external_uid),
        select(BankSessionClosure.id),
        select(Transaction.id),
    ):
        rows.append(sorted(tuple(map(str, row)) for row in await db.execute(query)))
    return rows


# ── POST /banking/connect ────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("source", "status_code"),
    [
        ("active", 200),
        ("expired", 200),
        ("disconnected", 409),
        ("pending", 409),
        ("another bank", 422),
        ("another user", 404),
        ("unknown", 404),
        ("missing", 422),
        ("not a uuid", 422),
    ],
)
async def test_a_renewal_needs_a_connection_of_the_user_that_can_be_renewed(
    client: AsyncClient,
    db: AsyncSession,
    bank: Any,
    source: str,
    status_code: int,
) -> None:
    user_id, headers = await sign_in(db)
    owner = await add_user(db) if source == "another user" else user_id
    is_status = source in ("active", "expired", "disconnected", "pending")
    connection_id: object = await add_connection(
        db,
        owner,
        "uid",
        bank_name="CaixaBank" if source == "another bank" else "BBVA",
        status=source if is_status else "active",
    )
    if source == "unknown":
        connection_id = uuid.uuid4()
    elif source == "not a uuid":
        connection_id = "1"
    body = {"bank_name": "BBVA", "bank_country": "ES", "operation": "renew"}
    if source != "missing":
        body["source_connection_id"] = str(connection_id)

    answer = await client.post(CONNECT, json=body, headers=headers)

    assert answer.status_code == status_code
    if status_code == 200:
        stored = await db.scalar(select(BankOAuthState.source_connection_id))
        assert stored == connection_id
    else:
        bank.list_aspsps.assert_not_awaited()
        bank.start_authorization.assert_not_awaited()
        assert await db.scalar(select(func.count(BankOAuthState.id))) == 0


async def test_a_new_connection_has_no_source(
    client: AsyncClient, db: AsyncSession, bank: Any
) -> None:
    user_id, headers = await sign_in(db)
    connection_id = await add_connection(db, user_id, "uid")
    body = {
        "bank_name": "BBVA",
        "bank_country": "ES",
        "operation": "connect",
        "source_connection_id": str(connection_id),
    }

    assert (await client.post(CONNECT, json=body, headers=headers)).status_code == 422
    bank.start_authorization.assert_not_awaited()

    del body["source_connection_id"]
    assert (await client.post(CONNECT, json=body, headers=headers)).status_code == 200


@pytest.mark.parametrize(
    "url",
    [
        "https://evil.example/banking/callback",
        "https://example.com.evil.example/banking/callback",
        "https://user@example.com/banking/callback",
        "https://example.com:444/banking/callback",
        "http://example.com/banking/callback",
        "//example.com/banking/callback",
        "/banking/callback",
        "https://example.com/banking/callback/../../other",
        "https://example.com/banking/callback?next=https://evil.example",
        "https://example.com/banking/callback#x",
        "https://example.com/other",
        "https://[example.com/banking/callback",
        "javascript:alert(1)",
    ],
)
async def test_a_foreign_callback_is_rejected_before_asking_the_provider(
    client: AsyncClient,
    db: AsyncSession,
    bank: Any,
    monkeypatch: pytest.MonkeyPatch,
    url: str,
) -> None:
    monkeypatch.setattr(settings, "enable_banking_redirect_url", CALLBACK)
    _, headers = await sign_in(db)
    body = {"bank_name": "BBVA", "bank_country": "ES", "redirect_url": url}

    answer = await client.post(CONNECT, json=body, headers=headers)

    assert answer.status_code == 422
    bank.list_aspsps.assert_not_awaited()
    bank.start_authorization.assert_not_awaited()


@pytest.mark.parametrize("path", ["/banking/callback", "/settings/callback"])
async def test_both_callbacks_of_wallo_are_accepted(
    client: AsyncClient,
    db: AsyncSession,
    bank: Any,
    monkeypatch: pytest.MonkeyPatch,
    path: str,
) -> None:
    monkeypatch.setattr(settings, "enable_banking_redirect_url", CALLBACK)
    _, headers = await sign_in(db)
    url = f"https://example.com{path}"
    body = {"bank_name": "BBVA", "bank_country": "ES", "redirect_url": url}

    answer = await client.post(CONNECT, json=body, headers=headers)

    assert answer.status_code == 200
    assert bank.start_authorization.await_args.kwargs["redirect_url"] == url


# ── POST /banking/callback ───────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("environment", "chosen", "authorized", "status_code"),
    [
        ("production", ("BBVA", "ES"), ("BBVA", "ES"), 200),
        ("production", ("BBVA", "ES"), (" bbva ", "es"), 200),
        ("production", ("BBVA", "ES"), ("BBVA", "PT"), 409),
        ("production", ("BBVA", "ES"), ("CaixaBank", "ES"), 409),
        # The stand-in of the sandbox means nothing in production.
        ("production", ("Banco Santander", "ES"), ("Mock ASPSP", "ES"), 409),
        ("sandbox", ("Banco Santander", "ES"), ("Mock ASPSP", "ES"), 200),
        ("sandbox", ("BBVA", "ES"), ("Mock ASPSP", "ES"), 409),
    ],
)
async def test_the_authorized_bank_has_to_be_the_chosen_one(
    client: AsyncClient,
    db: AsyncSession,
    bank: Any,
    monkeypatch: pytest.MonkeyPatch,
    environment: str,
    chosen: tuple[str, str],
    authorized: tuple[str, str],
    status_code: int,
) -> None:
    monkeypatch.setattr(settings, "enable_banking_environment", environment)
    _, headers = await sign_in(db)
    bank.create_session.return_value = bank_session(
        "s", "uid", bank_name=authorized[0], country=authorized[1]
    )
    body = {"bank_name": chosen[0], "bank_country": chosen[1]}
    state = (await client.post(CONNECT, json=body, headers=headers)).json()["state"]

    answer = await client.post(
        "/api/v1/banking/callback",
        json={"code": "code", "state": state},
        headers=headers,
    )

    assert answer.status_code == status_code
    listed = (await client.get(CONNECTIONS, headers=headers)).json()
    if status_code == 200:
        # With the name that the user knows, not the one of the stand-in.
        assert [(c["bank_name"], c["bank_country"]) for c in listed] == [chosen]
        bank.delete_session.assert_not_awaited()
    else:
        assert listed == []
        bank.delete_session.assert_awaited_once_with("s")


# ── Disconnecting ────────────────────────────────────────────────────────────


async def test_what_wallo_stores_does_not_need_the_provider(
    client: AsyncClient, db: AsyncSession
) -> None:
    """No client at all, as when its key is missing."""
    user_id, headers = await sign_in(db)
    connection_id = await add_connection(
        db, user_id, "uid", session_id="s", payments=("GIMNASIO",)
    )
    url = f"{CONNECTIONS}/{connection_id}"

    assert len((await client.get(CONNECTIONS, headers=headers)).json()) == 1
    accounts = await client.get("/api/v1/banking/accounts", headers=headers)
    assert len(accounts.json()) == 1
    exported = await client.get(f"{url}/export-csv", headers=headers)
    assert exported.status_code == 200

    answer = await client.post(f"{url}/disconnect", json={}, headers=headers)

    assert answer.status_code == 200
    assert answer.json()["local_disconnected"] is True
    assert answer.json()["external_closure_status"] == "pending"
    assert (await client.get(CONNECTIONS, headers=headers)).json() == []
    closures = await client.get(f"{CONNECTIONS}/closures", headers=headers)
    assert [(c["status"], c["attempts"]) for c in closures.json()] == [("pending", 0)]
    # What cannot be done without it says so.
    body = {"bank_name": "BBVA", "bank_country": "ES"}
    unavailable = await client.post(CONNECT, json=body, headers=headers)
    assert unavailable.status_code == 503


async def test_the_disconnection_is_stored_before_asking_the_provider(
    committed: Sessions,
) -> None:
    async with committed() as db:
        user_id = await add_user(db)
        connection_id = await add_connection(db, user_id, "uid", session_id="s")
    bank = make_bank()
    steps: list[object] = []

    async def note_what_is_stored(step: str) -> None:
        async with committed() as other:
            status = await other.scalar(select(BankConnection.status))
            queued = await other.scalar(select(BankSessionClosure.session_id_ref))
            steps.append((step, status, queued))

    async def close(_: str) -> None:
        await note_what_is_stored("provider")
        raise EnableBankingAPIError(500, "down")

    bank.delete_session.side_effect = close

    async with committed() as db:
        answer = await BankingService(db, bank).disconnect_bank(
            user_id,
            connection_id,
            on_committed=lambda: note_what_is_stored("cache"),
        )

    assert steps == [("cache", "disconnected", "s"), ("provider", "disconnected", "s")]
    assert answer.external_closure_status == "pending"


async def test_deleting_the_history_is_refused_without_touching_anything(
    client: AsyncClient, db: AsyncSession, bank: Any
) -> None:
    user_id, headers = await sign_in(db)
    connection_id = await add_connection(
        db, user_id, "uid", session_id="s", payments=("GIMNASIO",)
    )
    before = await contents(db)
    url = f"{CONNECTIONS}/{connection_id}"

    answers = [
        await client.post(
            f"{url}/disconnect", json={"delete_history": True}, headers=headers
        ),
        await client.delete(url, params={"delete_history": True}, headers=headers),
    ]

    assert [answer.status_code for answer in answers] == [409, 409]
    assert await contents(db) == before
    bank.delete_session.assert_not_awaited()


async def test_the_disconnected_banks_are_listed_only_on_request(
    client: AsyncClient, db: AsyncSession, bank: Any
) -> None:
    user_id, headers = await sign_in(db)
    active = await add_connection(db, user_id, "a", session_id="a")
    history = await add_connection(
        db,
        user_id,
        "b",
        bank_name="Banco Antiguo",
        status="disconnected",
        payments=("GIMNASIO",),
    )
    # Neither has anything to show: no movements, and never finished.
    await add_connection(db, user_id, "c", status="disconnected")
    await add_connection(db, user_id, status="pending")
    other = await add_user(db)
    await add_connection(db, other, "d", status="disconnected", payments=("CINE",))

    async def listed(**params: str) -> dict[str, dict[str, Any]]:
        answer = await client.get(CONNECTIONS, params=params, headers=headers)
        assert answer.status_code == 200
        return {row["id"]: row for row in answer.json()}

    assert set(await listed()) == {str(active)}
    assert set(await listed(include_disconnected="false")) == {str(active)}
    everything = await listed(include_disconnected="true")
    assert set(everything) == {str(active), str(history)}
    row = everything[str(history)]
    assert (row["status"], row["bank_name"]) == ("disconnected", "Banco Antiguo")
    assert (row["accounts_count"], row["sync_error"]) == (1, None)


@pytest.mark.parametrize(
    ("bank_name", "slug"),
    [
        ("Caja Ñandú & Cía.", "caja-nandu-cia"),
        ('x"; filename="evil.exe', "x-filename-evil-exe"),
        ("../../etc\r\nSet-Cookie: a=b", "etc-set-cookie-a-b"),
        ("銀行", "banco"),
    ],
)
async def test_the_name_of_the_exported_file_is_always_safe(
    client: AsyncClient, db: AsyncSession, bank: Any, bank_name: str, slug: str
) -> None:
    user_id, headers = await sign_in(db)
    connection_id = await add_connection(
        db, user_id, "uid", bank_name=bank_name, payments=("GIMNASIO",)
    )

    answer = await client.get(
        f"{CONNECTIONS}/{connection_id}/export-csv", headers=headers
    )

    assert answer.status_code == 200
    name = f"wallo-{slug}-{str(connection_id)[:8]}.csv"
    assert answer.headers["content-disposition"] == f'attachment; filename="{name}"'
    assert answer.headers["cache-control"] == "private, no-store"
    assert "set-cookie" not in answer.headers
    rows = list(csv.reader(io.StringIO(answer.text)))
    assert [row[2] for row in rows[1:]] == ["GIMNASIO"] * 4
    # Private: nobody else can download it.
    _, stranger = await sign_in(db)
    url = f"{CONNECTIONS}/{connection_id}/export-csv"
    assert (await client.get(url, headers=stranger)).status_code == 404


async def test_neither_the_answers_nor_the_logs_repeat_what_the_provider_said(
    client: AsyncClient,
    db: AsyncSession,
    bank: Any,
    caplog: pytest.LogCaptureFixture,
) -> None:
    marker = "PRIVATE-MARKER"
    user_id, headers = await sign_in(db)
    connection_id = await add_connection(
        db, user_id, f"{marker}-uid", session_id=f"{marker}-session"
    )
    failure = EnableBankingAPIError(500, marker)
    bank.create_session.side_effect = failure
    bank.delete_session.side_effect = failure
    bank.get_account_balances.side_effect = failure
    bank.get_all_transactions.side_effect = failure
    body = {"bank_name": "CaixaBank", "bank_country": "ES"}

    with caplog.at_level(logging.DEBUG, logger="app"):
        state = (await client.post(CONNECT, json=body, headers=headers)).json()["state"]
        answers = [
            await client.post(
                "/api/v1/banking/callback",
                json={"code": f"{marker}-code", "state": state},
                headers=headers,
            ),
            await client.post("/api/v1/banking/sync", headers=headers),
            await client.post(
                f"{CONNECTIONS}/{connection_id}/disconnect", json={}, headers=headers
            ),
            await client.get(f"{CONNECTIONS}/closures", headers=headers),
        ]

    assert [answer.status_code for answer in answers] == [502, 204, 200, 200]
    assert all(marker not in answer.text for answer in answers)
    assert marker not in caplog.text
    assert state not in caplog.text
    assert str(user_id) not in caplog.text
