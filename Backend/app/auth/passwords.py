"""T3.6 — Password strength, 72-byte UTF-8 bcrypt check, and local breached list."""

from __future__ import annotations

import re

from fastapi import HTTPException, status

MIN_PASSWORD_CHARS = 15
MAX_PASSWORD_UTF8_BYTES = 72

# Bundled local list of common / breached passphrases & passwords (normalized).
# Checked locally with zero external network calls.
_COMMON_PASSWORDS: frozenset[str] = frozenset(
    {
        "123456789012345",
        "1234567890123456",
        "12345678901234567890",
        "000000000000000",
        "111111111111111",
        "password1234567",
        "password12345678",
        "password123456789",
        "passwordpassword",
        "qwertyuiopasdfg",
        "qwertyuiopasdfgh",
        "qwerty123456789",
        "abcdefghijklmnop",
        "abcdefghijklmno",
        "contrasena12345",
        "contrasena123456",
        "contrasenasegura",
        "micontrasenasegura",
        "administrador123",
        "administrador1234",
        "correcthorsebatterystaple",
        "letmein12345678",
        "welcome12345678",
        "iloveyou1234567",
        "iloveyou12345678",
        "trustno1trustno1",
        "changeme1234567",
        "changemeinproduction",
        "wallopassword123",
        "wallofinanzas123",
        "testpassword123",
        "supersecretpassword",
        "mysecretpassword",
        "passw0rd1234567",
        "abcdef123456789",
        "0123456789abcde",
        "qazwsxedcrfvtgb",
        "1q2w3e4r5t6y7u8i",
        # Those of the demo users, public in scripts/seed_demo.py.
        "wallodemopassuno2026",
        "wallodemopassdos2026",
    }
)

_NON_ALNUM_RE = re.compile(r"[^a-z0-9]+")


def _normalize_candidate(password: str) -> str:
    return _NON_ALNUM_RE.sub("", password.casefold())


def is_common_password(password: str) -> bool:
    norm = _normalize_candidate(password)
    if norm in _COMMON_PASSWORDS:
        return True
    stripped = password.strip().casefold()
    if stripped in _COMMON_PASSWORDS:
        return True
    # Reject single-character or trivial 2-character repetitions (e.g. "ab" * 10)
    if len(set(password)) <= 2:
        return True
    return False


def validate_new_password(
    password: str,
    *,
    email: str | None = None,
    name: str | None = None,
) -> None:
    """Enforce T3.6 rules for new or changed single-factor passwords.

    - At least 15 characters.
    - At most 72 UTF-8 bytes (checked separately without truncating for bcrypt).
    - Not present in the local common/compromised password list.
    - Never echoes the password value in error details.
    """
    if "\x00" in password:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="La contraseña contiene caracteres no admitidos.",
        )

    if len(password) < MIN_PASSWORD_CHARS:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=(
                f"La contraseña debe tener al menos {MIN_PASSWORD_CHARS} caracteres."
            ),
        )

    byte_length = len(password.encode("utf-8"))
    if byte_length > MAX_PASSWORD_UTF8_BYTES:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=(
                f"La contraseña supera el máximo de {MAX_PASSWORD_UTF8_BYTES} bytes "
                "en UTF-8."
            ),
        )

    if is_common_password(password):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="La contraseña es demasiado común o conocida. Elige otra distinta.",
        )

    folded = password.casefold()
    if email:
        local_part = email.split("@", 1)[0].strip().casefold()
        if len(local_part) >= 4 and local_part in folded:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="La contraseña no debe incluir tu dirección de correo.",
            )
    if name:
        clean_name = name.strip().casefold()
        if len(clean_name) >= 5 and clean_name in folded:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="La contraseña no debe incluir tu nombre completo.",
            )
