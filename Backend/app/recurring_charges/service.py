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
from sqlalchemy.ext.asyncio import AsyncSession

from app.banking.models import BankAccount, BankConnection
from app.categories.models import Category
from app.core.logging_utils import mask_iban, opaque_ref
from app.exchange_rates.models import ExchangeRate
from app.exchange_rates.service import Rates, load_rates
from app.recurring_charges.detector import (
    ColdStartHint,
    DetectedSeries,
    FxTable,
    apply_lifecycle_status,
    compute_next_date_from_rule,
    detect_cold_start_hints,
    detect_option_c,
    last_day_of_month,
    lifecycle_thresholds,
)
from app.recurring_charges.models import RecurringCharge, RecurringOccurrence
from app.recurring_charges.normalization import (
    Direction,
    Txn,
    extract_counterparty,
    normalize_merchant_query,
)
from app.recurring_charges.schemas import (
    ColdStartHintResponse,
    RecurringChargeResponse,
    RecurringCreateRequest,
    RecurringDetailResponse,
    RecurringListResponse,
    RecurringOccurrenceResponse,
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
    txns: list[Txn], as_of: date, fx: FxTable
) -> tuple[list[DetectedSeries], set[str], dict[str, str]]:
    """Run Option C detection and extract merchant keys in a worker thread."""
    detected = detect_option_c(txns, as_of, fx)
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


async def _load_occurrence_states(
    db: AsyncSession, user_id: uuid.UUID
) -> list[tuple[RecurringOccurrence, str, date]]:
    """Return (occurrence, bank_connection_status, txn_date) for every user link."""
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
    return [(occ, conn_status, txn_date) for occ, conn_status, txn_date in rows]


def _resume_status_for(charge: RecurringCharge) -> str:
    if charge.user_confirmed or charge.occurrence_count >= 3:
        return "active"
    return "suggested"


def _is_legacy_row(charge: RecurringCharge) -> bool:
    return charge.series_key is None or charge.series_key.endswith("|legacy")


def _legacy_v2_keys(charge: RecurringCharge) -> set[str]:
    """Candidate Option C merchant keys for a migrated v1 |legacy row."""
    keys: set[str] = {charge.merchant_key} if charge.merchant_key else set()
    dir_val: Direction = "CRDT" if charge.direction == "CRDT" else "DBIT"
    for raw in (charge.display_name, charge.merchant_key):
        if not raw:
            continue
        dummy = Txn(
            id="",
            account_id="",
            bank_name="",
            connection_status="active",
            date=date.min,
            value_date=None,
            amount=Decimal("-1.00") if dir_val == "DBIT" else Decimal("1.00"),
            currency=charge.currency,
            direction=dir_val,
            status="BOOK",
            description=raw,
            creditor_name=raw if dir_val == "DBIT" else None,
            debtor_name=raw if dir_val == "CRDT" else None,
        )
        mk, _ = extract_counterparty(dummy, use_brand_aliases=True)
        if mk:
            keys.add(mk)
    return keys


async def _suspend_exclusive(
    db: AsyncSession,
    user_id: uuid.UUID,
    charges: Collection[RecurringCharge],
    active_merchants: set[str],
    occ_by_charge: dict[uuid.UUID, list[tuple[RecurringOccurrence, str, date]]]
    | None = None,
) -> None:
    """Suspend auto series paid only from disconnected banks; resume reconnected ones.

    Manual series (source == 'manual') and series with no linked or disconnected
    movements are never suspended.
    """
    kept = [
        c
        for c in charges
        if c.source == "auto" and c.status not in ("rejected", "ended")
    ]
    if not kept:
        return

    occ_map = occ_by_charge or {}
    fallback_keys: dict[uuid.UUID, set[str]] = {}
    fallback_candidates: list[RecurringCharge] = []
    for c in kept:
        if occ_map.get(c.id):
            continue
        keys = _legacy_v2_keys(c) if _is_legacy_row(c) else {c.merchant_key}
        fallback_keys[c.id] = keys
        if not (keys & active_merchants):
            fallback_candidates.append(c)

    disconnected_merchants: set[str] = set()
    if fallback_candidates:
        disconnected_merchants = await _paid_merchants(db, user_id, disconnected=True)

    for charge in kept:
        linked = occ_map.get(charge.id)
        if linked:
            has_active = any(conn_st != "disconnected" for _, conn_st, _ in linked)
            has_disconnected = any(
                conn_st == "disconnected" for _, conn_st, _ in linked
            )
            if has_disconnected and not has_active:
                charge.status = SUSPENDED
            elif charge.status == SUSPENDED and has_active:
                charge.status = _resume_status_for(charge)
        else:
            cand_keys = fallback_keys.get(charge.id, {charge.merchant_key})
            if cand_keys & (disconnected_merchants - active_merchants):
                charge.status = SUSPENDED
            elif charge.status == SUSPENDED and (cand_keys & active_merchants):
                charge.status = _resume_status_for(charge)


