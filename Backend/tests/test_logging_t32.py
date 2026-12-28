"""T3.2 — No sensitive markers in logs, errors, SQL errors, or search URLs."""

from __future__ import annotations

import logging
import os
from unittest.mock import AsyncMock, MagicMock

import pytest
from httpx import AsyncClient
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.banking.exceptions import EnableBankingAPIError, EnableBankingAuthError
from app.banking.router import get_eb_client
from app.database import engine
from app.main import app


def test_sqlalchemy_engine_hides_bound_parameters() -> None:
    assert engine.sync_engine.hide_parameters is True


async def test_validation_422_strips_echoed_input_values(
    client: AsyncClient, caplog: pytest.LogCaptureFixture
) -> None:
    marker = "SENSITIVE_VALIDATION_MARKER_9911"
    with caplog.at_level(logging.DEBUG):
        resp = await client.post(
            "/api/v1/auth/login",
            json={"email": f"{marker}@invalid", "password": f"pw-{marker}"},
        )
    assert resp.status_code == 422
    assert marker not in resp.text
    for record in caplog.records:
        assert marker not in record.getMessage()


async def test_search_rejects_url_query_and_uses_private_post_body(
    client: AsyncClient, caplog: pytest.LogCaptureFixture
) -> None:
    reg = await client.post(
        "/api/v1/auth/register",
        json={
            "email": "t32-search@example.com",
            "name": "Search User",
            "password": "ValidLongPassword!2026",
        },
    )
    assert reg.status_code == 201
    token = reg.json()["access_token"]
    headers = {"Authorization": f"Bearer {token}"}
    marker = "CLINICA_PRIVADA_MARKER_7733"

    with caplog.at_level(logging.DEBUG):
        # GET with search in URL must be rejected without echoing marker
        bad = await client.get(
            f"/api/v1/transactions/?search={marker}", headers=headers
        )
        assert bad.status_code == 422
        assert marker not in bad.text

        # POST search keeps search term out of URL and logs
        ok = await client.post(
            "/api/v1/transactions/search",
            json={"page": 1, "page_size": 20, "search": marker},
            headers=headers,
        )
        assert ok.status_code == 200
        assert ok.json()["total"] == 0

    for record in caplog.records:
        assert marker not in record.getMessage()


async def test_banking_errors_replace_provider_body_with_controlled_messages(
    client: AsyncClient, caplog: pytest.LogCaptureFixture
) -> None:
    reg = await client.post(
        "/api/v1/auth/register",
        json={
            "email": "t32-bank@example.com",
            "name": "Bank User",
            "password": "ValidLongPassword!2026",
        },
    )
    token = reg.json()["access_token"]
    headers = {"Authorization": f"Bearer {token}"}
    provider_marker = "PROVIDER_RAW_IBAN_ES9988776655_MARKER"

    mock_eb = MagicMock()
    mock_eb.list_aspsps = AsyncMock(return_value=[])
    mock_eb.start_authorization = AsyncMock(
        side_effect=EnableBankingAPIError(400, provider_marker)
    )
    mock_eb.create_session = AsyncMock(
        side_effect=EnableBankingAuthError(f"leak {provider_marker}")
    )
    app.dependency_overrides[get_eb_client] = lambda: mock_eb
    try:
        with caplog.at_level(logging.DEBUG):
            r1 = await client.post(
                "/api/v1/banking/connect",
                json={"bank_name": "BBVA", "bank_country": "ES"},
                headers=headers,
            )
            assert r1.status_code == 502
            assert provider_marker not in r1.text

            r2 = await client.post(
                "/api/v1/banking/callback",
                json={"code": "some-code", "state": "nonexistent-state-123456"},
                headers=headers,
            )
            assert r2.status_code in (400, 422, 502)
            assert provider_marker not in r2.text
    finally:
        app.dependency_overrides.pop(get_eb_client, None)

    for record in caplog.records:
        assert provider_marker not in record.getMessage()


@pytest.mark.asyncio
async def test_postgres_sql_error_hides_bound_parameters() -> None:
    pg_url = os.environ.get("WALLO_TEST_POSTGRES_URL")
    if not pg_url:
        pytest.skip("WALLO_TEST_POSTGRES_URL not set")

    marker = "SQL_SECRET_MARKER_554433@example.com"
    eng = create_async_engine(pg_url, echo=False, hide_parameters=True)
    maker = async_sessionmaker(eng, class_=AsyncSession, expire_on_commit=False)
    try:
        async with maker() as db:
            # Violate NOT NULL / duplicate constraint with marker parameter
            with pytest.raises(IntegrityError) as exc:
                await db.execute(
                    text(
                        "INSERT INTO users (email, name, hashed_password) "
                        "VALUES (:email, NULL, :pw)"
                    ),
                    {"email": marker, "pw": f"pw-{marker}"},
                )
            assert marker not in str(exc.value)
            await db.rollback()
    finally:
        await eng.dispose()
