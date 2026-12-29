"""Recurring charges service — Option C orchestration, occurrences, and API."""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from collections import Counter
from collections.abc import Collection, Sequence
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal

from fastapi import HTTPException, status
from sqlalchemy import delete as sa_delete
from sqlalchemy import or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.banking.models import BankAccount, BankConnection
from app.categories.models import Category
from app.core.logging_utils import mask_iban, opaque_ref
from app.exchange_rates.models import ExchangeRate
from app.exchange_rates.service import Rates, load_rates
from app.recurring_charges.assignment import (
    CATEGORY_FIELDS,
    SCHEDULE_FIELDS,
    Payment,
    fixed_by_user,
    forget_payments,
    link_payments,
    refresh_series,
    resume_status,
)
from app.recurring_charges.detector import (
    ColdStartHint,
    DetectedSeries,
    FxTable,
    compute_next_date_from_rule,
    detect_cold_start_hints,
    detect_option_c,
    last_day_of_month,
    lifecycle_thresholds,
)
from app.recurring_charges.models import (
    RecurringCharge,
    RecurringExclusion,
    RecurringOccurrence,
)
from app.recurring_charges.normalization import (
    Direction,
    Txn,
    extract_counterparty,
    normalize_merchant_query,
)
from app.recurring_charges.reconciliation import (
    Ledger,
    Link,
    Matcher,
    claim_loose_payments,
    is_legacy_row,
    legacy_merchant_keys,
)
from app.recurring_charges.schemas import (
    ColdStartHintResponse,
    RecurringChargeResponse,
    RecurringCreateRequest,
    RecurringDetailResponse,
    RecurringListResponse,
    RecurringOccurrenceResponse,
    RecurringPaymentResponse,
    RecurringSummaryResponse,
    RecurringUpdateRequest,
    UpcomingRecurringResponse,
)
from app.transactions.models import Transaction
from app.transfers.service import is_transfer

logger = logging.getLogger(__name__)

# Paid only from banks that the user disconnected. It is not shown, but it keeps what
# the user decided about it, and comes back with the bank.
SUSPENDED = "suspended"

_CENT = Decimal("0.01")
_ZERO = Decimal("0.00")

_MONTHLY_FACTORS: dict[str, Decimal] = {
    "WEEKLY": Decimal("52") / Decimal("12"),
    "BIWEEKLY": Decimal("26") / Decimal("12"),
    "SEMI_MONTHLY": Decimal("2"),
    "MONTHLY": Decimal("1"),
    "BIMONTHLY": Decimal("0.5"),
    "QUARTERLY": Decimal("1") / Decimal("3"),
    "SEMIANNUAL": Decimal("1") / Decimal("6"),
    "ANNUAL": Decimal("1") / Decimal("12"),
}

_ANNUAL_FACTORS: dict[str, Decimal] = {
    "WEEKLY": Decimal("52"),
    "BIWEEKLY": Decimal("26"),
    "SEMI_MONTHLY": Decimal("24"),
    "MONTHLY": Decimal("12"),
    "BIMONTHLY": Decimal("6"),
    "QUARTERLY": Decimal("4"),
    "SEMIANNUAL": Decimal("2"),
    "ANNUAL": Decimal("1"),
}

_DEFAULT_ANCHOR_TYPE: dict[str, str] = {
    "WEEKLY": "FIXED_DOW",
    "BIWEEKLY": "FIXED_DOW",
    "SEMI_MONTHLY": "SEMI_MONTHLY",
    "MONTHLY": "FIXED_DOM",
    "BIMONTHLY": "FIXED_DOM",
    "QUARTERLY": "FIXED_DOM",
    "SEMIANNUAL": "FIXED_DOM",
    "ANNUAL": "FIXED_MONTH_DAY",
}


# ---------------------------------------------------------------------------
# Pure CPU helpers (run via asyncio.to_thread)
# ---------------------------------------------------------------------------


def _run_detection(
    txns: list[Txn],
    as_of: date,
    fx: FxTable,
    unlinked: dict[str, set[str]],
) -> tuple[list[DetectedSeries], set[str], dict[str, str]]:
    """Run Option C detection and extract merchant keys in a worker thread.

    ``unlinked`` maps a movement to the merchants of the series that the user took it
    out of: it is no longer evidence of a series of those merchants.
    """
    active_merchants: set[str] = set()
    txn_keys: dict[str, str] = {}
    cache: dict[
        tuple[str, str | None, str | None, str | None, str | None], tuple[str, str]
    ] = {}
    for t in txns:
        ck = (
            t.direction,
            t.creditor_name,
            t.debtor_name,
            t.description,
            t.bank_transaction_code,
        )
        cached = cache.get(ck)
        if cached is None:
            cached = extract_counterparty(t, use_brand_aliases=True)
            cache[ck] = cached
        mk = cached[0]
        if mk:
            active_merchants.add(mk)
            txn_keys[t.id] = mk
    evidence = [t for t in txns if txn_keys.get(t.id) not in unlinked.get(t.id, ())]
    detected = detect_option_c(evidence, as_of, fx)
    return detected, active_merchants, txn_keys


def _merchant_keys(
    rows: Sequence[tuple[str, str | None, str | None, str | None, str | None]],
) -> set[str]:
    """CPU-bound counterparty key extraction for T3.5 fallback suspension."""
    keys: set[str] = set()
    for direction, creditor, debtor, description, btc in rows:
        dir_val: Direction = "CRDT" if direction == "CRDT" else "DBIT"
        dummy = Txn(
            id="",
            account_id="",
            bank_name="",
            connection_status="active",
            date=date.min,
            value_date=None,
            amount=Decimal("-1.00") if dir_val == "DBIT" else Decimal("1.00"),
            currency="EUR",
            direction=dir_val,
            status="BOOK",
            description=description,
            creditor_name=creditor,
            debtor_name=debtor,
            bank_transaction_code=btc,
        )
        mk, _ = extract_counterparty(dummy, use_brand_aliases=True)
        if mk:
            keys.add(mk)
    return keys


# ---------------------------------------------------------------------------
# DB loading helpers
# ---------------------------------------------------------------------------


async def _load_fx_table(db: AsyncSession, txns: list[Txn]) -> FxTable:
    """Load ECB exchange rates needed for EUR-equivalent detection in 1 query."""
    non_eur = sorted({t.currency for t in txns if t.currency != "EUR"})
    if not non_eur:
        return FxTable()
    max_day = max(t.date for t in txns)
    rows = (
        await db.execute(
            select(
                ExchangeRate.currency,
                ExchangeRate.rate_date,
                ExchangeRate.rate,
            ).where(
                ExchangeRate.currency.in_(non_eur),
                ExchangeRate.rate_date <= max_day,
            )
        )
    ).all()
    return FxTable([(cur, day, rate) for cur, day, rate in rows])


async def _paid_merchants(
    db: AsyncSession, user_id: uuid.UUID, *, disconnected: bool
) -> set[str]:
    """Counterparty keys on disconnected connections, or on active ones."""
    rows = (
        await db.execute(
            select(
                Transaction.credit_debit_indicator,
                Transaction.creditor_name,
                Transaction.debtor_name,
                Transaction.description,
                Transaction.bank_transaction_code,
            )
            .join(BankAccount, Transaction.account_id == BankAccount.id)
            .join(BankConnection, BankAccount.connection_id == BankConnection.id)
            .where(
                Transaction.user_id == user_id,
                Transaction.status == "BOOK",
                Transaction.amount != 0,
                ~is_transfer(),
                BankConnection.status == "disconnected"
                if disconnected
                else BankConnection.status != "disconnected",
            )
            .distinct()
        )
    ).all()
    return await asyncio.to_thread(_merchant_keys, [tuple(r) for r in rows])


