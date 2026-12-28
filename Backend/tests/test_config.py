"""T3.1 & T3.7 — Session secret validation, JWT claims, rotation, and Alembic."""

from __future__ import annotations

import json
import os
import secrets
import subprocess
import sys
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import jwt
import pytest
from fastapi import HTTPException

from app.auth.service import create_access_token, decode_access_token
from app.config import SessionSecretError, Settings, settings
from app.main import app


def _valid_secret() -> str:
    return secrets.token_urlsafe(48)


@pytest.mark.parametrize(
    ("secret", "expected_reason"),
    [
        ("", "missing"),
        ("   \t  ", "empty"),
        (f" {_valid_secret()} ", "whitespace_padding"),
        ("change-me-in-production", "example_value"),
        ("Change-Me-In-Production", "example_value"),
        ("PUT_A_LONG_RANDOM_SECRET_HERE_1234567890", "example_value"),
        ("short-but-random-X9!q2Z", "too_short"),
        ("a" * 64, "low_entropy"),
        ("abcd" * 16, "low_entropy"),
        ("0123456789" * 6, "low_entropy"),
        ("abcdefghijklmnopqrstuvwxyz0123456789", "low_entropy"),
    ],
)
def test_rejects_unsafe_session_secrets_without_leaking_value(
    secret: str, expected_reason: str
) -> None:
    cfg = Settings(_env_file=None, jwt_secret_key=secret, jwt_secret_key_file="")
    status = cfg.session_secret_status()
    assert status["status"] == "invalid"
    assert status["reason"] == expected_reason
    serialized = json.dumps(status)
    if secret.strip():
        assert secret.strip() not in serialized

    with pytest.raises(SessionSecretError) as exc_info:
        cfg.require_valid_session_secret()
    assert exc_info.value.reason == expected_reason
    if secret.strip():
        assert secret.strip() not in str(exc_info.value)


def test_accepts_strong_random_secret_without_leaking_it() -> None:
    strong = _valid_secret()
    cfg = Settings(_env_file=None, jwt_secret_key=strong, jwt_secret_key_file="")
    status = cfg.session_secret_status()
    assert status["status"] == "ok"
    assert status["reason"] == "valid"
    assert strong not in json.dumps(status)
    assert strong[:8] not in json.dumps(status)
    assert cfg.require_valid_session_secret() == strong