# ---------------------------------------------------------------------------
# Reconciliation helpers
# ---------------------------------------------------------------------------


def _matches_rejected(rc: RecurringCharge, d: DetectedSeries, fx: FxTable) -> bool:
    """True if rejected row ``rc`` suppresses detected series ``d``.

    Matches by (merchant_key, direction, periodicity, amount band) so rejecting
    one PayPal subscription does not block another plan on the same gateway.
    """
    if rc.direction != d.direction:
        return False
    same_key = rc.merchant_key == d.merchant_key
    is_legacy = _is_legacy_row(rc)
    if not same_key:
        if not is_legacy or d.merchant_key not in _legacy_v2_keys(rc):
            return False
    if rc.series_key == d.series_key:
        return True
    if is_legacy and same_key:
        return True
    if rc.periodicity != d.periodicity:
        return False
    rc_eur = fx.to_eur(abs(rc.amount), rc.currency, d.last_seen_date)
    tol = max(Decimal("1.00"), rc_eur * Decimal("0.15"))
    return abs(d.expected_amount_eur - rc_eur) <= tol


def _infer_category_id(
    txn_ids: list[str], txns_by_id: dict[str, Txn]
) -> uuid.UUID | None:
    cats = [
        txns_by_id[tid].category_id
        for tid in txn_ids
        if tid in txns_by_id and txns_by_id[tid].category_id is not None
    ]
    if not cats:
        return None
    most_common = Counter(cats).most_common(1)[0][0]
    return uuid.UUID(most_common) if most_common else None


def _unique_series_key(desired: str, taken: set[str]) -> str:
    candidate = desired[:160]
    suffix = 2
    while candidate in taken:
        candidate = f"{desired[:154]}#{suffix}"
        suffix += 1
    taken.add(candidate)
    return candidate


def _reconcile_installment(
    rc: RecurringCharge,
    linked_dates: list[date],
    default_status: str,
) -> str:
    """Update installment_paid from occurrences >= installment_start_date."""
    if not rc.is_installment or rc.installment_total is None:
        return default_status
    start = rc.installment_start_date or rc.first_seen_date or rc.last_seen_date
    rc.installment_start_date = start
    paid = sum(1 for d in linked_dates if d >= start)
    rc.installment_paid = paid
    if paid >= rc.installment_total:
        rc.end_reason = "installment_completed"
        rc.ended_at = max(linked_dates) if linked_dates else rc.last_seen_date
        return "ended"
    return default_status


# ---------------------------------------------------------------------------
# Main detection + persistence pipeline
# ---------------------------------------------------------------------------


