"""What to do with each movement that a bank sends, given what is already stored.

Nothing here reads or writes the database. ``store_transactions`` does what these
functions decide, and ``app.transactions.diagnostics`` only counts it.

The only proof that two versions are the same movement is an ``entry_reference`` that is
stored at most once in the account. Whatever merely looks alike stays apart.

A row stored without a reference may get one later. Whose it is, is decided at once for
all the payments of the answer, looking at all their versions:

- Every payment that could be the row counts, also those that already have their own
  row, have no reference or cannot be stored.
- A row that the user decided about, or that something points to, is only given to its
  only possible owner. While there are others, and later if there may have been, it
  stays as it is.
- The other rows are given if the result is the same whoever the owner was.
- The payments that do not fit in the rows that could be theirs are added. The others
  count as a conflict in each download.

So the same answer never writes anything the second time.
"""

from __future__ import annotations

import unicodedata
from collections import Counter, defaultdict, deque
from collections.abc import Collection, Hashable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, fields, replace
from datetime import date, datetime, timedelta, timezone
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from enum import Enum, auto
from typing import Any, TypeGuard
from uuid import UUID

from app.transactions.models import Transaction

# It ended without being charged.
CANCELLED = frozenset({"RJCT", "CNCL"})
# Nothing that the bank sends later changes these. Any other state is provisional: PDNG,
# HOLD, SCHD, or one that Wallo does not know.
FINAL = CANCELLED | {"BOOK"}

# What the columns accept.
_CENT = Decimal("0.01")
_MAX_AMOUNT = Decimal("9999999999.99")

# (date, signed amount, credit/debit indicator, description, currency)
Fingerprint = tuple[date, Decimal, str, str | None, str]


@dataclass(frozen=True, slots=True)
class BankMovement:
    """A movement as the bank describes it. ``None`` is what it did not say."""

    entry_reference: str | None
    status: str | None
    # Without a sign: that is up to the indicator.
    absolute: Decimal | None
    currency: str | None
    credit_debit_indicator: str | None
    value_date: date | None
    date: date | None
    description: str | None
    debtor_name: str | None
    creditor_name: str | None
    bank_transaction_code: str | None
    merchant_category_code: str | None

    @property
    def amount(self) -> Decimal | None:
        """Positive if it comes in (CRDT) and negative if it goes out (DBIT)."""
        if self.absolute is None or self.credit_debit_indicator is None:
            return None
        is_expense = self.credit_debit_indicator == "DBIT"
        return -self.absolute if is_expense else self.absolute

    @property
    def is_complete(self) -> bool:
        """Whether it has everything that a new row needs."""
        return None not in (self.status, self.amount, self.date)

    def fingerprint(self, account_currency: str) -> Fingerprint | None:
        """To recognise it without a reference. It has to be exactly the same."""
        amount, indicator = self.amount, self.credit_debit_indicator
        if self.date is None or amount is None or indicator is None:
            return None
        currency = _code(self.currency or account_currency)
        return self.date, amount, indicator, _same_text(self.description), currency


# Two versions that differ in one of these are not the same.
_ESSENTIAL = ("status", "absolute", "currency", "credit_debit_indicator", "date")
# A movement keeps these from the beginning to the end.
_FIXED = ("currency", "credit_debit_indicator")
_DESCRIPTIVE = tuple(
    each.name
    for each in fields(BankMovement)
    if each.name not in (*_ESSENTIAL, "entry_reference")
)


# ── Reading what the bank sent ───────────────────────────────────────────────


def _parse_date(value: object) -> date | None:
    """Parse an ISO date, with or without a time. None on failure."""
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        return datetime.fromisoformat(value.strip()).date()
    except ValueError:
        return None


def _fits(value: str, limit: int | None = None) -> bool:
    if (limit is not None and len(value) > limit) or "\x00" in value:
        return False
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def _parse_text(value: object, limit: int | None = None) -> str | None:
    """Optional fields cannot erase good data or roll back the account."""
    if isinstance(value, str) and value.strip() and _fits(value, limit):
        return value
    return None