async def _load_charges(db: AsyncSession, user_id: uuid.UUID) -> list[RecurringCharge]:
    """All recurring charges of the user across every lifecycle status."""
    rows = await db.scalars(
        select(RecurringCharge).where(RecurringCharge.user_id == user_id)
    )
    return list(rows.all())


async def _load_ledger(db: AsyncSession, user_id: uuid.UUID) -> Ledger:
    """The series of the user with their payments, also from disconnected banks."""
    rows = (
        await db.execute(
            select(
                RecurringOccurrence,
                BankConnection.status,
                Transaction.date,
            )
            .join(Transaction, RecurringOccurrence.transaction_id == Transaction.id)
            .join(BankAccount, Transaction.account_id == BankAccount.id)
            .join(BankConnection, BankAccount.connection_id == BankConnection.id)
            .where(RecurringOccurrence.user_id == user_id)
        )
    ).all()
    links: dict[uuid.UUID, list[Link]] = {}
    for occurrence, connection_status, day in rows:
        links.setdefault(occurrence.charge_id, []).append(
            Link(occurrence, day, disconnected=connection_status == "disconnected")
        )
    excluded = await db.execute(
        select(RecurringExclusion.charge_id, RecurringExclusion.transaction_id).where(
            RecurringExclusion.user_id == user_id,
            RecurringExclusion.charge_id.is_not(None),
        )
    )
    return Ledger(
        charges=await _load_charges(db, user_id),
        links=links,
        excluded={(charge_id, txn_id) for charge_id, txn_id in excluded.all()},
    )


async def _suspend_exclusive(
    db: AsyncSession,
    user_id: uuid.UUID,
    ledger: Ledger,
    active_merchants: set[str],
) -> None:
    """Suspend auto series paid only from disconnected banks; resume reconnected ones.

    Manual series (source == 'manual') and series with no linked or disconnected
    movements are never suspended.
    """
    kept = [
        c
        for c in ledger.charges
        if c.source == "auto" and c.status not in ("rejected", "ended")
    ]
    if not kept:
        return

    fallback_keys: dict[uuid.UUID, set[str]] = {}
    fallback_candidates: list[RecurringCharge] = []
    for c in kept:
        if ledger.links_of(c):
            continue
        keys = legacy_merchant_keys(c) if is_legacy_row(c) else {c.merchant_key}
        fallback_keys[c.id] = keys
        if not (keys & active_merchants):
            fallback_candidates.append(c)

    disconnected_merchants: set[str] = set()
    if fallback_candidates:
        disconnected_merchants = await _paid_merchants(db, user_id, disconnected=True)

    for charge in kept:
        linked = ledger.links_of(charge)
        if linked:
            if all(link.disconnected for link in linked):
                charge.status = SUSPENDED
            elif charge.status == SUSPENDED:
                charge.status = resume_status(charge)
        else:
            cand_keys = fallback_keys.get(charge.id, {charge.merchant_key})
            if cand_keys & (disconnected_merchants - active_merchants):
                charge.status = SUSPENDED
            elif charge.status == SUSPENDED and (cand_keys & active_merchants):
                charge.status = resume_status(charge)


# ---------------------------------------------------------------------------
# Reconciliation helpers
# ---------------------------------------------------------------------------


def _infer_category_id(
    txn_ids: list[uuid.UUID], txns_by_id: dict[uuid.UUID, Txn]
) -> uuid.UUID | None:
    cats = [txns_by_id[tid].category_id for tid in txn_ids if tid in txns_by_id]
    known = [cat for cat in cats if cat is not None]
    if not known:
        return None
    return uuid.UUID(Counter(known).most_common(1)[0][0])


def _unique_series_key(desired: str, taken: set[str]) -> str:
    candidate = desired[:160]
    suffix = 2
    while candidate in taken:
        candidate = f"{desired[:154]}#{suffix}"
        suffix += 1
    taken.add(candidate)
    return candidate


# ---------------------------------------------------------------------------
# Main detection + persistence pipeline
# ---------------------------------------------------------------------------


async def _load_movements(db: AsyncSession, user_id: uuid.UUID) -> list[Txn]:
    """Booked movements of the connected banks that are not transfers."""
    raw_rows = (
        await db.execute(
            select(
                Transaction.id,
                Transaction.account_id,
                BankConnection.bank_name,
                BankConnection.status,
                Transaction.date,
                Transaction.value_date,
                Transaction.amount,
                Transaction.currency,
                Transaction.credit_debit_indicator,
                Transaction.status,
                Transaction.description,
                Transaction.creditor_name,
                Transaction.debtor_name,
                Transaction.bank_transaction_code,
                Transaction.merchant_category_code,
                Transaction.category_id,
                Category.name,
            )
            .join(BankAccount, Transaction.account_id == BankAccount.id)
            .join(BankConnection, BankAccount.connection_id == BankConnection.id)
            .outerjoin(Category, Transaction.category_id == Category.id)
            .where(
                Transaction.user_id == user_id,
                Transaction.status == "BOOK",
                Transaction.amount != 0,
                ~is_transfer(),
                BankConnection.status != "disconnected",
            )
        )
    ).all()
    return [
        Txn(
            id=str(row[0]),
            account_id=str(row[1]),
            bank_name=row[2],
            connection_status=row[3],
            date=row[4],
            value_date=row[5],
            amount=row[6],
            currency=row[7],
            direction="CRDT" if row[8] == "CRDT" else "DBIT",
            status=row[9],
            description=row[10],
            creditor_name=row[11],
            debtor_name=row[12],
            bank_transaction_code=row[13],
            merchant_category_code=row[14],
            category_id=str(row[15]) if row[15] is not None else None,
            category_name=row[16],
        )
        for row in raw_rows
    ]


