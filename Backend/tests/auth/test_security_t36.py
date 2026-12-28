"""T3.6 — Password policy, rate limits, identity changes & revocable sessions."""

from __future__ import annotations

import pytest
from httpx import AsyncClient

from app.auth.models import User
from app.auth.service import hash_password
from app.config import settings
from app.main import app
from tests.conftest import TestSessionLocal, engine_test
from tests.dashboard.test_dashboard_queries import record_queries

STRONG_PASS = "Tranquilidad-Verde-9482!"  # noqa: S105
NEW_STRONG_PASS = "Montaña-Azul-Segura-7319!"  # noqa: S105


@pytest.mark.parametrize(
    "bad_password",
    [
        "Short123456789",  # 14 chars (< 15)
        "a" * 73,  # > 72 UTF-8 bytes ASCII
        "á" * 37,  # 37 chars but 74 UTF-8 bytes (> 72 bytes, must not truncate!)
        "🔑" * 19,  # 19 emoji chars = 76 UTF-8 bytes
        "password12345678",  # common password
        "Correct-Horse-Battery-Staple",  # known common passphrase
        "aaaaaaaaaaaaaaaa",  # single repeated char
        "titular1234567890!",  # contains email local-part
    ],
)
async def test_password_policy_enforces_length_utf8_bytes_and_common_list(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch, bad_password: str
) -> None:
    monkeypatch.setattr(settings, "enforce_password_policy", True)
    monkeypatch.setattr(settings, "allow_registration", True)
    monkeypatch.setattr(settings, "auth_rate_limit_enabled", False)

    resp = await client.post(
        "/api/v1/auth/register",
        json={
            "email": "titular@example.com",
            "name": "Titular Prueba",
            "password": bad_password,
        },
    )
    assert resp.status_code == 422
    assert bad_password not in resp.text


async def test_unicode_password_at_exact_72_utf8_bytes_accepted_and_legacy_login_works(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "enforce_password_policy", True)
    monkeypatch.setattr(settings, "allow_registration", True)
    monkeypatch.setattr(settings, "auth_rate_limit_enabled", False)

    # 35 two-byte chars + 2 ASCII chars = 72 UTF-8 bytes exact!
    exact_72 = "áéíóúñüÁÉÍÓÚÑÜáéíóúñüÁÉÍÓÚÑÜáéíóúñü9!"
    assert len(exact_72.encode("utf-8")) == 72

    reg = await client.post(
        "/api/v1/auth/register",
        json={"email": "uni@example.com", "name": "Uni", "password": exact_72},
    )
    assert reg.status_code == 201

    # Legacy existing account with older short password can still log in without lockout
    async with TestSessionLocal() as db:
        legacy = User(
            email="legacy@example.com",
            name="Legacy Owner",
            hashed_password=hash_password("OldPass1!"),
        )
        db.add(legacy)
        await db.commit()

    login = await client.post(
        "/api/v1/auth/login",
        json={"email": "legacy@example.com", "password": "OldPass1!"},
    )
    assert login.status_code == 200


async def test_sessions_individual_and_global_revocation_and_password_change(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "enforce_password_policy", True)
    monkeypatch.setattr(settings, "allow_registration", True)
    monkeypatch.setattr(settings, "auth_rate_limit_enabled", False)

    reg = await client.post(
        "/api/v1/auth/register",
        json={
            "email": "sess@example.com",
            "name": "Sess User",
            "password": STRONG_PASS,
        },
    )
    assert reg.status_code == 201
    token1 = reg.json()["access_token"]

    login2 = await client.post(
        "/api/v1/auth/login",
        json={"email": "sess@example.com", "password": STRONG_PASS},
        headers={"User-Agent": "TabTwoBrowser/1.0"},
    )
    assert login2.status_code == 200
    token2 = login2.json()["access_token"]

    h1 = {"Authorization": f"Bearer {token1}"}
    h2 = {"Authorization": f"Bearer {token2}"}

    # Both sessions work and list shows 2 sessions
    sessions_resp = await client.get("/api/v1/auth/sessions", headers=h1)
    assert sessions_resp.status_code == 200
    sessions = sessions_resp.json()
    assert len(sessions) == 2
    assert sum(1 for s in sessions if s["is_current"]) == 1

    # Logout of session 1 revokes ONLY session 1; session 2 stays valid
    out1 = await client.post("/api/v1/auth/logout", headers=h1)
    assert out1.status_code == 204
    assert (await client.get("/api/v1/auth/me", headers=h1)).status_code == 401
    assert (await client.get("/api/v1/auth/me", headers=h2)).status_code == 200

    # Open session 3, then change password -> revokes BOTH session 2 and session 3
    login3 = await client.post(
        "/api/v1/auth/login",
        json={"email": "sess@example.com", "password": STRONG_PASS},
    )
    token3 = login3.json()["access_token"]
    h3 = {"Authorization": f"Bearer {token3}"}

    # A wrong current password is rejected without ending the session: clients close it
    # when they get a 401.
    bad_pw = await client.post(
        "/api/v1/auth/change-password",
        json={
            "current_password": "WrongCurrentPassword!",
            "new_password": NEW_STRONG_PASS,
        },
        headers=h2,
    )
    assert bad_pw.status_code == 403
    assert (await client.get("/api/v1/auth/me", headers=h2)).status_code == 200

    ch_pw = await client.post(
        "/api/v1/auth/change-password",
        json={"current_password": STRONG_PASS, "new_password": NEW_STRONG_PASS},
        headers=h2,
    )
    assert ch_pw.status_code == 200
    token_new = ch_pw.json()["access_token"]
    h_new = {"Authorization": f"Bearer {token_new}"}

    assert (await client.get("/api/v1/auth/me", headers=h2)).status_code == 401
    assert (await client.get("/api/v1/auth/me", headers=h3)).status_code == 401
    assert (await client.get("/api/v1/auth/me", headers=h_new)).status_code == 200

    # Revoke-all revokes even the current session
    rev_all = await client.post("/api/v1/auth/sessions/revoke-all", headers=h_new)
    assert rev_all.status_code == 200
    assert rev_all.json()["revoked_count"] == 1
    assert (await client.get("/api/v1/auth/me", headers=h_new)).status_code == 401