async def detect_and_upsert(
    db: AsyncSession, user_id: uuid.UUID, *, as_of: date | None = None
) -> None:
    """Run Option C detection on user BOOK non-transfer transactions and reconcile.

    Idempotent across repeated runs. Preserves user edits (is_user_modified),
    manual series, manual occurrence links, rejected fingerprints, paused/ended
    lifecycle states, installment completion, and T3.5 disconnected-bank status.
    """
    t0 = time.perf_counter()
    today = as_of or date.today()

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

    txns: list[Txn] = [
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
    txns_by_id = {t.id: t for t in txns}
    fx = await _load_fx_table(db, txns)

    detected, active_merchants, txn_keys = await asyncio.to_thread(
        _run_detection, txns, today, fx
    )

    existing_charges = await _load_charges(db, user_id)
    occ_states = await _load_occurrence_states(db, user_id)

    occ_by_charge: dict[uuid.UUID, list[tuple[RecurringOccurrence, str, date]]] = {}
    occ_by_txn: dict[uuid.UUID, RecurringOccurrence] = {}
    for occ, conn_st, txn_date in occ_states:
        occ_by_charge.setdefault(occ.charge_id, []).append((occ, conn_st, txn_date))
        occ_by_txn[occ.transaction_id] = occ

    await _suspend_exclusive(
        db, user_id, existing_charges, active_merchants, occ_by_charge
    )

    rejected_charges = [rc for rc in existing_charges if rc.status == "rejected"]
    active_pool = [rc for rc in existing_charges if rc.status != "rejected"]
    by_series_key = {rc.series_key: rc for rc in active_pool if rc.series_key}
    taken_series_keys = set(by_series_key.keys())
    legacy_v2_map = {
        rc.id: _legacy_v2_keys(rc) for rc in active_pool if _is_legacy_row(rc)
    }

    matched_charge_ids: set[uuid.UUID] = set()
    claimed_txns: dict[uuid.UUID, uuid.UUID] = {
        occ.transaction_id: occ.charge_id for occ in occ_by_txn.values()
    }
    manual_txns: dict[uuid.UUID, uuid.UUID] = {
        occ.transaction_id: occ.charge_id
        for occ in occ_by_txn.values()
        if occ.match_method == "manual"
    }

    for d in detected:
        if any(_matches_rejected(rej, d, fx) for rej in rejected_charges):
            continue

        rc: RecurringCharge | None = None
        cand_sk = by_series_key.get(d.series_key)
        if cand_sk is not None and cand_sk.id not in matched_charge_ids:
            rc = cand_sk

        if rc is None:
            # Priority 2: overlap with existing occurrences (same merchant/direction)
            d_txn_uuids = {uuid.UUID(tid) for tid in d.transaction_ids}
            for candidate in active_pool:
                if candidate.id in matched_charge_ids:
                    continue
                if (
                    candidate.merchant_key == d.merchant_key
                    and candidate.direction == d.direction
                ):
                    cand_txns = {
                        occ.transaction_id
                        for occ, _, _ in occ_by_charge.get(candidate.id, [])
                    }
                    if cand_txns & d_txn_uuids:
                        rc = candidate
                        break

        if rc is None:
            # Priority 3: legacy migrated row matching exact or v2-normalized key
            legacy_matches: list[tuple[int, Decimal, RecurringCharge]] = []
            for candidate in active_pool:
                if candidate.id in matched_charge_ids:
                    continue
                if candidate.direction != d.direction or not _is_legacy_row(candidate):
                    continue
                exact = candidate.merchant_key == d.merchant_key
                if not exact and d.merchant_key not in legacy_v2_map.get(
                    candidate.id, ()
                ):
                    continue
                cand_eur = fx.to_eur(
                    abs(candidate.amount), candidate.currency, d.last_seen_date
                )
                amt_diff = abs(cand_eur - d.expected_amount_eur)
                legacy_matches.append((0 if exact else 1, amt_diff, candidate))
            if legacy_matches:
                legacy_matches.sort(key=lambda item: (item[0], item[1]))
                rc = legacy_matches[0][2]

        is_new = rc is None
        if rc is None:
            sk = _unique_series_key(d.series_key, taken_series_keys)
            inferred_cat = _infer_category_id(d.transaction_ids, txns_by_id)
            last_t = (
                txns_by_id.get(d.transaction_ids[-1]) if d.transaction_ids else None
            )
            rc = RecurringCharge(
                user_id=user_id,
                series_key=sk,
                merchant_key=d.merchant_key,
                display_name=d.display_name,
                direction=d.direction,
                source="auto",
                category_id=inferred_cat,
                account_id=uuid.UUID(last_t.account_id) if last_t else None,
                amount=d.expected_amount,
                amount_min=d.amount_min,
                amount_max=d.amount_max,
                amount_type=d.amount_type,
                currency=d.currency,
                previous_amount=d.previous_amount if d.price_changed else None,
                price_changed_at=d.price_changed_at if d.price_changed else None,
                periodicity=d.periodicity,
                anchor_type=d.anchor_type,
                anchor_value=d.anchor_value,
                weekend_mode=d.weekend_mode,
                status=d.status,
                end_reason="auto_lapsed" if d.status == "ended" else None,
                ended_at=today if d.status == "ended" else None,
                user_confirmed=False,
                confidence=d.confidence,
                occurrence_count=d.occurrence_count,
                first_seen_date=d.first_seen_date,
                last_seen_date=d.last_seen_date,
                next_predicted_date=d.next_expected_date,
                signals=d.signals or None,
            )
            db.add(rc)
            await db.flush()
            active_pool.append(rc)
            by_series_key[sk] = rc
            occ_by_charge[rc.id] = []
        else:
            if (
                rc.series_key is None or rc.series_key.endswith("|legacy")
            ) and d.series_key not in taken_series_keys:
                if rc.series_key:
                    taken_series_keys.discard(rc.series_key)
                rc.series_key = d.series_key
                taken_series_keys.add(d.series_key)
                by_series_key[d.series_key] = rc

        matched_charge_ids.add(rc.id)

        existing_links = occ_by_charge.get(rc.id, [])
        existing_txn_ids = {occ.transaction_id for occ, _, _ in existing_links}
        desired_txn_ids = {uuid.UUID(tid) for tid in d.transaction_ids}

        if rc.source == "auto" and not rc.is_user_modified:
            stale_ids = [
                occ.id
                for occ, conn_st, _ in existing_links
                if occ.match_method == "auto"
                and conn_st != "disconnected"
                and occ.transaction_id not in desired_txn_ids
            ]
            if stale_ids:
                await db.execute(
                    sa_delete(RecurringOccurrence).where(
                        RecurringOccurrence.id.in_(stale_ids)
                    )
                )
                stale_set = set(stale_ids)
                for occ, _, _ in existing_links:
                    if occ.id in stale_set:
                        claimed_txns.pop(occ.transaction_id, None)
                existing_links = [
                    item for item in existing_links if item[0].id not in stale_set
                ]
                occ_by_charge[rc.id] = existing_links
                existing_txn_ids = {occ.transaction_id for occ, _, _ in existing_links}

        for tid_str in d.transaction_ids:
            tid = uuid.UUID(tid_str)
            if tid in existing_txn_ids:
                continue
            if tid in manual_txns and manual_txns[tid] != rc.id:
                continue
            owner = claimed_txns.get(tid)
            if owner is not None and owner != rc.id:
                continue
            t_obj = txns_by_id.get(tid_str)
            new_occ = RecurringOccurrence(
                user_id=user_id,
                charge_id=rc.id,
                transaction_id=tid,
                match_method="auto",
                expected_date=t_obj.date if t_obj else None,
                expected_amount=d.expected_amount,
            )
            db.add(new_occ)
            claimed_txns[tid] = rc.id
            existing_txn_ids.add(tid)
            existing_links.append(
                (new_occ, "active", t_obj.date if t_obj else d.last_seen_date)
            )
        occ_by_charge[rc.id] = existing_links

        linked_dates = sorted(txn_date for _, _, txn_date in existing_links)
        total_occ = len(existing_links) if existing_links else d.occurrence_count
        eff_first = linked_dates[0] if linked_dates else d.first_seen_date
        eff_last = linked_dates[-1] if linked_dates else d.last_seen_date

        if not is_new:
            prev_status = rc.status
            if rc.is_user_modified or rc.source == "manual":
                rc.occurrence_count = total_occ
                rc.first_seen_date = eff_first
                if eff_last > rc.last_seen_date:
                    rc.last_seen_date = eff_last
                    rc.next_predicted_date = compute_next_date_from_rule(
                        eff_last,
                        rc.periodicity,
                        rc.anchor_type,
                        rc.anchor_value,
                        rc.weekend_mode,
                    )
                if d.price_changed and d.price_changed_at:
                    rc.previous_amount = d.previous_amount
                    rc.price_changed_at = d.price_changed_at
            else:
                rc.merchant_key = d.merchant_key
                rc.display_name = d.display_name
                rc.amount = d.expected_amount
                rc.amount_min = d.amount_min
                rc.amount_max = d.amount_max
                rc.amount_type = d.amount_type
                rc.currency = d.currency
                rc.periodicity = d.periodicity
                rc.anchor_type = d.anchor_type
                rc.anchor_value = d.anchor_value
                rc.weekend_mode = d.weekend_mode
                rc.confidence = d.confidence
                rc.occurrence_count = total_occ
                rc.first_seen_date = eff_first
                rc.last_seen_date = eff_last
                rc.next_predicted_date = d.next_expected_date
                rc.signals = d.signals or None
                if rc.category_id is None:
                    rc.category_id = _infer_category_id(d.transaction_ids, txns_by_id)
                if d.price_changed:
                    rc.previous_amount = d.previous_amount
                    rc.price_changed_at = d.price_changed_at

            if prev_status == "paused":
                if rc.paused_at is not None and eff_last > rc.paused_at:
                    rc.status = "active"
                    rc.paused_at = None
                    rc.end_reason = None
                else:
                    rc.status = "paused"
            elif prev_status == "ended":
                if rc.end_reason in ("installment_completed", "merged"):
                    rc.status = "ended"
                elif rc.ended_at is not None and eff_last > rc.ended_at:
                    rc.status = "suggested"
                    rc.ended_at = None
                    rc.end_reason = None
                else:
                    rc.status = "ended"
            else:
                if rc.is_user_modified or rc.source == "manual":
                    base_st = (
                        "active"
                        if (rc.user_confirmed or prev_status != "suggested")
                        else "suggested"
                    )
                    computed = apply_lifecycle_status(
                        base_st, rc.periodicity, rc.next_predicted_date, today
                    )
                else:
                    computed = (
                        "active"
                        if (rc.user_confirmed and d.status == "suggested")
                        else d.status
                    )
                computed = _reconcile_installment(rc, linked_dates, computed)
                if computed == "ended" and rc.end_reason is None:
                    rc.end_reason = "auto_lapsed"
                    rc.ended_at = today
                rc.status = computed

    # Match active transactions against unmatched manual / user-modified series
    for rc in active_pool:
        if rc.id in matched_charge_ids:
            continue
        if not (rc.source == "manual" or rc.is_user_modified):
            continue
        if rc.status in ("suspended", "rejected"):
            continue
        if rc.status == "ended" and rc.end_reason in (
            "installment_completed",
            "merged",
        ):
            continue

        pattern_key = normalize_merchant_query(
            rc.match_merchant_pattern or rc.merchant_key or rc.display_name
        )
        if not pattern_key:
            continue

        existing_links = occ_by_charge.get(rc.id, [])
        existing_txn_ids = {occ.transaction_id for occ, _, _ in existing_links}
        added_any = False

        for t in sorted(txns, key=lambda x: x.date):
            if t.direction != rc.direction:
                continue
            tid = uuid.UUID(t.id)
            if tid in existing_txn_ids or tid in claimed_txns:
                continue
            t_key = txn_keys.get(t.id, "")
            if not t_key:
                continue
            key_match = t_key == pattern_key or (
                len(pattern_key) >= 3 and (pattern_key in t_key or t_key in pattern_key)
            )
            if not key_match:
                continue
            amt = abs(t.amount)
            if rc.match_amount_min is not None or rc.match_amount_max is not None:
                if rc.match_amount_min is not None and amt < rc.match_amount_min:
                    continue
                if rc.match_amount_max is not None and amt > rc.match_amount_max:
                    continue
            else:
                if t.currency != rc.currency:
                    continue
                tol = max(Decimal("1.00"), rc.amount * Decimal("0.25"))
                if abs(amt - rc.amount) > tol:
                    continue

            new_occ = RecurringOccurrence(
                user_id=user_id,
                charge_id=rc.id,
                transaction_id=tid,
                match_method="auto",
                expected_date=t.date,
                expected_amount=rc.amount,
            )
            db.add(new_occ)
            claimed_txns[tid] = rc.id
            existing_txn_ids.add(tid)
            existing_links.append((new_occ, "active", t.date))
            added_any = True

        if added_any:
            occ_by_charge[rc.id] = existing_links
            linked_dates = sorted(txn_date for _, _, txn_date in existing_links)
            rc.occurrence_count = len(existing_links)
            rc.first_seen_date = linked_dates[0]
            new_last = linked_dates[-1]
            if new_last > rc.last_seen_date:
                rc.last_seen_date = new_last
                rc.next_predicted_date = compute_next_date_from_rule(
                    new_last,
                    rc.periodicity,
                    rc.anchor_type,
                    rc.anchor_value,
                    rc.weekend_mode,
                )
            if rc.status == "paused" and rc.paused_at and new_last > rc.paused_at:
                rc.status = "active"
                rc.paused_at = None
                rc.end_reason = None
            elif rc.status == "ended" and rc.ended_at and new_last > rc.ended_at:
                rc.status = "suggested"
                rc.ended_at = None
                rc.end_reason = None
            else:
                rc.status = _reconcile_installment(rc, linked_dates, rc.status)
            matched_charge_ids.add(rc.id)

    # Temporal overdue / auto-lapse transitions for unmatched existing series
    for rc in active_pool:
        if rc.id in matched_charge_ids:
            continue
        if rc.status not in ("suggested", "active", "overdue"):
            continue
        if (
            _is_legacy_row(rc)
            and rc.source == "auto"
            and rc.status == "suggested"
            and not rc.user_confirmed
            and not rc.is_user_modified
            and not occ_by_charge.get(rc.id)
        ):
            rc.status = "ended"
            rc.end_reason = "auto_lapsed"
            rc.ended_at = today
            continue
        base_st = "suggested" if rc.status == "suggested" else "active"
        new_st = apply_lifecycle_status(
            base_st, rc.periodicity, rc.next_predicted_date, today
        )
        if new_st == "ended":
            rc.status = "ended"
            rc.end_reason = "auto_lapsed"
            rc.ended_at = today
        elif new_st == "overdue":
            rc.status = "overdue"

    await db.flush()
    elapsed_ms = int((time.perf_counter() - t0) * 1000)
    logger.info(
        "recurring_detection_done user=%s txns=%d series=%d elapsed_ms=%d",
        opaque_ref(user_id),
        len(txns),
        len(detected),
        elapsed_ms,
    )


async def _suspend_without_detecting(db: AsyncSession, user_id: uuid.UUID) -> None:
    active_merchants = await _paid_merchants(db, user_id, disconnected=False)
    charges = await _load_charges(db, user_id)
    occ_states = await _load_occurrence_states(db, user_id)
    occ_by_charge: dict[uuid.UUID, list[tuple[RecurringOccurrence, str, date]]] = {}
    for occ, conn_st, txn_date in occ_states:
        occ_by_charge.setdefault(occ.charge_id, []).append((occ, conn_st, txn_date))
    await _suspend_exclusive(db, user_id, charges, active_merchants, occ_by_charge)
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
    """Count remaining occurrences of an active/overdue series in the current month."""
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


async def _refresh_occurrence_stats(db: AsyncSession, rc: RecurringCharge) -> None:
    """Recompute occurrence_count, date bounds, and installment_paid from DB links."""
    rows = (
        await db.execute(
            select(Transaction.date, Transaction.amount)
            .join(
                RecurringOccurrence,
                RecurringOccurrence.transaction_id == Transaction.id,
            )
            .where(RecurringOccurrence.charge_id == rc.id)
            .order_by(Transaction.date.asc())
        )
    ).all()
    rc.occurrence_count = len(rows)
    if rows:
        dates = [r[0] for r in rows]
        rc.first_seen_date = dates[0]
        rc.last_seen_date = dates[-1]
        if rc.is_installment and rc.installment_total is not None:
            start = rc.installment_start_date or dates[0]
            rc.installment_start_date = start
            rc.installment_paid = sum(1 for d in dates if d >= start)
            if rc.installment_paid >= rc.installment_total:
                rc.status = "ended"
                rc.end_reason = "installment_completed"
                rc.ended_at = dates[-1]
    elif rc.is_installment:
        rc.installment_paid = 0


# ---------------------------------------------------------------------------
# Mutations
# ---------------------------------------------------------------------------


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
        seed_txn = await db.scalar(
            select(Transaction).where(
                Transaction.id == data.seed_transaction_id,
                Transaction.user_id == user_id,
            )
        )
        if seed_txn is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Transaction not found",
            )
        is_tr = await db.scalar(
            select(Transaction.id).where(
                Transaction.id == seed_txn.id,
                is_transfer(),
            )
        )
        if is_tr is not None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Un traspaso no puede marcarse como recurrente.",
            )
        existing_link = await db.scalar(
            select(RecurringOccurrence.id).where(
                RecurringOccurrence.transaction_id == seed_txn.id
            )
        )
        if existing_link is not None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Este movimiento ya pertenece a una serie recurrente.",
            )

    merchant_key = normalize_merchant_query(
        data.match_merchant_pattern or data.display_name
    )
    if not merchant_key and seed_txn is not None:
        dummy = Txn(
            id=str(seed_txn.id),
            account_id=str(seed_txn.account_id),
            bank_name="",
            connection_status="active",
            date=seed_txn.date,
            value_date=seed_txn.value_date,
            amount=seed_txn.amount,
            currency=seed_txn.currency,
            direction="CRDT" if seed_txn.credit_debit_indicator == "CRDT" else "DBIT",
            status=seed_txn.status,
            description=seed_txn.description,
            creditor_name=seed_txn.creditor_name,
            debtor_name=seed_txn.debtor_name,
            bank_transaction_code=seed_txn.bank_transaction_code,
        )
        merchant_key = extract_counterparty(dummy, use_brand_aliases=True)[0]
    merchant_key = (merchant_key or data.display_name.upper().strip())[:120]

    anchor_type = data.anchor_type or _DEFAULT_ANCHOR_TYPE.get(
        data.periodicity, "FIXED_DOM"
    )
    if data.anchor_value is not None:
        anchor_value = data.anchor_value
    elif anchor_type == "FIXED_DOW":
        anchor_value = data.next_predicted_date.weekday()
    elif anchor_type == "FIXED_MONTH_DAY":
        anchor_value = (
            data.next_predicted_date.month * 100 + data.next_predicted_date.day
        )
    elif anchor_type == "LAST_BUSINESS_DAY":
        anchor_value = 0
    elif anchor_type == "END_OF_MONTH":
        anchor_value = 31
    else:
        anchor_value = data.next_predicted_date.day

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
        occurrence_count=1 if seed_txn else 0,
        first_seen_date=seed_txn.date if seed_txn else None,
        last_seen_date=seed_txn.date if seed_txn else data.next_predicted_date,
        next_predicted_date=data.next_predicted_date,
        is_user_modified=True,
        match_merchant_pattern=data.match_merchant_pattern,
        match_amount_min=data.match_amount_min,
        match_amount_max=data.match_amount_max,
        is_installment=data.is_installment,
        installment_total=data.installment_total if data.is_installment else None,
        installment_paid=((1 if seed_txn else 0) if data.is_installment else None),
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
        db.add(
            RecurringOccurrence(
                user_id=user_id,
                charge_id=rc.id,
                transaction_id=seed_txn.id,
                match_method="manual",
                expected_date=seed_txn.date,
                expected_amount=rc.amount,
            )
        )
        await db.flush()
        await _refresh_occurrence_stats(db, rc)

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

    for attr in (
        "display_name",
        "amount",
        "amount_min",
        "amount_max",
        "amount_type",
        "currency",
        "direction",
        "periodicity",
        "next_predicted_date",
        "anchor_type",
        "anchor_value",
        "weekend_mode",
        "category_id",
        "account_id",
        "is_installment",
        "installment_total",
        "installment_start_date",
        "contract_end_date",
        "notes",
        "match_merchant_pattern",
        "match_amount_min",
        "match_amount_max",
    ):
        if attr in fields:
            val = getattr(data, attr)
            if attr == "display_name" and val is not None:
                val = val.strip()
            setattr(rc, attr, val)

    if rc.is_installment and rc.installment_total is None:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Indica el número total de plazos.",
        )
    if rc.is_installment is False:
        rc.installment_total = None
        rc.installment_paid = None
        rc.installment_start_date = None

    rc.is_user_modified = True
    await db.flush()
    if rc.is_installment and rc.installment_total is not None:
        await _refresh_occurrence_stats(db, rc)
        await db.flush()

    cat = await db.get(Category, rc.category_id) if rc.category_id is not None else None
    today = date.today()
    rates = (
        await load_rates(db, (rc.currency, user_currency), (today,))
        if rc.currency != user_currency
        else None
    )
    return _to_response(rc, cat, rates, today, user_currency)


