"""European & multi-bank counterparty normalization and refund/reversal netting.

Pure Python, no database dependencies, decoupled from categories/text_cleaner.py
so learned merchant_mappings are never mutated.
"""

from __future__ import annotations

import re
import unicodedata
from collections import defaultdict
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Literal

Direction = Literal["DBIT", "CRDT"]


@dataclass(frozen=True)
class Txn:
    """Normalized view of a bank transaction for recurring detection."""

    id: str
    account_id: str
    bank_name: str
    connection_status: str  # active | expired | disconnected
    date: date
    value_date: date | None
    amount: Decimal  # signed: negative DBIT, positive CRDT
    currency: str
    direction: Direction
    status: str  # BOOK | PDNG | CNCL | RJCT | HOLD | SCHD
    description: str | None = None
    creditor_name: str | None = None
    debtor_name: str | None = None
    bank_transaction_code: str | None = None
    merchant_category_code: str | None = None
    category_name: str | None = None
    category_id: str | None = None
    is_active_transfer: bool = False
    original_amount: Decimal | None = None
    original_currency: str | None = None


# ── European character transliteration BEFORE ASCII folding ──────────────────
# Prevents Danish/Norwegian/German/Polish letters from vanishing (ø -> oe, not "").
_EURO_TRANSLIT = str.maketrans(
    {
        "ø": "oe",
        "Ø": "OE",
        "æ": "ae",
        "Æ": "AE",
        "å": "aa",
        "Å": "AA",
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
        "œ": "oe",
        "Œ": "OE",
    }
)

_PREFIX_PATTERNS: list[str] = [
    r"^ANULACION\s+PAGO\s+MOVIL\s+EN\s+",
    r"^PAGO\s+MOVIL\s+EN\s+",
    r"^COMPRA\s+INTERNET\s+EN\s+",
    r"^COMPRA\s+BIZUM\s+",
    r"^COMPRA\s+EN\s+",
    r"^COMPRA\s+(?:CON\s+)?TARJ(?:ETA)?\.?\s*",
    r"^COMPRA\s+",
    r"^BIZUM\s+A\s+FAVOR\s+DE\s+",
    r"^BIZUM\s+DE\s+",
    r"^BIZUM\s+",
    r"^TRANSFERENCIA\s+INMEDIATA\s+A\s+FAVOR\s+DE\s+",
    r"^TRANSFERENCIA\s+INMEDIATA\s+DE\s+",
    r"^TRANSFERENCIA\s+A\s+FAVOR\s+DE\s+",
    r"^TRANSFERENCIA\s+(?:DE|A|EMITIDA|RECIBIDA)\s+",
    r"^TRANSFERENCIA\s+",
    r"^RECIBO\s+(?:DOMICILIADO\s+)?",
    r"^ADEUDO\s+(?:DIRECTO\s+)?(?:SEPA\s+)?",
    r"^RETIRADA\s+DE\s+EFECTIVO\s+(?:EN\s+)?(?:CAJERO\s+(?:AUTOMATICO\s+)?)?",
    r"^LIQUIDACION\s+(?:POR\s+)?",
    r"^PAGO\s+(?:EN\s+)?COMERCIO\s+",
    r"^PAGO\s+(?:CON\s+)?TARJ(?:ETA)?\s+",
    r"^TRANSFER\s+OF\s+SALARY\b.*?\bFROM\s*:?\s*",
    r"^WE\s+HAVE\s+RECEIVED\s+THE\s+FOLLOWING\s+PAYMENT\s+FROM\s*:?\s*",
    r"^TO\s+",
    r"^FROM\s+",
]