async def detect_and_upsert(
    db: AsyncSession, user_id: uuid.UUID, *, as_of: date | None = None
) -> None:
    """Run detection on the movements of the user and reconcile it with what is stored.

    Running it again without new movements changes nothing. Whatever the user decided
    stays: edited fields, unlinked payments, and rejected, paused, reactivated, merged
    or ended series.
    """
    t0 = time.perf_counter()
    today = as_of or date.today()

    txns = await _load_movements(db, user_id)
    txns_by_id = {uuid.UUID(t.id): t for t in txns}
    fx = await _load_fx_table(db, txns)
    ledger = await _load_ledger(db, user_id)

    unlinked: dict[str, set[str]] = {}
    for charge_id, txn_id in ledger.excluded:
        series = ledger.by_id.get(charge_id) if charge_id else None
        # A series described by the user takes payments that may belong to another one.
        if series is not None and series.source == "auto":
            unlinked.setdefault(str(txn_id), set()).update(
                {series.merchant_key},
                {other.merchant_key for other in ledger.absorbed[series.id]},
            )

    detected, active_merchants, txn_keys = await asyncio.to_thread(
        _run_detection, txns, today, fx, unlinked
    )
    await _suspend_exclusive(db, user_id, ledger, active_merchants)

    matcher = Matcher(detected, ledger, fx)
    found: dict[uuid.UUID, list[DetectedSeries]] = {}
    for index, rc in matcher.series.items():
        found.setdefault(rc.id, []).append(detected[index])

    # Release first what is no longer in a series: another one may need it.
    for charge_id, group in found.items():
        await _release_stale_payments(db, ledger, ledger.by_id[charge_id], group)
    await db.flush()
    for charge_id, group in found.items():
        rc = ledger.by_id[charge_id]
        _adopt_identity(rc, group, ledger)
        _link_detected(db, ledger, rc, group, txns_by_id, today)

    rejected = [detected[index] for index in matcher.rejected]
    reserved = {txn_id for d in rejected for txn_id in d.transaction_ids}
    for rc in ledger.live:
        loose = claim_loose_payments(rc, ledger, txns, txn_keys, reserved)
        if loose:
            _link_to_series(
                db, ledger, rc, [(uuid.UUID(t.id), t.date) for t in loose], today
            )
        elif rc.id not in found:
            if _is_forgotten_legacy(rc, ledger):
                rc.status = "ended"
                rc.end_reason = "auto_lapsed"
                rc.ended_at = today
            else:
                refresh_series(rc, ledger.dates_of(rc), today)

    taken_keys = {
        rc.series_key
        for rc in ledger.charges
        if rc.series_key and rc.status != "rejected"
    }
    for _index, d in matcher.pending():
        free = [t for t in d.transaction_ids if ledger.is_free(uuid.UUID(t))]
        # The rest of a series that already has most of its payments is not a new one.
        if len(free) < 2 or len(free) * 2 <= len(d.transaction_ids):
            continue
        last_txn = txns_by_id[uuid.UUID(d.transaction_ids[-1])]
        rc = RecurringCharge(
            id=uuid.uuid4(),
            user_id=user_id,
            series_key=_unique_series_key(d.series_key, taken_keys),
            merchant_key=d.merchant_key,
            direction=d.direction,
            source="auto",
            account_id=uuid.UUID(last_txn.account_id),
            status="suggested",
            user_confirmed=False,
            needs_review=False,
            is_user_modified=False,
            is_installment=False,
            occurrence_count=0,
            last_seen_date=d.last_seen_date,
            next_predicted_date=d.next_expected_date,
        )
        db.add(rc)
        ledger.add(rc)
        _link_detected(db, ledger, rc, [d], txns_by_id, today)

    await db.flush()
    elapsed_ms = int((time.perf_counter() - t0) * 1000)
    logger.info(
        "recurring_detection_done user=%s txns=%d series=%d elapsed_ms=%d",
        opaque_ref(user_id),
        len(txns),
        len(detected),
        elapsed_ms,
    )


def _is_forgotten_legacy(rc: RecurringCharge, ledger: Ledger) -> bool:
    """A guess of the first version that detection does not see and nobody confirmed."""
    return (
        is_legacy_row(rc)
        and rc.source == "auto"
        and rc.status == "suggested"
        and not rc.user_confirmed
        and not rc.is_user_modified
        and not ledger.links_of(rc)
    )


async def _release_stale_payments(
    db: AsyncSession,
    ledger: Ledger,
    rc: RecurringCharge,
    group: list[DetectedSeries],
) -> None:
    """Unlink the automatic payments that detection no longer sees in the series."""
    if rc.source != "auto" or rc.is_user_modified:
        return
    wanted = {uuid.UUID(t) for d in group for t in d.transaction_ids}
    kept = []
    for link in ledger.links_of(rc):
        occurrence = link.occurrence
        if (
            occurrence.match_method == "auto"
            and not link.disconnected
            and occurrence.transaction_id not in wanted
        ):
            await db.delete(occurrence)
            ledger.owner.pop(occurrence.transaction_id, None)
        else:
            kept.append(link)
    ledger.links[rc.id] = kept


def _adopt_identity(
    rc: RecurringCharge, group: list[DetectedSeries], ledger: Ledger
) -> None:
    """Give the current keys to a series that detection has recognised."""
    if rc.source != "auto" or ledger.absorbed[rc.id]:
        return
    d = _latest(group)
    if is_legacy_row(rc):
        rc.merchant_key = d.merchant_key
        used = {other.series_key for other in ledger.charges}
        if d.series_key not in used:
            rc.series_key = d.series_key
    elif not rc.is_user_modified:
        rc.merchant_key = d.merchant_key


def _latest(group: list[DetectedSeries]) -> DetectedSeries:
    """The one that says how the series is now, if it is paid under several names."""
    return max(group, key=lambda d: (d.last_seen_date, d.occurrence_count))


def _link_detected(
    db: AsyncSession,
    ledger: Ledger,
    rc: RecurringCharge,
    group: list[DetectedSeries],
    txns_by_id: dict[uuid.UUID, Txn],
    today: date,
) -> None:
    if rc.status == SUSPENDED:
        rc.status = resume_status(rc)
    ids = [uuid.UUID(t) for d in group for t in d.transaction_ids]
    if rc.category_id is None and not fixed_by_user(rc, CATEGORY_FIELDS):
        rc.category_id = _infer_category_id(ids, txns_by_id)
    _link_to_series(
        db,
        ledger,
        rc,
        [(txn_id, txns_by_id[txn_id].date) for txn_id in ids],
        today,
        detected=_latest(group),
    )


def _link_to_series(
    db: AsyncSession,
    ledger: Ledger,
    rc: RecurringCharge,
    movements: list[tuple[uuid.UUID, date]],
    today: date,
    *,
    detected: DetectedSeries | None = None,
) -> None:
    """Link the movements that nobody has to the series, and update it."""
    dates = ledger.dates_of(rc)
    new: list[Payment] = []
    for txn_id, day in movements:
        if (rc.id, txn_id) in ledger.excluded or not ledger.is_free(txn_id):
            continue
        if txn_id in ledger.owner:
            # It was in a series that the user rejected.
            occurrence = ledger.take(txn_id)
            occurrence.charge_id = rc.id
            ledger.put(rc, Link(occurrence, day))
            dates.append(day)
        else:
            new.append(Payment(txn_id, day))
    added = link_payments(
        db, rc, new, method="auto", linked=dates, today=today, detected=detected
    )
    for payment, occurrence in zip(new, added, strict=True):
        ledger.put(rc, Link(occurrence, payment.date))


async def _suspend_without_detecting(db: AsyncSession, user_id: uuid.UUID) -> None:
    active_merchants = await _paid_merchants(db, user_id, disconnected=False)
    ledger = await _load_ledger(db, user_id)
    await _suspend_exclusive(db, user_id, ledger, active_merchants)
    await db.flush()


async def _suspend_all(db: AsyncSession, user_id: uuid.UUID) -> None:
    await db.execute(
        update(RecurringCharge)
        .where(
            RecurringCharge.user_id == user_id,
            RecurringCharge.source == "auto",
            RecurringCharge.status.in_(("suggested", "active", "overdue")),
        )
        .values(status=SUSPENDED)
    )


async def reconcile_after_disconnect(db: AsyncSession, user_id: uuid.UUID) -> None:
    """Stop showing charges of a bank that was just disconnected. Never raises.

    Uses a 3-tier fallback so a failure neither prevents disconnection nor leaves
    stale charges from the disconnected bank visible on screen.
    """
    for step in (detect_and_upsert, _suspend_without_detecting, _suspend_all):
        try:
            async with db.begin_nested():
                await step(db, user_id)
            return
        except Exception as exc:
            logger.warning(
                "recurring_reconcile_failed user=%s step=%s code=%s",
                opaque_ref(user_id),
                getattr(step, "__name__", "detect"),
                type(exc).__name__,
            )


# ---------------------------------------------------------------------------
# Response enrichment & FX summary math
# ---------------------------------------------------------------------------


def _remaining_hits_this_month(rc: RecurringCharge, today: date) -> int:
    """Payments of an active/overdue series still to come in the current month."""
    hits = _due_dates_this_month(rc, today)
    if rc.is_installment and rc.installment_total is not None:
        # A plan does not charge more than what is left of it.
        return min(hits, max(0, rc.installment_total - (rc.installment_paid or 0)))
    return hits