async def confirm(
    db: AsyncSession,
    user_id: uuid.UUID,
    charge_id: uuid.UUID,
    user_currency: str = "EUR",
) -> RecurringChargeResponse:
    """User manually confirms a suggested charge."""
    rc = _require_charge(await get_by_id(db, user_id, charge_id))
    rc.user_confirmed = True
    if rc.status != SUSPENDED:
        rc.status = "active"
        rc.end_reason = None
        rc.ended_at = None
        rc.paused_at = None
    await db.flush()
    cat = await db.get(Category, rc.category_id) if rc.category_id else None
    today = date.today()
    rates = (
        await load_rates(db, (rc.currency, user_currency), (today,))
        if rc.currency != user_currency
        else None
    )
    return _to_response(rc, cat, rates, today, user_currency)


async def dismiss(db: AsyncSession, user_id: uuid.UUID, charge_id: uuid.UUID) -> bool:
    """Reject a recurring charge ('No es recurrente'). Detection skips its band."""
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
    today = date.today()
    rc.status = "paused"
    rc.paused_at = today
    await db.flush()
    cat = await db.get(Category, rc.category_id) if rc.category_id else None
    rates = (
        await load_rates(db, (rc.currency, user_currency), (today,))
        if rc.currency != user_currency
        else None
    )
    return _to_response(rc, cat, rates, today, user_currency)