_TRAILING_CUT_PATTERNS: list[str] = [
    r",\s*TARJ(?:ETA)?[\s.,:*].*$",
    r",\s*TARJ\.?\s*$",
    r",\s*[\w\s]{2,30}(?:\s+ES|ES)\s*,.*$",
    r",\s*[\w\s]{2,30}(?:\s+ES|ES)\s*$",
    r",?\s*COMISION\s+[\d.,]+.*$",
    r",?\s*N[O\s]?\s*RECIBO\s+\S+.*$",
    r",?\s*REF\.?\s*MANDATO\s+.*$",
    r",?\s*ADEUDO\s+CUOTA\s+DEL\s+CONTRATO.*$",
    r",?\s*CONCEPTO[:\s].*$",
    r",\s+[A-Z][A-Z\s]{2,}\s*$",
    r"\s*-?CRDT-?[\d.].*$",
    r"\bEL\s+\d{2}/\d{2}/\d{4}.*$",
    r"\bPAN\s*:.*$",
]

_NOISE_PATTERNS: list[str] = [
    r"\b\d{4}\s*\*{4,}\s*\d{4}\b",
    r"\b\d{2}[/-]\d{2}[/-]\d{2,4}\b",
    r"\b\d{2}\.\d{2}\.\d{2,4}\b",
    r"\bREF[\s.:]*\w+\b",
    r"\b[A-Z]{2}\d{2}\s?\d{4}\s?\d{4}\s?\d{4}\s?\d{4}\s?\d{4}\b",
    r"\bES\d{18,22}\b",
    r"\bCOM\.\s*\d+[.,]\d+\b",
    r"\b\d{5,}\b",
    r"\b(?:S\.?A\.?R\.?L\.?|ET\s+CIE|S\.?A\.?U?\.?|S\.?L\.?U?\.?|"
    r"S\.?C\.?A?\.?|A/S|APS|GMBH|LTD|LIMITED|INC|LLC|B\.V\.|AB|COOP\.?)\b",
]

_SKIP_WORDS: frozenset[str] = frozenset(
    {
        "EN",
        "DE",
        "LA",
        "EL",
        "LOS",
        "LAS",
        "DEL",
        "AL",
        "UN",
        "UNA",
        "A",
        "Y",
        "O",
        "THE",
        "OF",
        "FOR",
        "AND",
        "POR",
        "WWW",
        "COM",
        "DK",
        "ES",
        "EU",
        "NET",
        "ORG",
        "BILL",
        "SUBSCR",
        "SUBSCRIPTION",
        "SUB",
        "PAYMENT",
        "PAY",
    }
)

# Payment gateways / multi-service aggregators where multiple independent
# subscriptions or one-offs coexist under the same merchant key.
GATEWAY_KEYS: frozenset[str] = frozenset(
    {
        "PAYPAL",
        "PAYPAL EUROPE",
        "APPLE",
        "APPLE BILL",
        "GOOGLE",
        "GOOGLE ONE",
        "GOOGLE PLAY",
        "AMAZON",
        "AMAZON PRIME",
        "STRIPE",
        "SUMUP",
        "KLARNA",
        "MOBILEPAY",
        "BIZUM",
    }
)

