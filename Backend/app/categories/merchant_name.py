"""Who is on the other side of a movement, from what banks write about it.

Each bank adds its own words: the kind of payment, the card, the city, references… Here
they go away, so that the same shop has the same name in every bank and country. This
module does not decide any category.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from typing import Literal

# ── Kind of movement ─────────────────────────────────────────────────────────

TransactionType = Literal[
    "person",  # Bizum, MobilePay…
    "transfer",
    "card",
    "refund",
    "direct_debit",
    "cash",
    "fee",
    "interest",
    "top_up",
    "payroll",
    "other",
]

# An app to send money. With the code of a shop, it paid in that shop instead.
_WALLET = re.compile(r"^(?:MOBILE ?PAY|VIPPS|SWISH|BIZUM|TWINT|MB WAY|BLIK)\b")
MONEY_SENDING_MCC: frozenset[str] = frozenset({"4829", "6012", "6051", "6538", "6540"})
# The ones of a cash machine. The bank may say that the card was used, which is true.
_CASH_MCC: frozenset[str] = frozenset({"6010", "6011"})

# The codes of Revolut, and the family and subfamily of ISO 20022. First match wins.
_TYPE_BY_CODE: list[tuple[re.Pattern[str], TransactionType]] = [
    (re.compile(pattern), tx_type)
    for pattern, tx_type in (
        (r"^CARD_REFUND|^CHARGE_REFUND", "refund"),
        (r"^CARD_|^CARD$", "card"),
        (r"^ATM|CWDL|CDPT", "cash"),
        (r"^CHARGE(?!_?BACK)|^FEE|\bCHRG\b|\bFEES\b|\bCOMM\b", "fee"),
        (r"^TOPUP", "top_up"),
        (r"INTEREST|INTR", "interest"),
        (r"POSD|POSP|POSC|CCRD|MCRD|OPCD", "card"),
        (r"PMDD|ESDD|BBDD|RDDT|IDDT", "direct_debit"),
        (r"SALA|PAYR", "payroll"),
        (r"^TRANSFER|RCDT|ICDT|IRCT|RRCT|DMCT|ESCT|XBCT|BOOK", "transfer"),
    )
]

STARTS_AS_TRANSFER = re.compile(
    r"^TRANSFERENCIA\b|^TRANSF\b|^TRF\b|^TRANSFER\b|^SEPA CREDIT"
    r"|^FASTER PAYMENT|^VIREMENT\b|^VIR\b|^UE?BERWEISUNG|^BONIFICO"
    r"|^OVERBOEKING|^OVERFOR(?:SEL|ING)|^PRZELEW|\bTILISIIRTO\b"
)

# What banks write when they send no code. Uppercase ASCII; the first match wins.
_TYPE_BY_SENTENCE: list[tuple[re.Pattern[str], TransactionType]] = [
    (re.compile(pattern), tx_type)
    for pattern, tx_type in (
        # Before the cash and the cards: "COMISION POR RETIRADA EN CAJERO".
        (r"^COMISION\b|\bCARD FEE\b|\bPLAN FEE\b", "fee"),
        # Before the cash: a shop can be called "ATM" or "EL CAJERO".
        (
            r"^(?:ANULACION |COMPENSACION |DEVOLUCION )?"
            r"(?:PAGO MOVIL|COMPRA|PAGO CON TARJ)",
            "card",
        ),
        (
            r"\bRETIRADA DE EFECTIVO\b|\bCAJERO\b|\bGELDAUTOMAT|\bBARGELD|^RETRAIT\b"
            r"|\bPRELIEVO\b|\bGELDOPNAME\b|\bHAEVEAUTOMAT\b|\bKONTANTUDTAG"
            r"|\bBANKOMAT\b|\bWYPLATA\b|\bLEVANTAMENTO\b|\bCASH WITHDRAWAL\b"
            r"|\bATM\b|^UTTAK\b|\bUTTAG\b|\bKASEAUTOMAAT|\bNOSTO\b",
            "cash",
        ),
        (
            r"^KARTENZAHLUNG|KARTENZAHLUNG$|^LASTSCHRIFT KARTE|^BEZAHLUNG KARTE"
            r"|^VISA DEBITKARTE|^PAIEMENT (?:PAR )?C(?:ARTE|B)\b|^CARTE \d"
            r"|^BANCONTACT|^PAGAMENTO POS\b|^PAG\. DEL|^POS\b|^POS\d|^VDP-"
            r"|^BETAALPAS|^BEA\b|^DANKORT|^VISA/DANKORT|^VISA (?:DEBIT|KOB|VARE)"
            r"|^KORT(?:KOB|KJOP|KOP|TIOSTO)|^VAREKJOP"
            r"|^ZAKUP|^PLATNOSC KARTA|^TRANSAKCJA KARTA"
            r"|^NAKUP KARTOU|^PLATBA KARTOU|^COMPRAS? (?:C|EM)\b"
            r"|^PURCHASE\b|^CARD (?:PAYMENT|PURCHASE|TRANSACTION)",
            "card",
        ),
        (
            r"^RECIBO\b|\bADEUDO\b|^RENTING\b|\bLASTSCHRIFT\b|^PRLV\b"
            r"|^PRELEVEMENT\b|^DOMICILIATION|\bINCASSO\b|\bADDEBITO (?:SDD|DIRETTO)"
            r"|^BETALINGSSERVICE|^AUTOGIRO|^AVTALEGIRO|^E-LASKU|^DEBITO DIRETO"
            r"|^DIRECT DEBIT|^DD\b|^D/D\b|^POLECENIE ZAPLATY|^INKASO",
            "direct_debit",
        ),
        (STARTS_AS_TRANSFER.pattern, "transfer"),
    )
]

# ── Name ─────────────────────────────────────────────────────────────────────

# Letters that Unicode does not split into a plain one and its accent.
_LETTERS = str.maketrans(
    {
        "ø": "o",
        "Ø": "O",
        "æ": "ae",
        "Æ": "AE",
        "œ": "oe",
        "Œ": "OE",
        "ß": "ss",
        "ẞ": "SS",
        "ł": "l",
        "Ł": "L",
        "đ": "d",
        "Đ": "D",
        "ð": "d",
        "Ð": "D",
        "þ": "th",
        "Þ": "TH",
        "ı": "i",  # noqa: RUF001
        "ħ": "h",
        "’": "'",  # noqa: RUF001
        "`": "'",
        "´": "'",  # noqa: RUF001
    }
)

# What goes before the name. The first match wins, so the longest go first.
_PREFIX = re.compile(
    "^(?:"
    + "|".join(
        (
            # Spain
            r"(?:ANULACION |COMPENSACION |DEVOLUCION )?"
            r"(?:PAGO MOVIL EN|COMPRA INTERNET EN|COMPRA BIZUM|COMPRA EN"
            r"|(?:COMPRA|PAGO) (?:CON )?TARJ(?:ETA)?\.?(?: [\d*X]+)?(?: EN)?"
            r"|COMPRA)\s+",
            r"RECIBO (?:DOMICILIADO )?",
            r"ADEUDO (?:DIRECTO )?(?:SEPA )?",
            r"BIZUM (?:A FAVOR DE |DE )?",
            r"TRANSFERENCIA (?:INMEDIATA |EMITIDA |RECIBIDA )?(?:A FAVOR DE |DE |A )?",
            r"RETIRADA DE EFECTIVO (?:EN )?(?:CAJERO (?:AUTOMATICO )?)?",
            # German
            r"KARTENZAHLUNG(?: GIROCARD)?\s+",
            r"(?:SEPA[- ])?LASTSCHRIFT\s+",
            r"BEZAHLUNG KARTE\s+(?:\S*/\d+\s+)?",
            r"VISA DEBITKARTE\s+",
            # French
            r"PAIEMENT (?:PAR )?(?:CARTE|CB)(?: X?\d{4})?\s+"
            r"(?:DU )?(?:\d{2}[/ ]?\d{2}(?:[/ ]?\d{2,4})?\s+)?(?:A \w+ - )?",
            r"CARTE \d{2}/\d{2}(?:/\d{2,4})?\s+",
            r"CB\s+",
            r"PRLV(?: SEPA)?\s+",
            r"PRELEVEMENT(?: SEPA)?(?: DE)?\s+",
            r"DOMICILIATION\s+",
            # Italian
            r"PAGAMENTO POS\s+(?:\d{2}/\d{2}(?:/\d{2,4})?\s+)?(?:\d{2}[:.]\d{2}\s+)?",
            r"PAG\. DEL .{0,30}?PRESSO:\s*",
            r"ADDEBITO (?:SDD|DIRETTO)(?: CORE)?\s+",
            # Dutch
            r"BETAALPAS\s+",
            r"BEA,?\s+(?:(?:BETAALPAS|APPLE PAY|GOOGLE PAY)\s+)?",
            r"SEPA INCASSO(?: ALGEMEEN DOORLOPEND)?\s+"
            r"(?:INCASSANT: \S+\s+)?(?:NAAM: )?",
            r"BANCONTACT\s+",
            # Danish, Norwegian, Swedish and Finnish
            r"(?:VISA/)?DANKORT(?:-KOB)?\s+",
            r"VISA (?:DEBIT|KOB)\s+",
            r"VISA VARE\s+(?:\d{2}\.\d{2}\s+)?",
            r"KORTKOB\s+",
            r"KORTKJOP\s+(?:\d{2}\.\d{2}\s+)?",
            r"KORTKOP\s+(?:\d{6}\s+)?",
            r"VAREKJOP\s+",
            r"VDP-",
            r"BETALINGSSERVICE\s+",
            r"AUTOGIRO\s+",
            r"AVTALEGIRO\s+",
            r"E-LASKU\s+",
            # Polish and Czech
            r"ZAKUP(?: PRZY UZYCIU KARTY| KARTA)?\s+",
            r"PLATNOSC KARTA\s+(?:\d{2}\.\d{2}\.\d{4}\s+)?",
            r"TRANSAKCJA KARTA(?: \w+)?,\s*",
            r"POLECENIE ZAPLATY\s+",
            r"NAKUP KARTOU\s+",
            r"PLATBA KARTOU\s+",
            r"INKASO\s+",
            # Portuguese
            r"COMPRA \d{4}\s+",
            r"COMPRAS? (?:C\.?DEB|EM|CARTAO)?\s*",
            r"DEBITO DIRETO\s+",
            # English
            r"CARD TRANSACTION OF [\d.,]+ [A-Z]{3} ISSUED BY\s+",
            r"(?:CARD )?PURCHASE\s+(?:AT )?",
            r"CARD PAYMENT(?: TO)?\s+",
            r"DIRECT DEBIT(?: TO)?\s+",
            r"(?:TRANSFER|PAYMENT) (?:TO|FROM)\s+",
            r"DD\s+",
            r"D/D\s+",
            # Several countries
            r"POS\s+\d{3,4}\s+K\d+\s+\d{2}\.\d{2}\.?\s+\d{2}[:.]\d{2}\s+(?:O\s+)?",
            r"POS\d{2}[A-Z]{3}\s+",
            r"POS\s+",
        )
    )
    + ")"
)

# From here to the end there is nothing about the name.
_TAIL = re.compile(
    r",?\s*\bTARJ(?:ETA)?\b[\s.:*]*[\d*]*.*$"
    r"|,?\s*\bCONCEPTO\b.*$"  # See find_reason
    r"|,?\s*N[O°]?\s*\.?\s*RECIBO\b.*$"
    r"|,?\s*REF\.?\s*MANDATO\b.*$"
    r"|,?\s*COMISION\s+\d.*$"
    r"|,\s*ADEUDO\b.*$"
    r"|\s+(?:PASVOLGNR|TRANSACTIE|KENMERK|MACHTIGING|OMSCHRIJVING|IBAN|MANDAT|ICS|RUM"
    r"|CREDITOR ID|END[- ]TO[- ]END|EREF|MREF|CRED|NOTA(?:NR)?|CARTA|KARTA|KARTE)\b.*$"
    r"|\s+KARTENZAHLUNG$|\s+DATO \d.*$|,\s*PAS\d+.*$"
    r"|//.*$|\\.*$"
)

# Whoever takes the payment for the shop, which goes after it.
_GATEWAY = re.compile(
    r"^(?:PAYPAL\s*[_*]+|PAYPAL\s+(?!EUROPE\b|\()|SUMUP\s*\*+|SUMUP\s"
    r"|(?:I?ZETTLE|IZ)\s*[_*]+|I?ZETTLE\s|SQUARE\s*\*+"
    r"|(?:KLARNA|STRIPE|MOLLIE|ADYEN|VIPPS)\s*[*:]+|FLATPAY\s*[*:]*"
    r"|(?:PP|SQ|SP|CCV|NYX|TST|BUT)\s*\*+"
    r"|(?:MOBILEPAY\s*[*:]*\s*){1,2})\s*"
)
_GATEWAY_WORDS: frozenset[str] = frozenset(
    "ADYEN CIE EUROPE FLATPAY IZETTLE KLARNA MOBILEPAY MOLLIE PAYPAL SQUARE STRIPE"
    " SUMUP VIPPS ZETTLE".split()
)
# They do not say who was paid: a town, or a word of many shops.
_VAGUE_KEYS: frozenset[str] = frozenset(
    {"CAMPANA", "CAMPANA CONTRATO", "SAN JUAN", "SERVICIOS"}
)

# What many different shops call themselves. Alone, they name none of them.
_KINDS_OF_SHOP: frozenset[str] = frozenset(
    "ALIMENTACION ASADOR AUTOESCUELA BAGERI BAKERY BAKKERIJ BAR BARBER BARBERIA"
    " BAZAR BISTRO BODEGA BOULANGERIE BRASSERIE CAFE CAFETERIA CARNICERIA CERVECERIA"
    " CHURRERIA CINE CLINICA COIFFEUR DENTAL DENTISTA DROGUERIA ESTANCO FARMACIA"
    " FERRETERIA FLORISTERIA FRISEUR FRISOR FRUTERIA GASOLINERA GIMNASIO GRILL GYM"
    " HELADERIA HOSTAL HOTEL IMBISS JOYERIA KEBAB KIOSCO KIOSK KIOSKO KIOSQUE LIBRERIA"
    " LOTERIA MARKET MERCADO MERCERIA MESON MINIMARKET MUSEO OPTICA PANADERIA PAPELERIA"
    " PARKING PASTELERIA PELUQUERIA PESCADERIA PHARMACIE PHARMACY PIZZA PIZZABAR"
    " PIZZERIA APOTEK APOTHEEK APOTHEKE RESTAURANT RESTAURANTE RISTORANTE SALON SHOP"
    " STORE SUPERMARKET SUPERMARKT SUPERMERCADO SUSHI TABAC TABACOS TABERNA TALLER TAXI"
    " TEATRO TIENDA TRATTORIA VETERINARIA VETERINARIO ZAPATERIA".split()
)

_LEGAL_FORM = re.compile(
    r"\b(?:S\.?\s?A\.?\s?R\.?\s?L|S\.?\s?A\.?\s?U|S\.?\s?L\.?\s?U|S\.?\s?C\.?\s?A"
    r"|S\.?\s?A\.?\s?S|S\.?\s?P\.?\s?A|S\.?\s?R\.?\s?L|S\.\s?A|S\.\s?L|SA|SL"
    r"|GMBH|MBH|AG|KG|OHG|UG|A/S|APS|I/S|B\.?V|N\.?V|LTD|LIMITED|PLC|INC|LLC|OYJ?"
    r"|AB|ASA|SP\.?\s?Z\.?\s?O\.?\s?O|LDA|ET CIE|COOP"
    r"|SOCIEDAD (?:ANONIMA|LIMITADA))\b\.?"
)
_NOISE = re.compile(
    r"\b[A-Z]{2}\d{2}(?:\s?[A-Z0-9]{4}){3,8}\b"  # IBAN
    r"|\b\d{4}\s*[*X]{2,}\s*\d{0,4}\b|\*+\s*\d{3,4}\b"  # Card
    r"|\b\d{1,2}[/.-]\d{1,2}[/.-]\d{2,4}\b|\b\d{1,2}[:.]\d{2}\b"  # Date and time
    r"|\bWWW\.|\bHTTPS?:"
)
_DOMAIN = re.compile(
    r"\b([A-Z0-9-]{2,})\.(?:COM|NET|ORG|ES|DK|DE|FR|IT|NL|BE|SE|NO|FI|PL|PT|EU|IO|CO|UK"
    r"|AT|CH|IE|CZ|GR|APP|AI|SHOP|TV|ME)\b(?:\.UK)?"
)
_PUNCTUATION = re.compile(r"[*_,;:()\[\]|¦\"/#+]+|\.(?=\s|$)|(?<=\s)-(?=\s)")

_WORD = re.compile(r"[^\W\d_]+(?:'[^\W\d_]+)?|\d+[^\W\d_]+|\d+")
# Articles and prepositions, which come and go when a bank cuts the name.
_EMPTY_WORDS: frozenset[str] = frozenset(
    "THE DE LA EL LOS LAS DEL AL EN Y I DER DIE DAS UND LE LES DU DES ET IL LO GLI E DI"
    " DA OG AF I/S AND OF AT VAN HET EEN AS TO FROM".split()
)
_MAX_LENGTH = 100


@dataclass(frozen=True, slots=True)
class Party:
    """Who is on the other side of a movement."""

    type: TransactionType
    name: str
    # What identifies them, to learn. Empty if it could be several.
    key: str
    is_person: bool
    # Something bought from a shop, or a bill.
    is_purchase: bool
    # The name as the bank wrote it, before taking its numbers away.
    source: str


def fold(text: str) -> str:
    """Uppercase and without accents. Keeps other alphabets, like the Greek one."""
    split = unicodedata.normalize("NFKD", text.translate(_LETTERS))
    return "".join(c for c in split if not unicodedata.combining(c)).upper().strip()


def detect_transaction_type(
    description: str, bank_code: str | None = None, mcc: str | None = None
) -> TransactionType:
    """What kind of movement it is: by the code of the bank, or else by its words."""
    text = fold(description)
    code = (bank_code or "").upper()
    is_shop = bool(mcc) and mcc not in MONEY_SENDING_MCC
    if _WALLET.search(text) and not is_shop:
        return "person"
    if code:
        for pattern, tx_type in _TYPE_BY_CODE:
            if pattern.search(code):
                is_cash = tx_type == "card" and mcc in _CASH_MCC
                return "cash" if is_cash else tx_type
    if mcc in _CASH_MCC:
        return "cash"
    if is_shop:
        return "card"
    for pattern, tx_type in _TYPE_BY_SENTENCE:
        if pattern.search(text):
            return tx_type
    return "other"


def clean_name(text: str) -> str:
    """The name in what a bank writes, or "" if there is none."""
    return _clean(find_name(text))


def find_name(text: str, *, with_city: bool = False) -> str:
    """The part of the text with the name, still with its numbers."""
    folded = fold(text)
    name = _PREFIX.sub("", folded, count=1)
    has_prefix = name != folded
    name = _TAIL.sub("", name).strip()
    if has_prefix and not with_city:
        name = name.partition(",")[0]  # The city goes after the comma
    return name


_REASON = re.compile(r"\bCONCEPTO\b[\s.:]*(.*)$")


def find_reason(text: str) -> str:
    """Why somebody sent the money, if the bank writes it apart. Never the names."""
    found = _REASON.search(fold(text))
    return found[1].strip() if found else ""


def _clean(name: str) -> str:
    name = _GATEWAY.sub("", name) or name
    name = _NOISE.sub(" ", _DOMAIN.sub(r"\1", name))
    without_form = _LEGAL_FORM.sub(" ", name)
    if re.search(r"\w{2}", without_form):
        name = without_form
    name = re.sub(r"\s+", " ", _PUNCTUATION.sub(" ", name)).strip(" .-'&")
    return _drop_codes(name)[:_MAX_LENGTH].strip()


def _drop_codes(name: str) -> str:
    """Without shop numbers or references: "LIDL246KBH 0012" is "LIDL KBH"."""
    first, *others = name.split() or [""]
    if re.fullmatch(r"\d{4,}", first) and others:
        first, *others = others
    elif re.fullmatch(r"\d{5,}", first):
        return ""
    first = re.sub(r"^0+\d*-", "", first)
    first = re.sub(r"^([A-Z]{3,})\d{2,}(?:[A-Z]\d+)?(?=[A-Z]|$)", r"\1 ", first).strip()
    kept = [
        word
        for word in others
        if not re.fullmatch(r"\d{5,}|0\d+", word)
        and not (
            len(word) >= 6
            and len(re.findall(r"\d", word)) >= 2
            and re.search(r"[A-Z]", word)
        )
    ]
    return " ".join([first, *kept]).strip()


def words_of(name: str) -> list[str]:
    """The words of a clean name that mean something, without repeating them."""
    words = _WORD.findall(name)
    useful = [
        word
        for word in words
        if word not in _EMPTY_WORDS and not word.isdigit() and len(word) > 1
    ]
    return list(dict.fromkeys(useful))


def merchant_key(name: str) -> str:
    """What identifies a clean name: all its words that mean something.

    It has no shop numbers, so that a merchant keeps its key in another branch.
    """
    words = words_of(name)
    if not words:
        words = [word for word in _WORD.findall(name) if len(word) > 1]
    return " ".join(words)[:_MAX_LENGTH].strip()


def is_specific(key: str) -> bool:
    """Whether a merchant key always means the same merchant.

    "FARMACIA" does not: every town has another one.
    """
    words = key.split()
    return (
        key not in _VAGUE_KEYS
        and any(len(word) > 2 for word in words)
        and not _GATEWAY_WORDS.issuperset(words)
        and not _KINDS_OF_SHOP.issuperset(words)
    )


def names_only_a_gateway(name: str) -> bool:
    """Whether a clean name says who took the payment, but not for which shop."""
    words = words_of(name)
    return bool(words) and _GATEWAY_WORDS.issuperset(words)


def names_a_business(text: str) -> bool:
    """Whether a name has a legal form, or says what kind of shop it is."""
    return _LEGAL_FORM.search(text) is not None or not _KINDS_OF_SHOP.isdisjoint(
        words_of(text)
    )


def is_paid_through_a_gateway(text: str) -> bool:
    return _GATEWAY.match(text) is not None


def read_party(
    *,
    description: str = "",
    creditor: str = "",
    debtor: str = "",
    bank_code: str | None = None,
    mcc: str | None = None,
    is_income: bool = False,
) -> Party:
    """Who paid, or was paid, in a movement. It is never the holder of the account."""
    tx_type = detect_transaction_type(description, bank_code, mcc)
    if tx_type == "cash" or (is_income and tx_type in ("card", "refund")):
        # Banks do not agree on which side they put the shop that returns the money.
        text = description
    else:
        text = (debtor if is_income else creditor) or description
    source = find_name(text)
    name = _clean(source)
    key = merchant_key(name)
    is_company = _LEGAL_FORM.search(_TAIL.sub("", fold(text))) is not None
    return Party(
        type=tx_type,
        name=name,
        key=key if is_specific(key) else "",
        is_person=tx_type in ("person", "transfer") and not is_company,
        is_purchase=not is_income and tx_type in ("card", "direct_debit"),
        source=source,
    )
