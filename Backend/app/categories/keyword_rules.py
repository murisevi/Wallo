"""Generic keyword-to-category rules for Spanish bank transactions.

Used as a fallback layer after the static merchant dictionary.  Rules match
generic business-type words that appear in descriptions that don't match any
known merchant name (e.g. "CAFETERIA CENTRAL SEVILLA" or "FARMACIA LA PAZ").

Matching uses the same word-boundary regex as merchant_dictionary so that
partial word matches are avoided.
"""

from __future__ import annotations

import re

# ── Keyword rule table ─────────────────────────────────────────────────────────
# Keys: uppercase keyword that appears in cleaned descriptions.
# Values: the internal name of a category of catalog.py.
# Listed longest-first within each group — the sort at module load handles order.

KEYWORD_RULES: dict[str, str] = {
    # ── Restaurantes y Bares ──────────────────────────────────────────────────
    "HAMBURGUESERIA": "Restaurantes y Bares",
    "CAFETERIA": "Restaurantes y Bares",
    "RESTAURANTE": "Restaurantes y Bares",
    "CERVECERIA": "Restaurantes y Bares",
    "CATERING": "Restaurantes y Bares",
    "VERMUTERIA": "Restaurantes y Bares",
    "TORTILLERIA": "Restaurantes y Bares",
    "HELADERIA": "Restaurantes y Bares",
    "CHURRERIA": "Restaurantes y Bares",
    "PIZZERIA": "Restaurantes y Bares",
    "TAPERIA": "Restaurantes y Bares",
    "BOCAO": "Restaurantes y Bares",
    "KEBAB": "Restaurantes y Bares",
    "TACOS": "Restaurantes y Bares",
    "TACO": "Restaurantes y Bares",
    "TAPAS": "Restaurantes y Bares",
    "CAFE": "Restaurantes y Bares",
    "BODEGAS": "Restaurantes y Bares",
    "BODEGA": "Restaurantes y Bares",
    "CERVEZA": "Restaurantes y Bares",
    "ASADOR": "Restaurantes y Bares",
    "TABERNA": "Restaurantes y Bares",
    "CANTINA": "Restaurantes y Bares",
    "MESÓN": "Restaurantes y Bares",
    "MESON": "Restaurantes y Bares",
    "CHIRINGUITO": "Restaurantes y Bares",

    # ── Alimentación ─────────────────────────────────────────────────────────
    "SUPERMERCADOS": "Alimentación",
    "SUPERMERCADO": "Alimentación",
    "PRIMAPRIX": "Alimentación",
    "COSTCO": "Alimentación",
    "MERCADO": "Alimentación",
    "MARKET": "Alimentación",
    "CARNICERIA": "Alimentación",
    "CARNES": "Alimentación",

    # ── Salud ─────────────────────────────────────────────────────────────────
    "PARAFARMACIA": "Salud",
    "FISIOTERAPIA": "Salud",
    "FISIOTERAPEUTA": "Salud",
    "LABORATORIO": "Salud",
    "PSICOLOGIA": "Salud",
    "PSICOLOGO": "Salud",
    "SANAFARMACIA": "Salud",
    "FARMACIA": "Salud",
    "DENTISTA": "Salud",
    "OCULISTA": "Salud",
    "ORTOPEDIA": "Salud",
    "OPTICA": "Salud",
    "CLINICA": "Salud",
    "HOSPITAL": "Salud",

    # ── Transporte ────────────────────────────────────────────────────────────
    "GASOLINERA": "Transporte",
    "AUTOPISTA": "Transporte",
    "APARCAMIENTO": "Transporte",
    "AUTOLAVADO": "Transporte",
    "PARKING": "Transporte",
    "PEAJE": "Transporte",

    # ── Vivienda ──────────────────────────────────────────────────────────────
    "COMUNIDAD": "Vivienda",    # "CUOTA COMUNIDAD VECINOS"

    # ── Muebles y hogar ───────────────────────────────────────────────────────
    "FERRETERIA": "Muebles y hogar",
    "FONTANERO": "Muebles y hogar",
    "ELECTRICISTA": "Muebles y hogar",
    "CARPINTERO": "Muebles y hogar",
    "REFORMAS": "Muebles y hogar",
    "PINTOR": "Muebles y hogar",
    "CERRAJERO": "Muebles y hogar",
    "ELECTRODOMESTICOS": "Muebles y hogar",
    "MUEBLES": "Muebles y hogar",

    # ── Cuidado personal ──────────────────────────────────────────────────────
    "PELUQUERIA": "Cuidado personal",    # "PELUQUERIA CANINA" is longer, so it wins
    "PERFUMERIA": "Cuidado personal",
    "BARBERSHOP": "Cuidado personal",
    "BARBERIA": "Cuidado personal",
    "ESTETICA": "Cuidado personal",
    "COIFFEUR": "Cuidado personal",
    "FRISEUR": "Cuidado personal",
    "FRISOR": "Cuidado personal",

    # ── Seguros ───────────────────────────────────────────────────────────────
    "ASEGURADORA": "Seguros",
    "SEGUROS": "Seguros",
    "POLIZA": "Seguros",

    # ── Educación ─────────────────────────────────────────────────────────────
    "AUTOESCUELA": "Educación",
    "ACADEMIA": "Educación",
    "UNIVERSIDAD": "Educación",
    "PAPELERIA": "Educación",
    "LIBRERIA": "Educación",

    # ── Mascotas ──────────────────────────────────────────────────────────────
    "VETERINARIO": "Mascotas",
    "VETERINARIA": "Mascotas",
    "PELUQUERIA CANINA": "Mascotas",

    # ── Ocio ──────────────────────────────────────────────────────────────────
    "POLIDEPORTIVO": "Ocio",
    "ESPECTACULO": "Ocio",
    "CONCIERTO": "Ocio",
    "GIMNASIO": "Ocio",
    "LOTERIA": "Ocio",
    "JUEGOS": "Ocio",
    "FERIA": "Ocio",
    "CAMPING": "Viajes",
    "TEATRO": "Ocio",
    "MUSEO": "Ocio",
    "CINE": "Ocio",
}

