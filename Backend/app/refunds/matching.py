"""Rules that find which charge a refund gives back.

Taking a real income off the expenses is worse than missing a refund. An equal amount
proves nothing on its own: the bank has to call it a refund in some way, and in doubt
the movement stays an income.
"""

import re
import uuid
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Literal

from app.categories.merchant_name import (
    STARTS_AS_TRANSFER,
    TransactionType,
    clean_name,
    detect_transaction_type,
    fold,
    is_specific,
    merchant_key,
)

# What was given back: a bill, a fee, a purchase, or a charge that the bank pays itself.
Kind = Literal["bill", "fee", "purchase", "bonus"]
CategoryKind = Literal["none", "refunds", "expense", "other_income"]
# With another one, the user has already said where the money counts. Wallo never gives
# the category of an expense to what comes in.
OPEN: frozenset[CategoryKind] = frozenset({"none", "refunds"})
Status = Literal["returned", "refund"]

# Why an income that could be a refund has no charge, or is not a refund.
Reason = Literal[
    "not_booked",
    "type",  # It is a transfer, a salary, cash…
    "word",  # It says that it is a salary, a tax, an interest…
    "category",  # The one of an expense or of another income
    "no_signal",  # Only its category says that it is a refund
    "no_charge",
    "too_old",  # There is a charge, but from long before
    "other_type",  # There is a charge, but not of the kind that is given back like this
    "doubtful",  # Several charges, of different categories or of none
]

# A bill can be sent back within eight weeks.
MAX_DAYS: dict[Kind, int] = {"bill": 60, "fee": 31, "purchase": 31, "bonus": 3}

_NEVER_A_REFUND: frozenset[TransactionType] = frozenset(
    {"transfer", "person", "payroll", "interest", "cash", "top_up"}
)
_NEVER_A_PURCHASE: frozenset[TransactionType] = frozenset(
    {"cash", "person", "transfer"}
)
_OTHER_INCOME = re.compile(
    r"\b(?:NOMINA|SALARIO|SALARY|SALARIES|PAYROLL|WAGE|FINIQUITO|INTERES(?:ES)?"
    r"|INTEREST|RENTER?|IRPF|AEAT|HACIENDA|TRIBUTARIA|SKAT|DIVIDENDO?)S?\b"
)

_RETURNED_CODE = re.compile(r"UPDD|PRDD")
_REFUND_CODE = re.compile(r"^(?:CARD|CHARGE)_REFUND")
_RETURNED_BILL = re.compile(r"^(?:DEVOLUCION|ANULACION) (?:DEL? )?(?:RECIBO|ADEUDO)\b")
_REFUND = re.compile(
    r"\b(?:DEVOLUCION|REEMBOLSO|RETROCESION|ANULACION|REFUND|REVERSAL)\b"
)
_BONUS = re.compile(r"\b(?:BONIFICACION|LIQUIDACION)\b")
# What only a refund says, so it is one although its charge is not found.
_SURELY_A_REFUND = re.compile(
    r"^(?:DEVOLUCION|ANULACION|REEMBOLSO) (?:DEL? )?"
    r"(?:(?:COMPRA|RECIBO|ADEUDO|PAGO MOVIL)\b|PAGO CON TARJ)"
)
# They go before the name of the shop, which the charge has without them.
_REFUND_WORDS = re.compile(
    rf"(?:{_REFUND.pattern}|{_BONUS.pattern})(?:\W+DEL?\b)?[\W_]*"
)
# And before what was sent, with as many small words as the bank likes.
_STARTS_AS_REFUND = re.compile(
    rf"^(?:{_REFUND.pattern}|\b(?:DEL?|LA|EL|LAS|LOS|UNA?|SU|OF|THE|FOR|A)\b|\s)+"
)
_SIGNS = re.compile(r"[\W_]+")