def _due_dates_this_month(rc: RecurringCharge, today: date) -> int:
    month_end = date(
        today.year, today.month, last_day_of_month(today.year, today.month)
    )
    occ_date = rc.next_predicted_date
    if occ_date > month_end:
        return 0
    hits = 0
    # Overdue charge whose missed due date is in the past still counts once this cycle
    if occ_date < today:
        if rc.status == "overdue" or _is_within_upcoming_window(rc, today):
            hits += 1
        # Advance forward into today..month_end for weekly/biweekly
        for _ in range(6):
            nxt = compute_next_date_from_rule(
                occ_date,
                rc.periodicity,
                rc.anchor_type,
                rc.anchor_value,
                rc.weekend_mode,
            )
            if nxt <= occ_date:
                break
            occ_date = nxt
            if today <= occ_date <= month_end:
                hits += 1
            elif occ_date > month_end:
                break
        return hits

    # occ_date is within today..month_end
    for _ in range(6):
        if occ_date > month_end:
            break
        if occ_date >= today:
            hits += 1
        nxt = compute_next_date_from_rule(
            occ_date,
            rc.periodicity,
            rc.anchor_type,
            rc.anchor_value,
            rc.weekend_mode,
        )
        if nxt <= occ_date:
            break
        occ_date = nxt
    return hits


def _to_response(
    rc: RecurringCharge,
    category: Category | None,
    rates: Rates | None,
    today: date,
    user_currency: str,
) -> RecurringChargeResponse:
    resp = RecurringChargeResponse.model_validate(rc)
    if category is not None:
        resp.category_name = category.name
        resp.category_icon = category.icon
    if rates is not None:
        conv = rates.convert(rc.amount, rc.currency, today, user_currency)
    elif rc.currency == user_currency:
        conv = rc.amount
    else:
        conv = None
    resp.converted_amount = conv
    if conv is not None:
        factor = _MONTHLY_FACTORS.get(rc.periodicity, Decimal("1"))
        resp.monthly_equivalent = (conv * factor).quantize(_CENT, ROUND_HALF_UP)
    else:
        resp.monthly_equivalent = None
    return resp


def _compute_summary(
    all_rows: list[tuple[RecurringCharge, Category | None]],
    rates: Rates | None,
    today: date,
    user_currency: str,
) -> RecurringSummaryResponse:
    monthly_exp = _ZERO
    monthly_inc = _ZERO
    annual_exp = _ZERO
    annual_inc = _ZERO
    rem_exp = _ZERO
    rem_inc = _ZERO
    unconverted: set[str] = set()
    active_count = 0
    suggested_count = 0
    overdue_count = 0

    for rc, _ in all_rows:
        if rc.status == "suggested":
            if _is_within_upcoming_window(rc, today):
                suggested_count += 1
            continue
        if rc.status not in ("active", "overdue"):
            continue
        if not _is_within_upcoming_window(rc, today):
            continue

        active_count += 1
        if rc.status == "overdue":
            overdue_count += 1

        if rates is not None:
            conv = rates.convert(rc.amount, rc.currency, today, user_currency)
        elif rc.currency == user_currency:
            conv = rc.amount
        else:
            conv = None

        if conv is None:
            unconverted.add(rc.currency)
            continue

        m_eq = (conv * _MONTHLY_FACTORS.get(rc.periodicity, Decimal("1"))).quantize(
            _CENT, ROUND_HALF_UP
        )
        a_eq = (conv * _ANNUAL_FACTORS.get(rc.periodicity, Decimal("12"))).quantize(
            _CENT, ROUND_HALF_UP
        )
        rem_hits = _remaining_hits_this_month(rc, today)
        rem_amt = (conv * Decimal(rem_hits)).quantize(_CENT, ROUND_HALF_UP)

        if rc.direction == "CRDT":
            monthly_inc += m_eq
            annual_inc += a_eq
            rem_inc += rem_amt
        else:
            monthly_exp += m_eq
            annual_exp += a_eq
            rem_exp += rem_amt

    return RecurringSummaryResponse(
        monthly_expenses=monthly_exp,
        monthly_income=monthly_inc,
        monthly_net=(monthly_inc - monthly_exp).quantize(_CENT, ROUND_HALF_UP),
        annual_expenses=annual_exp,
        annual_income=annual_inc,
        remaining_this_month_expenses=rem_exp,
        remaining_this_month_income=rem_inc,
        currency=user_currency,
        unconverted_currencies=sorted(unconverted),
        active_count=active_count,
        suggested_count=suggested_count,
        overdue_count=overdue_count,
    )


def _is_within_upcoming_window(charge: RecurringCharge, today: date) -> bool:
    base_st = "suggested" if charge.status == "suggested" else "active"
    _, lapse = lifecycle_thresholds(charge.periodicity, base_st)
    return (today - charge.next_predicted_date).days <= lapse


# ---------------------------------------------------------------------------
# Queries
# ---------------------------------------------------------------------------


async def list_recurring(
    db: AsyncSession,
    user_id: uuid.UUID,
    user_currency: str = "EUR",
    *,
    statuses: list[str] | None = None,
    direction: str | None = None,
    include_ended: bool = False,
    as_of: date | None = None,
) -> RecurringListResponse:
    """List recurring series with FX conversion and aggregated summary."""
    today = as_of or date.today()
    stmt = (
        select(RecurringCharge, Category)
        .outerjoin(Category, RecurringCharge.category_id == Category.id)
        .where(RecurringCharge.user_id == user_id)
        .order_by(RecurringCharge.next_predicted_date.asc(), RecurringCharge.id)
    )
    all_rows = [(rc, cat) for rc, cat in (await db.execute(stmt)).all()]

    currencies = {rc.currency for rc, _ in all_rows}
    needs_fx = bool(currencies - {user_currency})
    rates = (
        await load_rates(db, currencies | {user_currency}, (today,))
        if needs_fx
        else None
    )

    summary = _compute_summary(all_rows, rates, today, user_currency)

    filtered: list[tuple[RecurringCharge, Category | None]] = []
    for rc, cat in all_rows:
        if direction and rc.direction != direction:
            continue
        if statuses:
            if rc.status not in statuses:
                continue
        else:
            if not include_ended and rc.status in ("ended", "rejected", "suspended"):
                continue
        filtered.append((rc, cat))

    items = [_to_response(rc, cat, rates, today, user_currency) for rc, cat in filtered]
    return RecurringListResponse(items=items, summary=summary)


async def get_upcoming_feed(
    db: AsyncSession,
    user_id: uuid.UUID,
    user_currency: str = "EUR",
    *,
    days: int = 35,
    as_of: date | None = None,
) -> UpcomingRecurringResponse:
    """Dashboard / upcoming feed: active & overdue within horizon + summary counts.

    Executes only 1 SQL query when there are no non-main-currency charges.
    """
    today = as_of or date.today()
    horizon = today + timedelta(days=days)

    stmt = (
        select(RecurringCharge, Category)
        .outerjoin(Category, RecurringCharge.category_id == Category.id)
        .where(
            RecurringCharge.user_id == user_id,
            RecurringCharge.status.in_(["suggested", "active", "overdue"]),
        )
        .order_by(RecurringCharge.next_predicted_date.asc(), RecurringCharge.id)
    )
    rows = [(rc, cat) for rc, cat in (await db.execute(stmt)).all()]
    if not rows:
        return UpcomingRecurringResponse(items=[], currency=user_currency)

    currencies = {rc.currency for rc, _ in rows}
    needs_fx = bool(currencies - {user_currency})
    rates = (
        await load_rates(db, currencies | {user_currency}, (today,))
        if needs_fx
        else None
    )

    summary = _compute_summary(rows, rates, today, user_currency)
    items = [
        _to_response(rc, cat, rates, today, user_currency)
        for rc, cat in rows
        if rc.status in ("active", "overdue")
        and _is_within_upcoming_window(rc, today)
        and rc.next_predicted_date <= horizon
    ]
    return UpcomingRecurringResponse(
        items=items,
        suggested_count=summary.suggested_count,
        remaining_this_month_expenses=summary.remaining_this_month_expenses,
        remaining_this_month_income=summary.remaining_this_month_income,
        currency=user_currency,
        unconverted_currencies=summary.unconverted_currencies,
    )


