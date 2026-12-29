"""Recurring charges service — Option C orchestration, occurrences, and lifecycle."""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from collections import Counter
from collections.abc import Collection, Sequence
from datetime import date
from decimal import Decimal

from fastapi import HTTPException, status
from sqlalchemy import delete as sa_delete
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.banking.models import BankAccount, BankConnection
from app.categories.models import Category
from app.core.logging_utils import opaque_ref
from app.exchange_rates.models import ExchangeRate
from app.recurring_charges.detector import (
    DetectedSeries,
    FxTable,
    apply_lifecycle_status,
    compute_next_date_from_rule,
    detect_option_c,
    lifecycle_thresholds,
)
from app.recurring_charges.models import RecurringCharge, RecurringOccurrence
from app.recurring_charges.normalization import (
    Direction,
    Txn,
    extract_counterparty,
    normalize_merchant_query,
)
from app.recurring_charges.schemas import RecurringChargeResponse
from app.transactions.models import Transaction
from app.transfers.service import is_transfer

logger = logging.getLogger(__name__)

# Paid only from banks that the user disconnected. It is not shown, but it keeps what
# the user decided about it, and comes back with the bank.
SUSPENDED = "suspended"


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
    # Identify charges that have no linked occurrences and need merchant-level fallback
    fallback_candidates = [
        c
        for c in kept
        if not occ_map.get(c.id) and c.merchant_key not in active_merchants
    ]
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
            if charge.merchant_key in disconnected_merchants - active_merchants:
                charge.status = SUSPENDED
            elif charge.status == SUSPENDED and charge.merchant_key in active_merchants:
                charge.status = _resume_status_for(charge)


# ---------------------------------------------------------------------------
# Reconciliation helpers
# ---------------------------------------------------------------------------


def _matches_rejected(rc: RecurringCharge, d: DetectedSeries, fx: FxTable) -> bool:
    """True if rejected row ``rc`` suppresses detected series ``d``.

    Matches by (merchant_key, direction, periodicity, amount band) so rejecting
    one PayPal subscription does not block another plan on the same gateway.
    """
    if rc.merchant_key != d.merchant_key or rc.direction != d.direction:
        return False
    if rc.series_key == d.series_key:
        return True
    if rc.series_key is None or rc.series_key.endswith("|legacy"):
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

    matched_charge_ids: set[uuid.UUID] = set()
    # Map charge_id -> set of active-connection txn_ids claimed by its occurrences
    claimed_txns: dict[uuid.UUID, uuid.UUID] = {
        occ.transaction_id: occ.charge_id for occ in occ_by_txn.values()
    }
    manual_txns: dict[uuid.UUID, uuid.UUID] = {
        occ.transaction_id: occ.charge_id
        for occ in occ_by_txn.values()
        if occ.match_method == "manual"
    }

    for d in detected:
        # 1. Respect rejected suppression fingerprints
        if any(_matches_rejected(rej, d, fx) for rej in rejected_charges):
            continue

        # 2. Match to an existing non-rejected series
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
            # Priority 3: legacy migrated row with same (merchant_key, direction)
            for candidate in active_pool:
                if candidate.id in matched_charge_ids:
                    continue
                if (
                    candidate.merchant_key == d.merchant_key
                    and candidate.direction == d.direction
                    and (
                        candidate.series_key is None
                        or candidate.series_key.endswith("|legacy")
                    )
                ):
                    rc = candidate
                    break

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
            # Upgrade legacy series_key cleanly if not already taken
            if (
                rc.series_key is None or rc.series_key.endswith("|legacy")
            ) and d.series_key not in taken_series_keys:
                if rc.series_key:
                    taken_series_keys.discard(rc.series_key)
                rc.series_key = d.series_key
                taken_series_keys.add(d.series_key)
                by_series_key[d.series_key] = rc

        matched_charge_ids.add(rc.id)

        # 3. Sync recurring_occurrences idempotently (never delete manual or
        # disconnected links, never steal a txn linked to another charge).
        existing_links = occ_by_charge.get(rc.id, [])
        existing_txn_ids = {occ.transaction_id for occ, _, _ in existing_links}
        desired_txn_ids = {uuid.UUID(tid) for tid in d.transaction_ids}

        # Remove stale auto links on active connections when auto & unmodified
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

        # Insert new auto links for transactions not claimed by another charge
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

        # 4. Update fields & reconcile lifecycle status on existing charges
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

            # Lifecycle state transitions
            if prev_status == "paused":
                if rc.paused_at is not None and eff_last > rc.paused_at:
                    rc.status = "active"
                    rc.paused_at = None
                    rc.end_reason = None
                else:
                    rc.status = "paused"
            elif prev_status == "ended":
                if rc.end_reason == "installment_completed":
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

    # 5. Match active transactions against unmatched manual / user-modified series
    for rc in active_pool:
        if rc.id in matched_charge_ids:
            continue
        if not (rc.source == "manual" or rc.is_user_modified):
            continue
        if rc.status in ("suspended", "rejected"):
            continue
        if rc.status == "ended" and rc.end_reason == "installment_completed":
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

    # 6. Temporal overdue / auto-lapse transitions for unmatched existing series
    for rc in active_pool:
        if rc.id in matched_charge_ids:
            continue
        if rc.status not in ("suggested", "active", "overdue"):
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
# Queries
# ---------------------------------------------------------------------------


def _is_within_upcoming_window(charge: RecurringCharge, today: date) -> bool:
    base_st = "suggested" if charge.status == "suggested" else "active"
    _, lapse = lifecycle_thresholds(charge.periodicity, base_st)
    return (today - charge.next_predicted_date).days <= lapse


async def get_upcoming(
    db: AsyncSession, user_id: uuid.UUID, *, as_of: date | None = None
) -> list[RecurringChargeResponse]:
    """Return active (suggested, active, overdue) non-expired charges by date."""
    today = as_of or date.today()
    stmt = (
        select(RecurringCharge)
        .where(
            RecurringCharge.user_id == user_id,
            RecurringCharge.status.in_(["suggested", "active", "overdue"]),
        )
        .order_by(RecurringCharge.next_predicted_date.asc())
    )
    charges = (await db.execute(stmt)).scalars().all()
    visible = [rc for rc in charges if _is_within_upcoming_window(rc, today)]
    return [RecurringChargeResponse.model_validate(rc) for rc in visible]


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


# ---------------------------------------------------------------------------
# Mutations
# ---------------------------------------------------------------------------


async def confirm(
    db: AsyncSession, user_id: uuid.UUID, charge_id: uuid.UUID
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
    return RecurringChargeResponse.model_validate(rc)


async def dismiss(db: AsyncSession, user_id: uuid.UUID, charge_id: uuid.UUID) -> bool:
    """User rejects/dismisses a charge. Detection will skip its fingerprint."""
    rc = await get_by_id(db, user_id, charge_id)
    if rc is None:
        return False
    rc.status = "rejected"
    await db.flush()
    return True


async def set_installment(
    db: AsyncSession,
    user_id: uuid.UUID,
    charge_id: uuid.UUID,
    total: int,
    *,
    start_date: date | None = None,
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
    return RecurringChargeResponse.model_validate(rc)


async def delete(db: AsyncSession, user_id: uuid.UUID, charge_id: uuid.UUID) -> bool:
    """Delete a manual series or reject an auto-detected one."""
    rc = await get_by_id(db, user_id, charge_id)
    if rc is None:
        return False
    await db.delete(rc)
    await db.flush()
    return True