async def end_series(
    db: AsyncSession,
    user_id: uuid.UUID,
    charge_id: uuid.UUID,
    user_currency: str = "EUR",
) -> RecurringChargeResponse:
    """Mark a recurring series as cancelled by the user ('Me he dado de baja')."""
    rc = _require_charge(await get_by_id(db, user_id, charge_id))
    today = date.today()
    rc.status = "ended"
    rc.end_reason = "user_cancelled"
    rc.ended_at = today
    rc.paused_at = None
    await db.flush()
    cat = await db.get(Category, rc.category_id) if rc.category_id else None
    rates = (
        await load_rates(db, (rc.currency, user_currency), (today,))
        if rc.currency != user_currency
        else None
    )
    return _to_response(rc, cat, rates, today, user_currency)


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

    rc.status = "active"
    rc.user_confirmed = True
    rc.paused_at = None
    rc.ended_at = None
    rc.end_reason = None
    await db.flush()
    cat = await db.get(Category, rc.category_id) if rc.category_id else None
    today = date.today()
    rates = (
        await load_rates(db, (rc.currency, user_currency), (today,))
        if rc.currency != user_currency
        else None
    )
    return _to_response(rc, cat, rates, today, user_currency)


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
    effective_start = (
        start_date
        or rc.installment_start_date
        or rc.first_seen_date
        or rc.last_seen_date
    )
    rc.installment_start_date = effective_start

    linked_dates = list(
        (
            await db.scalars(
                select(Transaction.date)
                .join(
                    RecurringOccurrence,
                    RecurringOccurrence.transaction_id == Transaction.id,
                )
                .where(RecurringOccurrence.charge_id == rc.id)
            )
        ).all()
    )
    if linked_dates:
        rc.installment_paid = sum(1 for d in linked_dates if d >= effective_start)
        if rc.installment_paid >= total:
            rc.status = "ended"
            rc.end_reason = "installment_completed"
            rc.ended_at = max(linked_dates)
    else:
        rc.installment_paid = rc.occurrence_count
        if rc.installment_paid >= total:
            rc.status = "ended"
            rc.end_reason = "installment_completed"
            rc.ended_at = rc.last_seen_date

    await db.flush()
    cat = await db.get(Category, rc.category_id) if rc.category_id else None
    today = date.today()
    rates = (
        await load_rates(db, (rc.currency, user_currency), (today,))
        if rc.currency != user_currency
        else None
    )
    return _to_response(rc, cat, rates, today, user_currency)