def test_source_precedence_file_env_and_dotenv(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    dotenv_secret = _valid_secret()
    env_secret = _valid_secret()
    file_secret = _valid_secret()

    dotenv_path = tmp_path / ".env"
    dotenv_path.write_text(f"JWT_SECRET_KEY={dotenv_secret}\n", encoding="utf-8")

    # 1. dotenv only
    monkeypatch.delenv("JWT_SECRET_KEY", raising=False)
    monkeypatch.delenv("JWT_SECRET_KEY_FILE", raising=False)
    cfg_dotenv = Settings(_env_file=dotenv_path)
    assert cfg_dotenv.require_valid_session_secret() == dotenv_secret

    # 2. env overrides dotenv
    monkeypatch.setenv("JWT_SECRET_KEY", env_secret)
    cfg_env = Settings(_env_file=dotenv_path)
    assert cfg_env.require_valid_session_secret() == env_secret
    assert cfg_env.session_secret_status()["source"] == "env"

    # 3. secret file takes precedence over env and fails closed if unreadable
    secret_file = tmp_path / "jwt.key"
    secret_file.write_text(file_secret + "\n", encoding="utf-8")
    monkeypatch.setenv("JWT_SECRET_KEY_FILE", str(secret_file))
    cfg_file = Settings(_env_file=dotenv_path)
    assert cfg_file.require_valid_session_secret() == file_secret
    assert cfg_file.session_secret_status()["source"] == "file"

    # Unreadable/missing secret file must NOT fall back to env_secret
    missing_file = tmp_path / "missing.key"
    monkeypatch.setenv("JWT_SECRET_KEY_FILE", str(missing_file))
    cfg_bad_file = Settings(_env_file=dotenv_path)
    status = cfg_bad_file.session_secret_status()
    assert status == {
        "status": "invalid",
        "reason": "unreadable_file",
        "source": "file",
    }
    assert str(missing_file) not in json.dumps(status)
    with pytest.raises(SessionSecretError) as exc:
        cfg_bad_file.require_valid_session_secret()
    assert exc.value.reason == "unreadable_file"
    assert env_secret not in str(exc.value)


def test_secret_file_cache_avoids_rereads_reloads_on_rotation_and_fails_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    secret_a = _valid_secret()
    secret_b = _valid_secret()
    key_file = tmp_path / "jwt_cached.key"
    key_file.write_text(secret_a + "\n", encoding="utf-8")
    # Age mtime by 10s so the stat-validated cache activates (avoiding racy-mtime skip).
    old_ts = os.path.getmtime(key_file) - 10.0
    os.utime(key_file, (old_ts, old_ts))

    cfg = Settings(_env_file=None, jwt_secret_key="", jwt_secret_key_file=str(key_file))
    reads = 0
    original_read_text = Path.read_text

    def counting_read_text(self: Path, *args: object, **kwargs: object) -> str:
        nonlocal reads
        if self == key_file:
            reads += 1
        return original_read_text(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", counting_read_text)

    assert cfg.require_valid_session_secret() == secret_a
    assert cfg.require_valid_session_secret() == secret_a
    assert reads == 1

    # Atomic replacement (new inode) reloads immediately without restart.
    rotated = tmp_path / "jwt_cached.key.new"
    rotated.write_text(secret_b + "\n", encoding="utf-8")
    rotated.replace(key_file)
    assert cfg.require_valid_session_secret() == secret_b
    assert reads == 2

    # Removing the file fails closed immediately instead of serving stale cache.
    key_file.unlink()
    with pytest.raises(SessionSecretError) as exc:
        cfg.require_valid_session_secret()
    assert exc.value.reason == "unreadable_file"


@pytest.mark.parametrize("bad_alg", ["none", "RS256", "HS1"])
def test_rejects_disallowed_jwt_algorithm(bad_alg: str) -> None:
    cfg = Settings(
        _env_file=None,
        jwt_secret_key=_valid_secret(),
        jwt_algorithm=bad_alg,
    )
    assert cfg.session_secret_status()["reason"] == "invalid_algorithm"
    with pytest.raises(SessionSecretError) as exc:
        cfg.require_valid_session_secret()
    assert exc.value.reason == "invalid_algorithm"


def test_jwt_claims_and_rotation_enforcement(monkeypatch: pytest.MonkeyPatch) -> None:
    secret_a = _valid_secret()
    secret_b = _valid_secret()
    monkeypatch.setattr(settings, "jwt_secret_key", secret_a)
    monkeypatch.setattr(settings, "jwt_secret_key_file", "")

    uid = str(uuid.uuid4())
    token = create_access_token({"sub": uid})
    decoded = decode_access_token(token)
    assert decoded["sub"] == uid
    assert decoded["typ"] == "access"
    assert decoded["aud"] == settings.jwt_audience
    assert decoded["iss"] == settings.jwt_issuer
    assert "exp" in decoded and "iat" in decoded and "jti" in decoded

    # Reject missing exp
    now = datetime.now(timezone.utc)
    no_exp = jwt.encode(
        {
            "sub": uid,
            "iat": now,
            "iss": settings.jwt_issuer,
            "aud": settings.jwt_audience,
            "typ": "access",
            "jti": str(uuid.uuid4()),
        },
        secret_a,
        algorithm=settings.jwt_algorithm,
    )
    with pytest.raises(HTTPException) as exc:
        decode_access_token(no_exp)
    assert exc.value.status_code == 401

    # Reject wrong typ
    wrong_typ = jwt.encode(
        {
            "sub": uid,
            "iat": now,
            "exp": now + timedelta(minutes=10),
            "iss": settings.jwt_issuer,
            "aud": settings.jwt_audience,
            "typ": "refresh",
            "jti": str(uuid.uuid4()),
        },
        secret_a,
        algorithm=settings.jwt_algorithm,
    )
    with pytest.raises(HTTPException) as exc:
        decode_access_token(wrong_typ)
    assert exc.value.status_code == 401

    # Reject wrong aud
    wrong_aud = jwt.encode(
        {
            "sub": uid,
            "iat": now,
            "exp": now + timedelta(minutes=10),
            "iss": settings.jwt_issuer,
            "aud": "other-service",
            "typ": "access",
            "jti": str(uuid.uuid4()),
        },
        secret_a,
        algorithm=settings.jwt_algorithm,
    )
    with pytest.raises(HTTPException) as exc:
        decode_access_token(wrong_aud)
    assert exc.value.status_code == 401

    # Key rotation immediately invalidates previous sessions
    monkeypatch.setattr(settings, "jwt_secret_key", secret_b)
    with pytest.raises(HTTPException) as exc:
        decode_access_token(token)
    assert exc.value.status_code == 401


async def test_app_startup_fails_closed_with_invalid_secret(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "jwt_secret_key", "change-me-in-production")
    monkeypatch.setattr(settings, "jwt_secret_key_file", "")
    with pytest.raises(SessionSecretError) as exc:
        async with app.router.lifespan_context(app):
            pass
    assert exc.value.reason == "example_value"


def test_alembic_can_load_without_session_or_bank_secrets(tmp_path: Path) -> None:
    backend_dir = Path(__file__).resolve().parents[1]
    env = {
        "PATH": os.environ.get("PATH", ""),
        "WALLO_DISABLE_DOTENV": "1",
        "DATABASE_URL": "postgresql+asyncpg://lab:lab@127.0.0.1:5432/lab",
    }
    proc = subprocess.run(
        [sys.executable, "-m", "alembic", "heads"],
        cwd=backend_dir,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() != ""


def test_python_jose_removed_from_dependencies() -> None:
    backend_dir = Path(__file__).resolve().parents[1]
    for filename in ("requirements.txt", "constraints.txt", "pyproject.toml"):
        text = (backend_dir / filename).read_text(encoding="utf-8")
        assert "python-jose" not in text, f"python-jose still present in {filename}"
    constraints = (backend_dir / "constraints.txt").read_text(encoding="utf-8")
    assert "ecdsa==" not in constraints
    assert "PyJWT==" in constraints
