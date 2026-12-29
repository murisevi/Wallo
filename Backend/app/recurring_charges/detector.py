"""Option C recurring payments & income detection engine — pure Python.

Statistical-calendar engine enriched with ISO 20022/rail banking signals,
amount-first 1D clustering, gap-tolerant DP subsequence extraction, price-change
stitching, calendar/business-day anchors, and retail false-positive guardrails.
Zero database dependencies.
"""

from __future__ import annotations

import math
import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal
from statistics import median
from typing import ClassVar, Literal

from app.recurring_charges.normalization import (
    Direction,
    Txn,
    extract_counterparty,
    is_gateway_key,
    net_refunds_and_reversals,
    normalize_european_text,
)

Periodicity = Literal[
    "WEEKLY",
    "BIWEEKLY",
    "SEMI_MONTHLY",
    "MONTHLY",
    "BIMONTHLY",
    "QUARTERLY",
    "SEMIANNUAL",
    "ANNUAL",
]
AnchorType = Literal[
    "FIXED_DOW",
    "FIXED_DOM",
    "END_OF_MONTH",
    "LAST_BUSINESS_DAY",
    "SEMI_MONTHLY",
    "FIXED_MONTH_DAY",
]
AmountType = Literal["fixed", "fx_variable", "variable"]
WeekendMode = Literal["none", "before", "after", "in_month"]
SeriesStatus = Literal[
    "suggested",
    "active",
    "overdue",
    "paused",
    "ended",
    "rejected",
    "suspended",
]

PERIOD_DAYS: dict[str, int] = {
    "WEEKLY": 7,
    "BIWEEKLY": 14,
    "SEMI_MONTHLY": 15,
    "MONTHLY": 30,
    "BIMONTHLY": 60,
    "QUARTERLY": 91,
    "SEMIANNUAL": 182,
    "ANNUAL": 365,
}

PERIOD_MONTHS: dict[str, int] = {
    "WEEKLY": 0,
    "BIWEEKLY": 0,
    "SEMI_MONTHLY": 0,
    "MONTHLY": 1,
    "BIMONTHLY": 2,
    "QUARTERLY": 3,
    "SEMIANNUAL": 6,
    "ANNUAL": 12,
}

_CENT = Decimal("0.01")


class FxTable:
    """In-memory lookup table for EUR-equivalent clustering during detection.

    Uses real ECB rates loaded from the database when available; falls back to
    reference ratios ONLY for internal clustering when a currency has no rate
    stored yet (never used for user-facing totals or converted_amount).
    """

    DEFAULT_PER_EUR: ClassVar[dict[str, Decimal]] = {
        "EUR": Decimal("1.0"),
        "DKK": Decimal("7.4580"),
        "USD": Decimal("1.0850"),
        "GBP": Decimal("0.8540"),
        "SEK": Decimal("11.3200"),
        "NOK": Decimal("11.6100"),
        "CHF": Decimal("0.9420"),
        "PLN": Decimal("4.2950"),
    }

    def __init__(self, rows: list[tuple[str, date, Decimal]] | None = None) -> None:
        self._by_currency: dict[str, list[tuple[date, Decimal]]] = {}
        if rows:
            for cur, d, rate in rows:
                self._by_currency.setdefault(cur, []).append((d, rate))
            for lst in self._by_currency.values():
                lst.sort(key=lambda x: x[0])

    def rate_per_eur(self, currency: str, day: date) -> Decimal | None:
        if currency == "EUR":
            return Decimal("1")
        hist = self._by_currency.get(currency)
        if hist:
            lo, hi = 0, len(hist) - 1
            best: Decimal | None = None
            while lo <= hi:
                mid = (lo + hi) // 2
                if hist[mid][0] <= day:
                    best = hist[mid][1]
                    lo = mid + 1
                else:
                    hi = mid - 1
            if best is not None:
                return best
            return hist[0][1]
        return self.DEFAULT_PER_EUR.get(currency)

    def to_eur(self, amount: Decimal, currency: str, day: date) -> Decimal:
        rate = self.rate_per_eur(currency, day)
        if rate is None or rate == 0:
            return amount.quantize(_CENT, ROUND_HALF_UP)
        return (amount / rate).quantize(_CENT, ROUND_HALF_UP)


@dataclass
class DetectedSeries:
    """Output of the recurring detection engine for one recurring stream."""

    series_key: str
    merchant_key: str
    display_name: str
    direction: Direction
    periodicity: Periodicity
    status: SeriesStatus
    confidence: float
    expected_amount: Decimal
    amount_min: Decimal
    amount_max: Decimal
    amount_type: AmountType
    currency: str
    expected_amount_eur: Decimal
    occurrence_count: int
    first_seen_date: date
    last_seen_date: date
    next_expected_date: date
    anchor_type: AnchorType
    anchor_value: int
    weekend_mode: WeekendMode = "none"
    transaction_ids: list[str] = field(default_factory=list)
    banks: list[str] = field(default_factory=list)
    currencies_seen: list[str] = field(default_factory=list)
    price_changed: bool = False
    previous_amount: Decimal | None = None
    price_change_pct: float | None = None
    price_changed_at: date | None = None
    signals: list[str] = field(default_factory=list)
    # Enough evidence to be active without asking the user.
    auto_confirmed: bool = False
    is_installment: bool = False
    installment_total: int | None = None
    installment_paid: int | None = None
    installment_start_date: date | None = None


@dataclass(frozen=True)
class ColdStartHint:
    """Single-occurrence high-signal transaction proposed for assisted onboarding."""

    txn_id: str
    date: date
    merchant_key: str
    display_name: str
    direction: Direction
    amount: Decimal
    currency: str
    reason: str
    account_id: str
    bank_name: str


@dataclass
class UserOverride:
    """Persisted user lifecycle decisions used by pure lifecycle reconciliation."""

    series_key: str
    status: SeriesStatus | None = None
    user_confirmed: bool = False
    is_installment: bool = False
    installment_total: int | None = None
    installment_start_date: date | None = None
    paused_at: date | None = None
    ended_at: date | None = None


# ── Calendar helpers ─────────────────────────────────────────────────────────


def is_business_day(d: date) -> bool:
    return d.weekday() < 5


def last_day_of_month(year: int, month: int) -> int:
    nxt = date(year + 1, 1, 1) if month == 12 else date(year, month + 1, 1)
    return (nxt - timedelta(days=1)).day


def last_business_day_of_month(year: int, month: int) -> date:
    d = date(year, month, last_day_of_month(year, month))
    while not is_business_day(d):
        d -= timedelta(days=1)
    return d


