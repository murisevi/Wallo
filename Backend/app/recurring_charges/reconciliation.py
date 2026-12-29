"""Decide which stored series each detected one is. Pure Python, no database access.

A series is recognised by the payments that it already has. Its key and its amount only
count when it has none in common, because both change: the key of a series may be taken
by another one of the same merchant as soon as a bank is disconnected.
"""

from __future__ import annotations

import uuid
from collections import Counter, defaultdict
from collections.abc import Collection, Iterable
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal

from app.recurring_charges.detector import (
    PERIOD_DAYS,
    PERIOD_MONTHS,
    DetectedSeries,
    FxTable,
    add_months_clamped,
    covered_cycle,
)
from app.recurring_charges.models import RecurringCharge, RecurringOccurrence
from app.recurring_charges.normalization import (
    Direction,
    Txn,
    extract_counterparty,
    is_gateway_key,
    normalize_merchant_query,
)

_ONE = Decimal("1.00")
_HALF = Decimal("0.50")


@dataclass
class Link:
    """A payment linked to a series."""

    occurrence: RecurringOccurrence
    date: date
    disconnected: bool = False


@dataclass
class Ledger:
    """The series of a user, their payments, and what the user took apart."""

    charges: list[RecurringCharge]
    links: dict[uuid.UUID, list[Link]] = field(default_factory=dict)
    excluded: set[tuple[uuid.UUID | None, uuid.UUID]] = field(default_factory=set)

    def __post_init__(self) -> None:
        self.by_id = {rc.id: rc for rc in self.charges}
        self.owner: dict[uuid.UUID, RecurringCharge] = {
            link.occurrence.transaction_id: self.by_id[charge_id]
            for charge_id, links in self.links.items()
            for link in links
            if charge_id in self.by_id
        }
        self.absorbed: dict[uuid.UUID, list[RecurringCharge]] = defaultdict(list)
        for rc in self.charges:
            if rc.merged_into_id is not None:
                self.absorbed[rc.merged_into_id].append(rc)

    def links_of(self, rc: RecurringCharge) -> list[Link]:
        return self.links.setdefault(rc.id, [])

    def dates_of(self, rc: RecurringCharge) -> list[date]:
        return [link.date for link in self.links_of(rc)]

    def add(self, rc: RecurringCharge) -> None:
        self.charges.append(rc)
        self.by_id[rc.id] = rc

    def put(self, rc: RecurringCharge, link: Link) -> None:
        self.links_of(rc).append(link)
        self.owner[link.occurrence.transaction_id] = rc

    def take(self, transaction_id: uuid.UUID) -> RecurringOccurrence:
        """Take the payment out of the series that has it."""
        links = self.links_of(self.owner.pop(transaction_id))
        for position, link in enumerate(links):
            if link.occurrence.transaction_id == transaction_id:
                return links.pop(position).occurrence
        raise KeyError(transaction_id)

    @property
    def live(self) -> list[RecurringCharge]:
        return [
            rc
            for rc in self.charges
            if rc.status != "rejected" and rc.end_reason != "merged"
        ]

    def is_free(self, transaction_id: uuid.UUID) -> bool:
        """Nobody has it, or only a series that the user said was not one."""
        owner = self.owner.get(transaction_id)
        return owner is None or owner.status == "rejected"


# ---------------------------------------------------------------------------
# Comparisons
# ---------------------------------------------------------------------------


def is_legacy_row(rc: RecurringCharge) -> bool:
    return rc.series_key is None or rc.series_key.endswith("|legacy")


def legacy_merchant_keys(rc: RecurringCharge) -> set[str]:
    """Merchant keys that a series stored by the first version may have now."""
    keys = {rc.merchant_key} if rc.merchant_key else set()
    direction: Direction = "CRDT" if rc.direction == "CRDT" else "DBIT"
    for raw in (rc.display_name, rc.merchant_key):
        if not raw:
            continue
        movement = Txn(
            id="",
            account_id="",
            bank_name="",
            connection_status="active",
            date=date.min,
            value_date=None,
            amount=Decimal("-1.00") if direction == "DBIT" else Decimal("1.00"),
            currency=rc.currency,
            direction=direction,
            status="BOOK",
            description=raw,
            creditor_name=raw if direction == "DBIT" else None,
            debtor_name=raw if direction == "CRDT" else None,
        )
        key, _ = extract_counterparty(movement, use_brand_aliases=True)
        if key:
            keys.add(key)
    return keys