async def get_upcoming(
    db: AsyncSession, user_id: uuid.UUID, *, as_of: date | None = None
) -> list[RecurringChargeResponse]:
    """Return active + overdue non-expired charges ordered by next_predicted_date."""
    today = as_of or date.today()
    stmt = (
        select(RecurringCharge)
        .where(
            RecurringCharge.user_id == user_id,
            RecurringCharge.status.in_(["active", "overdue"]),
        )
        .order_by(RecurringCharge.next_predicted_date.asc())
    )
    charges = (await db.execute(stmt)).scalars().all()
    visible = [rc for rc in charges if _is_within_upcoming_window(rc, today)]
    return [RecurringChargeResponse.model_validate(rc) for rc in visible]


async def load_recurring_links(
    db: AsyncSession,
    user_id: uuid.UUID,
    transaction_ids: Collection[uuid.UUID],
) -> dict[uuid.UUID, tuple[uuid.UUID, str]]:
    """Map transaction_id -> (charge_id, display_name) in 1 batch query.

    Returns {} with zero queries when ``transaction_ids`` is empty.
    """
    if not transaction_ids:
        return {}
    rows = (
        await db.execute(
            select(
                RecurringOccurrence.transaction_id,
                RecurringCharge.id,
                RecurringCharge.display_name,
            )
            .join(RecurringCharge, RecurringOccurrence.charge_id == RecurringCharge.id)
            .where(
                RecurringOccurrence.user_id == user_id,
                RecurringOccurrence.transaction_id.in_(transaction_ids),
                RecurringCharge.status != "rejected",
            )
        )
    ).all()
    return {txn_id: (charge_id, name) for txn_id, charge_id, name in rows}


async def get_by_id(
    db: AsyncSession, user_id: uuid.UUID, charge_id: uuid.UUID
) -> RecurringCharge | None:
    """Fetch a single charge owned by user_id, or None."""
    stmt = select(RecurringCharge).where(
        RecurringCharge.id == charge_id,
        RecurringCharge.user_id == user_id,
    )
    return (await db.execute(stmt)).scalar_one_or_none()


def _require_charge(rc: RecurringCharge | None) -> RecurringCharge:
    if rc is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Recurring charge not found",
        )
    return rc


async def get_detail(
    db: AsyncSession,
    user_id: uuid.UUID,
    charge_id: uuid.UUID,
    user_currency: str = "EUR",
    *,
    as_of: date | None = None,
) -> RecurringDetailResponse:
    """Fetch a recurring charge together with its real linked occurrences."""
    today = as_of or date.today()
    row = (
        await db.execute(
            select(RecurringCharge, Category)
            .outerjoin(Category, RecurringCharge.category_id == Category.id)
            .where(
                RecurringCharge.id == charge_id,
                RecurringCharge.user_id == user_id,
            )
        )
    ).one_or_none()
    if row is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Recurring charge not found",
        )
    rc, cat = row

    occ_rows = (
        await db.execute(
            select(
                RecurringOccurrence,
                Transaction,
                BankAccount.iban,
                BankConnection.bank_name,
            )
            .join(Transaction, RecurringOccurrence.transaction_id == Transaction.id)
            .join(BankAccount, Transaction.account_id == BankAccount.id)
            .join(BankConnection, BankAccount.connection_id == BankConnection.id)
            .where(
                RecurringOccurrence.charge_id == rc.id,
                RecurringOccurrence.user_id == user_id,
            )
            .order_by(Transaction.date.desc(), Transaction.id)
        )
    ).all()

    currencies = {rc.currency} | {txn.currency for _, txn, _, _ in occ_rows}
    days = {today} | {txn.date for _, txn, _, _ in occ_rows}
    needs_fx = bool(currencies - {user_currency})
    rates = (
        await load_rates(db, currencies | {user_currency}, days) if needs_fx else None
    )

    base = _to_response(rc, cat, rates, today, user_currency)
    occurrences: list[RecurringOccurrenceResponse] = []
    for occ, txn, iban, bank_name in occ_rows:
        amt = abs(txn.amount)
        if rates is not None:
            conv = rates.convert(amt, txn.currency, txn.date, user_currency)
        elif txn.currency == user_currency:
            conv = amt
        else:
            conv = None
        occurrences.append(
            RecurringOccurrenceResponse(
                id=occ.id,
                transaction_id=txn.id,
                date=txn.date,
                amount=amt,
                currency=txn.currency,
                converted_amount=conv,
                description=txn.description or txn.creditor_name or txn.debtor_name,
                bank_name=bank_name,
                account_iban=mask_iban(iban),
                match_method=occ.match_method,
                expected_date=occ.expected_date,
                expected_amount=occ.expected_amount,
            )
        )
    return RecurringDetailResponse(**base.model_dump(), occurrences=occurrences)


async def payments_of_month(
    db: AsyncSession,
    user_id: uuid.UUID,
    year: int,
    month: int,
    user_currency: str = "EUR",
) -> list[RecurringPaymentResponse]:
    """Movements linked to the series during a month, converted at their own rate."""
    first = date(year, month, 1)
    rows = (
        await db.execute(
            select(
                RecurringOccurrence.charge_id,
                Transaction.id,
                Transaction.date,
                Transaction.amount,
                Transaction.currency,
            )
            .join(Transaction, RecurringOccurrence.transaction_id == Transaction.id)
            .join(RecurringCharge, RecurringOccurrence.charge_id == RecurringCharge.id)
            .where(
                RecurringOccurrence.user_id == user_id,
                RecurringCharge.status != "rejected",
                Transaction.date >= first,
                Transaction.date <= first.replace(day=last_day_of_month(year, month)),
            )
            .order_by(Transaction.date, Transaction.id)
        )
    ).all()
    currencies = {row.currency for row in rows} | {user_currency}
    rates = (
        await load_rates(db, currencies, {row.date for row in rows})
        if len(currencies) > 1
        else None
    )
    return [
        RecurringPaymentResponse(
            charge_id=row.charge_id,
            transaction_id=row.id,
            date=row.date,
            amount=abs(row.amount),
            currency=row.currency,
            converted_amount=(
                rates.convert(abs(row.amount), row.currency, row.date, user_currency)
                if rates is not None
                else abs(row.amount)
            ),
        )
        for row in rows
    ]


# ---------------------------------------------------------------------------
# Ownership validation helpers
# ---------------------------------------------------------------------------


async def _validate_category_ownership(
    db: AsyncSession, user_id: uuid.UUID, category_id: uuid.UUID | None
) -> None:
    if category_id is None:
        return
    cat = await db.scalar(
        select(Category.id).where(
            Category.id == category_id,
            or_(Category.user_id.is_(None), Category.user_id == user_id),
        )
    )
    if cat is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Category not found"
        )