def add_months_clamped(d: date, months: int, target_dom: int | None = None) -> date:
    total_m = (d.year * 12 + (d.month - 1)) + months
    y, m0 = divmod(total_m, 12)
    m = m0 + 1
    dom = target_dom if target_dom is not None else d.day
    return date(y, m, min(dom, last_day_of_month(y, m)))


def adjust_weekend_tink(d: date, mode: str = "in_month") -> date:
    """Apply weekend adjustment rule (none, before, after, or Tink in_month)."""
    if is_business_day(d) or mode == "none":
        return d
    if mode == "before":
        while not is_business_day(d):
            d -= timedelta(days=1)
        return d
    if mode == "after":
        while not is_business_day(d):
            d += timedelta(days=1)
        return d
    fwd = d
    while not is_business_day(fwd):
        fwd += timedelta(days=1)
    if fwd.month == d.month:
        return fwd
    bwd = d
    while not is_business_day(bwd):
        bwd -= timedelta(days=1)
    return bwd


# A payment this close to the next nominal date is that one, paid early: a payment due
# on Sunday the 1st arrives on Friday the 30th of the month before.
_EARLY_DAYS = 7
# And one this far before the nominal date of its month is late for the month before.
_PREVIOUS_CYCLE_DAYS = 20


def covered_cycle(
    paid_on: date, periodicity: str, anchor_type: str, anchor_value: int
) -> date:
    """Nominal due date that a payment settles, before any weekend adjustment."""
    if PERIOD_MONTHS.get(periodicity, 1) == 0:
        return paid_on

    if (
        periodicity == "ANNUAL"
        and anchor_type == "FIXED_MONTH_DAY"
        and 1 <= anchor_value // 100 <= 12
    ):
        month, dom = divmod(anchor_value, 100)
        nominals = [
            date(year, month, max(1, min(dom, last_day_of_month(year, month))))
            for year in (paid_on.year - 1, paid_on.year, paid_on.year + 1)
        ]
        nearest = min(nominals, key=lambda d: abs((d - paid_on).days))
        if abs((nearest - paid_on).days) <= 45:
            return nearest

    def nominal(months: int) -> date:
        month_start = add_months_clamped(paid_on, months, target_dom=1)
        if anchor_type == "LAST_BUSINESS_DAY":
            return last_business_day_of_month(month_start.year, month_start.month)
        dom = 31 if anchor_type == "END_OF_MONTH" else anchor_value % 100
        return add_months_clamped(month_start, 0, max(1, min(31, dom or paid_on.day)))

    if (nominal(1) - paid_on).days <= _EARLY_DAYS:
        return nominal(1)
    if (nominal(0) - paid_on).days >= _PREVIOUS_CYCLE_DAYS:
        return nominal(-1)
    return nominal(0)


def compute_next_date_from_rule(
    last_date: date,
    periodicity: str,
    anchor_type: str,
    anchor_value: int,
    weekend_mode: str = "none",
) -> date:
    """Project the next expected date after ``last_date`` using stored anchor rules."""
    months_step = PERIOD_MONTHS.get(periodicity, 1)
    if months_step == 0:
        step = PERIOD_DAYS.get(periodicity, 7)
        nxt = last_date + timedelta(days=step)
        if anchor_type == "FIXED_DOW" and 0 <= anchor_value <= 6:
            diff = (anchor_value - nxt.weekday()) % 7
            if diff == 1:
                nxt += timedelta(days=1)
            elif diff == 6:
                nxt -= timedelta(days=1)
        return nxt

    paid = covered_cycle(last_date, periodicity, anchor_type, anchor_value)
    if anchor_type == "LAST_BUSINESS_DAY":
        nxt = add_months_clamped(paid, months_step, target_dom=1)
        return last_business_day_of_month(nxt.year, nxt.month)
    if anchor_type == "END_OF_MONTH":
        return add_months_clamped(paid, months_step, target_dom=31)
    dom = max(1, min(31, anchor_value % 100 or last_date.day))
    return adjust_weekend_tink(
        add_months_clamped(paid, months_step, target_dom=dom), mode=weekend_mode
    )


# Product rule: two payments never confirm a series, whatever its periodicity.
AUTO_CONFIRM_MIN_PAYMENTS = 3
AUTO_CONFIRM_MIN_CONFIDENCE = 0.76


def has_enough_evidence(payments: int, confidence: float) -> bool:
    """True if a series can be active without the user confirming it."""
    return (
        payments >= AUTO_CONFIRM_MIN_PAYMENTS
        and confidence >= AUTO_CONFIRM_MIN_CONFIDENCE
    )