def _parse_description(remittance: object) -> str | None:
    if isinstance(remittance, list):
        return " ".join(part for p in remittance if (part := _parse_text(p))) or None
    return _parse_text(remittance)


def _code(value: str) -> str:
    return value.strip().upper()


def _parse_code(value: object) -> str | None:
    return (_code(value) or None) if isinstance(value, str) else None


def _same_text(text: str | None) -> str | None:
    """Without the spaces that only depend on how it was joined."""
    return " ".join(text.split()) or None if text else None


# Rows of earlier versions may be spelled in another way. They are recognised, but not
# rewritten.


def stored_status(row: Transaction) -> str:
    return _code(row.status)


def stored_currency(row: Transaction) -> str:
    return _code(row.currency)


def stored_indicator(row: Transaction) -> str:
    return _code(row.credit_debit_indicator)


def is_by_hand(row: Transaction) -> bool:
    """Whether the user decided its category, or that it has none."""
    return bool(row.is_manually_corrected) or row.categorization_method == "manual"


def _changes_what_is_fixed(row: Transaction, new: BankMovement) -> bool:
    return new.currency not in (None, stored_currency(row)) or (
        new.credit_debit_indicator not in (None, stored_indicator(row))
    )


def _amount(raw: object) -> Decimal | None:
    try:
        if isinstance(raw, str):
            raw = Decimal(raw)
        if isinstance(raw, Decimal) and raw.is_finite():
            rounded = raw.copy_abs().quantize(_CENT, rounding=ROUND_HALF_UP)
            if rounded <= _MAX_AMOUNT:
                return rounded
    except InvalidOperation:
        pass
    return None


def read_movement(raw: Mapping[str, Any]) -> BankMovement:
    """Read one parsed movement. Missing values are never inferred from today's date."""
    status = _parse_text(_parse_code(raw.get("status")), 10)
    indicator = _parse_code(raw.get("credit_debit_indicator"))
    reference = raw.get("entry_reference")
    return BankMovement(
        # Turning something else into text would give the same one to several payments.
        entry_reference=(
            reference.strip() or None if isinstance(reference, str) else None
        ),
        status=status,
        absolute=_amount(raw.get("amount")),
        currency=_parse_code(raw.get("currency")),
        credit_debit_indicator=indicator if indicator in ("CRDT", "DBIT") else None,
        date=_parse_date(raw.get("booking_date"))
        or _parse_date(raw.get("transaction_date"))
        or _parse_date(raw.get("value_date")),
        value_date=_parse_date(raw.get("value_date")),
        description=_parse_description(raw.get("remittance_information")),
        debtor_name=_parse_text(raw.get("debtor_name"), 200),
        creditor_name=_parse_text(raw.get("creditor_name"), 200),
        bank_transaction_code=_parse_text(raw.get("bank_transaction_code"), 50),
        merchant_category_code=_parse_text(raw.get("merchant_category_code"), 10),
    )


# ── Several versions in one answer ───────────────────────────────────────────


def _values(copies: Iterable[BankMovement], name: str) -> set[Any]:
    return {getattr(copy, name) for copy in copies} - {None}


def _best(copies: Iterable[BankMovement], name: str) -> Any:
    """The value that says the most, whatever order they came in."""
    values = _values(copies, name)
    return max(values, key=lambda each: (len(str(each)), str(each)), default=None)


def _merge(copies: Collection[BankMovement]) -> BankMovement | None:
    """One movement out of its copies, or None if they contradict each other."""
    if any(len(_values(copies, name)) > 1 for name in _ESSENTIAL):
        return None
    return BankMovement(
        **{each.name: _best(copies, each.name) for each in fields(BankMovement)}
    )


@dataclass(frozen=True)
class Versions:
    """What an answer says of the payment with a reference."""

    # Only the final state's own fields can replace stored data. Earlier copies may
    # supply missing information for a new row and evidence of a late reference. Both
    # are None if the copies contradict each other.
    explicit: BankMovement | None
    insertion: BankMovement | None
    fingerprints: set[Fingerprint]
    # The one of a new row, if it is known.
    last: Fingerprint | None