async def _validate_account_ownership(
    db: AsyncSession, user_id: uuid.UUID, account_id: uuid.UUID | None
) -> None:
    if account_id is None:
        return
    acc = await db.scalar(
        select(BankAccount.id).where(
            BankAccount.id == account_id,
            BankAccount.user_id == user_id,
        )
    )
    if acc is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Bank account not found"
        )


async def _linked_dates(db: AsyncSession, rc: RecurringCharge) -> list[date]:
    rows = await db.scalars(
        select(Transaction.date)
        .join(RecurringOccurrence, RecurringOccurrence.transaction_id == Transaction.id)
        .where(RecurringOccurrence.charge_id == rc.id)
    )
    return list(rows.all())


async def _saved_response(
    db: AsyncSession, rc: RecurringCharge, user_currency: str
) -> RecurringChargeResponse:
    """Store the series and answer with it."""
    try:
        await db.flush()
    except IntegrityError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="La serie ha cambiado mientras tanto. Vuelve a intentarlo.",
        ) from exc
    cat = await db.get(Category, rc.category_id) if rc.category_id else None
    today = date.today()
    rates = (
        await load_rates(db, (rc.currency, user_currency), (today,))
        if rc.currency != user_currency
        else None
    )
    return _to_response(rc, cat, rates, today, user_currency)


async def _movement_for_series(
    db: AsyncSession, user_id: uuid.UUID, txn_id: uuid.UUID, *, transfer_detail: str
) -> Transaction:
    """A movement of the user that can be in a series: not a transfer."""
    txn = await db.scalar(
        select(Transaction).where(
            Transaction.id == txn_id,
            Transaction.user_id == user_id,
        )
    )
    if txn is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Transaction not found"
        )
    is_tr = await db.scalar(
        select(Transaction.id).where(Transaction.id == txn.id, is_transfer())
    )
    if is_tr is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail=transfer_detail
        )
    return txn


async def _link_by_hand(
    db: AsyncSession, rc: RecurringCharge, txn: Transaction, *, taken_detail: str
) -> None:
    """Link a movement because the user says so, which outweighs any earlier unlink.

    A series that the user rejected does not keep its movements to itself.
    """
    today = date.today()
    row = (
        await db.execute(
            select(RecurringOccurrence, RecurringCharge)
            .join(RecurringCharge, RecurringOccurrence.charge_id == RecurringCharge.id)
            .where(RecurringOccurrence.transaction_id == txn.id)
        )
    ).one_or_none()
    if row is not None:
        occurrence, owner = row
        if owner.id == rc.id:
            occurrence.match_method = "manual"
            return
        if owner.status != "rejected":
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT, detail=taken_detail
            )
        await db.delete(occurrence)
        await db.flush()
        refresh_series(owner, await _linked_dates(db, owner), today)
    await db.execute(
        sa_delete(RecurringExclusion).where(
            RecurringExclusion.charge_id == rc.id,
            RecurringExclusion.transaction_id == txn.id,
        )
    )
    link_payments(
        db,
        rc,
        [Payment(txn.id, txn.date)],
        method="manual",
        linked=await _linked_dates(db, rc),
        today=today,
    )
    try:
        await db.flush()
    except IntegrityError as exc:
        # Another request linked it after it was checked above.
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail=taken_detail
        ) from exc


# ---------------------------------------------------------------------------
# Mutations
# ---------------------------------------------------------------------------


def _anchor_value_for(anchor_type: str, day: date) -> int:
    """Value of the anchor of a series that is due on ``day``."""
    if anchor_type == "FIXED_DOW":
        return day.weekday()
    if anchor_type == "FIXED_MONTH_DAY":
        return day.month * 100 + day.day
    if anchor_type == "LAST_BUSINESS_DAY":
        return 0
    if anchor_type == "END_OF_MONTH":
        return 31
    return day.day


def _merchant_key_of(txn: Transaction) -> str:
    """How detection identifies who was paid in this movement."""
    movement = Txn(
        id=str(txn.id),
        account_id=str(txn.account_id),
        bank_name="",
        connection_status="active",
        date=txn.date,
        value_date=txn.value_date,
        amount=txn.amount,
        currency=txn.currency,
        direction="CRDT" if txn.credit_debit_indicator == "CRDT" else "DBIT",
        status=txn.status,
        description=txn.description,
        creditor_name=txn.creditor_name,
        debtor_name=txn.debtor_name,
        bank_transaction_code=txn.bank_transaction_code,
    )
    return extract_counterparty(movement, use_brand_aliases=True)[0]


async def create_manual(
    db: AsyncSession,
    user_id: uuid.UUID,
    data: RecurringCreateRequest,
    user_currency: str = "EUR",
) -> RecurringDetailResponse:
    """Create a manual recurring series, optionally seeded from a real transaction."""
    await _validate_category_ownership(db, user_id, data.category_id)
    await _validate_account_ownership(db, user_id, data.account_id)

    seed_txn: Transaction | None = None
    if data.seed_transaction_id is not None:
        seed_txn = await _movement_for_series(
            db,
            user_id,
            data.seed_transaction_id,
            transfer_detail="Un traspaso no puede marcarse como recurrente.",
        )

    # The name that the user writes is for them. The bank keeps using its own, and that
    # is the one that recognises the next payments.
    merchant_key = normalize_merchant_query(data.match_merchant_pattern or "")
    if not merchant_key and seed_txn is not None:
        merchant_key = _merchant_key_of(seed_txn)
    if not merchant_key:
        merchant_key = normalize_merchant_query(data.display_name)
    merchant_key = (merchant_key or data.display_name.upper().strip())[:120]

    anchor_type = data.anchor_type or _DEFAULT_ANCHOR_TYPE.get(
        data.periodicity, "FIXED_DOM"
    )
    anchor_value = (
        data.anchor_value
        if data.anchor_value is not None
        else _anchor_value_for(anchor_type, data.next_predicted_date)
    )

    rc = RecurringCharge(
        user_id=user_id,
        series_key=f"MANUAL|{uuid.uuid4().hex[:16]}",
        merchant_key=merchant_key,
        display_name=data.display_name.strip(),
        direction=data.direction,
        source="manual",
        category_id=data.category_id or (seed_txn.category_id if seed_txn else None),
        account_id=data.account_id or (seed_txn.account_id if seed_txn else None),
        amount=data.amount,
        amount_min=data.amount_min if data.amount_min is not None else data.amount,
        amount_max=data.amount_max if data.amount_max is not None else data.amount,
        amount_type=data.amount_type,
        currency=data.currency,
        periodicity=data.periodicity,
        anchor_type=anchor_type,
        anchor_value=anchor_value,
        weekend_mode=data.weekend_mode,
        status="active",
        user_confirmed=True,
        confidence=1.0,
        occurrence_count=0,
        last_seen_date=data.next_predicted_date,
        next_predicted_date=data.next_predicted_date,
        is_user_modified=True,
        match_merchant_pattern=data.match_merchant_pattern,
        match_amount_min=data.match_amount_min,
        match_amount_max=data.match_amount_max,
        is_installment=data.is_installment,
        installment_total=data.installment_total if data.is_installment else None,
        installment_paid=0 if data.is_installment else None,
        installment_start_date=(
            data.installment_start_date
            or (seed_txn.date if seed_txn else data.next_predicted_date)
            if data.is_installment
            else None
        ),
        contract_end_date=data.contract_end_date,
        notes=data.notes,
        signals=["manual"],
    )
    db.add(rc)
    await db.flush()

    if seed_txn is not None:
        await _link_by_hand(
            db,
            rc,
            seed_txn,
            taken_detail="Este movimiento ya pertenece a una serie recurrente.",
        )

    return await get_detail(db, user_id, rc.id, user_currency)