async def link_transaction(
    db: AsyncSession,
    user_id: uuid.UUID,
    charge_id: uuid.UUID,
    transaction_id: uuid.UUID,
    user_currency: str = "EUR",
) -> RecurringDetailResponse:
    """Manually link a user transaction to a recurring series."""
    rc = _require_charge(await get_by_id(db, user_id, charge_id))
    txn = await db.scalar(
        select(Transaction).where(
            Transaction.id == transaction_id,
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
            status_code=status.HTTP_409_CONFLICT,
            detail="Un traspaso no puede vincularse a una serie recurrente.",
        )

    existing = await db.scalar(
        select(RecurringOccurrence).where(RecurringOccurrence.transaction_id == txn.id)
    )
    if existing is not None:
        if existing.charge_id == rc.id:
            existing.match_method = "manual"
        else:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Este movimiento ya está vinculado a otra serie recurrente.",
            )
    else:
        db.add(
            RecurringOccurrence(
                user_id=user_id,
                charge_id=rc.id,
                transaction_id=txn.id,
                match_method="manual",
                expected_date=txn.date,
                expected_amount=rc.amount,
            )
        )
    await db.flush()
    await _refresh_occurrence_stats(db, rc)
    if txn.date >= rc.last_seen_date and rc.next_predicted_date <= txn.date:
        rc.next_predicted_date = compute_next_date_from_rule(
            txn.date,
            rc.periodicity,
            rc.anchor_type,
            rc.anchor_value,
            rc.weekend_mode,
        )
    await db.flush()
    return await get_detail(db, user_id, rc.id, user_currency)