def _settle(copies: Sequence[BankMovement], currency: str) -> Versions:
    """Consolidate before querying. Keep every possible exact fingerprint."""
    # A split copy with no currency must not match the account's currency if
    # another page explicitly supplies a different one for that reference.
    currency = _best(copies, "currency") or currency
    before = [copy for copy in copies if copy.status and copy.status not in FINAL]
    # A copy without a state does not say that it came before the final one: it can
    # complete it, but if it says something else nobody knows which one is right.
    last = [copy for copy in copies if not copy.status or copy.status in FINAL]
    if not any(copy.status for copy in last):
        last = [*copies]
    explicit = insertion = _merge(last)
    if any(len(_values(copies, name)) > 1 for name in _FIXED):
        explicit = insertion = None
    versions = [*copies]
    if explicit:
        versions.append(explicit)
        if explicit.status in FINAL and before:
            # Even a provisional version can arrive split across two pages.
            if provisional := _merge(before):
                versions.append(provisional)
            names = ["currency", *_DESCRIPTIVE]
            if explicit.status in CANCELLED:
                names += ["credit_debit_indicator", "absolute", "date"]
            extra = {
                name: _best(before, name)
                for name in names
                if getattr(explicit, name) is None and len(_values(before, name)) == 1
            }
            insertion = replace(explicit, **extra)
            versions.append(insertion)
    fingerprints = {fp for each in versions if (fp := each.fingerprint(currency))}
    return Versions(
        explicit,
        insertion,
        fingerprints,
        insertion.fingerprint(currency) if insertion else None,
    )


@dataclass
class Answer:
    references: dict[str, Versions]
    # With their fingerprints
    loose: list[tuple[BankMovement, Fingerprint | None]]
    invalid: int


def prepare(incoming: Iterable[BankMovement], currency: str) -> Answer:
    """The same input to the candidate query and both passes of the decision."""
    groups: dict[str, list[BankMovement]] = defaultdict(list)
    loose = []
    invalid = 0
    for movement in incoming:
        reference = movement.entry_reference
        if (reference and not _fits(reference, 100)) or (
            movement.currency and not _fits(movement.currency, 3)
        ):
            # Never truncate an identity or turn a bad currency into the account's.
            invalid += 1
        elif reference is None:
            loose.append((movement, movement.fingerprint(currency)))
        else:
            groups[reference].append(movement)
    # In any order that is not the one of the answer. Those that do not say their state
    # take what is left.
    loose.sort(key=lambda each: (each[0].status is None, each[0].status, repr(each[0])))
    return Answer(
        {ref: _settle(copies, currency) for ref, copies in groups.items()},
        loose,
        invalid,
    )


# ── Against what is stored ───────────────────────────────────────────────────


class Action(Enum):
    UPDATE = auto()
    KEEP = auto()
    # It lacks something. Nothing is written, but it may arrive another time.
    INCOMPLETE = auto()
    # It contradicts what is stored. Asking again would give the same answer.
    CONFLICT = auto()


def _is_current(stored: Transaction, downloaded_at: datetime | None) -> bool:
    """Whether the answer is newer than the row.

    Two downloads may be stored in the opposite order. A final state settles it, but
    between two provisional versions only the time tells which one is the last.
    """
    if downloaded_at is None:
        return False
    updated_at = stored.updated_at
    if updated_at.tzinfo is None:  # SQLite, used in tests
        updated_at = updated_at.replace(tzinfo=timezone.utc)
    return downloaded_at >= updated_at


