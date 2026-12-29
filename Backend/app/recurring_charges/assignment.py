"""The only way to assign a payment to a recurring series.

Detection, manual series, creating a series from a movement and linking by hand all end
here, so there is a single set of rules for the dates, counters and status of a series.
"""

from __future__ import annotations

import uuid
from collections.abc import Collection, Iterable
from dataclasses import dataclass
from datetime import date

from sqlalchemy.ext.asyncio import AsyncSession

from app.recurring_charges.detector import (
    AUTO_CONFIRM_MIN_PAYMENTS,
    PERIOD_MONTHS,
    DetectedSeries,
    adjust_weekend_tink,
    apply_lifecycle_status,
    compute_next_date_from_rule,
    covered_cycle,
    has_enough_evidence,
)
from app.recurring_charges.models import RecurringCharge, RecurringOccurrence

# Fields that detection updates together: the user fixes all of them or none.
NAME_FIELDS = frozenset({"display_name"})
AMOUNT_FIELDS = frozenset(
    {"amount", "amount_min", "amount_max", "amount_type", "currency"}
)
SCHEDULE_FIELDS = frozenset(
    {
        "periodicity",
        "next_predicted_date",
        "anchor_type",
        "anchor_value",
        "weekend_mode",
    }
)
CATEGORY_FIELDS = frozenset({"category_id"})


@dataclass(frozen=True)
class Payment:
    """A movement that is going to be linked to a series."""

    transaction_id: uuid.UUID
    date: date


def fixed_by_user(rc: RecurringCharge, fields: Collection[str]) -> bool:
    """True if detection must respect the current value of these fields."""
    if rc.source == "manual":
        return True
    if not rc.is_user_modified:
        return False
    # Modified, but without saying what: respect everything.
    return rc.edited_fields is None or not set(fields).isdisjoint(rc.edited_fields)


def link_payments(
    db: AsyncSession,
    rc: RecurringCharge,
    payments: Iterable[Payment],
    *,
    method: str,
    linked: Iterable[date],
    today: date,
    detected: DetectedSeries | None = None,
) -> list[RecurringOccurrence]:
    """Link the payments to the series and update everything that depends on them.

    ``linked`` are the dates of the payments that it already had. The caller flushes.
    """
    new = list(payments)
    dates = sorted([*linked, *(payment.date for payment in new)])
    # A payment may move the day of the series: expected is what it said before.
    was_known = bool(rc.occurrence_count) or rc.source == "manual"
    expected = [_expected_date(rc, p.date, dates) for p in new] if was_known else []
    added = [
        RecurringOccurrence(
            user_id=rc.user_id,
            charge_id=rc.id,
            transaction_id=payment.transaction_id,
            match_method=method,
            expected_amount=detected.expected_amount if detected else rc.amount,
        )
        for payment in new
    ]
    db.add_all(added)
    refresh_series(rc, dates, today, detected=detected)
    if not was_known:
        expected = [_expected_date(rc, p.date, dates) for p in new]
    for occurrence, day in zip(added, expected, strict=True):
        occurrence.expected_date = day
    return added


def _expected_date(
    rc: RecurringCharge, paid_on: date, dates: list[date]
) -> date | None:
    """Day on which the series should have been charged, instead of ``paid_on``."""
    if PERIOD_MONTHS.get(rc.periodicity, 1):
        due = covered_cycle(paid_on, rc.periodicity, rc.anchor_type, rc.anchor_value)
        if rc.anchor_type in ("END_OF_MONTH", "LAST_BUSINESS_DAY"):
            return due
        return adjust_weekend_tink(due, rc.weekend_mode)
    # Counted in days: from the payment before. Nothing says when to expect the first.
    previous = max((day for day in dates if day < paid_on), default=None)
    return _next_after(rc, previous) if previous else None


def refresh_series(
    rc: RecurringCharge,
    dates: Iterable[date],
    today: date,
    *,
    detected: DetectedSeries | None = None,
) -> None:
    """Recompute dates, counters and status from the payments linked to the series.

    Running it again with the same payments on the same day changes nothing.
    """
    paid = sorted(dates)
    previous_last = rc.last_seen_date if rc.occurrence_count else None
    if detected is not None:
        _copy_detected(rc, detected)
    if paid:
        rc.occurrence_count = len(paid)
        rc.first_seen_date = paid[0]
        rc.last_seen_date = paid[-1]
        _reschedule(rc, previous_last, detected)
    _delay_until_resumed(rc)
    arrived = bool(paid) and (previous_last is None or paid[-1] > previous_last)
    _update_status(rc, paid, today, arrived=arrived, detected=detected)


def forget_payments(rc: RecurringCharge, removed: date, today: date) -> None:
    """The last payment of the series was unlinked: expect that cycle again."""
    rc.occurrence_count = 0
    rc.first_seen_date = None
    rc.next_predicted_date = min(
        rc.next_predicted_date,
        covered_cycle(removed, rc.periodicity, rc.anchor_type, rc.anchor_value),
    )
    rc.last_seen_date = rc.next_predicted_date
    if rc.is_installment:
        rc.installment_paid = 0
    refresh_series(rc, (), today)