async def unlink_transaction(
    db: AsyncSession,
    user_id: uuid.UUID,
    charge_id: uuid.UUID,
    transaction_id: uuid.UUID,
) -> bool:
    """Remove the occurrence link between a charge and a transaction."""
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
    await db.delete(occ)
    await db.flush()
    await _refresh_occurrence_stats(db, rc)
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

    await db.execute(
        update(RecurringOccurrence)
        .where(
            RecurringOccurrence.charge_id == source.id,
            RecurringOccurrence.user_id == user_id,
        )
        .values(charge_id=target.id)
    )
    target.is_user_modified = True
    if source.source == "manual":
        await db.delete(source)
    else:
        source.status = "ended"
        source.end_reason = "merged"
        source.ended_at = date.today()
        source.occurrence_count = 0
        source.series_key = None

    await db.flush()
    await _refresh_occurrence_stats(db, target)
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
    limit: int,
) -> list[ColdStartHint]:
    raw_hints = detect_cold_start_hints(txns, linked_txn_ids, limit=limit * 4)
    filtered = [
        h for h in raw_hints if (h.merchant_key, h.direction) not in existing_keys
    ]
    return filtered[:limit]


async def get_cold_start_hints(
    db: AsyncSession, user_id: uuid.UUID, *, limit: int = 5
) -> list[ColdStartHintResponse]:
    """Return up to ``limit`` 1-occurrence high-signal hints respecting dismissals."""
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
    if not raw_rows:
        return []

    txns: list[Txn] = [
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

    hints = await asyncio.to_thread(
        _build_cold_start_hints, txns, linked_ids, existing_keys, limit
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
    txn = await db.scalar(
        select(Transaction).where(
            Transaction.id == txn_id,
            Transaction.user_id == user_id,
        )
    )
    if txn is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Transaction not found",
        )

    direction: Direction = "CRDT" if txn.credit_debit_indicator == "CRDT" else "DBIT"
    dummy = Txn(
        id=str(txn.id),
        account_id=str(txn.account_id),
        bank_name="",
        connection_status="active",
        date=txn.date,
        value_date=txn.value_date,
        amount=txn.amount,
        currency=txn.currency,
        direction=direction,
        status=txn.status,
        description=txn.description,
        creditor_name=txn.creditor_name,
        debtor_name=txn.debtor_name,
        bank_transaction_code=txn.bank_transaction_code,
    )
    mk, disp = extract_counterparty(dummy, use_brand_aliases=True)
    mk = (mk or (txn.description or "UNKNOWN").upper().strip())[:120]
    disp = (disp or txn.description or mk)[:200]

    existing = await db.scalar(
        select(RecurringCharge.id).where(
            RecurringCharge.user_id == user_id,
            RecurringCharge.merchant_key == mk,
            RecurringCharge.direction == direction,
            RecurringCharge.status == "rejected",
        )
    )
    if existing is not None:
        return True

    amt = abs(txn.amount).quantize(_CENT, ROUND_HALF_UP)
    db.add(
        RecurringCharge(
            user_id=user_id,
            series_key=f"HINT|{txn.id}",
            merchant_key=mk,
            display_name=disp,
            direction=direction,
            source="auto",
            amount=amt,
            amount_min=amt,
            amount_max=amt,
            currency=txn.currency,
            periodicity="MONTHLY",
            status="rejected",
            user_confirmed=False,
            confidence=0.4,
            occurrence_count=1,
            first_seen_date=txn.date,
            last_seen_date=txn.date,
            next_predicted_date=txn.date,
        )
    )
    await db.flush()
    return True