def compare(
    stored: Transaction, new: BankMovement, downloaded_at: datetime | None = None
) -> tuple[Action, dict[str, Any]]:
    """What to do with a row and a later version of it, and the columns to change."""
    changes = {
        name: value
        for name in ("status", "amount", "date", *_DESCRIPTIVE)
        if (value := getattr(new, name)) is not None and value != getattr(stored, name)
    }
    if _changes_what_is_fixed(stored, new):
        return Action.CONFLICT, {}

    is_enough = new.is_complete or new.status in CANCELLED
    status = stored_status(stored)
    if new.status == status:
        changes.pop("status", None)
    if status in FINAL:
        if new.status is not None and new.status not in FINAL:
            return Action.KEEP, {}  # Late
        if changes.keys() & {"status", "amount", "date"}:
            return Action.CONFLICT, {}
        return Action.KEEP if is_enough else Action.INCOMPLETE, {}
    if not is_enough:
        return Action.INCOMPLETE, {}
    if not changes or not (new.status in FINAL or _is_current(stored, downloaded_at)):
        return Action.KEEP, {}
    return Action.UPDATE, changes


@dataclass
class Plan:
    """What an answer changes. Each of its movements is counted once."""

    inserts: list[BankMovement] = field(default_factory=list)
    # The rows with the columns that change
    updates: list[tuple[Transaction, dict[str, Any]]] = field(default_factory=list)
    unchanged: int = 0
    incomplete: int = 0
    conflicts: int = 0
    # The rows that it looked at to find the ones of its payments. They cannot change
    # before writing the plan.
    considered: list[Transaction] = field(default_factory=list)
    # Whether Wallo has everything that the bank sent. What an incomplete movement lacks
    # does not matter if its row is already final.
    complete: bool = True

    def lacks_data(self) -> None:
        self.incomplete += 1
        self.complete = False


# ── Whose is each row ────────────────────────────────────────────────────────


@dataclass(frozen=True)
class Stored:
    """What the account has that matters to an answer."""

    by_reference: Mapping[str, Sequence[Transaction]]
    # With the day and the amount of some version of its payments
    alike: Collection[Transaction]
    # Those of them that a transfer or a recurring charge points to
    linked: Collection[UUID] = frozenset()
    # The last two rows of the account that were stored or changed, and when
    latest: Collection[tuple[UUID, datetime]] = ()
    # How many rows of the account have no reference
    orphans: int = 0


# Rows that are alike for the bank: the same fingerprint, the same state, and whether
# they have no reference. Thousands of identical payments cost the same as thousands of
# different ones.
Place = tuple[Fingerprint, str, bool]


def _share_out(
    wanted: Mapping[Hashable, Sequence[Place]], room: Mapping[Place, int]
) -> dict[Hashable, Place]:
    """Find a row for as many payments as possible. The first ones never lose theirs.

    It is a maximum matching: each payment looks for room, moving others if necessary.
    """
    taken: dict[Place, set[Hashable]] = defaultdict(set)
    full: set[Place] = set()
    for payment, places in wanted.items():
        # How each place was reached: who can move to it, and from where.
        reached: dict[Place, tuple[Place, Hashable] | None]
        reached = {place: None for place in places if place not in full}
        queue = deque(reached)
        while queue:
            place = queue.popleft()
            if len(taken[place]) < room[place]:
                while step := reached[place]:
                    previous, other = step
                    taken[previous].remove(other)
                    taken[place].add(other)
                    place = previous
                taken[place].add(payment)
                break
            for other in taken[place]:
                for following in wanted[other]:
                    if following not in reached and following not in full:
                        reached[following] = place, other
                        queue.append(following)
        else:
            full.update(reached)
    return {payment: place for place, those in taken.items() for payment in those}


