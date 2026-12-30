"""The category of each Merchant Category Code (MCC), the shop code of the cards."""

from __future__ import annotations

import re

# (first, last, category), without overlaps. "Otros gastos" and "Regalos" are only
# suggested: see is_by_hand in catalog.py.
# Those that say little are left out: 4829 and 6012 (sending money), 4816 (services on
# the internet), 5300 to 5399 (shops with everything), 5931 (second hand), 5999 (other
# shops), 7299 and 7399 (other services).
_RANGES: tuple[tuple[int, int, str], ...] = (
    (742, 742, "Mascotas"),
    (1520, 1799, "Muebles y hogar"),
    (2741, 2842, "Otros gastos"),
    (3000, 3999, "Viajes"),
    (4011, 4011, "Transporte"),
    (4111, 4112, "Transporte"),
    (4119, 4119, "Salud"),
    (4121, 4131, "Transporte"),
    (4214, 4225, "Otros gastos"),
    (4411, 4457, "Viajes"),
    (4468, 4468, "Transporte"),
    (4511, 4582, "Viajes"),
    (4722, 4723, "Viajes"),
    (4784, 4789, "Transporte"),
    (4814, 4814, "Suministros"),
    (4821, 4821, "Suministros"),
    (4899, 4899, "Suscripciones"),
    (4900, 4900, "Suministros"),
    (5013, 5013, "Transporte"),
    (5021, 5021, "Muebles y hogar"),
    (5039, 5039, "Muebles y hogar"),
    (5072, 5074, "Muebles y hogar"),
    (5122, 5122, "Salud"),
    (5137, 5139, "Ropa"),
    (5172, 5172, "Transporte"),
    (5192, 5192, "Educación"),
    (5193, 5193, "Regalos"),
    (5200, 5261, "Muebles y hogar"),
    (5411, 5499, "Alimentación"),
    (5511, 5599, "Transporte"),
    (5611, 5699, "Ropa"),
    (5712, 5722, "Muebles y hogar"),
    (5732, 5732, "Otros gastos"),
    (5733, 5733, "Ocio"),
    (5734, 5734, "Otros gastos"),
    (5735, 5735, "Ocio"),
    (5811, 5814, "Restaurantes y Bares"),
    (5816, 5816, "Ocio"),
    (5912, 5912, "Salud"),
    (5921, 5921, "Alimentación"),
    (5932, 5937, "Otros gastos"),
    (5940, 5940, "Transporte"),
    (5941, 5941, "Ocio"),
    (5942, 5943, "Educación"),
    (5944, 5944, "Ropa"),
    (5945, 5946, "Ocio"),
    (5947, 5947, "Regalos"),
    (5950, 5950, "Muebles y hogar"),
    (5960, 5960, "Seguros"),
    (5970, 5973, "Ocio"),
    (5975, 5976, "Salud"),
    (5977, 5977, "Cuidado personal"),
    (5978, 5978, "Educación"),
    (5983, 5983, "Suministros"),
    (5992, 5992, "Regalos"),
    (5993, 5994, "Otros gastos"),
    (5995, 5995, "Mascotas"),
    (5996, 5996, "Muebles y hogar"),
    (5997, 5998, "Otros gastos"),
    (6211, 6211, "Inversión"),
    (6300, 6399, "Seguros"),
    (6513, 6513, "Vivienda"),
    (7011, 7033, "Viajes"),
    (7210, 7221, "Otros gastos"),
    (7230, 7230, "Cuidado personal"),
    (7251, 7297, "Otros gastos"),
    (7298, 7298, "Cuidado personal"),
    (7394, 7394, "Otros gastos"),
    (7512, 7519, "Viajes"),
    (7523, 7549, "Transporte"),
    (7622, 7622, "Otros gastos"),
    (7623, 7629, "Muebles y hogar"),
    (7631, 7631, "Otros gastos"),
    (7641, 7641, "Muebles y hogar"),
    (7692, 7699, "Otros gastos"),
    (7829, 7999, "Ocio"),
    (8011, 8099, "Salud"),
    (8111, 8111, "Otros gastos"),
    (8211, 8299, "Educación"),
    (8351, 8351, "Educación"),
    (8398, 8699, "Otros gastos"),
    (9211, 9405, "Otros gastos"),
)
# Something digital was bought, which can be a subscription or a single purchase.
_DIGITAL: frozenset[int] = frozenset({5815, 5817, 5818, 5968, 7372})


def match_mcc_category(value: str | None) -> tuple[str, float] | None:
    """Return (category_name, confidence) for a code that says what was bought.

    With a low confidence it is only good to suggest.
    """
    if value is None or not re.fullmatch(r"\d{4}", value):
        return None
    code = int(value)
    if code in _DIGITAL:
        return "Suscripciones", 0.60
    for first, last, category in _RANGES:
        if first <= code <= last:
            return category, 0.95
    return None