# Lightweight brand canonicalization (~20 high-impact rules for known cross-bank
# descriptor renames & multi-descriptor SaaS).
_BRAND_ALIASES: list[tuple[re.Pattern[str], str, str]] = [
    (
        re.compile(r"\b(?:ANTHROPIC|CLAUDE(?:\s+AI)?)\b"),
        "ANTHROPIC CLAUDE",
        "Anthropic Claude",
    ),
    (re.compile(r"\b(?:OPENAI|CHATGPT)\b"), "OPENAI CHATGPT", "OpenAI ChatGPT"),
    (re.compile(r"\bGOOGLE\s+ONE\b"), "GOOGLE ONE", "Google One"),
    (
        re.compile(r"\bAPPLE\s+(?:COM|BILL|ICLOUD|MUSIC|SERVICES)\b"),
        "APPLE",
        "Apple",
    ),
    (re.compile(r"\bAMAZON\s+PRIME\b"), "AMAZON PRIME", "Amazon Prime"),
    (re.compile(r"\bAMZN\s+MKTP\b|\bAMAZON\b"), "AMAZON", "Amazon"),
    (re.compile(r"\bPAYPAL\s+EUROPE\b"), "PAYPAL EUROPE", "PayPal Europe"),
    (re.compile(r"\bNETFLIX\b"), "NETFLIX", "Netflix"),
    (re.compile(r"\bSPOTIFY\b"), "SPOTIFY", "Spotify"),
    (re.compile(r"\bDISNEY\s*PLUS\b|\bDISNEYPLUS\b"), "DISNEY PLUS", "Disney+"),
    (re.compile(r"\bGITHUB\b"), "GITHUB", "GitHub"),
    (re.compile(r"\bADOBE\b"), "ADOBE", "Adobe"),
    (re.compile(r"\bMICROSOFT\b|\bMSFT\b"), "MICROSOFT", "Microsoft"),
    (re.compile(r"\bIBERDROLA\b"), "IBERDROLA", "Iberdrola"),
    (re.compile(r"\bENDESA\b"), "ENDESA", "Endesa"),
    (re.compile(r"\bNATURGY\b"), "NATURGY", "Naturgy"),
    (re.compile(r"\bVODAFONE\b"), "VODAFONE", "Vodafone"),
    (re.compile(r"\bMOVISTAR\b|\bTELEFONICA\b"), "MOVISTAR", "Movistar"),
    (re.compile(r"\bDIGI\s+SPAIN\b|\bDIGI\s+MOBIL\b"), "DIGI", "Digi"),
    (re.compile(r"\bLEBARA\b"), "LEBARA", "Lebara"),
    (
        re.compile(r"\bBONIFICACION\s+(?:DE\s+)?CAMPANA\b"),
        "BONIFICACION CAMPANA",
        "Bonificación Campaña",
    ),
    (re.compile(r"\bRENTING\s+TEC\b"), "RENTING TEC", "Renting Tec"),
]


def normalize_european_text(text: str) -> str:
    """Transliterate Nordic/European letters, strip accents, uppercase ASCII."""
    trans = text.translate(_EURO_TRANSLIT)
    nfkd = unicodedata.normalize("NFKD", trans)
    return nfkd.encode("ASCII", "ignore").decode("ASCII").upper().strip()


def clean_description_v2(raw_text: str) -> str:
    """Improved multi-bank, multi-language description cleaner."""
    text = normalize_european_text(raw_text)
    for pat in _PREFIX_PATTERNS:
        new_text = re.sub(pat, "", text, count=1)
        if new_text != text:
            text = new_text.strip()
            break
    for pat in _TRAILING_CUT_PATTERNS:
        text = re.sub(pat, "", text).strip()
    for pat in _NOISE_PATTERNS:
        text = re.sub(pat, " ", text)
    # Normalize punctuation (keeps * / _ separated so Google*google*one splits cleanly)
    text = re.sub(r"[*/#\-_.,;:()\[\]]+", " ", text)
    tokens = text.split()
    cleaned_tokens: list[str] = []
    for tok in tokens:
        # Skip mixed alphanumeric reference tokens (>= 6 chars with letters & digits)
        if (
            len(tok) >= 6
            and any(c.isdigit() for c in tok)
            and any(c.isalpha() for c in tok)
        ):
            continue
        # Skip trailing short code like "14M" after brand tokens
        if cleaned_tokens and re.fullmatch(r"\d+[A-Z]{1,2}", tok):
            continue
        # Collapse consecutive duplicate tokens (e.g., "GOOGLE GOOGLE ONE")
        if cleaned_tokens and cleaned_tokens[-1] == tok:
            continue
        cleaned_tokens.append(tok)
    return " ".join(cleaned_tokens).strip()