async def update_charge(
    db: AsyncSession,
    user_id: uuid.UUID,
    charge_id: uuid.UUID,
    data: RecurringUpdateRequest,
    user_currency: str = "EUR",
) -> RecurringChargeResponse:
    """Update user-editable fields and lock automatic overwrites (is_user_modified)."""
    rc = _require_charge(await get_by_id(db, user_id, charge_id))
    fields = data.model_fields_set

    if "category_id" in fields:
        await _validate_category_ownership(db, user_id, data.category_id)
    if "account_id" in fields:
        await _validate_account_ownership(db, user_id, data.account_id)

    previous_periodicity = rc.periodicity
    changed: set[str] = set()
    for attr in fields:
        val = getattr(data, attr)
        if attr == "display_name":
            val = val.strip()
        if getattr(rc, attr) != val:
            setattr(rc, attr, val)
            changed.add(attr)

    if rc.is_installment and rc.installment_total is None:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Indica el número total de plazos.",
        )
    if rc.is_installment is False:
        rc.installment_total = None
        rc.installment_paid = None
        rc.installment_start_date = None

    if changed:
        # Only what the user changed stops following the bank.
        if not rc.is_user_modified:
            rc.edited_fields = sorted(changed)
        elif rc.edited_fields is not None:
            rc.edited_fields = sorted(changed.union(rc.edited_fields))
        rc.is_user_modified = True
        dates = await _linked_dates(db, rc)
        if "next_predicted_date" in changed:
            rc.resumed_at = None
        if changed & SCHEDULE_FIELDS:
            _apply_edited_schedule(rc, changed, previous_periodicity, dates)
        refresh_series(rc, dates, date.today())
    return await _saved_response(db, rc, user_currency)


# Anchors that make sense for each kind of periodicity.
_WEEKLY = frozenset({"WEEKLY", "BIWEEKLY"})
_MONTH_END = frozenset({"END_OF_MONTH", "LAST_BUSINESS_DAY"})


def _anchor_fits(anchor_type: str, periodicity: str) -> bool:
    if periodicity in _WEEKLY:
        return anchor_type == "FIXED_DOW"
    if periodicity == "SEMI_MONTHLY":
        return anchor_type == "SEMI_MONTHLY"
    if anchor_type in _MONTH_END:
        return True
    return anchor_type == _DEFAULT_ANCHOR_TYPE[periodicity]


def _apply_edited_schedule(
    rc: RecurringCharge,
    changed: set[str],
    previous_periodicity: str,
    dates: list[date],
) -> None:
    """Keep the day of the charge, its periodicity and the next date consistent."""
    if "next_predicted_date" in changed or not dates:
        due = rc.next_predicted_date
    else:
        due = max(dates)

    if "anchor_type" not in changed:
        moved = "next_predicted_date" in changed and rc.anchor_type in _MONTH_END
        if moved or not _anchor_fits(rc.anchor_type, rc.periodicity):
            rc.anchor_type = _DEFAULT_ANCHOR_TYPE[rc.periodicity]
    if "anchor_value" not in changed:
        same_day = (
            "next_predicted_date" not in changed
            and rc.periodicity == previous_periodicity
            and "anchor_type" not in changed
        )
        if not same_day:
            rc.anchor_value = _anchor_value_for(rc.anchor_type, due)
    if "next_predicted_date" not in changed and dates:
        rc.next_predicted_date = compute_next_date_from_rule(
            due, rc.periodicity, rc.anchor_type, rc.anchor_value, rc.weekend_mode
        )


async def confirm(
    db: AsyncSession,
    user_id: uuid.UUID,
    charge_id: uuid.UUID,
    user_currency: str = "EUR",
) -> RecurringChargeResponse:
    """User manually confirms a suggested charge."""
    rc = _require_charge(await get_by_id(db, user_id, charge_id))
    rc.user_confirmed = True
    rc.needs_review = False
    if rc.status != SUSPENDED:
        await _activate(db, rc)
    return await _saved_response(db, rc, user_currency)


async def _activate(db: AsyncSession, rc: RecurringCharge) -> None:
    """Make active a series that the user wants, whatever its status was."""
    today = date.today()
    if rc.status in ("paused", "ended", "rejected"):
        rc.resumed_at = today
    if rc.end_reason == "installment_completed":
        # The plan was paid. What goes on being charged is no longer that plan.
        rc.is_installment = False
        rc.installment_total = None
        rc.installment_paid = None
        rc.installment_start_date = None
    rc.status = "active"
    rc.end_reason = None
    rc.ended_at = None
    rc.paused_at = None
    refresh_series(rc, await _linked_dates(db, rc), today)


async def dismiss(db: AsyncSession, user_id: uuid.UUID, charge_id: uuid.UUID) -> bool:
    """Reject a recurring charge ('No es recurrente'). Detection skips that series."""
    rc = await get_by_id(db, user_id, charge_id)
    if rc is None:
        return False
    rc.status = "rejected"
    await db.flush()
    return True


async def pause(
    db: AsyncSession,
    user_id: uuid.UUID,
    charge_id: uuid.UUID,
    user_currency: str = "EUR",
) -> RecurringChargeResponse:
    """Pause a recurring series until user resumes or a new charge arrives."""
    rc = _require_charge(await get_by_id(db, user_id, charge_id))
    rc.status = "paused"
    rc.paused_at = date.today()
    return await _saved_response(db, rc, user_currency)


async def end_series(
    db: AsyncSession,
    user_id: uuid.UUID,
    charge_id: uuid.UUID,
    user_currency: str = "EUR",
) -> RecurringChargeResponse:
    """Mark a recurring series as cancelled by the user ('Me he dado de baja')."""
    rc = _require_charge(await get_by_id(db, user_id, charge_id))
    rc.status = "ended"
    rc.end_reason = "user_cancelled"
    rc.ended_at = date.today()
    rc.paused_at = None
    return await _saved_response(db, rc, user_currency)


async def resume(
    db: AsyncSession,
    user_id: uuid.UUID,
    charge_id: uuid.UUID,
    user_currency: str = "EUR",
) -> RecurringChargeResponse:
    """Reactivate a paused, ended, or rejected series."""
    rc = _require_charge(await get_by_id(db, user_id, charge_id))
    if rc.status == SUSPENDED:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Esta serie pertenece a un banco desconectado.",
        )
    # If un-rejecting and another active row already holds series_key, disambiguate
    if rc.status == "rejected" and rc.series_key is not None:
        clash = await db.scalar(
            select(RecurringCharge.id).where(
                RecurringCharge.user_id == user_id,
                RecurringCharge.series_key == rc.series_key,
                RecurringCharge.status != "rejected",
                RecurringCharge.id != rc.id,
            )
        )
        if clash is not None:
            rc.series_key = f"{rc.series_key[:140]}#resumed-{uuid.uuid4().hex[:8]}"

    rc.user_confirmed = True
    rc.needs_review = False
    rc.merged_into_id = None
    await _activate(db, rc)
    return await _saved_response(db, rc, user_currency)


async def set_installment(
    db: AsyncSession,
    user_id: uuid.UUID,
    charge_id: uuid.UUID,
    total: int,
    *,
    start_date: date | None = None,
    user_currency: str = "EUR",
) -> RecurringChargeResponse:
    """Mark a charge as a fixed-term installment plan."""
    rc = _require_charge(await get_by_id(db, user_id, charge_id))
    rc.is_installment = True
    rc.installment_total = total
    rc.installment_start_date = (
        start_date
        or rc.installment_start_date
        or rc.first_seen_date
        or rc.last_seen_date
    )
    refresh_series(rc, await _linked_dates(db, rc), date.today())
    return await _saved_response(db, rc, user_currency)


