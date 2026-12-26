"""Tests for the encryption of third-party secrets at rest."""

import pytest
from cryptography.fernet import Fernet

from app.config import settings
from app.core.crypto import (
    EncryptionNotConfiguredError,
    SecretDecryptionError,
    decrypt_secret,
    encrypt_secret,
)


def _use_key(monkeypatch: pytest.MonkeyPatch, key: str) -> None:
    monkeypatch.setattr(settings, "investments_encryption_key", key)


def test_round_trip(monkeypatch: pytest.MonkeyPatch) -> None:
    _use_key(monkeypatch, Fernet.generate_key().decode())
    secret = encrypt_secret("123456789012345678901234")
    assert "123456789012345678901234" not in secret
    assert decrypt_secret(secret) == "123456789012345678901234"


def test_missing_key_is_reported(monkeypatch: pytest.MonkeyPatch) -> None:
    _use_key(monkeypatch, "")
    with pytest.raises(EncryptionNotConfiguredError):
        encrypt_secret("x")


def test_malformed_key_is_reported(monkeypatch: pytest.MonkeyPatch) -> None:
    _use_key(monkeypatch, "no-es-una-clave")
    with pytest.raises(EncryptionNotConfiguredError):
        encrypt_secret("x")


def test_changed_key_raises_domain_error(monkeypatch: pytest.MonkeyPatch) -> None:
    _use_key(monkeypatch, Fernet.generate_key().decode())
    secret = encrypt_secret("123456789012345678901234")
    _use_key(monkeypatch, Fernet.generate_key().decode())
    with pytest.raises(SecretDecryptionError):
        decrypt_secret(secret)