SUGGESTION_KEYWORD_RULES: dict[str, str] = {
    "EVENTOS": "Ocio",
    "CASETA": "Ocio",
    "DISCOTECA": "Ocio",    # Or what was drunk there
    "VIVEROS": "Muebles y hogar",
    "VIVERO": "Muebles y hogar",
    "BAR": "Restaurantes y Bares",
    "ESTANCO": "Otros gastos",
}

# Pre-sort keys by descending length once at module load — longest wins.
_SORTED_RULES: list[str] = sorted(KEYWORD_RULES, key=len, reverse=True)
_SORTED_SUGGESTION_RULES: list[str] = sorted(
    SUGGESTION_KEYWORD_RULES, key=len, reverse=True
)

# Compiled regex cache.
_PATTERN_CACHE: dict[str, re.Pattern[str]] = {}


def _word_match(text: str, keyword: str) -> bool:
    """Return True if *keyword* appears in *text* as a whole-word token."""
    if keyword not in _PATTERN_CACHE:
        _PATTERN_CACHE[keyword] = re.compile(
            r"(?<![A-Z0-9])" + re.escape(keyword) + r"(?![A-Z0-9])"
        )
    return bool(_PATTERN_CACHE[keyword].search(text))


def match_keyword_rule(
    cleaned_description: str,
) -> tuple[str, float] | None:
    """Return (category_name, confidence) for the first matching keyword rule.

    Checks keywords longest-first. Ambiguous rules return medium confidence so
    the service stores them as suggestions instead of confirmed categories.

    Args:
        cleaned_description: Output of merchant_name.clean_name().

    Returns:
        ``(category_name, confidence)`` on a match, ``None`` otherwise.
    """
    text = re.sub(r"[-.]", " ", cleaned_description)
    for keyword in _SORTED_RULES:
        if _word_match(text, keyword):
            return KEYWORD_RULES[keyword], 0.82
    for keyword in _SORTED_SUGGESTION_RULES:
        if _word_match(text, keyword):
            return SUGGESTION_KEYWORD_RULES[keyword], 0.62
    return None


# ── Why somebody sent money ───────────────────────────────────────────────────

# They add nothing to the reason: "mi parte de la cena del viernes".
_FILLER: frozenset[str] = frozenset(
    "A AL ANOCHE AYER BIZUM CON CUOTA DE DEL EL EN EUR EURO EUROS HOY LA LAS LO LOS MES"
    " MI MIS MITAD PAGO PARTE POR PARA SU TU UN UNA Y"
    " LUNES MARTES MIERCOLES JUEVES VIERNES SABADO DOMINGO"
    " ENERO FEBRERO MARZO ABRIL MAYO JUNIO JULIO AGOSTO SEPTIEMBRE OCTUBRE NOVIEMBRE"
    " DICIEMBRE MY FOR THE OF AND LAST NIGHT".split()
)
# Left out on purpose: "comida" and "compra" can be of a shop or of a restaurant,
# "agua" and "gas" can be a drink or a bill, and a present does not say what it is.
_REASONS: dict[str, str] = {
    word: category
    for category, words in {
        "Restaurantes y Bares": "ALMUERZO BIRRAS CAFE CAFES CENA CENAS CENITA CERVEZA"
        " CERVEZAS COPAS DESAYUNO RESTAURANTE TAPAS BREAKFAST DINNER LUNCH",
        "Vivienda": "ALQUILER HIPOTECA RENT",
        "Suministros": "INTERNET LUZ WIFI",
        "Transporte": "BUS GASOLINA PARKING PEAJE PEAJES TAXI TREN",
        "Ocio": "CINE CONCIERTO ENTRADAS GIMNASIO PADEL",
        "Viajes": "HOTEL VUELO VUELOS",
    }.items()
    for word in words.split()
}


def match_reason(reason: str) -> str | None:
    """The category of what somebody wrote when sending money, if all of it is clear.

    It is free text, with names of people and shops. So a single word that is not in
    these lists, or two that disagree, and it says nothing.
    """
    words = [word for word in re.findall(r"\w+", reason) if not word.isdigit()]
    meant = {_REASONS.get(word) for word in words if word not in _FILLER}
    return meant.pop() if len(meant) == 1 else None