async def link_transaction(
    db: AsyncSession,
    user_id: uuid.UUID,
    charge_id: uuid.UUID,
    transaction_id: uuid.UUID,
    user_currency: str = "EUR",
) -> RecurringDetailResponse:
    """Manually link a user transaction to a recurring series."""
    rc = _require_charge(await get_by_id(db, user_id, charge_id))
    txn = await _movement_for_series(
        db,
        user_id,
        transaction_id,
        transfer_detail="Un traspaso no puede vincularse a una serie recurrente.",
    )
    await _link_by_hand(
        db,
        rc,
        txn,
        taken_detail="Este movimiento ya está vinculado a otra serie recurrente.",
    )
    await db.flush()
    return await get_detail(db, user_id, rc.id, user_currency)


async def unlink_transaction(
    db: AsyncSession,
    user_id: uuid.UUID,
    charge_id: uuid.UUID,
    transaction_id: uuid.UUID,
) -> bool:
    """Take a movement out of a series, also for the next synchronisations."""
    rc = _require_charge(await get_by_id(db, user_id, charge_id))
    occ = await db.scalar(
        select(RecurringOccurrence).where(
            RecurringOccurrence.charge_id == rc.id,
            RecurringOccurrence.transaction_id == transaction_id,
            RecurringOccurrence.user_id == user_id,
        )
    )
    if occ is None:
        return False
    removed = await db.scalar(
        select(Transaction.date).where(Transaction.id == transaction_id)
    )
    try:
        async with db.begin_nested():
            await db.execute(
                sa_delete(RecurringOccurrence).where(RecurringOccurrence.id == occ.id)
            )
            db.add(
                RecurringExclusion(
                    user_id=user_id, charge_id=rc.id, transaction_id=transaction_id
                )
            )
    except IntegrityError:
        # The same request twice at once: the other one has just done it.
        return False
    dates = await _linked_dates(db, rc)
    if dates:
        refresh_series(rc, dates, date.today())
    elif removed is not None:
        forget_payments(rc, removed, date.today())
    await db.flush()
    return True


async def merge_series(
    db: AsyncSession,
    user_id: uuid.UUID,
    source_id: uuid.UUID,
    target_id: uuid.UUID,
    user_currency: str = "EUR",
) -> RecurringDetailResponse:
    """Merge ``source_id`` into ``target_id``, moving all occurrences safely."""
    source = _require_charge(await get_by_id(db, user_id, source_id))
    target = _require_charge(await get_by_id(db, user_id, target_id))
    if source.direction != target.direction:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="No se puede fusionar un gasto con un ingreso.",
        )
    if target.status == "rejected" or target.merged_into_id is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="La serie de destino ya no está en uso.",
        )

    await db.execute(
        update(RecurringOccurrence)
        .where(
            RecurringOccurrence.charge_id == source.id,
            RecurringOccurrence.user_id == user_id,
        )
        .values(charge_id=target.id)
    )
    # The source stays as a pointer: its next payments also belong to the target.
    await db.execute(
        update(RecurringCharge)
        .where(
            RecurringCharge.user_id == user_id,
            RecurringCharge.merged_into_id == source.id,
        )
        .values(merged_into_id=target.id)
    )
    source.status = "ended"
    source.end_reason = "merged"
    source.ended_at = date.today()
    source.occurrence_count = 0
    source.merged_into_id = target.id

    # The user chose to keep the name of the target.
    if not target.is_user_modified:
        target.edited_fields = ["display_name"]
    elif target.edited_fields is not None:
        target.edited_fields = sorted({"display_name", *target.edited_fields})
    target.is_user_modified = True
    await db.flush()
    refresh_series(target, await _linked_dates(db, target), date.today())
    await db.flush()
    return await get_detail(db, user_id, target.id, user_currency)


async def delete(db: AsyncSession, user_id: uuid.UUID, charge_id: uuid.UUID) -> bool:
    """Delete a manual series permanently; mark an auto-detected series as rejected."""
    rc = await get_by_id(db, user_id, charge_id)
    if rc is None:
        return False
    if rc.source == "manual":
        await db.delete(rc)
    else:
        rc.status = "rejected"
    await db.flush()
    return True


# ---------------------------------------------------------------------------
# Step 6: Assisted 1-occurrence cold-start hints
# ---------------------------------------------------------------------------


def _build_cold_start_hints(
    txns: list[Txn],
    linked_txn_ids: set[str],
    existing_keys: set[tuple[str, str]],
    ignored_txn_ids: set[str],
    limit: int,
) -> list[ColdStartHint]:
    # Ignoring a hint is about who is paid, not only about that movement.
    hidden = existing_keys | {
        (extract_counterparty(t, use_brand_aliases=True)[0], t.direction)
        for t in txns
        if t.id in ignored_txn_ids
    }
    raw_hints = detect_cold_start_hints(txns, linked_txn_ids, limit=limit * 4)
    filtered = [h for h in raw_hints if (h.merchant_key, h.direction) not in hidden]
    return filtered[:limit]


async def get_cold_start_hints(
    db: AsyncSession, user_id: uuid.UUID, *, limit: int = 5
) -> list[ColdStartHintResponse]:
    """Return up to ``limit`` 1-occurrence high-signal hints respecting dismissals."""
    txns = await _load_movements(db, user_id)
    if not txns:
        return []

    linked_ids = {
        str(tid)
        for tid in (
            await db.scalars(
                select(RecurringOccurrence.transaction_id).where(
                    RecurringOccurrence.user_id == user_id
                )
            )
        ).all()
    }
    existing_keys = {
        (mk, direction)
        for mk, direction in (
            await db.execute(
                select(
                    RecurringCharge.merchant_key,
                    RecurringCharge.direction,
                ).where(RecurringCharge.user_id == user_id)
            )
        ).all()
    }

    ignored = {
        str(txn_id)
        for txn_id in await db.scalars(
            select(RecurringExclusion.transaction_id).where(
                RecurringExclusion.user_id == user_id,
                RecurringExclusion.charge_id.is_(None),
            )
        )
    }

    hints = await asyncio.to_thread(
        _build_cold_start_hints, txns, linked_ids, existing_keys, ignored, limit
    )
    return [
        ColdStartHintResponse(
            txn_id=uuid.UUID(h.txn_id),
            date=h.date,
            merchant_key=h.merchant_key,
            display_name=h.display_name,
            direction=h.direction,
            amount=h.amount,
            currency=h.currency,
            reason=h.reason,
            account_id=uuid.UUID(h.account_id),
            bank_name=h.bank_name,
        )
        for h in hints
    ]


async def dismiss_cold_start_hint(
    db: AsyncSession, user_id: uuid.UUID, txn_id: uuid.UUID
) -> bool:
    """Persist dismissal of a 1-occurrence cold-start hint so it does not reappear."""
    owned = await db.scalar(
        select(Transaction.id).where(
            Transaction.id == txn_id,
            Transaction.user_id == user_id,
        )
    )
    if owned is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Transaction not found",
        )
    already = await db.scalar(
        select(RecurringExclusion.id).where(
            RecurringExclusion.transaction_id == txn_id,
            RecurringExclusion.charge_id.is_(None),
        )
    )
    if already is None:
        # Only the hint: if it does repeat, the user will want to know.
        try:
            async with db.begin_nested():
                db.add(
                    RecurringExclusion(
                        user_id=user_id, charge_id=None, transaction_id=txn_id
                    )
                )
        except IntegrityError:
            pass  # The same request twice at once.
    return True