class _Rows:
    """The rows of other payments, or of nobody knows which, and who could own them."""

    def __init__(self, stored: Stored, answer: Answer) -> None:
        self._stored = stored
        self._places: dict[Fingerprint, list[Place]] = defaultdict(list)
        self.at: dict[Place, list[Transaction]] = defaultdict(list)
        # The states of the rows with a reference, also if the answer has it.
        self._referenced: dict[Fingerprint, set[str]] = defaultdict(set)
        self.protected: set[Place] = set()
        for row in sorted(stored.alike, key=lambda row: row.id, reverse=True):
            fingerprint = (
                row.date,
                row.amount,
                stored_indicator(row),
                _same_text(row.description),
                stored_currency(row),
            )
            status, is_free = stored_status(row), row.entry_reference is None
            if not is_free:
                self._referenced[fingerprint].add(status)
            if row.entry_reference not in answer.references:
                place = fingerprint, status, is_free
                if place not in self.at:
                    self._places[fingerprint].append(place)
                self.at[place].append(row)
                if is_free and (is_by_hand(row) or row.id in stored.linked):
                    self.protected.add(place)

        self.of_loose = [self._of_loose(*each) for each in answer.loose]
        self.of_reference = {
            reference: self._of_versions(versions)
            for reference, versions in answer.references.items()
        }
        # How many payments could be there, and whether one of them could also be in
        # another place.
        self._owners: Counter[Place] = Counter()
        self._is_open: set[Place] = set()
        for places in (*self.of_loose, *self.of_reference.values()):
            self._owners.update(places)
            if len(places) > 1:
                self._is_open.update(places)
        self._claims: dict[Place, list[Versions]] = defaultdict(list)
        for reference, places in self.of_reference.items():
            for place in places:
                self._claims[place].append(answer.references[reference])

    def _of_loose(
        self, new: BankMovement, fingerprint: Fingerprint | None
    ) -> list[Place]:
        """Where it may be stored: first in its own state, and with a reference."""
        if fingerprint is None:
            return []
        found = [
            place
            for place in self._places.get(fingerprint, ())
            # What was cancelled is not something that was charged, nor vice versa.
            if place[1] == new.status or not {place[1], new.status} & CANCELLED
        ]
        return sorted(found, key=lambda place: (place[1] != new.status, place[1:]))

    def _of_versions(self, versions: Versions) -> list[Place]:
        """Where the rows without a reference that match any of the versions are."""
        new = versions.explicit
        found = []
        for fingerprint in versions.fingerprints:
            day, amount, _, text, _ = fingerprint
            # A final row never changes: it has to match the final version, not an
            # earlier price, day or text of this payment.
            is_last = new is None or (
                new.amount in (None, amount)
                and new.date in (None, day)
                and _same_text(new.description) in (None, text)
            )
            final = new.status if new else None
            found += [
                place
                for place in self._places.get(fingerprint, ())
                if place[2]
                and (place[1] not in FINAL or (is_last and final in (None, place[1])))
            ]
        return found

    def can_be_given(self, place: Place, newcomers: int, is_clear: bool) -> bool:
        """Whether it is right to give these rows to those who fit in them.

        ``newcomers`` are the payments of the answer that had no row, and ``is_clear``
        tells whether it is known which rows all of them could be.
        """
        if place in self._is_open:
            return False
        rows, is_disputed = self.at[place], self._owners[place] > 1
        if place not in self.protected:
            # Whoever the owners are, the result has to be the same.
            return len({_details(row) for row in rows}) == 1 and not (
                is_disputed
                and any(_loses_details(rows[0], each) for each in self._claims[place])
            )
        [row, *others] = rows
        if is_disputed or others or not is_clear:
            return False
        fingerprint, status, _ = place
        others_like_it = self._referenced.get(fingerprint, set())
        if status in FINAL:
            return status not in others_like_it
        # What is provisional may change: another payment could have been like this row
        # in an earlier answer. If they competed for it, one of them got its own row
        # then, unless there was one more without a reference to share out.
        return (
            not others_like_it
            and not any(
                id_ != row.id and changed_at > row.created_at
                for id_, changed_at in self._stored.latest
            )
            and (newcomers == 1 or self._stored.orphans == 1)
        )


# All that a row says of its payment, besides its fingerprint.
_DETAILS = tuple(name for name in _DESCRIPTIVE if name != "description")


def _details(row: Transaction) -> tuple[Any, ...]:
    return tuple(getattr(row, name) for name in _DETAILS)