def _is_users(rc: RecurringCharge) -> bool:
    return rc.source == "manual" or rc.is_user_modified


def _merchant_pattern(rc: RecurringCharge) -> str:
    return normalize_merchant_query(
        rc.match_merchant_pattern or rc.merchant_key or rc.display_name
    )


def _pattern_matches(pattern: str, merchant_key: str) -> bool:
    """One of the names has all the words of the other, in the same order."""
    if not pattern or not merchant_key:
        return False
    ours, theirs = f" {pattern} ", f" {merchant_key} "
    return ours in theirs or theirs in ours


def _close(a: Decimal, b: Decimal, share: str = "0.15", least: Decimal = _ONE) -> bool:
    return abs(a - b) <= max(least, b * Decimal(share))


# ---------------------------------------------------------------------------
# Matching
# ---------------------------------------------------------------------------


class Matcher:
    """Recognise the detected series that are already stored, best evidence first.

    ``series`` and ``rejected`` hold the result, by position in the detected list. What
    is in neither of them is new.
    """

    def __init__(
        self, detected: list[DetectedSeries], ledger: Ledger, fx: FxTable
    ) -> None:
        self.detected = detected
        self.ledger = ledger
        self.fx = fx
        self.series: dict[int, RecurringCharge] = {}
        self.rejected: set[int] = set()
        self._taken: set[uuid.UUID] = set()
        # Rejected series that are still being charged as one of the detected ones.
        self._seen_rejected: set[uuid.UUID] = set()

        shared = self._shared_payments()
        for index, rc in shared:
            if rc.status != "rejected":
                self._assign(index, rc)
        for index, rc in shared:
            if rc.status == "rejected" and index not in self.series:
                self._seen_rejected.add(rc.id)
                self._reject_unless_created_by_hand(index)
        self._by_key()
        self._by_legacy_row()
        self._by_rejected_row()
        self._by_users_series()

    def pending(self) -> list[tuple[int, DetectedSeries]]:
        return [
            (index, d)
            for index, d in enumerate(self.detected)
            if index not in self.series and index not in self.rejected
        ]

    def _available(self, rc: RecurringCharge) -> bool:
        # A series that absorbed others may be paid under several names.
        return rc.id not in self._taken or bool(self.ledger.absorbed[rc.id])

    def _assign(self, index: int, rc: RecurringCharge) -> None:
        if index not in self.series and self._available(rc):
            self.series[index] = rc
            self._taken.add(rc.id)

    # -- Payments in common -------------------------------------------------

    def _shared_payments(self) -> list[tuple[int, RecurringCharge]]:
        """Pairs with payments in common, the ones that share more of them first."""
        by_hand = {
            link.occurrence.transaction_id
            for links in self.ledger.links.values()
            for link in links
            if link.occurrence.match_method != "auto"
        }
        found: list[tuple[int, bool, int, RecurringCharge]] = []
        for index, d in enumerate(self.detected):
            owners: Counter[uuid.UUID] = Counter()
            for transaction_id in map(uuid.UUID, d.transaction_ids):
                owner = self.ledger.owner.get(transaction_id)
                # What the user linked does not make another merchant the same one.
                if owner is not None and (
                    transaction_id not in by_hand or self._same_payee(owner, d)
                ):
                    owners[owner.id] += 1
            for charge_id, shared in owners.items():
                rc = self.ledger.by_id[charge_id]
                # A few payments in common do not make another merchant the same.
                if rc.direction == d.direction and (
                    self._same_payee(rc, d) or shared * 2 >= len(d.transaction_ids)
                ):
                    found.append((shared, rc.series_key == d.series_key, index, rc))
        found.sort(key=lambda item: (-item[0], not item[1], item[2]))
        return [(index, rc) for _shared, _same_key, index, rc in found]

    def _same_payee(self, rc: RecurringCharge, d: DetectedSeries) -> bool:
        keys = {rc.merchant_key}
        keys.update(other.merchant_key for other in self.ledger.absorbed[rc.id])
        if is_legacy_row(rc):
            keys |= legacy_merchant_keys(rc)
        return d.merchant_key in keys or (
            _is_users(rc) and _pattern_matches(_merchant_pattern(rc), d.merchant_key)
        )

    def _reject_unless_created_by_hand(self, index: int) -> None:
        """The user rejected this series, unless they created it again themselves."""
        d = self.detected[index]
        for rc in self.ledger.live:
            if (
                rc.source == "manual"
                and self._available(rc)
                and self._fits_users_series(rc, d)
                and _close(d.expected_amount_eur, self._eur(rc, d), "0.05", _HALF)
            ):
                self._assign(index, rc)
                return
        self.rejected.add(index)

    # -- Nothing in common --------------------------------------------------

    def _eur(self, rc: RecurringCharge, d: DetectedSeries) -> Decimal:
        return self.fx.to_eur(abs(rc.amount), rc.currency, d.last_seen_date)

    def _continues(self, rc: RecurringCharge, d: DetectedSeries) -> bool:
        """Two series charged during the same months are not the same one."""
        return not self.ledger.links_of(rc) or d.first_seen_date > rc.last_seen_date

    def _by_key(self) -> None:
        by_key = {
            candidate.series_key: rc
            for rc in self.ledger.live
            for candidate in (rc, *self.ledger.absorbed[rc.id])
            if candidate.series_key and not is_legacy_row(candidate)
        }
        for index, d in self.pending():
            rc = by_key.get(d.series_key)
            if (
                rc is not None
                and self._continues(rc, d)
                and _close(d.expected_amount_eur, self._eur(rc, d), "0.85")
            ):
                self._assign(index, rc)

    def _by_legacy_row(self) -> None:
        """Rows of the first version: one per merchant, and without payments."""
        pending = self.pending()
        merchants = Counter((d.merchant_key, d.direction) for _, d in pending)
        pairs: list[tuple[bool, Decimal, bool, int, RecurringCharge]] = []
        for rc in self.ledger.live:
            if not is_legacy_row(rc) or self.ledger.links_of(rc):
                continue
            keys = legacy_merchant_keys(rc)
            for index, d in pending:
                if rc.direction != d.direction or d.merchant_key not in keys:
                    continue
                amount = self._eur(rc, d)
                if is_gateway_key(d.merchant_key):
                    plausible = _close(d.expected_amount_eur, amount, "0.25")
                else:
                    # The bill of the only series of a merchant may vary a lot.
                    plausible = merchants[d.merchant_key, d.direction] == 1 or _close(
                        d.expected_amount_eur, amount, "0.85"
                    )
                if plausible:
                    pairs.append(
                        (
                            rc.merchant_key != d.merchant_key,
                            abs(amount - d.expected_amount_eur),
                            not rc.user_confirmed,
                            index,
                            rc,
                        )
                    )
        pairs.sort(key=lambda pair: pair[:4])
        for *_order, index, rc in pairs:
            self._assign(index, rc)

    def _by_rejected_row(self) -> None:
        rows = [
            rc
            for rc in self.ledger.charges
            if rc.status == "rejected" and rc.id not in self._seen_rejected
        ]
        for index, d in self.pending():
            if any(self._still_rejected(rc, d) for rc in rows):
                self.rejected.add(index)

    def _still_rejected(self, rc: RecurringCharge, d: DetectedSeries) -> bool:
        """True if ``d`` is what the user rejected, now without its old payments.

        Another series of the same merchant is not: it was charged at the same time, or
        for another amount.
        """
        if rc.direction != d.direction:
            return False
        same_merchant = rc.merchant_key == d.merchant_key
        if is_legacy_row(rc):
            if same_merchant:
                return True
            if d.merchant_key not in legacy_merchant_keys(rc):
                return False
        elif not same_merchant or not self._continues(rc, d):
            return False
        return rc.periodicity == d.periodicity and _close(
            d.expected_amount_eur, self._eur(rc, d)
        )

    def _by_users_series(self) -> None:
        for index, d in self.pending():
            for rc in self.ledger.live:
                if self._available(rc) and self._fits_users_series(rc, d):
                    self._assign(index, rc)
                    break

    def _fits_users_series(self, rc: RecurringCharge, d: DetectedSeries) -> bool:
        """True if ``d`` is the series that the user described or edited."""
        if (
            not _waits_for_payments(rc)
            or rc.direction != d.direction
            or rc.periodicity != d.periodicity
            or not _pattern_matches(_merchant_pattern(rc), d.merchant_key)
            or not self._continues(rc, d)
        ):
            return False
        if rc.match_amount_min is not None or rc.match_amount_max is not None:
            return _in_match_range(rc, d.expected_amount)
        return _close(d.expected_amount_eur, self._eur(rc, d), "0.25")


