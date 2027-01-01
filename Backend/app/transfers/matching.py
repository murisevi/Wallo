"""Rules that recognise money moved between accounts of the same user.

Hiding a real expense is worse than missing a transfer. An equal amount on close days
proves nothing on its own, so without a proof the two movements keep counting.
"""

import re
import unicodedata
import uuid
from collections import Counter, defaultdict, deque
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Literal

Reason = Literal["reference", "own_name", "card", "product"]
Product = Literal["savings_account", "money_market_fund"]

# Banks book each half on its own day: this covers weekends and holidays.
MAX_DAYS = 5

# Relatives share surnames, so the name must be complete to tell who it is.
_MIN_NAME_WORDS = 3
_MIN_REFERENCE_LENGTH = 10

# Where the banks that do not give the name apart write it. Anywhere else, a name may
# be the one of the holder: a bill includes who pays it.
_RECIPIENT = re.compile(
    r"(?:BIZUM|TRANSFERENCIA)(?: INMEDIATA)? (?:A FAVOR DE|A) (?P<name>.+)"
)
_SENDER = re.compile(r"(?:BIZUM|TRANSFERENCIA)(?: INMEDIATA)? DE (?P<name>.+)")
# There is someone on the other side of the texts that begin like this.
_WITH_SOMEONE = {"ADEUDO", "BIZUM", "COMPRA", "PAGO", "RECIBO", "TRANSFERENCIA"}

# A card that tops up Revolut, and the same movement seen from there.
_CARD_PAYMENT = re.compile(r"\bREVOLUT\*\*\d{4}(?!\d)")
_TOP_UP = re.compile(r"\bTOP.?UP BY \*(\d{4})(?!\d)")
_TOP_UP_CODE = "TOPUP"
# Paying a friend through a link looks like topping up: once may be a coincidence.
_MIN_CARD_USES = 2

# What Revolut writes when the money goes to its savings or comes back. Exactly this:
# someone else may be called something similar.
_PRODUCT_CODE = "TRANSFER"
_PRODUCTS: dict[str, Product] = {
    "CUENTA REMUNERADA": "savings_account",
    "FONDOS MONETARIOS FLEXIBLES": "money_market_fund",
}


@dataclass(frozen=True, slots=True, eq=False)  # Compared by identity, which is faster
class Movement:
    """A booked movement, with what is needed to recognise its other half."""

    id: uuid.UUID
    account_id: uuid.UUID
    bank: str
    holder: str | None  # Name of the account
    amount: Decimal  # Negative when the money goes out
    currency: str
    date: date
    value_date: date | None
    description: str | None
    counterparty: str | None  # Only if the bank gives it apart from the text
    code: str | None  # Kind of operation, as the bank calls it
    other_counterparty: str | None = None  # The opposite party field, if any


@dataclass(frozen=True, slots=True)
class Pair:
    """Both halves of a transfer, or the only one that is in Wallo."""

    outflow: Movement | None
    inflow: Movement | None
    reason: Reason


# The last digits of a card, and the account that it may take the money from.
CardUse = tuple[str, uuid.UUID]


def find_pairs(
    movements: Iterable[Movement],
    known_uses: Mapping[CardUse, int] | None = None,
    rejected_uses: Mapping[CardUse, int] | None = None,
) -> list[Pair]:
    """Pair the halves of each transfer. The order of ``movements`` does not matter.

    ``known_uses`` is how many times other active transfers, which are not among the
    movements, show that a card is of an account. ``rejected_uses`` raises how many
    matches that pair of card and account needs, without helping a rival account win.

    When several could go together, as many as possible are paired; then stronger
    proofs before card top-ups; then the ones with fewer days in between. The amount
    is the same in all of them, so choosing one or another does not change the totals.
    """
    inflows: dict[tuple[str, Decimal], list[Movement]] = defaultdict(list)
    outflows = []
    for movement in sorted(movements, key=lambda m: (m.date, m.id)):
        if movement.amount > 0:
            inflows[movement.currency, movement.amount].append(movement)
        elif movement.amount < 0:
            outflows.append(movement)

    close: list[tuple[Movement, Movement, int]] = []
    for outflow in outflows:
        for inflow in inflows.get((outflow.currency, -outflow.amount), ()):
            days = _days_between(outflow, inflow)
            if inflow.account_id == outflow.account_id or days > MAX_DAYS:
                continue
            close.append((outflow, inflow, days))

    card_accounts = _card_accounts(close, known_uses or {}, rejected_uses or {})
    card_penalty = (MAX_DAYS + 1) * max(len(outflows), 1)
    reasons: dict[tuple[Movement, Movement], Reason] = {}
    options: _Options = defaultdict(dict)
    for outflow, inflow, days in close:
        reason = _proof(outflow, inflow)
        if reason is None and card_use(outflow, inflow) in card_accounts:
            reason = "card"
        if reason:
            reasons[outflow, inflow] = reason
            options[outflow][inflow] = days + (card_penalty if reason == "card" else 0)
    return [
        Pair(outflow, inflow, reasons[outflow, inflow])
        for outflow, inflow in _assign(options).items()
    ]