def _loses_details(row: Transaction, versions: Versions) -> bool:
    """Whether the row would say something of this payment that the bank does not."""
    new, explicit = versions.insertion, versions.explicit
    if new is None or explicit is None:
        return False  # It will not have the row.
    is_rewritten = stored_status(row) not in FINAL and explicit.status in FINAL
    return any(
        value not in (None, getattr(new, name))
        and not (is_rewritten and getattr(explicit, name) is not None)
        for name, value in zip(_DETAILS, _details(row), strict=True)
    )


def _compare_known(
    plan: Plan,
    row: Transaction,
    explicit: BankMovement,
    insertion: BankMovement,
    downloaded_at: datetime | None,
) -> None:
    # An inherited currency or direction is still evidence of a contradiction.
    if _changes_what_is_fixed(row, insertion):
        plan.conflicts += 1
        return
    action, changes = compare(row, explicit, downloaded_at)
    if action is Action.UPDATE:
        plan.updates.append((row, changes))
    elif action is Action.KEEP:
        plan.unchanged += 1
    elif action is Action.CONFLICT:
        plan.conflicts += 1
    elif stored_status(row) in FINAL:
        plan.incomplete += 1
    else:
        plan.lacks_data()


def make_plan(
    answer: Answer, stored: Stored, downloaded_at: datetime | None = None
) -> Plan:
    """Decide the whole answer before changing any row."""
    plan = Plan(incomplete=answer.invalid, complete=not answer.invalid)
    rows = _Rows(stored, answer)
    # The payments with a reference and without a row, if they can be stored or not.
    new: dict[str, tuple[BankMovement, BankMovement]] = {}
    unclear: list[str] = []
    # Not in the order of the answer: that must not decide anything.
    for reference, versions in sorted(answer.references.items()):
        same = stored.by_reference.get(reference, ())
        explicit, insertion = versions.explicit, versions.insertion
        if explicit is None or insertion is None or len(same) > 1:
            plan.conflicts += 1
            if not same:
                unclear.append(reference)
        elif same:
            _compare_known(plan, same[0], explicit, insertion, downloaded_at)
        elif insertion.is_complete:
            new[reference] = explicit, insertion
        else:
            plan.lacks_data()
            unclear.append(reference)

    looked_at = {place for each in new for place in rows.of_reference[each]}
    plan.considered = [row for place in looked_at for row in rows.at[place]]
    room = Counter({place: len(those) for place, those in rows.at.items()})
    wanted: dict[Hashable, Sequence[Place]] = {}
    remaining = []
    # A copy in the same state is the row that is stored. Only after all of those, so
    # that a pending copy never uses the only booking when the answer has both.
    for number, ((movement, _), places) in enumerate(
        zip(answer.loose, rows.of_loose, strict=True)
    ):
        exact = (each for each in places if each[1] == movement.status and room[each])
        if place := next(exact, None):
            room[place] -= 1
            plan.unchanged += 1
        else:
            wanted[number] = places
            remaining.append(number)
    # They will not have a row. But the protected ones may be theirs.
    for reference in unclear:
        places = rows.of_reference[reference]
        if not rows.protected.isdisjoint(places):
            wanted[reference] = places
    # First those that will still be like the row when they are only final.
    wanted |= sorted(
        ((reference, rows.of_reference[reference]) for reference in new),
        key=lambda each: answer.references[each[0]].last not in {p[0] for p in each[1]},
    )
    shared = _share_out(wanted, room)

    newcomers = len(new) + len(unclear)
    is_clear = not answer.invalid and all(
        versions.last or (not versions.explicit and versions.fingerprints)
        for versions in map(answer.references.__getitem__, unclear)
    )
    for number in remaining:
        movement, fingerprint = answer.loose[number]
        if number in shared:
            plan.unchanged += 1
            continue
        newcomers += 1
        is_clear = is_clear and fingerprint is not None
        if movement.is_complete:
            plan.inserts.append(movement)
        else:
            plan.lacks_data()
    given = {
        place: rows.can_be_given(place, newcomers, is_clear)
        for place in {shared[reference] for reference in new if reference in shared}
    }
    for reference, (explicit, insertion) in new.items():
        place = shared.get(reference)
        if place is None:
            plan.inserts.append(insertion)
        elif given[place]:
            row = rows.at[place].pop()
            _, changes = compare(row, explicit, downloaded_at)
            plan.updates.append((row, {"entry_reference": reference, **changes}))
        else:
            plan.conflicts += 1
    return plan


