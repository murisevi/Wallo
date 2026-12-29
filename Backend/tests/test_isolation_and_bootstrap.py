"""T2.2 & T2.7 — Demo isolation, closed registration, and atomic owner bootstrap."""

from __future__ import annotations

import asyncio
import re
from pathlib import Path
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi import HTTPException
from httpx import AsyncClient
from sqlalchemy import delete, func, select
from starlette.requests import Request

from app.auth.bootstrap import (
    complete_bootstrap,
    ensure_bootstrap_row,
    issue_bootstrap_token,
)
from app.auth.models import AppBootstrapState, User, UserSession
from app.auth.passwords import validate_new_password
from app.auth.schemas import UserCreate
from app.auth.service import create_access_token
from app.banking.demo import DemoEnableBankingClient
from app.banking.router import get_psu_headers
from app.config import Settings, settings
from app.exchange_rates import service as fx_service
from app.exchange_rates.models import ExchangeRate
from scripts.seed_demo import DEMO_USERS
from tests.conftest import TestSessionLocal
from tests.servers import isolated_postgres

REPO_ROOT = Path(__file__).resolve().parents[2]


# ── T2.2: Demo isolation & offline simulation ────────────────────────────────


def test_isolated_demo_rejects_external_provider_before_connecting() -> None:
    bad_cases = [
        {"enable_banking_environment": "production"},
        {"enable_banking_environment": "sandbox"},
        {"ibkr_flex_environment": "production"},
        {"exchange_rates_mode": "ecb"},
        {"tiingo_api_token": "real-looking-token"},
        {"merchant_model_api_key": "real-looking-key"},
        {"banking_auto_sync": True},
    ]
    base_kwargs = {
        "_env_file": None,
        "wallo_isolated_demo": True,
        "enable_banking_environment": "demo",
        "ibkr_flex_environment": "sandbox",
        "exchange_rates_mode": "demo",
        "tiingo_api_token": "",
        "banking_auto_sync": False,
    }
    # Clean isolated demo config succeeds
    Settings(**base_kwargs).validate_demo_isolation()

    for override in bad_cases:
        cfg = Settings(**{**base_kwargs, **override})
        with pytest.raises(RuntimeError, match="Isolated demo rejected"):
            cfg.validate_demo_isolation()


def _published_demo_values() -> dict[str, str]:
    """Defaults that anyone can read in the Compose file of the demo."""
    compose = (REPO_ROOT / "docker-compose.demo.yml").read_text(encoding="utf-8")
    return dict(re.findall(r"\$\{(DEMO_\w+):-([^}]+)\}", compose))


@pytest.mark.parametrize(
    ("variable", "setting"),
    [
        ("DEMO_JWT_SECRET", "jwt_secret_key"),
        ("DEMO_FERNET_KEY", "investments_encryption_key"),
        ("DEMO_DB_PASSWORD", "database_url"),
    ],
)
def test_published_demo_values_only_work_in_the_demo(
    variable: str, setting: str
) -> None:
    value = _published_demo_values().get(variable)
    if value is None:
        pytest.skip(f"docker-compose.demo.yml has no default for {variable}")
    url = f"postgresql+asyncpg://wallo:{value}@db:5432/wallo"
    configured = {setting: url if setting == "database_url" else value}

    outside = Settings(_env_file=None, wallo_isolated_demo=False, **configured)
    with pytest.raises(RuntimeError) as error:
        outside.validate_demo_isolation()
        outside.require_valid_session_secret()
        pytest.fail(f"{variable} was accepted outside the demo")
    assert value not in str(error.value)
    if setting == "jwt_secret_key":
        assert outside.session_secret_status()["reason"] == "example_value"

    demo = Settings(
        _env_file=None,
        wallo_isolated_demo=True,
        enable_banking_environment="demo",
        ibkr_flex_environment="sandbox",
        exchange_rates_mode="demo",
        banking_auto_sync=False,
        **configured,
    )
    demo.validate_demo_isolation()
    if setting == "jwt_secret_key":
        assert demo.require_valid_session_secret() == value


@pytest.mark.parametrize("password", [password for *_, password in DEMO_USERS])
def test_passwords_of_the_demo_users_cannot_be_chosen(password: str) -> None:
    with pytest.raises(HTTPException, match="demasiado común"):
        validate_new_password(password)


