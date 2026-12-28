"""T3.9 / T3.5 — Safe CSV helpers protecting text cells against formula injection."""

from __future__ import annotations

import unicodedata

# Characters that spreadsheet applications (Excel, LibreOffice Calc, Google Sheets)
# may interpret as starting a formula or command execution directive.
_FORMULA_TRIGGERS = ("=", "+", "-", "@")


def _strip_leading_space_and_controls(text: str) -> str:
    idx = 0
    length = len(text)
    while idx < length:
        ch = text[idx]
        if ch.isspace() or unicodedata.category(ch)[0] in ("C", "Z"):
            idx += 1
            continue
        break
    return text[idx:]


def sanitize_csv_cell(value: object) -> str:
    """Neutralize formula triggers in text CSV cells while preserving readability.

    Numeric columns (such as negative monetary amounts like ``-45.50``) must NOT
    be passed through this function so spreadsheets keep them as numbers.
    """
    if value is None:
        return ""
    text = str(value)
    if not text:
        return ""

    # Replace embedded line breaks so line-oriented or non-RFC4180 CSV readers
    # cannot split a single text field into a new row starting with a formula.
    text = text.replace("\r\n", " ").replace("\r", " ").replace("\n", " ")

    first = text[0]
    stripped = _strip_leading_space_and_controls(text)
    starts_with_control = first in ("\t", "\v", "\f") or unicodedata.category(
        first
    ).startswith("C")
    if (
        first in _FORMULA_TRIGGERS
        or starts_with_control
        or (stripped and stripped[0] in _FORMULA_TRIGGERS)
    ):
        return f"'{text}"
    return text