# ── Against an imported statement ────────────────────────────────────────────

# How far the bank can move a payment. The matching of the statement uses the same.
_MOVED = timedelta(days=5)


def _letters(text: str | None) -> str:
    """What is left of a text that two sources spell in their own way."""
    plain = unicodedata.normalize("NFKD", (text or "").upper())
    return "".join(c for c in plain if c.isalnum())


def _has_reference_of(row: Transaction, new: BankMovement) -> bool:
    return bool(row.entry_reference) and row.entry_reference == new.entry_reference


def _has_text_of(row: Transaction, new: BankMovement) -> bool:
    return bool(_letters(new.description)) and (
        _letters(row.description) == _letters(new.description)
    )


def _has_part_of_the_text_of(row: Transaction, new: BankMovement) -> bool:
    """One of them can be cut. Without any text, nothing tells what it is."""
    a, b = _letters(row.description), _letters(new.description)
    return bool(a and b) and (a in b or b in a)


def _is_a_version_of(row: Transaction, new: BankMovement) -> bool:
    """Its reference says so, unless it is already final and had another price."""
    return (
        _has_reference_of(row, new)
        and not _changes_what_is_fixed(row, new)
        and (new.amount in (None, row.amount) or stored_status(row) not in FINAL)
    )


def _is_a_copy_of(row: Transaction, new: BankMovement) -> bool:
    """Without a reference in common, only if nothing else is different."""
    return (
        not (row.entry_reference and new.entry_reference)
        and (new.date, new.amount) == (row.date, row.amount)
        and _same_text(new.description) == _same_text(row.description)
        and not _changes_what_is_fixed(row, new)
        and (stored_status(row) in CANCELLED) == (new.status in CANCELLED)
    )