async def test_demo_exchange_rates_never_contact_ecb(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "exchange_rates_mode", "demo")
    monkeypatch.setattr(settings, "wallo_isolated_demo", True)
    network_spy = AsyncMock(side_effect=AssertionError("Must not call ECB"))
    monkeypatch.setattr(fx_service, "download_history", network_spy)

    async with TestSessionLocal() as db:
        inserted = await fx_service.refresh_rates(db)
        assert inserted > 0
        count = await db.scalar(select(func.count()).select_from(ExchangeRate))
        assert count == inserted
        # Idempotent on second call
        assert await fx_service.refresh_rates(db) == 0
    network_spy.assert_not_called()


async def test_demo_enable_banking_client_is_offline() -> None:
    client = DemoEnableBankingClient()
    banks = await client.list_aspsps("ES")
    assert any(b["country"] == "ES" for b in banks)
    auth = await client.start_authorization(
        "Banco Demo Europa", "ES", "https://localhost:3100/banking/callback", state="s1"
    )
    assert "code=" in auth["url"] and "state=s1" in auth["url"]
    sess = await client.create_session("demo-code-12345678")
    assert len(sess["accounts"]) == 2
    balances = await client.get_account_balances(sess["accounts"][0]["uid"])
    assert balances[0]["balance_type"] == "ITAV"
    txns = await client.get_all_transactions(sess["accounts"][0]["uid"])
    assert len(txns) == 2
    await client.delete_session(sess["session_id"])
    assert sess["session_id"] in client.closed_sessions