# ---------------------------------------------------------------------------
# Loose payments
# ---------------------------------------------------------------------------


def _waits_for_payments(rc: RecurringCharge) -> bool:
    """True for a series of the user that can still receive payments."""
    return (
        _is_users(rc)
        and rc.status not in ("suspended", "rejected")
        and rc.end_reason not in ("installment_completed", "merged")
    )


def _in_match_range(rc: RecurringCharge, amount: Decimal) -> bool:
    if rc.match_amount_min is not None and amount < rc.match_amount_min:
        return False
    return rc.match_amount_max is None or amount <= rc.match_amount_max


def claim_loose_payments(
    rc: RecurringCharge,
    ledger: Ledger,
    movements: Iterable[Txn],
    merchant_keys: dict[str, str],
    reserved: Collection[str] = (),
) -> list[Txn]:
    """Movements without a series that pay one of the user, at most one per cycle.

    Two payments are enough neither for detection nor for a series whose day has just
    changed, so these series also look for their payments one by one.
    """
    if not _waits_for_payments(rc):
        return []
    pattern = _merchant_pattern(rc)
    by_range = rc.match_amount_min is not None or rc.match_amount_max is not None
    period = PERIOD_DAYS.get(rc.periodicity, 30)
    paid = {_cycles_from_next(rc, day)[0] for day in ledger.dates_of(rc)}
    # By definition, the next one is not paid yet.
    paid.discard(0)

    best: dict[int, tuple[Decimal, int, Txn]] = {}
    for movement in movements:
        if (
            movement.direction != rc.direction
            or movement.id in reserved
            or not _pattern_matches(pattern, merchant_keys.get(movement.id, ""))
        ):
            continue
        transaction_id = uuid.UUID(movement.id)
        if transaction_id in ledger.owner or (rc.id, transaction_id) in ledger.excluded:
            continue
        amount = abs(movement.amount)
        if by_range:
            same_amount = _in_match_range(rc, amount)
            if not same_amount:
                continue
        elif movement.currency != rc.currency or not _close(amount, rc.amount, "0.25"):
            continue
        else:
            same_amount = _close(amount, rc.amount, "0.05", _HALF)
            # A bill or a subscription changes its price. The payments of a plan do not.
            if rc.is_installment and not same_amount:
                continue
        cycle, days_off = _cycles_from_next(rc, movement.date)
        # The day may move if the amount does not, but not both at once.
        if cycle in paid or (days_off > max(2, period // 3) and not same_amount):
            continue
        candidate = (abs(amount - rc.amount), days_off, movement)
        if cycle not in best or candidate[:2] < best[cycle][:2]:
            best[cycle] = candidate
    return [movement for _difference, _days, movement in best.values()]


def _cycles_from_next(rc: RecurringCharge, day: date) -> tuple[int, int]:
    """Closest due date to ``day``: cycles from the next one, and days of difference."""
    due = covered_cycle(
        rc.next_predicted_date, rc.periodicity, rc.anchor_type, rc.anchor_value
    )
    months = PERIOD_MONTHS.get(rc.periodicity, 1)
    period = PERIOD_DAYS.get(rc.periodicity, 30)
    if months:
        guess = ((day.year - due.year) * 12 + day.month - due.month) // months
        dates = {
            n: add_months_clamped(due, n * months) for n in range(guess - 1, guess + 3)
        }
    else:
        guess = (day - due).days // period
        dates = {
            n: due + timedelta(days=n * period) for n in range(guess - 1, guess + 3)
        }
    cycle = min(dates, key=lambda n: (abs((dates[n] - day).days), n))
    return cycle, abs((dates[cycle] - day).days)