class Imports:
    """The rows that a statement brought into the account, next to an answer.

    Each one is a payment that the bank can send again, perhaps with another date, text
    or reference. Nothing tells that one from another equal payment, so Wallo does not
    try: within the days of the statement, and next to them, it adds nothing by itself.
    The bank almost never sends such old days again, so this costs little.

    What is not added is kept apart, in ``held``, until somebody decides whether it is
    another payment: see app.banking.recovery. Meanwhile the history is not complete.
    """

    def __init__(
        self,
        rows: Collection[Transaction],
        held: Collection[Transaction] = (),
        added: Collection[Transaction] = (),
        known: Collection[Transaction] = (),
    ) -> None:
        """``added`` are the confirmed payments of those days that are not imports.

        ``known`` are the visible ones that have a reference of the answer.
        """
        self._rows = rows
        self._held = held
        self._added = added
        self._known = known
        self._doubts: list[BankMovement] = []
        self.unchanged = 0
        self.incomplete = 0
        self.conflicts = 0
        # What to keep apart, and the rows kept before with the columns that change.
        self.to_hold: list[BankMovement] = []
        self.updates: list[tuple[Transaction, dict[str, Any]]] = []
        # Whether nothing that was charged is left out.
        self.complete = True

    @property
    def origin_id(self) -> UUID | None:
        """A hidden account of the same bank: the one of the last import."""
        if not self._rows:
            return next((row.account_id for row in self._held), None)
        return max(self._rows, key=lambda row: (row.date, row.id)).original_account_id

    def set_aside(self, answer: Answer) -> Answer:
        """Take out of the answer what is of the period of the statement.

        A reference already represents all its versions. Each payment uses an import of
        its settled day and signed amount, if its reference or its text say that it is
        that one. Any other is a doubt.
        """
        if not self._rows and not self._held:
            return answer
        outside = Answer({}, [], answer.invalid)
        inside: list[BankMovement] = []
        waiting = {row.entry_reference for row in self._held}
        for reference, versions in answer.references.items():
            if self._is_covered(versions.insertion):
                inside.append(versions.insertion)
            elif reference in waiting and versions.insertion:
                self._doubts.append(versions.insertion)
            else:
                outside.references[reference] = versions
        for movement, fingerprint in answer.loose:
            if self._is_covered(movement):
                inside.append(movement)
            else:
                outside.loose.append((movement, fingerprint))

        by_day: dict[tuple[date, Decimal], list[Transaction]] = defaultdict(list)
        for row in (*self._rows, *self._added):
            by_day[row.date, row.amount].append(row)
        for is_its_own in (_has_reference_of, _has_text_of, _has_part_of_the_text_of):
            remaining: list[BankMovement] = []
            for new in inside:
                day = by_day.get((new.date, new.amount), [])  # type: ignore[arg-type]
                own = next((row for row in day if is_its_own(row, new)), None)
                # What was cancelled is not something that was charged.
                if own is None or new.status in CANCELLED:
                    remaining.append(new)
                else:
                    day.remove(own)
                    self.unchanged += 1
            inside = remaining
        for new in inside:
            if any(_is_a_version_of(row, new) for row in self._known):
                self.conflicts += 1  # It is already visible, with its other date.
            else:
                self._doubts.append(new)
        return outside

    def _is_covered(self, new: BankMovement | None) -> TypeGuard[BankMovement]:
        if not self._rows or new is None or new.date is None:
            return False
        # A cancellation can update a pending row by reference even without an amount. A
        # loose row without an amount can only count as incomplete.
        if new.amount is None and new.entry_reference is None:
            return False
        days = [row.date for row in self._rows]
        return min(days) <= new.date <= max(days)

    def _could_have(self, new: BankMovement) -> bool:
        """Whether it could be one of them, whatever else the answer has."""
        if any(_has_reference_of(row, new) for row in self._rows):
            return True
        days = [row.date for row in self._rows]
        if new.date and min(days) - _MOVED <= new.date <= max(days) + _MOVED:
            return True
        settled = [row.value_date for row in self._rows if row.value_date]
        return (
            bool(settled)
            and new.value_date is not None
            and min(settled) <= new.value_date <= max(settled)
        )

    def hold_back(self, plan: Plan, downloaded_at: datetime | None = None) -> None:
        """Do not add what could be an import. Neither is it joined to it.

        It looks at nothing else of the answer: another payment like it does not prove
        which one is the import.
        """
        if self._rows:
            kept: list[BankMovement] = []
            for new in plan.inserts:
                (self._doubts if self._could_have(new) else kept).append(new)
            plan.inserts = kept
        free = [*self._held]
        waiting = {row.id for row in self._held if not row.original_status}
        for is_its_own in (_is_a_version_of, _is_a_copy_of):
            remaining = []
            for new in self._doubts:
                row = next((row for row in free if is_its_own(row, new)), None)
                if row is None:
                    remaining.append(new)
                    continue
                free.remove(row)
                _, changes = compare(row, new, downloaded_at)
                if new.entry_reference and not row.entry_reference:
                    changes["entry_reference"] = new.entry_reference
                if changes:
                    self.updates.append((row, changes))
                if row.original_status:
                    self.unchanged += 1
                else:
                    self.conflicts += 1
                if changes.get("status", stored_status(row)) in CANCELLED:
                    waiting.discard(row.id)
            self._doubts = remaining
        for new in self._doubts:
            if new.status in CANCELLED:
                self.conflicts += 1  # Nobody misses it.
            elif new.is_complete:
                self.conflicts += 1
                self.to_hold.append(new)
            else:
                self.incomplete += 1
                self.complete = False
        # Also if the bank does not send them any more.
        waiting -= {row.id for row in free if stored_status(row) in CANCELLED}
        if waiting or self.to_hold:
            self.complete = False