def test_compose_files_isolate_networks_ports_and_frontend_env() -> None:
    demo = (REPO_ROOT / "docker-compose.demo.yml").read_text(encoding="utf-8")
    dev = (REPO_ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    prod = (REPO_ROOT / "docker-compose.prod.yml").read_text(encoding="utf-8")

    # Demo never loads .env and uses internal networks + loopback-only port
    assert "env_file:" not in demo
    assert 'WALLO_DISABLE_DOTENV: "1"' in demo
    assert "internal: true" in demo
    assert "127.0.0.1:${WALLO_DEMO_PORT:-3100}:3000" in demo

    # Dev binds all exposed ports strictly to 127.0.0.1 and frontend has no env_file
    assert '"5432:5432"' not in dev
    assert '"6379:6379"' not in dev
    assert '"8000:8000"' not in dev
    assert '"3000:3000"' not in dev
    assert '"5050:80"' not in dev
    assert "PGADMIN_DEFAULT_PASSWORD: admin" not in dev

    # Prod binds only nginx on 127.0.0.1 and isolates migrate/frontend from secrets
    assert "127.0.0.1:${WALLO_PORT:-3000}:3000" in prod
    assert 'WALLO_DISABLE_DOTENV: "1"' in prod
    assert "internal: true" in prod


# ── T2.7: Closed registration, atomic bootstrap & trusted proxy ──────────────


def test_production_policy_is_the_default() -> None:
    defaults = Settings(_env_file=None)
    assert defaults.allow_registration is False
    assert defaults.enforce_password_policy is True
    # And the one of every test that does not ask for another.
    assert settings.allow_registration is False
    assert settings.enforce_password_policy is True


async def test_signed_token_without_a_session_is_rejected(client: AsyncClient) -> None:
    """conftest.py stores sessions for one old file only, not for every token."""
    async with TestSessionLocal() as db:
        user = User(
            email="no-session@example.com",
            name="No Session",
            hashed_password="unused",  # noqa: S106 - nobody logs in
        )
        db.add(user)
        await db.commit()

    token = create_access_token({"sub": str(user.id)})
    response = await client.get(
        "/api/v1/auth/me", headers={"Authorization": f"Bearer {token}"}
    )

    assert response.status_code == 401
    async with TestSessionLocal() as db:
        assert await db.scalar(select(func.count()).select_from(UserSession)) == 0


async def test_bootstrap_applies_the_real_password_policy(client: AsyncClient) -> None:
    async with TestSessionLocal() as db:
        token = await issue_bootstrap_token(db)
        await db.commit()
    owner = {"token": token, "email": "owner@example.com", "name": "Owner"}

    for weak in ("Short-1!", "password12345678", "x\x00" + "long-enough-password"):
        rejected = await client.post(
            "/api/v1/auth/bootstrap", json={**owner, "password": weak}
        )
        assert rejected.status_code == 422
        assert weak not in rejected.text

    # The rejections have not spent the token.
    accepted = await client.post(
        "/api/v1/auth/bootstrap",
        json={**owner, "password": "Tranquilidad-Verde-9482!"},
    )
    assert accepted.status_code == 201


async def test_anonymous_register_rejected_on_empty_db_when_closed(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "allow_registration", False)
    status_resp = await client.get("/api/v1/auth/status")
    assert status_resp.status_code == 200
    assert status_resp.json() == {"registration_open": False}

    resp = await client.post(
        "/api/v1/auth/register",
        json={
            "email": "anon@example.com",
            "name": "Anon",
            "password": "LongSecurePassword!2026",
        },
    )
    assert resp.status_code == 403


async def test_bootstrap_is_one_time_and_deleting_last_user_never_reopens(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "allow_registration", False)
    async with TestSessionLocal() as db:
        token = await issue_bootstrap_token(db)
        await db.commit()

    # Valid bootstrap creates first owner
    resp = await client.post(
        "/api/v1/auth/bootstrap",
        json={
            "token": token,
            "email": "owner@example.com",
            "name": "Owner",
            "password": "Tranquilidad-Verde-9482!",
        },
    )
    assert resp.status_code == 201
    assert resp.json()["email"] == "owner@example.com"

    # Second use of the same token fails
    resp2 = await client.post(
        "/api/v1/auth/bootstrap",
        json={
            "token": token,
            "email": "second@example.com",
            "name": "Second",
            "password": "Tranquilidad-Verde-9482!",
        },
    )
    assert resp2.status_code == 403

    # Deleting the last user NEVER reopens registration or bootstrap
    async with TestSessionLocal() as db:
        await db.execute(delete(User))
        await db.commit()

    async with TestSessionLocal() as db:
        with pytest.raises(Exception) as exc:
            await issue_bootstrap_token(db)
        assert getattr(exc.value, "status_code", None) == 409

    reg_after = await client.post(
        "/api/v1/auth/register",
        json={
            "email": "after@example.com",
            "name": "After",
            "password": "Tranquilidad-Verde-9482!",
        },
    )
    assert reg_after.status_code == 403


async def test_concurrent_bootstrap_on_postgres_allows_only_one() -> None:
    async with isolated_postgres() as sessions:
        async with sessions() as db:
            token = await issue_bootstrap_token(db)
            await db.commit()

        async def attempt(email: str) -> int:
            async with sessions() as db:
                try:
                    await complete_bootstrap(
                        db,
                        token=token,
                        user_data=UserCreate(
                            email=email,
                            name="Concurrent Owner",
                            password="Tranquilidad-Verde-9482!",  # noqa: S106
                        ),
                    )
                    await db.commit()
                    return 201
                except HTTPException as exc:
                    await db.rollback()
                    return exc.status_code

        outcomes = await asyncio.gather(
            attempt("owner1@example.com"),
            attempt("owner2@example.com"),
        )

        assert sorted(outcomes) == [201, 403]
        async with sessions() as db:
            assert await db.scalar(select(func.count()).select_from(User)) == 1


async def test_concurrent_first_use_on_postgres_creates_one_row() -> None:
    """A table without its row, as if the migration had not inserted it."""
    async with isolated_postgres() as sessions:

        async def first_use() -> None:
            async with sessions() as db:
                row = await ensure_bootstrap_row(db)
                assert row.initialized is False
                await db.commit()

        await asyncio.gather(*(first_use() for _ in range(4)))

        async with sessions() as db:
            rows = select(func.count()).select_from(AppBootstrapState)
            assert await db.scalar(rows) == 1


def test_trusted_proxy_controls_forwarded_for(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "trusted_proxy_ips", "127.0.0.1,10.0.0.0/8")

    def make_req(client_ip: str, xff: str) -> Request:
        scope = {
            "type": "http",
            "method": "POST",
            "path": "/api/v1/banking/sync",
            "client": (client_ip, 12345),
            "headers": [
                (b"x-forwarded-for", xff.encode()),
                (b"user-agent", b"WalloTest/1.0"),
            ],
        }
        return Request(scope)

    # Trusted proxy -> honors X-Forwarded-For
    trusted = get_psu_headers(make_req("10.0.0.5", "198.51.100.7, 10.0.0.5"))
    assert trusted["psu_ip"] == "198.51.100.7"

    # Untrusted peer -> ignores spoofed X-Forwarded-For and uses direct peer IP
    untrusted = get_psu_headers(make_req("203.0.113.9", "198.51.100.7"))
    assert untrusted["psu_ip"] == "203.0.113.9"


def test_demo_ecb_never_uses_real_http_transport() -> None:
    # Ensure DemoEnableBankingClient does not hold an httpx client
    demo = DemoEnableBankingClient()
    assert not any(isinstance(val, httpx.AsyncClient) for val in demo.__dict__.values())