def lifecycle_thresholds(periodicity: str, base_status: str) -> tuple[int, int]:
    """Return (grace_days, lapse_days) for overdue and auto_lapsed transitions."""
    p_days = PERIOD_DAYS.get(periodicity, 30)
    grace = min(10, max(3, p_days // 5))
    if base_status == "suggested":
        lapse = max(12, int(p_days * 0.60))
    else:
        lapse = max(21, int(p_days * 1.15))
    return grace, lapse


def apply_lifecycle_status(
    base_status: str,
    periodicity: str,
    next_expected: date,
    as_of: date,
) -> SeriesStatus:
    """Compute active -> overdue -> ended based on overdue days.

    Nobody has confirmed a suggestion, so it is never overdue: it waits, and then ends.
    """
    grace, lapse = lifecycle_thresholds(periodicity, base_status)
    overdue_days = (as_of - next_expected).days
    if overdue_days > lapse:
        return "ended"
    if base_status != "active":
        return "suggested"
    return "overdue" if overdue_days > grace else "active"


# ── Internal math & filters ──────────────────────────────────────────────────


def _dec_median(vals: list[Decimal]) -> Decimal:
    s = sorted(vals)
    n = len(s)
    if n == 0:
        return Decimal("0.00")
    if n % 2 == 1:
        return s[n // 2].quantize(_CENT, ROUND_HALF_UP)
    return ((s[n // 2 - 1] + s[n // 2]) / Decimal("2")).quantize(_CENT, ROUND_HALF_UP)


def _cv(vals: list[Decimal]) -> float:
    if len(vals) < 2:
        return 0.0
    fvals = [float(v) for v in vals]
    mean = sum(fvals) / len(fvals)
    if mean <= 1e-9:
        return 0.0
    var = sum((x - mean) ** 2 for x in fvals) / len(fvals)
    return math.sqrt(var) / mean


def _month_diff(d1: date, d2: date) -> int:
    return (d2.year - d1.year) * 12 + (d2.month - d1.month)


def _effective_eur(t: Txn, fx: FxTable) -> Decimal:
    if t.original_amount is not None and t.original_currency:
        return fx.to_eur(abs(t.original_amount), t.original_currency, t.date)
    return fx.to_eur(abs(t.amount), t.currency, t.date)


def _clean_base_filter(
    txns: list[Txn], include_disconnected: bool = False
) -> list[Txn]:
    out: list[Txn] = []
    for t in txns:
        if not include_disconnected and t.connection_status == "disconnected":
            continue
        if t.status != "BOOK":
            continue
        if t.is_active_transfer:
            continue
        if abs(t.amount) == 0:
            continue
        out.append(t)
    return out


# ── Cadence specs & ISO 20022/rail/domain signals ────────────────────────────


@dataclass(frozen=True)
class _CadenceSpec:
    name: Periodicity
    target_days: float
    months_step: int
    min_iv: int
    max_iv: int
    skip_min: int
    skip_max: int
    min_hits: int
    allow_skip_min_hits: int


_CADENCE_SPECS: list[_CadenceSpec] = [
    _CadenceSpec("WEEKLY", 7.0, 0, 5, 9, 12, 16, 3, 4),
    _CadenceSpec("BIWEEKLY", 14.0, 0, 11, 19, 25, 32, 3, 4),
    _CadenceSpec("MONTHLY", 30.44, 1, 23, 39, 54, 67, 2, 3),
    _CadenceSpec("BIMONTHLY", 60.88, 2, 53, 69, 112, 130, 2, 3),
    _CadenceSpec("QUARTERLY", 91.31, 3, 81, 102, 172, 195, 2, 3),
    _CadenceSpec("SEMIANNUAL", 182.62, 6, 168, 198, 350, 382, 2, 3),
    _CadenceSpec("ANNUAL", 365.25, 12, 348, 383, 710, 750, 2, 3),
]

_NON_RECURRING_MCCS: frozenset[str] = frozenset(
    {
        "5411",
        "5422",
        "5441",
        "5451",
        "5462",
        "5499",
        "5812",
        "5813",
        "5814",
        "5200",
        "5211",
        "5251",
        "5311",
        "5651",
        "5691",
        "5912",
        "6011",
        "4111",
        "4121",
        "4131",
    }
)

_NON_RECURRING_TEXT_RE = re.compile(
    r"\b(?:MERCADONA|CARREFOUR|CARREF|LIDL|ALDI|DIA\s|NETTO|FOETEX|FOTEX|REMA\s*1000|"
    r"BILKA|COOP\s+KVICKLY|IRMA|SUPECO|SUPERMERCADO|PRIMAPRIX|"
    r"FARMACIA|APOTEK|SANAFARMACIA|"
    r"CAFE\s+BAR|CAFETERIA|RESTAURANTE|BAR\s+\d+|\w+\s+BAR|ESPRESSO\s+HOUSE|"
    r"STARBUCKS|MCDONALD|BURGER\s+KING|KEBAB|PIZZA|"
    r"JEM\s+FIX|IKEA|ZARA|UNIQLO|NORMAL\s+|"
    r"METRO\s+(?:SEVILLA|DE\s+MALAGA|MADRID)|REJSEKORT|BLABLACAR|UBER\s+EATS|"
    r"RETIRADA\s+DE\s+EFECTIVO|CAJERO|ATM|7\s*ELEVEN)\b"
)

_SALARY_GRANT_RE = re.compile(
    r"\b(?:NOMINA|ABONO\s+NOMINA|TRANSFER\s+OF\s+SALARY|SALARY|PAYROLL|SUELDO|PENSION|"
    r"UDBETALING|STYRELSEN|UDDANNELSES|BOLIGSTOETTE|STATENS\s+UDDANNELSES|"
    r"STIPEND|BECA|SUBVENCION)\b|\bSU\b"
)

_DIRECT_DEBIT_RE = re.compile(
    r"^(?:RECIBO|ADEUDO|RENTING)\b|"
    r"\b(?:REF\.?\s*MANDATO|BETALINGSSERVICE|SEPA\s+DIRECT\s+DEBIT)\b"
)

_UTILITY_HOUSING_RE = re.compile(
    r"\b(?:IBERDROLA|ENDESA|NATURGY|REPSOL|HOLALUZ|OCTOPUS|ENERGIA|ELECTRIC|AGUA|"
    r"EMASA|ALJARAFESA|KOLLEGI|BOLIG|ALQUILER|HUSLEJE|RENT\b|LEBARA|VODAFONE|"
    r"MOVISTAR|ORANGE|DIGI|LOWI|O2|PEPEPHONE|SEGURO|INSURANCE|FORSIKRING|MAPFRE|"
    r"MUTUA|SANITAS|ADESLAS|ALLIANZ|TRYG)\b"
)


@dataclass(frozen=True)
class _Signals:
    is_direct_debit: bool = False
    is_standing_order: bool = False
    is_salary_or_grant: bool = False
    is_bank_plan_fee: bool = False
    is_utility_or_housing: bool = False
    is_non_recurring_retail: bool = False
    has_recurring_category: bool = False
    is_p2p: bool = False

    def labels(self) -> list[str]:
        out = []
        if self.is_direct_debit:
            out.append("direct_debit")
        if self.is_standing_order:
            out.append("standing_order")
        if self.is_salary_or_grant:
            out.append("salary_or_grant")
        if self.is_bank_plan_fee:
            out.append("bank_plan_fee")
        if self.is_utility_or_housing:
            out.append("utility_or_housing")
        if self.is_non_recurring_retail:
            out.append("retail_guard")
        if self.has_recurring_category:
            out.append("category_prior")
        if self.is_p2p:
            out.append("p2p")
        return out


def _extract_signals(txns: list[Txn]) -> _Signals:
    is_dd = False
    is_stdo = False
    is_sal = False
    is_plan_fee = False
    is_util = False
    is_retail = False
    has_cat = False
    is_p2p = False

    seen_sigs: set[
        tuple[
            str | None,
            str | None,
            str | None,
            str | None,
            str | None,
            str | None,
        ]
    ] = set()
    for t in txns:
        key = (
            t.bank_transaction_code,
            t.merchant_category_code,
            t.category_name,
            t.creditor_name,
            t.debtor_name,
            t.description[:80] if t.description else None,
        )
        if key in seen_sigs:
            continue
        seen_sigs.add(key)

        btc = (t.bank_transaction_code or "").upper()
        mcc = (t.merchant_category_code or "").strip()
        nd = normalize_european_text(t.description or "")
        nc = normalize_european_text(t.creditor_name or "")
        ndb = normalize_european_text(t.debtor_name or "")
        combined = f"{nd} {nc} {ndb}"

        if any(tok in btc for tok in ("IDDT", "RDDT", "ESDD", "PMDD", "BBDD")):
            is_dd = True
        if _DIRECT_DEBIT_RE.search(nd):
            is_dd = True
        if "STDO" in btc:
            is_stdo = True
        if t.direction == "CRDT" and (
            any(tok in btc for tok in ("SALA", "PENS", "SSBE", "BENE"))
            or _SALARY_GRANT_RE.search(combined)
            or t.category_name == "Nómina"
        ):
            is_sal = True
        if btc == "CHARGE" and ("PLAN FEE" in nd or "SUBSCRIPTION" in nd):
            is_plan_fee = True
        if _UTILITY_HOUSING_RE.search(combined):
            is_util = True
        if (
            btc in {"ATM", "TOPUP", "EXCHANGE", "CASH"}
            or mcc in _NON_RECURRING_MCCS
            or _NON_RECURRING_TEXT_RE.search(combined)
        ):
            is_retail = True
        if t.category_name in {"Suscripciones", "Nómina", "Suministros", "Seguros"}:
            has_cat = True
        if "BIZUM" in nd or "MOBILEPAY" in combined:
            is_p2p = True

    if is_dd or is_stdo or is_sal:
        is_retail = False
    return _Signals(
        is_direct_debit=is_dd,
        is_standing_order=is_stdo,
        is_salary_or_grant=is_sal,
        is_bank_plan_fee=is_plan_fee,
        is_utility_or_housing=is_util,
        is_non_recurring_retail=is_retail,
        has_recurring_category=has_cat,
        is_p2p=is_p2p,
    )


def _cluster_amounts_1d(
    items: list[tuple[Txn, Decimal]],
    rel_eps: float = 0.09,
    abs_eps: Decimal = Decimal("0.60"),
    max_spread: float = 0.17,
) -> tuple[list[list[tuple[Txn, Decimal]]], list[tuple[Txn, Decimal]]]:
    """1D sorted-gap amount clustering in EUR-equivalent space."""
    if not items:
        return [], []
    ordered = sorted(items, key=lambda x: x[1])
    raw_clusters: list[list[tuple[Txn, Decimal]]] = [[ordered[0]]]
    for item in ordered[1:]:
        cur = raw_clusters[-1]
        prev_amt = cur[-1][1]
        first_amt = cur[0][1]
        step_tol = max(abs_eps, Decimal(str(rel_eps)) * prev_amt)
        spread_tol = max(Decimal("1.20"), Decimal(str(max_spread)) * first_amt)
        if (item[1] - prev_amt) <= step_tol and (item[1] - first_amt) <= spread_tol:
            cur.append(item)
        else:
            raw_clusters.append([item])

    clusters = [c for c in raw_clusters if len(c) >= 2]
    singles = [c[0] for c in raw_clusters if len(c) == 1]
    return clusters, singles


@dataclass
class _ChainMatch:
    spec: _CadenceSpec
    items: list[tuple[Txn, Decimal]]
    skips: int
    mean_err_days: float
    cadence_score: float


def _fit_best_chain(
    items: list[tuple[Txn, Decimal]],
    *,
    allow_biweekly_2: bool = False,
) -> _ChainMatch | None:
    """Find the strongest periodic subsequence via gap-tolerant DP."""
    ordered = sorted(items, key=lambda x: (x[0].date, x[0].id))
    if len(ordered) > 120:
        ordered = ordered[-120:]
    n = len(ordered)
    if n < 2:
        return None

    best_overall: _ChainMatch | None = None

    for spec in _CADENCE_SPECS:
        min_hits = (
            2 if (spec.name == "BIWEEKLY" and allow_biweekly_2) else spec.min_hits
        )

        dp_len = [1] * n
        dp_skips = [0] * n
        dp_err = [0.0] * n
        dp_prev = [-1] * n

        for i in range(1, n):
            di = ordered[i][0].date
            best_tuple = (1, 0, 0.0, -1)
            for j in range(i - 1, -1, -1):
                dj = ordered[j][0].date
                gap = (di - dj).days
                if gap <= 0:
                    continue
                if gap > spec.skip_max:
                    break

                is_step = False
                is_skip = False
                err = 0.0

                if spec.min_iv <= gap <= spec.max_iv:
                    if spec.months_step >= 1:
                        mdiff = _month_diff(dj, di)
                        if mdiff == spec.months_step:
                            expected = add_months_clamped(dj, spec.months_step)
                            err = abs((di - expected).days)
                            is_step = True
                        elif (
                            spec.name == "MONTHLY"
                            and mdiff in (0, 2)
                            and 23 <= gap <= 38
                        ):
                            err = abs(gap - 30.0)
                            is_step = True
                    else:
                        err = abs(gap - spec.target_days)
                        is_step = True
                elif spec.skip_min <= gap <= spec.skip_max:
                    if dp_skips[j] == 0:
                        if spec.months_step >= 1:
                            expected = add_months_clamped(dj, spec.months_step * 2)
                            err = abs((di - expected).days) + 2.0
                        else:
                            err = abs(gap - spec.target_days * 2) + 2.0
                        is_skip = True

                if not (is_step or is_skip):
                    continue

                cand_len = dp_len[j] + 1
                cand_skips = dp_skips[j] + (1 if is_skip else 0)
                cand_err = dp_err[j] + err
                cand_key = (cand_len, -cand_skips, -cand_err)
                best_key = (best_tuple[0], -best_tuple[1], -best_tuple[2])
                if cand_key > best_key:
                    best_tuple = (cand_len, cand_skips, cand_err, j)

            dp_len[i], dp_skips[i], dp_err[i], dp_prev[i] = best_tuple

        best_end = -1
        best_end_key = (0, -999, -999999.0, date.min)
        for i in range(n):
            chain_len = dp_len[i]
            sk = dp_skips[i]
            if chain_len < min_hits:
                continue
            if sk > 0 and chain_len < spec.allow_skip_min_hits:
                continue
            key = (chain_len, -sk, -dp_err[i], ordered[i][0].date)
            if key > best_end_key:
                best_end_key = key
                best_end = i

        if best_end < 0:
            continue

        chain: list[tuple[Txn, Decimal]] = []
        cur = best_end
        while cur != -1:
            chain.append(ordered[cur])
            cur = dp_prev[cur]
        chain.reverse()

        chain_len = len(chain)
        sk = dp_skips[best_end]
        mean_err = dp_err[best_end] / max(1, chain_len - 1)

        total_span = (chain[-1][0].date - chain[0][0].date).days
        expected_cycles = (chain_len - 1) + sk
        avg_cycle = total_span / max(1, expected_cycles)
        max_avg_drift = (
            5.5 if spec.name == "MONTHLY" else max(2.0, spec.target_days * 0.14)
        )
        if abs(avg_cycle - spec.target_days) > max_avg_drift:
            continue

        if spec.name == "MONTHLY" and chain_len == 2 and not (24 <= total_span <= 35):
            continue

        if spec.months_step >= 1 and chain_len >= 3:
            doms = [x[0].date.day for x in chain]
            anchor_dom = Counter(doms).most_common(1)[0][0]
            if Counter(doms)[anchor_dom] >= 2:
                anchor_errs = []
                for x in chain:
                    d_x = x[0].date
                    nom = date(
                        d_x.year,
                        d_x.month,
                        min(anchor_dom, last_day_of_month(d_x.year, d_x.month)),
                    )
                    anchor_errs.append(
                        min(
                            abs((d_x - nom).days),
                            abs((d_x - add_months_clamped(nom, -1, anchor_dom)).days),
                        )
                    )
                mean_err = min(mean_err, sum(anchor_errs) / len(anchor_errs))

        norm_tol = max(2.5, spec.target_days * 0.12)
        cadence_score = max(0.0, 1.0 - (mean_err / (norm_tol * 2.0)))
        if sk > 0:
            cadence_score = max(0.0, cadence_score - 0.08 * sk)

        cand = _ChainMatch(
            spec=spec,
            items=chain,
            skips=sk,
            mean_err_days=mean_err,
            cadence_score=cadence_score,
        )
        if best_overall is None:
            best_overall = cand
        else:
            c_rank = (
                len(cand.items),
                round(cand.cadence_score, 2),
                -cand.spec.target_days,
            )
            b_rank = (
                len(best_overall.items),
                round(best_overall.cadence_score, 2),
                -best_overall.spec.target_days,
            )
            if c_rank > b_rank:
                best_overall = cand

    return best_overall


def _infer_anchor_and_next_date(
    dates: list[date],
    spec: _CadenceSpec,
    direction: Direction,
) -> tuple[AnchorType, int, WeekendMode, date]:
    """Infer calendar/business-day anchor, weekend mode, and next expected date."""
    last = dates[-1]

    if spec.months_step == 0:
        dow = Counter(d.weekday() for d in dates).most_common(1)[0][0]
        nxt = compute_next_date_from_rule(last, spec.name, "FIXED_DOW", dow)
        return "FIXED_DOW", dow, "none", nxt

    if spec.name == "ANNUAL":
        anchor_val = last.month * 100 + last.day
        nxt = add_months_clamped(last, 12, target_dom=last.day)
        return "FIXED_MONTH_DAY", anchor_val, "none", nxt

    lbd_hits = sum(1 for d in dates if d == last_business_day_of_month(d.year, d.month))
    if lbd_hits >= max(2, len(dates) - 1) and all(d.day >= 26 for d in dates):
        nxt_raw = add_months_clamped(last, spec.months_step, target_dom=1)
        nxt = last_business_day_of_month(nxt_raw.year, nxt_raw.month)
        return "LAST_BUSINESS_DAY", 0, "before", nxt

    eom_hits = sum(1 for d in dates if d.day == last_day_of_month(d.year, d.month))
    has_diff_month_lens = len({last_day_of_month(d.year, d.month) for d in dates}) >= 2
    if (
        eom_hits == len(dates)
        and has_diff_month_lens
        and all(d.day >= 28 for d in dates)
    ):
        nxt_raw = add_months_clamped(last, spec.months_step, target_dom=31)
        return "END_OF_MONTH", 31, "none", nxt_raw

    doms = [d.day for d in dates]
    dom_counts = Counter(doms)
    most_common_dom, top_cnt = dom_counts.most_common(1)[0]
    if top_cnt >= 2:
        anchor_dom = most_common_dom
    elif len(dates) == 2 and abs(doms[1] - doms[0]) > 10:
        if (
            dates[1] == last_business_day_of_month(dates[1].year, dates[1].month)
            and dates[1].day >= 28
        ):
            nxt_raw = add_months_clamped(last, spec.months_step, target_dom=1)
            return (
                "LAST_BUSINESS_DAY",
                0,
                "before",
                last_business_day_of_month(nxt_raw.year, nxt_raw.month),
            )
        anchor_dom = doms[1]
    else:
        adjusted_doms = [
            30 if (d.day <= 3 and any(x.day >= 28 for x in dates)) else d.day
            for d in dates
        ]
        anchor_dom = max(1, min(31, round(median(adjusted_doms))))

    shifted_after = 0
    shifted_before = 0
    for d in dates:
        nom = covered_cycle(d, spec.name, "FIXED_DOM", anchor_dom)
        if not is_business_day(nom):
            delta = (d - nom).days
            if 1 <= delta <= 3:
                shifted_after += 1
            elif -3 <= delta <= -1:
                shifted_before += 1
        elif d.day <= 3 and anchor_dom >= 28:
            shifted_after += 1

    mode: WeekendMode
    if shifted_after > shifted_before:
        mode = "after"
    elif shifted_before > shifted_after:
        mode = "before"
    elif direction == "CRDT":
        mode = "before"
    else:
        mode = "none"

    nxt = compute_next_date_from_rule(last, spec.name, "FIXED_DOM", anchor_dom, mode)
    return "FIXED_DOM", anchor_dom, mode, nxt


def _build_series_from_chain(
    merchant_key: str,
    display_name: str,
    direction: Direction,
    chain: _ChainMatch,
    merchant_total_txns: int,
    merchant_span_months: float,
    as_of: date,
    fx: FxTable,
    signals: _Signals | None,
    *,
    price_changed: bool = False,
    previous_amount: Decimal | None = None,
    price_change_pct: float | None = None,
    price_changed_at: date | None = None,
    cluster_idx: int = 0,
) -> DetectedSeries | None:
    items = chain.items
    txns = [x[0] for x in items]
    eur_amts = [x[1] for x in items]
    dates = [t.date for t in txns]
    occ = len(txns)
    spec = chain.spec

    gateway = is_gateway_key(merchant_key)
    purity = occ / max(1, merchant_total_txns)
    density = merchant_total_txns / max(1.0, merchant_span_months)

    if not gateway and merchant_total_txns >= 6:
        if density >= 4.0 and purity < 0.45:
            return None
        if spec.name == "WEEKLY" and density >= 6.0 and purity < 0.65:
            return None

    cv_eur = _cv(eur_amts)
    ratio_eur = float(max(eur_amts) / min(eur_amts)) if min(eur_amts) > 0 else 999.0

    primary_currency = txns[-1].currency
    native_amts = [abs(t.amount) for t in txns if t.currency == primary_currency]
    recent_native = native_amts[-3:] if native_amts else [abs(txns[-1].amount)]
    use_latest = price_changed or (len(native_amts) == 2 and ratio_eur >= 1.25)
    expected_native = abs(txns[-1].amount) if use_latest else _dec_median(recent_native)
    expected_eur = fx.to_eur(expected_native, primary_currency, txns[-1].date)

    native_cv = _cv(native_amts) if len(native_amts) >= 2 else cv_eur
    currencies_seen = sorted({t.currency for t in txns})

    if native_cv <= 0.005 and len(currencies_seen) == 1:
        amt_type: AmountType = "fixed"
    elif cv_eur <= 0.09:
        amt_type = (
            "fx_variable"
            if (len(currencies_seen) > 1 or native_cv > 0.005)
            else "fixed"
        )
    else:
        amt_type = "variable"

    sig_bonus = 0.0
    if signals is not None:
        if signals.is_non_recurring_retail:
            if occ < 3 or cv_eur > 0.05 or chain.mean_err_days > 2.0:
                return None
            sig_bonus -= 0.22
        if signals.is_standing_order:
            sig_bonus += 0.25
        if signals.is_direct_debit and not gateway:
            sig_bonus += 0.18
        elif signals.is_direct_debit and gateway:
            sig_bonus += 0.06
        if signals.is_salary_or_grant:
            sig_bonus += 0.24
        if signals.is_utility_or_housing:
            sig_bonus += 0.10
        if signals.has_recurring_category:
            sig_bonus += 0.05

    if cv_eur <= 0.01:
        amt_score = 1.00
    elif cv_eur <= 0.08:
        amt_score = 0.90
    elif cv_eur <= 0.20:
        amt_score = 0.74
    elif cv_eur <= 0.45:
        amt_score = 0.52
    else:
        if signals and (signals.is_salary_or_grant or signals.is_direct_debit):
            amt_score = 0.45
        else:
            return None

    if occ >= 5:
        occ_score = 0.96
    elif occ == 4:
        occ_score = 0.88
    elif occ == 3:
        occ_score = 0.76
    else:
        occ_score = 0.42

    if occ == 2:
        if spec.name == "WEEKLY":
            return None
        if spec.name == "BIWEEKLY" and not (
            signals and (signals.is_standing_order or signals.is_salary_or_grant)
        ):
            return None
        strong_signal = bool(
            signals
            and (
                signals.is_direct_debit
                or signals.is_standing_order
                or signals.is_salary_or_grant
            )
        )
        if not strong_signal and (cv_eur > 0.08 or ratio_eur > 1.15):
            return None
        if not strong_signal and chain.mean_err_days > 3.5:
            return None
        if not gateway and not strong_signal:
            if density >= 2.2:
                return None
            if spec.name != "ANNUAL" and merchant_total_txns >= 4 and purity < 0.70:
                return None
            if (
                spec.name in {"BIMONTHLY", "QUARTERLY", "SEMIANNUAL"}
                and merchant_total_txns >= 3
                and purity < 0.75
            ):
                return None

    purity_factor = 1.0 if gateway else min(1.0, 0.5 + 0.5 * purity)
    confidence = (
        0.38 * occ_score
        + 0.30 * chain.cadence_score
        + 0.24 * amt_score
        + 0.08 * purity_factor
        + sig_bonus
    )
    confidence = max(0.0, min(0.99, round(confidence, 3)))

    if confidence < 0.52:
        return None

    # With exactly three payments, a very variable amount still needs the user.
    steady = (
        occ > AUTO_CONFIRM_MIN_PAYMENTS
        or cv_eur <= 0.12
        or (
            signals is not None
            and (signals.is_direct_debit or signals.is_salary_or_grant)
        )
    )
    can_auto_confirm = has_enough_evidence(occ, confidence) and steady
    base_status = "active" if can_auto_confirm else "suggested"

    anchor_type, anchor_value, weekend_mode, next_dt = _infer_anchor_and_next_date(
        dates, spec, direction
    )
    status = apply_lifecycle_status(base_status, spec.name, next_dt, as_of)

    amt_bucket = f"{expected_eur:.0f}" if gateway or cluster_idx > 0 else "main"
    series_key = f"{direction}|{merchant_key}|{spec.name}|{amt_bucket}"[:160]

    return DetectedSeries(
        series_key=series_key,
        merchant_key=merchant_key,
        display_name=display_name,
        direction=direction,
        periodicity=spec.name,
        status=status,
        confidence=confidence,
        expected_amount=expected_native,
        amount_min=min(native_amts) if native_amts else expected_native,
        amount_max=max(native_amts) if native_amts else expected_native,
        amount_type=amt_type,
        currency=primary_currency,
        expected_amount_eur=expected_eur,
        occurrence_count=occ,
        first_seen_date=dates[0],
        last_seen_date=dates[-1],
        next_expected_date=next_dt,
        anchor_type=anchor_type,
        anchor_value=anchor_value,
        weekend_mode=weekend_mode,
        transaction_ids=[t.id for t in txns],
        banks=sorted({t.bank_name for t in txns}),
        currencies_seen=currencies_seen,
        price_changed=price_changed,
        previous_amount=previous_amount,
        price_change_pct=price_change_pct,
        price_changed_at=price_changed_at,
        signals=signals.labels() if signals else [],
        auto_confirmed=can_auto_confirm,
    )


def detect_option_c(
    txns: list[Txn],
    as_of: date,
    fx: FxTable,
    *,
    include_disconnected: bool = False,
) -> list[DetectedSeries]:
    """Option C: statistical-calendar engine + ISO 20022/rail signals & retail guard."""
    clean = _clean_base_filter(txns, include_disconnected=include_disconnected)
    clean, _refund_ids = net_refunds_and_reversals(clean, use_brand_aliases=True)

    name_cache: dict[
        tuple[str, str | None, str | None, str | None, str | None], tuple[str, str]
    ] = {}
    buckets: dict[tuple[str, Direction], list[tuple[Txn, Decimal, str]]] = defaultdict(
        list
    )
    for t in clean:
        ck = (
            t.direction,
            t.creditor_name,
            t.debtor_name,
            t.description,
            t.bank_transaction_code,
        )
        cached = name_cache.get(ck)
        if cached is None:
            cached = extract_counterparty(t, use_brand_aliases=True)
            name_cache[ck] = cached
        mk, disp = cached
        if not mk:
            continue
        eur_amt = _effective_eur(t, fx)
        buckets[(mk, t.direction)].append((t, eur_amt, disp))

    results: list[DetectedSeries] = []
    seen_series_keys: set[str] = set()

    for (mk, direction), bucket in buckets.items():
        if len(bucket) < 2:
            continue
        all_txns = [x[0] for x in bucket]
        all_dates = [t.date for t in all_txns]
        span_days = max(30, (max(all_dates) - min(all_dates)).days + 1)
        span_months = max(1.0, span_days / 30.44)
        latest_disp = max(bucket, key=lambda x: x[0].date)[2]
        signals = _extract_signals(all_txns)

        items = [(t, eur) for t, eur, _ in bucket]
        gateway = is_gateway_key(mk)

        # Fast-path guard for high-density retail buckets
        if (
            not gateway
            and len(bucket) >= 12
            and (len(bucket) / span_months) >= 6.0
            and signals.is_non_recurring_retail
        ):
            continue

        matched_chains: list[_ChainMatch] = []
        used_ids: set[str] = set()
        if not gateway and (
            signals.is_salary_or_grant
            or (signals.is_direct_debit and (len(bucket) / span_months) <= 1.8)
        ):
            whole_ch = _fit_best_chain(items)
            if whole_ch is not None and len(whole_ch.items) >= max(2, len(items) - 1):
                matched_chains.append(whole_ch)
                used_ids |= {x[0].id for x in whole_ch.items}

        if not used_ids:
            clusters, _singles = _cluster_amounts_1d(items)
            for cluster in clusters:
                rem = list(cluster)
                max_iters = 5 if gateway else 2
                iters = 0
                while len(rem) >= 2 and iters < max_iters:
                    iters += 1
                    ch = _fit_best_chain(rem)
                    if ch is None:
                        break
                    matched_chains.append(ch)
                    ch_ids = {x[0].id for x in ch.items}
                    used_ids |= ch_ids
                    rem = [x for x in rem if x[0].id not in ch_ids]

        # Pass 1b: Price-change stitching across sequential chains
        stitched_flags: dict[
            int, tuple[bool, Decimal | None, float | None, date | None]
        ] = {}
        matched_chains.sort(key=lambda c: c.items[0][0].date)
        merged_indices: set[int] = set()
        for i in range(len(matched_chains)):
            if i in merged_indices:
                continue
            ci = matched_chains[i]
            for j in range(i + 1, len(matched_chains)):
                if j in merged_indices:
                    continue
                cj = matched_chains[j]
                if ci.spec.name != cj.spec.name:
                    continue
                if ci.items[-1][0].date >= cj.items[0][0].date:
                    continue
                anchor_i = int(median([x[0].date.day for x in ci.items]))
                anchor_j = int(median([x[0].date.day for x in cj.items]))
                dom_diff = min(abs(anchor_i - anchor_j), 30 - abs(anchor_i - anchor_j))
                if ci.spec.months_step >= 1 and dom_diff > 4:
                    continue
                gap = (cj.items[0][0].date - ci.items[-1][0].date).days
                cycles = round(gap / ci.spec.target_days)
                if cycles < 1 or cycles > 6:
                    continue
                if abs(gap - cycles * ci.spec.target_days) > max(6.0, cycles * 2.5):
                    continue
                med_i = _dec_median([x[1] for x in ci.items])
                med_j = _dec_median([x[1] for x in cj.items])
                ratio = float(med_j / med_i) if med_i > 0 else 999.0
                if not (0.55 <= ratio <= 1.85):
                    continue
                prev_native = _dec_median([abs(x[0].amount) for x in ci.items])
                new_native = _dec_median([abs(x[0].amount) for x in cj.items])
                pct = (
                    round(
                        (float(new_native - prev_native) / float(prev_native)) * 100.0,
                        1,
                    )
                    if prev_native > 0
                    else None
                )
                real_price_chg = (
                    pct is not None
                    and abs(pct) >= 5.0
                    and abs(new_native - prev_native) >= Decimal("0.50")
                )
                change_date = cj.items[0][0].date if real_price_chg else None
                combined_items = ci.items + cj.items
                matched_chains[i] = _ChainMatch(
                    spec=ci.spec,
                    items=combined_items,
                    skips=ci.skips + cj.skips,
                    mean_err_days=(ci.mean_err_days + cj.mean_err_days) / 2.0,
                    cadence_score=min(ci.cadence_score, cj.cadence_score),
                )
                ci = matched_chains[i]
                stitched_flags[i] = (
                    real_price_chg,
                    prev_native if real_price_chg else None,
                    pct if real_price_chg else None,
                    change_date,
                )
                merged_indices.add(j)

        active_chains: list[
            tuple[_ChainMatch, bool, Decimal | None, float | None, date | None]
        ] = []
        for idx, ch in enumerate(matched_chains):
            if idx in merged_indices:
                continue
            pc, pa, pp, pdate = stitched_flags.get(idx, (False, None, None, None))
            active_chains.append((ch, pc, pa, pp, pdate))

        # Pass 1c: Absorb single trailing price-hike observation
        unassigned = [x for x in items if x[0].id not in used_ids]
        for c_idx, (ch, _pc, _pa, _pp, _pdate) in enumerate(active_chains):
            if not unassigned:
                break
            dates_c = [x[0].date for x in ch.items]
            _, _, _, pred_next = _infer_anchor_and_next_date(
                dates_c, ch.spec, direction
            )
            med_eur = _dec_median([x[1] for x in ch.items])
            prev_native = _dec_median([abs(x[0].amount) for x in ch.items])
            tol_days = 4 if gateway else 6
            for cand in sorted(unassigned, key=lambda x: x[0].date):
                if cand[0].date <= ch.items[-1][0].date:
                    continue
                if abs((cand[0].date - pred_next).days) <= tol_days:
                    ratio = float(cand[1] / med_eur) if med_eur > 0 else 999.0
                    if 0.55 <= ratio <= 1.85 and abs(ratio - 1.0) >= 0.05:
                        new_native = abs(cand[0].amount)
                        pct = (
                            round(
                                (float(new_native - prev_native) / float(prev_native))
                                * 100.0,
                                1,
                            )
                            if prev_native > 0
                            else None
                        )
                        new_ch = _ChainMatch(
                            spec=ch.spec,
                            items=[*ch.items, cand],
                            skips=ch.skips,
                            mean_err_days=ch.mean_err_days,
                            cadence_score=ch.cadence_score,
                        )
                        active_chains[c_idx] = (
                            new_ch,
                            True,
                            prev_native,
                            pct,
                            cand[0].date,
                        )
                        used_ids.add(cand[0].id)
                        unassigned = [x for x in unassigned if x[0].id != cand[0].id]
                        break

        # Pass 2: Variable-bill residual pass (utilities, variable rent/salary)
        rem_items = [x for x in items if x[0].id not in used_ids]
        if len(rem_items) >= 2 and not gateway:
            rem_dates = sorted(x[0].date for x in rem_items)
            rem_span_m = max(1.0, ((rem_dates[-1] - rem_dates[0]).days + 1) / 30.44)
            rem_density = len(rem_items) / rem_span_m
            has_burst = any(
                (rem_dates[k + 2] - rem_dates[k]).days <= 7
                for k in range(len(rem_dates) - 2)
            )
            strong_rail = bool(
                signals.is_direct_debit
                or signals.is_standing_order
                or signals.is_salary_or_grant
                or signals.is_utility_or_housing
            )
            if (rem_density <= 1.8 and not has_burst) or strong_rail:
                var_ch = _fit_best_chain(rem_items)
                if var_ch is not None:
                    var_cv = _cv([x[1] for x in var_ch.items])
                    if len(var_ch.items) >= 3 or var_cv <= 0.15 or strong_rail:
                        active_chains.append((var_ch, False, None, None, None))
                        used_ids |= {x[0].id for x in var_ch.items}

        # Materialize & score all extracted chains
        for c_idx, (ch, pc, pa, pp, pdate) in enumerate(active_chains):
            ch_signals = _extract_signals([x[0] for x in ch.items])
            series = _build_series_from_chain(
                merchant_key=mk,
                display_name=latest_disp,
                direction=direction,
                chain=ch,
                merchant_total_txns=len(bucket),
                merchant_span_months=span_months,
                as_of=as_of,
                fx=fx,
                signals=ch_signals,
                price_changed=pc,
                previous_amount=pa,
                price_change_pct=pp,
                price_changed_at=pdate,
                cluster_idx=c_idx,
            )
            if series is not None:
                # Guarantee unique series_key within a detection pass
                base_sk = series.series_key
                suffix = 2
                while series.series_key in seen_series_keys:
                    series.series_key = f"{base_sk[:154]}#{suffix}"
                    suffix += 1
                seen_series_keys.add(series.series_key)
                results.append(series)

    results.sort(key=lambda s: (s.next_expected_date, s.series_key))
    return results


def detect_cold_start_hints(
    txns: list[Txn],
    linked_txn_ids: set[str],
    *,
    include_disconnected: bool = False,
    limit: int = 5,
) -> list[ColdStartHint]:
    """Optional 1-occurrence cold-start hints strictly for hard banking signals.

    Surfaces Standing Orders (STDO), Salaries/Grants (SALA), non-gateway Direct
    Debits (ESDD/PMDD/RECIBO), and explicit Bank Plan Fees (CHARGE).
    """
    clean = _clean_base_filter(txns, include_disconnected=include_disconnected)
    clean, _ = net_refunds_and_reversals(clean, use_brand_aliases=True)

    hints: list[ColdStartHint] = []
    seen_keys: set[tuple[str, str]] = set()
    for t in sorted(clean, key=lambda x: x.date, reverse=True):
        if t.id in linked_txn_ids:
            continue
        mk, disp = extract_counterparty(t, use_brand_aliases=True)
        if not mk or (mk, t.direction) in seen_keys:
            continue
        sig = _extract_signals([t])
        reason: str | None = None
        if sig.is_standing_order:
            reason = "standing_order"
        elif sig.is_salary_or_grant:
            reason = "salary_or_grant"
        elif sig.is_direct_debit and not is_gateway_key(mk):
            reason = "direct_debit"
        elif sig.is_bank_plan_fee:
            reason = "bank_plan_fee"
        if reason:
            seen_keys.add((mk, t.direction))
            hints.append(
                ColdStartHint(
                    txn_id=t.id,
                    date=t.date,
                    merchant_key=mk,
                    display_name=disp,
                    direction=t.direction,
                    amount=abs(t.amount).quantize(_CENT, ROUND_HALF_UP),
                    currency=t.currency,
                    reason=reason,
                    account_id=t.account_id,
                    bank_name=t.bank_name,
                )
            )
            if len(hints) >= limit:
                break
    return hints


def reconcile_with_lifecycle(
    detected: list[DetectedSeries],
    overrides: dict[str, UserOverride],
    txns_by_id: dict[str, Txn],
) -> list[DetectedSeries]:
    """Reconcile fresh detector output with persisted user lifecycle decisions."""
    out: list[DetectedSeries] = []
    for s in detected:
        ov = overrides.get(s.series_key)
        if ov is None:
            out.append(s)
            continue

        if ov.status == "rejected":
            s.status = "rejected"
            out.append(s)
            continue

        if ov.status == "paused":
            if ov.paused_at and s.last_seen_date > ov.paused_at:
                s.status = "active"
            else:
                s.status = "paused"
            out.append(s)
            continue

        if ov.status == "ended":
            if ov.ended_at and s.last_seen_date > ov.ended_at:
                s.status = "suggested"
            else:
                s.status = "ended"
            out.append(s)
            continue

        if ov.is_installment and ov.installment_total is not None:
            start = ov.installment_start_date or s.first_seen_date
            paid_since_start = sum(
                1
                for tid in s.transaction_ids
                if tid in txns_by_id and txns_by_id[tid].date >= start
            )
            s.is_installment = True
            s.installment_total = ov.installment_total
            s.installment_paid = paid_since_start
            s.installment_start_date = start
            if paid_since_start >= ov.installment_total:
                s.status = "ended"
            elif ov.user_confirmed and s.status == "suggested":
                s.status = "active"
            out.append(s)
            continue

        if ov.user_confirmed and s.status == "suggested":
            s.status = "active"
        out.append(s)

    return out