async def test_email_change_closed_without_channel_and_verified_when_configured(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "enforce_password_policy", True)
    monkeypatch.setattr(settings, "allow_registration", True)
    monkeypatch.setattr(settings, "auth_rate_limit_enabled", False)

    reg = await client.post(
        "/api/v1/auth/register",
        json={"email": "old@example.com", "name": "Mail User", "password": STRONG_PASS},
    )
    token = reg.json()["access_token"]
    headers = {"Authorization": f"Bearer {token}"}

    # Direct email mutation via PATCH /auth/profile is rejected
    direct = await client.patch(
        "/api/v1/auth/profile",
        json={"email": "hijack@example.com"},
        headers=headers,
    )
    assert direct.status_code == 400
    me_after_direct = await client.get("/api/v1/auth/me", headers=headers)
    assert me_after_direct.json()["email"] == "old@example.com"

    # Without confirmation channel configured, email change stays closed (503)
    monkeypatch.setattr(settings, "email_verification_enabled", False)
    closed = await client.post(
        "/api/v1/auth/email-change/request",
        json={"current_password": STRONG_PASS, "new_email": "new@example.com"},
        headers=headers,
    )
    assert closed.status_code == 503

    # Every request checks the session and the user with one query, and writes nothing.
    with record_queries(engine_test) as log:
        assert (await client.get("/api/v1/auth/me", headers=headers)).status_code == 200
    (query,) = log.statements
    assert query.startswith("SELECT") and "JOIN user_sessions" in query

    # With confirmation channel configured: old email kept until token confirmed,
    # old address notified, token is single-use
    sent: list[tuple[str, str, str, str]] = []

    async def notifier(
        old_email: str, new_email: str, raw_token: str, req_id: str
    ) -> None:
        sent.append((old_email, new_email, raw_token, req_id))

    monkeypatch.setattr(settings, "email_verification_enabled", True)
    app.state.email_notifier = notifier
    try:
        wrong = await client.post(
            "/api/v1/auth/email-change/request",
            json={"current_password": "Wrong-1!", "new_email": "new@example.com"},
            headers=headers,
        )
        assert wrong.status_code == 403
        assert sent == []

        req = await client.post(
            "/api/v1/auth/email-change/request",
            json={"current_password": STRONG_PASS, "new_email": "new@example.com"},
            headers=headers,
        )
        assert req.status_code == 202
        assert len(sent) == 1
        old_e, new_e, raw_tok, _ = sent[0]
        assert (old_e, new_e) == ("old@example.com", "new@example.com")
        # Email STILL old until confirmed
        me_pending = await client.get("/api/v1/auth/me", headers=headers)
        assert me_pending.json()["email"] == "old@example.com"

        # Invalid token fails
        bad_conf = await client.post(
            "/api/v1/auth/email-change/confirm",
            json={"token": "invalid-token-1234567890"},
            headers=headers,
        )
        assert bad_conf.status_code == 400

        # Valid token updates email
        conf = await client.post(
            "/api/v1/auth/email-change/confirm",
            json={"token": raw_tok},
            headers=headers,
        )
        assert conf.status_code == 200
        assert conf.json()["email"] == "new@example.com"

        # Token cannot be reused
        reuse = await client.post(
            "/api/v1/auth/email-change/confirm",
            json={"token": raw_tok},
            headers=headers,
        )
        assert reuse.status_code == 400
    finally:
        app.state.email_notifier = None
