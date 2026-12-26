"""Symmetric encryption for third-party secrets stored in the database."""

from cryptography.fernet import Fernet, InvalidToken

from app.config import settings


class EncryptionNotConfiguredError(Exception):
    """INVESTMENTS_ENCRYPTION_KEY is missing or is not a valid Fernet key."""


class SecretDecryptionError(Exception):
    """The stored secret cannot be read with the current key."""


def _fernet() -> Fernet:
    # Read on every call, so a changed key never leaves a stale cipher behind.
    key = settings.investments_encryption_key
    if not key:
        raise EncryptionNotConfiguredError("INVESTMENTS_ENCRYPTION_KEY is not set")
    try:
        return Fernet(key)
    except ValueError:
        # "from None": the original error must not carry details about the key.
        raise EncryptionNotConfiguredError(
            "INVESTMENTS_ENCRYPTION_KEY is not a valid Fernet key"
        ) from None


def encrypt_secret(value: str) -> str:
    return _fernet().encrypt(value.encode()).decode()


def decrypt_secret(token: str) -> str:
    cipher = _fernet()
    try:
        return cipher.decrypt(token.encode()).decode()
    except InvalidToken:
        raise SecretDecryptionError(
            "The secret was encrypted with a different key"
        ) from None