@dataclass(frozen=True, slots=True, eq=False)  # Compared by identity, which is faster
class Movement:
    """A movement that counts, with what is needed to recognise a refund."""

    id: uuid.UUID
    account_id: uuid.UUID
    amount: Decimal  # Negative when the money goes out
    currency: str
    booked_on: date
    valued_on: date | None
    description: str | None
    creditor: str | None
    debtor: str | None
    code: str | None  # Kind of operation, as the bank calls it
    mcc: str | None
    status: str
    category_id: uuid.UUID | None = None
    category_kind: CategoryKind = "none"
    is_investment: bool = False

    @property
    def is_open(self) -> bool:
        """Whether its category leaves Wallo decide if it is a refund."""
        return self.category_kind in OPEN

    @property
    def is_booked(self) -> bool:
        return self.status.strip().upper() == "BOOK"

    @property
    def type(self) -> TransactionType:
        return _type_of(self.description or "", self.code, self.mcc)

    @property
    def text(self) -> str:
        return _words(self.description)


@dataclass(frozen=True, slots=True)
class Result:
    """What is known of an income that may be a refund.

    Without a status it stays an income, and the reason says why. A refund without a
    charge also has a reason.
    """

    refund: Movement
    kind: Kind | None
    charge: Movement | None = None
    status: Status | None = None
    reason: Reason | None = None


def find_refunds(movements: Iterable[Movement]) -> list[Result]:
    """Find the charge of each refund. The order of ``movements`` does not matter.

    Those that have nothing to do with a refund are not in the result.
    """
    charges: dict[tuple[uuid.UUID, str, Decimal], list[Movement]] = defaultdict(list)
    results = []
    refunds: list[tuple[Movement, Kind]] = []
    for movement in sorted(movements, key=lambda m: (m.booked_on, m.id)):
        if movement.amount < 0:
            if movement.is_booked:
                key = movement.account_id, movement.currency, -movement.amount
                charges[key].append(movement)
        elif movement.amount > 0:
            kind, reason = _read(movement)
            if reason:
                results.append(Result(movement, kind, reason=reason))
            elif kind:
                refunds.append((movement, kind))

    # What the user put somewhere never takes the charge of another one.
    refunds.sort(key=lambda each: not each[0].is_open)
    for refund, kind in refunds:
        equal = charges[refund.account_id, refund.currency, refund.amount]
        charge, reason = _choose(refund, kind, equal)
        status: Status | None = None
        if charge:
            equal.remove(charge)  # It is given back only once
            status = "returned" if kind == "bill" else "refund"
        elif not refund.is_open:
            reason = "category"
        elif _is_surely_a_refund(refund):
            status = "refund"
        results.append(Result(refund, kind, charge, status, reason))
    return results


# ── What the bank writes ──────────────────────────────────────────────────────


def _words(text: str | None) -> str:
    """Without signs, so that "DEVOLUCION: BIZUM" is read as "DEVOLUCION BIZUM"."""
    return _SIGNS.sub(" ", fold(text or "")).strip()


def _type_of(text: str, code: str | None, mcc: str | None) -> TransactionType:
    """The type, but a transfer about a bill is not a bill if only the text says so."""
    found = detect_transaction_type(text, code, mcc)
    if (
        found == "direct_debit"
        and STARTS_AS_TRANSFER.search(fold(text))
        and detect_transaction_type("", code, mcc) != "direct_debit"
    ):
        return "transfer"
    return found


# ── The refund ────────────────────────────────────────────────────────────────


def _read(movement: Movement) -> tuple[Kind | None, Reason | None]:
    """What it gives back, and why it is not a refund if something says so."""
    kind = _kind(movement)
    if kind is None:
        by_category = movement.category_kind in ("refunds", "expense")
        return None, "no_signal" if by_category else None
    texts = map(_words, (movement.description, movement.creditor, movement.debtor))
    if not movement.is_booked:
        return kind, "not_booked"
    if movement.type in _NEVER_A_REFUND or _is_sent_money(movement):
        return kind, "type"
    if any(_OTHER_INCOME.search(text) for text in texts):
        return kind, "word"
    # A bill that was sent back and its money never count, whatever their categories.
    return kind, None if movement.is_open or kind == "bill" else "category"


def is_bonus(description: str | None, code: str | None, mcc: str | None) -> bool:
    """Whether the bank describes the movement as a bonus, not a refund."""
    return _kind_from_text(description, code, mcc) == "bonus"


