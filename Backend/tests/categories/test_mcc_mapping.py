"""The shop code of a card payment."""

import pytest

from app.categories.mcc_mapping import _DIGITAL, _RANGES, match_mcc_category
from app.categories.seed import DEFAULT_CATEGORIES


@pytest.mark.parametrize(
    ("code", "expected"),
    [
        ("5411", "Alimentación"),
        ("5813", "Restaurantes y Bares"),
        ("3042", "Viajes"),
        ("4511", "Viajes"),
        ("7011", "Viajes"),
        ("5732", "Otros gastos"),
        ("5733", "Ocio"),
        ("5712", "Muebles y hogar"),
        ("7230", "Cuidado personal"),
        ("4119", "Salud"),
        # They say too little.
        ("4816", None),
        ("4829", None),
        ("5311", None),
        ("5931", None),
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


@pytest.mark.parametrize("code", ["5815", "5817", "5818", "5968", "7372"])
def test_something_digital_may_be_a_single_purchase(code: str) -> None:
    assert match_mcc_category(code) == ("Suscripciones", 0.60)


def test_every_range_is_valid() -> None:
    names = {c["name"] for c in DEFAULT_CATEGORIES if c["type"] == "expense"}
    assert all(name in names for *_, name in _RANGES)

    ends = [end for first, last, _ in _RANGES for end in (first, last)]
    assert ends == sorted(ends)
    # Each code has only one meaning.
    starts = [first for first, *_ in _RANGES]
    assert len(set(starts)) == len(starts)
    assert all(
        last < following
        for (_, last, _), following in zip(_RANGES, starts[1:], strict=False)
    )
    assert not any(
        first <= code <= last for first, last, _ in _RANGES for code in _DIGITAL
    )
