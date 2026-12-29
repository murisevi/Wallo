"""The shop code of a card payment."""

import pytest

from app.categories.mcc_mapping import _RANGES, match_mcc_category
from app.categories.seed import DEFAULT_CATEGORIES


@pytest.mark.parametrize(
    ("code", "expected"),
    [
        ("5411", "Alimentación"),
        ("5813", "Restaurantes y Bares"),
        ("3042", "Viajes"),
        ("4511", "Viajes"),
        ("7011", "Viajes"),
        # The most specific range wins.
        ("5732", "Otros gastos"),
        ("5733", "Ocio"),
        # They say too little.
        ("4829", None),
        ("5999", None),
        ("6012", None),
        ("7299", None),
        ("7399", None),
        ("0000", None),
        ("", None),
        ("54", None),
        (None, None),
    ],
)
def test_match_mcc_category(code: str | None, expected: str | None) -> None:
    match = match_mcc_category(code)

    assert (match and match[0]) == expected


def test_every_range_is_valid() -> None:
    names = {c["name"] for c in DEFAULT_CATEGORIES if c["type"] == "expense"}

    assert all(first <= last and name in names for first, last, name in _RANGES)