def _kind(movement: Movement) -> Kind | None:
    """By what the bank writes. Not by the name of the other party, nor by the category.

    Wallo also puts taxes and interests among the refunds.
    """
    return _kind_from_text(movement.description, movement.code, movement.mcc)


def _kind_from_text(
    description: str | None, code: str | None, mcc: str | None
) -> Kind | None:
    text = _words(description)
    tx_type = _type_of(description or "", code, mcc)
    norm_code = (code or "").strip().upper()
    if (
        tx_type == "direct_debit"
        or _RETURNED_CODE.search(norm_code)
        or _RETURNED_BILL.search(text)
    ):
        return "bill"
    if tx_type == "fee":
        return "fee"
    if tx_type == "refund" or _REFUND.search(text):
        return "purchase"
    return "bonus" if _BONUS.search(text) else None


def _is_sent_money(movement: Movement) -> bool:
    """Whether the text says that a Bizum or a transfer is what comes back.

    Its type does not tell when the word of the refund goes first. The money of a friend
    is never taken off the expenses.
    """
    if _is_surely_a_refund(movement):
        return False
    text = _STARTS_AS_REFUND.sub("", movement.text)
    return _type_of(text, movement.code, movement.mcc) in ("person", "transfer")


def _is_surely_a_refund(movement: Movement) -> bool:
    code = _code(movement)
    return bool(
        _REFUND_CODE.search(code)
        or _RETURNED_CODE.search(code)
        or _SURELY_A_REFUND.search(movement.text)
    )


def _code(movement: Movement) -> str:
    return (movement.code or "").strip().upper()


# ── The charge ────────────────────────────────────────────────────────────────


def _choose(
    refund: Movement, kind: Kind, equal: Iterable[Movement]
) -> tuple[Movement | None, Reason | None]:
    """The charge that it gives back, among those of the same account and amount."""
    options: list[tuple[int, uuid.UUID, Movement]] = []
    reason: Reason = "no_charge"
    for charge in equal:
        if charge.is_investment and kind != "bill":
            continue
        days = _days_before(charge, refund)
        if days is None:
            continue
        if days > MAX_DAYS[kind]:
            reason = "too_old" if reason == "no_charge" else reason
        elif not _can_give_back(kind, charge.type):
            reason = "other_type"
        else:
            options.append((days, charge.id, charge))
    if not options:
        return None, reason

    if len(options) > 1:
        alike = [option for option in options if _is_same_shop(refund, option[-1])]
        options = alike or options
    if len(options) > 1:
        categories = {charge.category_id for *_, charge in options}
        if len(categories) > 1 or None in categories:
            return None, "doubtful"
    # The last one, and the lowest identifier of those of that day.
    return min(options, key=lambda option: option[:2])[-1], None


def _days_before(charge: Movement, refund: Movement) -> int | None:
    """From the charge to the refund, or None if it came later.

    Some banks book a charge days after its value date.
    """
    days = (
        (refund.booked_on - day).days
        for day in (charge.booked_on, charge.valued_on)
        if day is not None and day <= refund.booked_on
    )
    return min(days, default=None)


def _can_give_back(kind: Kind, charge_type: TransactionType) -> bool:
    if kind == "bill":
        return charge_type == "direct_debit"
    if kind == "fee":
        return charge_type == "fee"
    return charge_type not in _NEVER_A_PURCHASE


def _is_same_shop(refund: Movement, charge: Movement) -> bool:
    if refund.text and refund.text == charge.text:
        return True
    # Banks do not agree on which side they put the shop that returns the money.
    shops = _shops(refund.description, refund.creditor, refund.debtor)
    return not shops.isdisjoint(_shops(charge.description, charge.creditor))


def _shops(*texts: str | None) -> set[str]:
    """What identifies each name, without the words that say that it is a refund."""
    names = (_REFUND_WORDS.sub(" ", fold(text)).strip() for text in texts if text)
    return {key for name in names if is_specific(key := merchant_key(clean_name(name)))}