def find_savings(movements: Iterable[Movement]) -> list[Pair]:
    """Movements to and from a savings product, whose other half the bank hides."""
    return [
        Pair(m, None, "product") if m.amount < 0 else Pair(None, m, "product")
        for m in movements
        if savings_product(
            m.bank,
            m.amount,
            m.description,
            (m.counterparty or "").strip() or (m.other_counterparty or "").strip(),
            m.code,
        )
    ]


def savings_product(
    bank: str | None,
    amount: Decimal,
    description: str | None,
    counterparty: str | None,
    code: str | None,
    status: str = "BOOK",
) -> Product | None:
    """The savings product that a movement goes to or comes from."""
    if (
        status != "BOOK"
        or not amount
        or "revolut" not in (bank or "").lower()
        or code != _PRODUCT_CODE
        or (counterparty and counterparty.strip())
    ):
        return None
    # Revolut writes some of them with a hard space.
    way, _, name = " ".join(_plain(description).split()).partition(" ")
    return _PRODUCTS.get(name) if way == ("TO" if amount < 0 else "FROM") else None


def _days_between(one: Movement, other: Movement) -> int:
    """Between the closest dates: the value date is often the one that matches."""
    return min(
        abs((a - b).days)
        for a in (one.date, one.value_date or one.date)
        for b in (other.date, other.value_date or other.date)
    )


# ── Proof ─────────────────────────────────────────────────────────────────────


def _proof(outflow: Movement, inflow: Movement) -> Reason | None:
    # With accounts of several people, only what names both holders is a transfer.
    holders = (_words(outflow.holder), _words(inflow.holder))
    parties = {_other_party(half, holders) for half in (outflow, inflow)}
    if "someone_else" in parties or "me" not in parties:
        return None
    # A purchase and its refund share it too: it only completes the name of one half.
    if _references(outflow) & _references(inflow):
        return "reference"
    return "own_name" if parties == {"me"} else None


def _other_party(
    movement: Movement, holders: Iterable[list[str]]
) -> Literal["me", "someone_else", "unknown"]:
    """Who is on the other side of the movement.

    The name given by the bank decides. Without it, only the text before «CONCEPTO»
    counts, because anyone can write what comes after.
    """
    if movement.counterparty and movement.counterparty.strip():
        is_me = _is_name_of(_words(movement.counterparty), holders)
        return "me" if is_me else "someone_else"

    text = _words(_plain(movement.description).split("CONCEPTO")[0])
    pattern = _RECIPIENT if movement.amount < 0 else _SENDER
    match = pattern.fullmatch(" ".join(text))
    if match and _is_name_of(match["name"].split(), holders):
        return "me"
    return "someone_else" if text and text[0] in _WITH_SOMEONE else "unknown"


def names_its_holder(movement: Movement) -> bool:
    """Whether the bank says that the other side is the holder of the account too."""
    return _other_party(movement, [_words(movement.holder)]) == "me"


def _is_name_of(name: list[str], holders: Iterable[list[str]]) -> bool:
    """Whether it is the name of every holder, with the words in any order.

    One word more is someone else: a relative with a middle name, or a company.
    """
    return all(
        len(holder) >= _MIN_NAME_WORDS and sorted(name) == sorted(holder)
        for holder in holders
    )