def extract_counterparty(txn: Txn, use_brand_aliases: bool = True) -> tuple[str, str]:
    """Extract canonical (merchant_key, display_name) handling both DBIT and CRDT.

    - Uses creditor_name for DBIT and debtor_name for CRDT when available.
    - Handles POS / aggregator prefixes ('SumUp *Cafe', 'PayPal *Kiosken') so
      sub-merchants stay distinct, while pure 'PayPal Europe' direct debits
      stay grouped cleanly.
    - Preserves Nordic/European characters via transliteration.
    """
    primary = (
        (txn.creditor_name or "").strip()
        if txn.direction == "DBIT"
        else (txn.debtor_name or "").strip()
    )
    desc = (txn.description or "").strip()
    raw = primary or desc
    if not raw:
        return "", ""

    cleaned = clean_description_v2(raw)
    if not cleaned and desc and primary:
        cleaned = clean_description_v2(desc)
    if not cleaned:
        return "", ""

    # Strip POS / aggregator prefix when a distinct sub-merchant follows
    pos_match = re.match(
        r"^(?:SUMUP|IZETTLE|ZETTLE|SQ|SQUARE|CRV|CURVE|SP)\s+(.+)$", cleaned
    )
    if pos_match and len(pos_match.group(1).strip()) >= 3:
        cleaned = pos_match.group(1).strip()
    elif cleaned.startswith("PAYPAL ") and not cleaned.startswith("PAYPAL EUROPE"):
        sub = cleaned[len("PAYPAL ") :].strip()
        if len(sub) >= 3:
            cleaned = sub

    # Check brand aliases when enabled AND not a P2P transfer
    if use_brand_aliases:
        is_p2p_transfer = (
            (txn.bank_transaction_code or "").upper() == "TRANSFER"
            and bool(primary)
            and not re.search(
                r"\b(?:KOLLEGI|BOLIG|S\.?L\.?|S\.?A\.?|A/S|APS|LTD|INC)\b", cleaned
            )
        )
        if not is_p2p_transfer:
            for pat, alias_key, alias_display in _BRAND_ALIASES:
                if pat.search(cleaned):
                    return alias_key, alias_display

    words = cleaned.split()
    sig = [
        w for w in words if (len(w) >= 2 and w not in _SKIP_WORDS and not w.isdigit())
    ]
    if not sig:
        sig = [w for w in words if len(w) >= 2]
    key_words = sig[:2] if len(sig) >= 2 else sig[:1]
    key = " ".join(key_words)[:120]

    display = (
        primary.strip()[:200]
        if primary and len(primary.strip()) <= 60
        else cleaned.title()[:200]
    )
    return key, display


def normalize_merchant_query(raw_text: str) -> str:
    """Normalize a user-entered merchant name/pattern to a canonical key."""
    cleaned = clean_description_v2(raw_text)
    if not cleaned:
        return ""
    for pat, alias_key, _ in _BRAND_ALIASES:
        if pat.search(cleaned):
            return alias_key[:120]
    words = cleaned.split()
    sig = [
        w for w in words if (len(w) >= 2 and w not in _SKIP_WORDS and not w.isdigit())
    ]
    if not sig:
        sig = [w for w in words if len(w) >= 2]
    key_words = sig[:2] if len(sig) >= 2 else sig[:1]
    return " ".join(key_words)[:120]


def is_gateway_key(merchant_key: str) -> bool:
    if merchant_key in GATEWAY_KEYS:
        return True
    first = merchant_key.split()[0] if merchant_key else ""
    return (
        first in {"PAYPAL", "APPLE", "AMAZON", "STRIPE", "KLARNA"}
        and len(merchant_key.split()) <= 2
    )