def resume_status(rc: RecurringCharge) -> str:
    """Status of a series when its disconnected bank is back."""
    if rc.paused_at is not None:
        return "paused"
    if rc.needs_review:
        return "suggested"
    if rc.user_confirmed or has_enough_evidence(rc.occurrence_count, rc.confidence):
        return "active"
    return "suggested"


def _copy_detected(rc: RecurringCharge, detected: DetectedSeries) -> None:
    """Update what the user has not fixed with what detection sees now."""
    if not fixed_by_user(rc, NAME_FIELDS):
        rc.display_name = detected.display_name
    if not fixed_by_user(rc, AMOUNT_FIELDS):
        rc.amount = detected.expected_amount
        rc.amount_min = detected.amount_min
        rc.amount_max = detected.amount_max
        rc.amount_type = detected.amount_type
        rc.currency = detected.currency
    if not fixed_by_user(rc, SCHEDULE_FIELDS):
        rc.periodicity = detected.periodicity
        rc.anchor_type = detected.anchor_type
        rc.anchor_value = detected.anchor_value
        rc.weekend_mode = detected.weekend_mode
    if detected.price_changed and detected.price_changed_at:
        rc.previous_amount = detected.previous_amount
        rc.price_changed_at = detected.price_changed_at
    if rc.source == "auto":
        rc.confidence = detected.confidence
        rc.signals = detected.signals or None


def _next_after(rc: RecurringCharge, day: date) -> date:
    return compute_next_date_from_rule(
        day, rc.periodicity, rc.anchor_type, rc.anchor_value, rc.weekend_mode
    )


def _reschedule(
    rc: RecurringCharge, previous_last: date | None, detected: DetectedSeries | None
) -> None:
    last = rc.last_seen_date
    fixed = fixed_by_user(rc, SCHEDULE_FIELDS)
    if detected is not None and not fixed and last == detected.last_seen_date:
        rc.next_predicted_date = detected.next_expected_date
    elif last != previous_last or (detected is not None and not fixed):
        following = _next_after(rc, last)
        if fixed and (previous_last is None or last > previous_last):
            # An old payment does not bring forward the date that the user wrote.
            following = max(following, rc.next_predicted_date)
        rc.next_predicted_date = following


def _delay_until_resumed(rc: RecurringCharge) -> None:
    """Nothing is expected for the time that the series was stopped."""
    while rc.resumed_at is not None and rc.next_predicted_date < rc.resumed_at:
        following = _next_after(rc, rc.next_predicted_date)
        if following <= rc.next_predicted_date:
            return
        rc.next_predicted_date = following


def _update_status(
    rc: RecurringCharge,
    paid: list[date],
    today: date,
    *,
    arrived: bool,
    detected: DetectedSeries | None,
) -> None:
    if rc.status in ("rejected", "suspended"):
        return
    if rc.status == "paused":
        if not arrived or rc.paused_at is None or paid[-1] <= rc.paused_at:
            return
        rc.status = "active"
        rc.paused_at = None
        rc.end_reason = None
    elif rc.status == "ended" and rc.end_reason == "installment_completed":
        if _installments_completed(rc, paid):
            return
        # The plan was corrected, or a payment was not one of its own: more to come.
        rc.status = resume_status(rc)
        rc.ended_at = None
        rc.end_reason = None
    elif rc.status == "ended":
        if not arrived or rc.end_reason == "merged":
            return
        if rc.end_reason == "user_cancelled":
            if rc.ended_at is not None and paid[-1] <= rc.ended_at:
                return
            # The user said that it was over, and it is being charged again.
            rc.needs_review = True
            rc.user_confirmed = False
        # Otherwise it only looked finished because its payments arrived late.
        rc.status = resume_status(rc)
        rc.ended_at = None
        rc.end_reason = None

    status = apply_lifecycle_status(
        _base_status(rc, paid, detected),
        rc.periodicity,
        rc.next_predicted_date,
        today,
    )
    if _installments_completed(rc, paid):
        status = "ended"
        rc.end_reason = "installment_completed"
        rc.ended_at = rc.last_seen_date
    elif status == "ended":
        rc.end_reason = "auto_lapsed"
        rc.ended_at = today
    rc.status = status


def _base_status(
    rc: RecurringCharge, paid: list[date], detected: DetectedSeries | None
) -> str:
    """``active`` or ``suggested``, before looking at how late the next payment is."""
    if rc.needs_review:
        return "suggested"
    if rc.user_confirmed or rc.source == "manual":
        return "active"
    was_active = rc.status in ("active", "overdue")
    if was_active and rc.is_user_modified:
        return "active"
    enough = len(paid) >= AUTO_CONFIRM_MIN_PAYMENTS
    if detected is not None:
        return "active" if detected.auto_confirmed and enough else "suggested"
    # Without payments there is nothing to correct what was known.
    return "active" if was_active and (enough or not paid) else "suggested"


def _installments_completed(rc: RecurringCharge, paid: list[date]) -> bool:
    if not rc.is_installment or rc.installment_total is None:
        return False
    start = rc.installment_start_date or rc.first_seen_date or rc.last_seen_date
    rc.installment_start_date = start
    if paid:
        rc.installment_paid = sum(1 for day in paid if day >= start)
    elif rc.installment_paid is None:
        rc.installment_paid = rc.occurrence_count
    return (rc.installment_paid or 0) >= rc.installment_total