def card_use(outflow: Movement, inflow: Movement) -> CardUse | None:
    """The card and the account of what looks like a top-up. It does not prove it."""
    top_up = inflow.code == _TOP_UP_CODE and _TOP_UP.search(_plain(inflow.description))
    if top_up and _CARD_PAYMENT.search(_plain(outflow.description)):
        return top_up[1], outflow.account_id
    return None


def _card_accounts(
    close: Iterable[tuple[Movement, Movement, int]],
    known_uses: Mapping[CardUse, int],
    rejected_uses: Mapping[CardUse, int],
) -> set[CardUse]:
    """The account of each card, for those whose use leaves no doubt.

    It counts top-ups and not pairs: one that fits two equal payments is only one.
    Rejections raise what that account needs without helping a rival account win.
    """
    options: dict[CardUse, _Options] = defaultdict(lambda: defaultdict(dict))
    for outflow, inflow, days in close:
        if use := card_use(outflow, inflow):
            options[use][outflow][inflow] = days

    uses: dict[str, Counter[CardUse]] = defaultdict(Counter)
    for use in options.keys() | known_uses.keys():
        found = len(_assign(options[use])) if use in options else 0
        total = found + known_uses.get(use, 0)
        if total > 0:
            uses[use[0]][use] = total

    accounts = set()
    for counter in uses.values():
        (best, times), *others = counter.most_common(2)
        needed = _MIN_CARD_USES + rejected_uses.get(best, 0)
        if times >= needed and all(times > other for _, other in others):
            accounts.add(best)
    return accounts


def _references(movement: Movement) -> set[str]:
    """Words that look like the identifier of an operation."""
    return {
        word
        for word in _words(movement.description)
        if len(word) >= _MIN_REFERENCE_LENGTH
        and any(char.isdigit() for char in word)
        and any(char.isalpha() for char in word)
    }


def _words(text: str | None) -> list[str]:
    return re.findall(r"[^\W_]+", _plain(text))


def _plain(text: str | None) -> str:
    """In capitals and without accents."""
    decomposed = unicodedata.normalize("NFKD", text or "")
    return "".join(c for c in decomposed if not unicodedata.combining(c)).upper()


# ── Choice ────────────────────────────────────────────────────────────────────

# The inflows that each outflow could go with, and the days in between.
_Options = dict[Movement, dict[Movement, int]]


def _assign(options: _Options) -> dict[Movement, Movement]:
    """Choose an inflow for each outflow: most pairs first, then lowest cost.

    Outflows are added one by one. Each looks for the cheapest chain of changes that
    makes room for it, so the choice is the best one after every step (this is the
    Hungarian method on a graph with few edges).
    """
    # Leaving one outflow out costs more than every other pair together.
    worst = max(
        (weight for row in options.values() for weight in row.values()), default=0
    )
    left_out = (worst + 1) * len(options)
    chosen: dict[Movement, Movement] = {}
    taken_by: dict[Movement, Movement] = {}

    for new in options:
        # What it costs that each outflow loses its inflow, and who takes it.
        cost = {new: 0}
        replaced: dict[Movement, tuple[Movement, Movement]] = {}
        best: tuple[int, Movement, Movement | None] = (left_out, new, None)
        pending = deque([new])
        while pending:
            outflow = pending.popleft()
            if cost[outflow] + left_out < best[0]:
                best = (cost[outflow] + left_out, outflow, None)
            for inflow, days in options[outflow].items():
                total = cost[outflow] + days
                rival = taken_by.get(inflow)
                if rival is None:
                    if total < best[0]:
                        best = (total, outflow, inflow)
                elif rival != outflow:
                    total -= options[rival][inflow]
                    if total < cost.get(rival, left_out):
                        cost[rival] = total
                        replaced[rival] = (outflow, inflow)
                        pending.append(rival)

        # Apply the chain from its end, up to the new outflow.
        _, outflow, free = best
        if free is None:
            chosen.pop(outflow, None)
        else:
            chosen[outflow] = free
            taken_by[free] = outflow
        while outflow != new:
            outflow, inflow = replaced[outflow]
            chosen[outflow] = inflow
            taken_by[inflow] = outflow
    return chosen