_REFUND_WORDS = ("REFUND", "DEVOLUC", "ANULAC", "REVERSAL", "TERMINATION")
_REFUND_CODES = ("REFUND", "UPDD", "PRDD", "IDDT-PMDD")
_REBATE_WORDS = ("BONIFICACION", "CASHBACK", "CAMPANA", "REBATE")
# What a refund says without saying whose it is.
_NAMELESS_WORDS = frozenset(
    {
        "ABONO",
        "ADEUDO",
        "BANCO",
        "BANK",
        "CARD",
        "CHARGE",
        "COMPRA",
        "CUENTA",
        "DEBIT",
        "DEBITO",
        "DEL",
        "DIRECT",
        "DIRECTO",
        "DOMICILIADO",
        "FOR",
        "FROM",
        "IMPORTE",
        "INTERNET",
        "MOVIL",
        "ORDER",
        "PAGO",
        "PAYMENT",
        "POR",
        "PURCHASE",
        "RECIBO",
        "REEMBOLSO",
        "REFUNDED",
        "RETROCESION",
        "RETURN",
        "RETURNED",
        "SEPA",
        "TARJ",
        "TARJETA",
        "THE",
        "TRANSACTION",
        "TRANSFER",
        "TRANSFERENCIA",
    }
)


def _refund_words(credit: Txn) -> set[str]:
    """Words of a refund that may name who gives the money back."""
    text = f"{credit.debtor_name or ''} {credit.description or ''}"
    return {
        word
        for word in clean_description_v2(text).split()
        if len(word) > 2
        and not word.isdigit()
        and word not in _NAMELESS_WORDS
        and not word.startswith(_REFUND_WORDS)
    }


def _refunded_charge(
    credit: Txn, debits: list[Txn], *, use_brand_aliases: bool, max_days: int
) -> Txn | None:
    """The charge of the same amount that ``credit`` gives back, if there is one."""
    text = normalize_european_text(credit.description or "")
    if any(word in text for word in _REBATE_WORDS):
        return None
    code = (credit.bank_transaction_code or "").upper()
    explicit = any(c in code for c in _REFUND_CODES) or any(
        word in text for word in _REFUND_WORDS
    )
    window = 31 if explicit else max_days
    candidates = [
        (d, extract_counterparty(d, use_brand_aliases=use_brand_aliases)[0])
        for d in debits
        if 0 <= (credit.date - d.date).days <= window
    ]
    if not candidates:
        return None

    payer, _ = extract_counterparty(credit, use_brand_aliases=use_brand_aliases)
    words = _refund_words(credit) if explicit else set()

    def same_party(key: str) -> bool:
        if not key:
            return False
        named = bool(payer) and key.split()[0] == payer.split()[0]
        return named or set(key.split()) <= words

    refunded = [d for d, key in candidates if same_party(key)]
    if not refunded and explicit and not words:
        # It does not say whose it is: only if it cannot be of anybody else.
        if len({key for _, key in candidates}) == 1:
            refunded = [d for d, _ in candidates]
    return max(refunded, key=lambda d: d.date, default=None)


def net_refunds_and_reversals(
    txns: list[Txn],
    use_brand_aliases: bool = True,
    max_days: int = 10,
) -> tuple[list[Txn], set[str]]:
    """Identify and exclude paired charge + full refund/reversal pairs.

    A refund gives back the last charge of whoever it names, and never the one of
    another merchant that happens to cost the same. Protects recurring
    rebates/cashbacks (BONIFICACION, CASHBACK, CAMPANA, REBATE).
    Returns (remaining_txns, excluded_txn_ids).
    """
    by_bucket: dict[tuple[str, str, Decimal], list[Txn]] = defaultdict(list)
    for t in txns:
        amt = abs(t.amount)
        if amt == 0:
            continue
        by_bucket[(t.account_id, t.currency, amt)].append(t)

    excluded: set[str] = set()
    for bucket in by_bucket.values():
        debits = [t for t in bucket if t.direction == "DBIT"]
        credits = [t for t in bucket if t.direction == "CRDT"]
        for credit in sorted(credits, key=lambda t: t.date):
            charge = _refunded_charge(
                credit,
                [d for d in debits if d.id not in excluded],
                use_brand_aliases=use_brand_aliases,
                max_days=max_days,
            )
            if charge is not None:
                excluded.update((charge.id, credit.id))

    remaining = [t for t in txns if t.id not in excluded]
    return remaining, excluded
