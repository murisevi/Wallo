"""Unit tests for Option C recurring detection engine & 15 adversarial scenarios.

100% synthetic data (zero personal data). Ports S01-S15 from the validated
reference prototype into pytest alongside normalization and cold-start tests.
"""

from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal

import pytest

from app.recurring_charges.detector import (
    DetectedSeries,
    FxTable,
    apply_lifecycle_status,
    compute_next_date_from_rule,
    detect_cold_start_hints,
    detect_option_c,
)
from app.recurring_charges.normalization import (
    Txn,
    extract_counterparty,
    net_refunds_and_reversals,
    normalize_european_text,
)


def _t(
    tid: str,
    d: date,
    amt: str,
    *,
    cur: str = "EUR",
    direction: str = "DBIT",
    desc: str = "",
    cred: str | None = None,
    debt: str | None = None,
    bank: str = "Revolut",
    acc: str = "acc_rev_eur",
    btc: str | None = "CARD_PAYMENT",
    mcc: str | None = None,
    cat: str | None = None,
    status: str = "BOOK",
    is_transfer: bool = False,
) -> Txn:
    dec = Decimal(amt)
    signed = -abs(dec) if direction == "DBIT" else abs(dec)
    return Txn(
        id=tid,
        account_id=acc,
        bank_name=bank,
        connection_status="active",
        date=d,
        value_date=d if status == "BOOK" else None,
        amount=signed,
        currency=cur,
        direction=direction,  # type: ignore[arg-type]
        status=status,
        description=desc,
        creditor_name=cred,
        debtor_name=debt,
        bank_transaction_code=btc,
        merchant_category_code=mcc,
        category_name=cat,
        is_active_transfer=is_transfer,
    )


def _visible(series: list[DetectedSeries]) -> list[DetectedSeries]:
    return [s for s in series if s.status in ("active", "suggested", "overdue")]


def _active_only(series: list[DetectedSeries]) -> list[DetectedSeries]:
    return [s for s in series if s.status in ("active", "overdue")]


class TestNormalization:
    def test_european_transliteration_preserves_nordic_and_polish(self) -> None:
        assert normalize_european_text("Prøvekollegiet") == "PROEVEKOLLEGIET"
        assert normalize_european_text("Ørn Klatreklub") == "OERN KLATREKLUB"
        assert normalize_european_text("Łódź Telekom") == "LODZ TELEKOM"
        assert normalize_european_text("Straße") == "STRASSE"

    def test_pos_prefix_stripped_but_paypal_europe_preserved(self) -> None:
        t_pos = _t("p1", date(2026, 1, 1), "4.50", cred="SumUp *Cafe Sol")
        t_pp_sub = _t("p2", date(2026, 1, 1), "4.50", cred="PayPal *Kiosken")
        t_pp_eu = _t(
            "p3",
            date(2026, 1, 1),
            "7.49",
            desc="RECIBO PayPal Europe S.a.r.l. et Cie S.C.A Nº RECIBO 001",
            btc=None,
        )
        assert extract_counterparty(t_pos)[0] == "CAFE SOL"
        assert extract_counterparty(t_pp_sub)[0] == "KIOSKEN"
        assert extract_counterparty(t_pp_eu)[0] == "PAYPAL EUROPE"

    def test_symmetric_dbit_and_crdt_counterparty(self) -> None:
        t_in = _t(
            "c1",
            date(2026, 1, 25),
            "2500.00",
            direction="CRDT",
            debt="Acme Corp A/S",
            desc="Transfer of salary from Acme Corp",
        )
        assert extract_counterparty(t_in)[0] == "ACME CORP"


class TestAdversarialSuiteOptionC:
    """All 15 adversarial scenarios (S01-S15) ported from the reference prototype."""

    def test_s01_non_recurring_habits_zero_fp(self) -> None:
        txns: list[Txn] = []
        sup_entries = [
            (date(2026, 9, 1), "12.40"),
            (date(2026, 9, 4), "1.30"),
            (date(2026, 9, 8), "24.10"),
            (date(2026, 9, 11), "1.30"),
            (date(2026, 9, 15), "8.90"),
            (date(2026, 9, 18), "1.30"),
            (date(2026, 9, 22), "31.20"),
            (date(2026, 9, 25), "1.30"),
            (date(2026, 9, 29), "15.00"),
            (date(2026, 10, 4), "4.50"),
            (date(2026, 10, 11), "19.80"),
            (date(2026, 10, 18), "7.20"),
            (date(2026, 10, 25), "1.30"),
            (date(2026, 11, 1), "22.40"),
            (date(2026, 11, 8), "9.10"),
            (date(2026, 11, 15), "16.50"),
            (date(2026, 11, 22), "1.30"),
            (date(2026, 11, 29), "14.20"),
        ]
        for i, (d, a) in enumerate(sup_entries):
            txns.append(
                _t(
                    f"s01_sup_{i}",
                    d,
                    a,
                    cred="Netto Market",
                    desc="Netto Market",
                    mcc="5411",
                    cat="Alimentación",
                )
            )
        txns += [
            _t(
                "s01_caf_1",
                date(2026, 10, 15),
                "2.00",
                cred="Cafe Bar Sol",
                desc="PAGO MOVIL EN CAFE BAR SOL, MADRID ES, TARJ.",
                mcc="5812",
                cat="Restaurantes y Bares",
            ),
            _t(
                "s01_caf_2",
                date(2026, 10, 29),
                "5.20",
                cred="Cafe Bar Sol",
                desc="PAGO MOVIL EN CAFE BAR SOL, MADRID ES, TARJ.",
                mcc="5812",
                cat="Restaurantes y Bares",
            ),
            _t(
                "s01_caf_3",
                date(2026, 11, 12),
                "5.20",
                cred="Cafe Bar Sol",
                desc="PAGO MOVIL EN CAFE BAR SOL, MADRID ES, TARJ.",
                mcc="5812",
                cat="Restaurantes y Bares",
            ),
            _t(
                "s01_hw_1",
                date(2026, 11, 8),
                "18.60",
                cred="Jem & Fix",
                desc="Jem & Fix",
                mcc="5251",
            ),
            _t(
                "s01_hw_2",
                date(2026, 11, 13),
                "12.40",
                cred="Jem & Fix",
                desc="Jem & Fix",
                mcc="5251",
            ),
            _t(
                "s01_bk_1",
                date(2026, 10, 9),
                "16.20",
                cred="Bilka Ficticio",
                desc="Bilka Ficticio",
                mcc="5411",
            ),
            _t(
                "s01_bk_2",
                date(2026, 10, 22),
                "13.80",
                cred="Bilka Ficticio",
                desc="Bilka Ficticio",
                mcc="5411",
            ),
        ]
        for i, (d, a) in enumerate(
            [
                (date(2026, 10, 1), "1.40"),
                (date(2026, 10, 8), "0.70"),
                (date(2026, 10, 15), "1.40"),
                (date(2026, 10, 22), "2.80"),
                (date(2026, 10, 29), "1.40"),
                (date(2026, 11, 5), "0.70"),
            ]
        ):
            txns.append(
                _t(
                    f"s01_met_{i}",
                    d,
                    a,
                    cred="Metro Sevilla",
                    desc="Metro Sevilla",
                    mcc="4111",
                    cat="Transporte",
                )
            )

        res = detect_option_c(txns, date(2026, 12, 1), FxTable())
        assert _visible(res) == []

    def test_s02_usd_to_eur_fx_drift(self) -> None:
        txns = [
            _t(
                "s02_1",
                date(2026, 8, 10),
                "17.50",
                cred="CloudAI Pro",
                desc="COMPRA CLOUDAI PRO, SAN FRANCISCO",
                bank="Banco Santander",
                btc=None,
            ),
            _t(
                "s02_2",
                date(2026, 9, 10),
                "18.80",
                cred="CloudAI Pro",
                desc="COMPRA CLOUDAI PRO, SAN FRANCISCO",
                bank="Banco Santander",
                btc=None,
            ),
            _t(
                "s02_3",
                date(2026, 10, 12),
                "17.90",
                cred="CloudAI Pro",
                desc="COMPRA CLOUDAI PRO, SAN FRANCISCO",
                bank="Banco Santander",
                btc=None,
            ),
            _t(
                "s02_4",
                date(2026, 11, 10),
                "18.60",
                cred="CloudAI Pro",
                desc="COMPRA CLOUDAI PRO, SAN FRANCISCO",
                bank="Banco Santander",
                btc=None,
            ),
        ]
        res = detect_option_c(txns, date(2026, 11, 20), FxTable())
        act = _active_only(res)
        assert len(act) == 1
        assert act[0].periodicity == "MONTHLY"
        assert act[0].occurrence_count == 4
        assert act[0].amount_type == "fx_variable"

    def test_s03_variable_utilities_monthly_and_bimonthly(self) -> None:
        txns = [
            _t(
                "s03_e1",
                date(2026, 7, 5),
                "48.20",
                desc="RECIBO IBERDROLA CLIENTES S.A.U. REF. MANDATO M01",
                bank="Banco Santander",
                btc="PMNT-IDDT-ESDD",
                cat="Suministros",
            ),
            _t(
                "s03_e2",
                date(2026, 8, 5),
                "72.40",
                desc="RECIBO IBERDROLA CLIENTES S.A.U. REF. MANDATO M01",
                bank="Banco Santander",
                btc="PMNT-IDDT-ESDD",
                cat="Suministros",
            ),
            _t(
                "s03_e3",
                date(2026, 9, 7),
                "55.10",
                desc="RECIBO IBERDROLA CLIENTES S.A.U. REF. MANDATO M01",
                bank="Banco Santander",
                btc="PMNT-IDDT-ESDD",
                cat="Suministros",
            ),
            _t(
                "s03_e4",
                date(2026, 10, 5),
                "81.90",
                desc="RECIBO IBERDROLA CLIENTES S.A.U. REF. MANDATO M01",
                bank="Banco Santander",
                btc="PMNT-IDDT-ESDD",
                cat="Suministros",
            ),
            _t(
                "s03_w1",
                date(2026, 6, 15),
                "31.50",
                desc="RECIBO AGUAS EMASA S.A. Nº RECIBO 111",
                bank="Banco Santander",
                btc="PMNT-IDDT-ESDD",
                cat="Suministros",
            ),
            _t(
                "s03_w2",
                date(2026, 8, 17),
                "46.80",
                desc="RECIBO AGUAS EMASA S.A. Nº RECIBO 222",
                bank="Banco Santander",
                btc="PMNT-IDDT-ESDD",
                cat="Suministros",
            ),
            _t(
                "s03_w3",
                date(2026, 10, 15),
                "38.20",
                desc="RECIBO AGUAS EMASA S.A. Nº RECIBO 333",
                bank="Banco Santander",
                btc="PMNT-IDDT-ESDD",
                cat="Suministros",
            ),
        ]
        vis = _visible(detect_option_c(txns, date(2026, 10, 25), FxTable()))
        assert any(
            s.periodicity == "MONTHLY" and "IBERDROLA" in s.merchant_key for s in vis
        )
        assert any(
            s.periodicity == "BIMONTHLY" and "AGUAS" in s.merchant_key for s in vis
        )

    def test_s04_multiple_plans_same_gateway_and_same_day(self) -> None:
        txns = [
            _t(
                "s04_a1",
                date(2026, 9, 15),
                "0.99",
                cred="Apple.com/bill",
                desc="Apple.com/bill",
            ),
            _t(
                "s04_a2",
                date(2026, 9, 15),
                "10.99",
                cred="Apple.com/bill",
                desc="Apple.com/bill",
            ),
            _t(
                "s04_a3",
                date(2026, 10, 3),
                "4.99",
                cred="Apple.com/bill",
                desc="Apple.com/bill",
            ),
            _t(
                "s04_a4",
                date(2026, 10, 15),
                "0.99",
                cred="Apple.com/bill",
                desc="Apple.com/bill",
            ),
            _t(
                "s04_a5",
                date(2026, 10, 15),
                "10.99",
                cred="Apple.com/bill",
                desc="Apple.com/bill",
            ),
            _t(
                "s04_a6",
                date(2026, 11, 15),
                "0.99",
                cred="Apple.com/bill",
                desc="Apple.com/bill",
            ),
            _t(
                "s04_a7",
                date(2026, 11, 15),
                "10.99",
                cred="Apple.com/bill",
                desc="Apple.com/bill",
            ),
            _t(
                "s04_p1",
                date(2026, 9, 29),
                "5.50",
                desc="RECIBO PayPal Europe S.a.r.l. et Cie S.C.A Nº RECIBO 001",
                bank="Banco Santander",
                btc=None,
            ),
            _t(
                "s04_p2",
                date(2026, 10, 5),
                "14.30",
                desc="RECIBO PayPal (Europe) S.a r.l. et Cie, S.C.A. Nº RECIBO 002",
                bank="Banco Santander",
                btc=None,
            ),
            _t(
                "s04_p3",
                date(2026, 10, 10),
                "7.49",
                desc="RECIBO PayPal Europe S.a.r.l. et Cie S.C.A Nº RECIBO 003",
                bank="Banco Santander",
                btc=None,
            ),
            _t(
                "s04_p4",
                date(2026, 10, 29),
                "5.50",
                desc="RECIBO PayPal Europe S.a.r.l. et Cie S.C.A Nº RECIBO 004",
                bank="Banco Santander",
                btc=None,
            ),
            _t(
                "s04_p5",
                date(2026, 11, 10),
                "7.49",
                desc="RECIBO PayPal Europe S.a.r.l. et Cie S.C.A Nº RECIBO 005",
                bank="Banco Santander",
                btc=None,
            ),
            _t(
                "s04_p6",
                date(2026, 11, 30),
                "5.50",
                desc="RECIBO PayPal Europe S.a.r.l. et Cie S.C.A Nº RECIBO 006",
                bank="Banco Santander",
                btc=None,
            ),
            _t(
                "s04_p7",
                date(2026, 12, 10),
                "7.49",
                desc="RECIBO PayPal Europe S.a.r.l. et Cie S.C.A Nº RECIBO 007",
                bank="Banco Santander",
                btc=None,
            ),
            _t("s04_z1", date(2026, 9, 20), "4.99", cred="Amazon", desc="Amazon"),
            _t("s04_z2", date(2026, 9, 27), "32.50", cred="Amazon", desc="Amazon"),
            _t("s04_z3", date(2026, 10, 20), "4.99", cred="Amazon", desc="Amazon"),
            _t("s04_z4", date(2026, 10, 24), "18.90", cred="Amazon", desc="Amazon"),
            _t("s04_z5", date(2026, 11, 12), "64.00", cred="Amazon", desc="Amazon"),
            _t("s04_z6", date(2026, 11, 20), "4.99", cred="Amazon", desc="Amazon"),
        ]
        vis = _visible(detect_option_c(txns, date(2026, 12, 15), FxTable()))
        amts = sorted(float(s.expected_amount) for s in vis)
        assert len(vis) == 5
        assert all(
            abs(a - b) < 0.05
            for a, b in zip(amts, [0.99, 4.99, 5.5, 7.49, 10.99], strict=True)
        )

    def test_s05_skipped_month_and_bounced_direct_debit(self) -> None:
        txns = [
            _t(
                "s05_g1",
                date(2026, 1, 10),
                "34.90",
                cred="CityFit Gym",
                desc="CityFit Gym",
            ),
            _t(
                "s05_g2",
                date(2026, 2, 10),
                "34.90",
                cred="CityFit Gym",
                desc="CityFit Gym",
            ),
            _t(
                "s05_g3",
                date(2026, 4, 10),
                "34.90",
                cred="CityFit Gym",
                desc="CityFit Gym",
            ),
            _t(
                "s05_g4",
                date(2026, 5, 10),
                "34.90",
                cred="CityFit Gym",
                desc="CityFit Gym",
            ),
            _t(
                "s05_r1",
                date(2026, 3, 1),
                "312.40",
                cur="EUR",
                cred="NordKollegiet",
                desc="NordKollegiet",
                bank="Revolut",
                btc="TRANSFER",
            ),
            _t(
                "s05_r2",
                date(2026, 4, 1),
                "2375.20",
                cur="DKK",
                desc="NordKollegiet",
                bank="Danske Bank",
                acc="acc_dk",
                btc="RDDT-PMDD",
            ),
            _t(
                "s05_r2_rev",
                date(2026, 4, 3),
                "2375.20",
                cur="DKK",
                direction="CRDT",
                desc="NordKollegiet",
                bank="Danske Bank",
                acc="acc_dk",
                btc="IDDT-PMDD",
            ),
            _t(
                "s05_r2_rep",
                date(2026, 4, 8),
                "319.50",
                cur="EUR",
                cred="NordKollegiet",
                desc="NordKollegiet",
                bank="Revolut",
                btc="TRANSFER",
            ),
            _t(
                "s05_r3",
                date(2026, 5, 1),
                "2316.30",
                cur="DKK",
                desc="NordKollegiet",
                bank="Danske Bank",
                acc="acc_dk",
                btc="RDDT-PMDD",
            ),
        ]
        act = _active_only(detect_option_c(txns, date(2026, 5, 20), FxTable()))
        assert any("CITYFIT" in s.merchant_key and s.occurrence_count == 4 for s in act)
        assert any(
            "NORDKOLLEGIET" in s.merchant_key and s.occurrence_count == 3 for s in act
        )

    def test_s06_calendar_anchors_day31_weekend_and_lbd(self) -> None:
        txns = [
            _t(
                "s06_e1",
                date(2026, 1, 31),
                "14.99",
                cred="EndMonth SaaS",
                desc="EndMonth SaaS",
            ),
            _t(
                "s06_e2",
                date(2026, 2, 28),
                "14.99",
                cred="EndMonth SaaS",
                desc="EndMonth SaaS",
            ),
            _t(
                "s06_e3",
                date(2026, 3, 31),
                "14.99",
                cred="EndMonth SaaS",
                desc="EndMonth SaaS",
            ),
            _t(
                "s06_e4",
                date(2026, 4, 30),
                "14.99",
                cred="EndMonth SaaS",
                desc="EndMonth SaaS",
            ),
            _t(
                "s06_w1",
                date(2026, 2, 19),
                "21.49",
                cred="Renting Device",
                desc="Renting Device",
            ),
            _t(
                "s06_w2",
                date(2026, 3, 19),
                "21.49",
                cred="Renting Device",
                desc="Renting Device",
            ),
            _t(
                "s06_w3",
                date(2026, 4, 20),
                "21.49",
                cred="Renting Device",
                desc="Renting Device",
            ),
            _t(
                "s06_s1",
                date(2026, 1, 30),
                "2400.00",
                direction="CRDT",
                debt="Acme Corp",
                desc="ABONO NOMINA",
                btc="PMNT-RCDT-SALA",
            ),
            _t(
                "s06_s2",
                date(2026, 2, 27),
                "2400.00",
                direction="CRDT",
                debt="Acme Corp",
                desc="ABONO NOMINA",
                btc="PMNT-RCDT-SALA",
            ),
            _t(
                "s06_s3",
                date(2026, 3, 31),
                "2400.00",
                direction="CRDT",
                debt="Acme Corp",
                desc="ABONO NOMINA",
                btc="PMNT-RCDT-SALA",
            ),
            _t(
                "s06_s4",
                date(2026, 4, 30),
                "2400.00",
                direction="CRDT",
                debt="Acme Corp",
                desc="ABONO NOMINA",
                btc="PMNT-RCDT-SALA",
            ),
        ]
        res = detect_option_c(txns, date(2026, 5, 5), FxTable())
        by_m = {s.merchant_key: s for s in res}
        e = next(s for k, s in by_m.items() if "ENDMONTH" in k)
        w = next(s for k, s in by_m.items() if "RENTING" in k)
        sal = next(s for k, s in by_m.items() if "ACME" in k)
        assert e.next_expected_date == date(2026, 5, 31)
        assert w.next_expected_date == date(2026, 5, 19)
        assert sal.next_expected_date == date(2026, 5, 29)

    def test_s07_descriptor_and_bank_switch(self) -> None:
        txns = [
            _t(
                "s07_1",
                date(2026, 2, 10),
                "16.90",
                desc="COMPRA CLAUDE.AI SUBSCRIPTION, SAN FRANCISCO, TARJETA 1111",
                bank="Banco Santander",
                acc="acc_san",
                btc=None,
            ),
            _t(
                "s07_2",
                date(2026, 3, 10),
                "17.20",
                desc="COMPRA CLAUDE.AI SUBSCRIPTION, SAN FRANCISCO, TARJETA 1111",
                bank="Banco Santander",
                acc="acc_san",
                btc=None,
            ),
            _t(
                "s07_3",
                date(2026, 4, 10),
                "16.75",
                desc="COMPRA CLAUDE.AI SUBSCRIPTION, SAN FRANCISCO, TARJETA 1111",
                bank="Banco Santander",
                acc="acc_san",
                btc=None,
            ),
            _t(
                "s07_4",
                date(2026, 5, 11),
                "17.30",
                cred="Anthropic* Claude Sub",
                desc="Anthropic* Claude Sub",
                bank="Revolut",
                acc="acc_rev",
            ),
            _t(
                "s07_5",
                date(2026, 6, 10),
                "17.45",
                cred="Anthropic* Claude Sub",
                desc="Anthropic* Claude Sub",
                bank="Revolut",
                acc="acc_rev",
            ),
        ]
        vis = _visible(detect_option_c(txns, date(2026, 6, 20), FxTable()))
        assert len(vis) == 1
        assert vis[0].occurrence_count == 5

    def test_s08_multicurrency_and_european_characters(self) -> None:
        txns = [
            _t(
                "s08_l1",
                date(2026, 9, 3),
                "49.90",
                cur="DKK",
                cred="Lebara Mobile",
                desc="Lebara Mobile",
                acc="acc_rev_dkk",
            ),
            _t(
                "s08_l2",
                date(2026, 10, 3),
                "6.70",
                cur="EUR",
                cred="Lebara Mobile",
                desc="Lebara Mobile",
                acc="acc_rev_eur",
            ),
            _t(
                "s08_l3",
                date(2026, 11, 3),
                "6.70",
                cur="EUR",
                cred="Lebara Mobile",
                desc="Lebara Mobile",
                acc="acc_rev_eur",
            ),
            _t(
                "s08_k0",
                date(2026, 8, 29),
                "0.00",
                cur="DKK",
                cred="Ørn Klatreklub",
                desc="Ørn Klatreklub",
                acc="acc_rev_dkk",
            ),
            _t(
                "s08_k1",
                date(2026, 9, 1),
                "47.10",
                cur="EUR",
                cred="Ørn Klatreklub",
                desc="Ørn Klatreklub",
            ),
            _t(
                "s08_k0b",
                date(2026, 9, 22),
                "0.00",
                cur="DKK",
                cred="Ørn Klatreklub",
                desc="Ørn Klatreklub",
                acc="acc_rev_dkk",
            ),
            _t(
                "s08_k2",
                date(2026, 10, 8),
                "47.20",
                cur="EUR",
                cred="Ørn Klatreklub",
                desc="Ørn Klatreklub",
            ),
            _t(
                "s08_k0c",
                date(2026, 10, 29),
                "0.00",
                cur="DKK",
                cred="Ørn Klatreklub",
                desc="Ørn Klatreklub",
                acc="acc_rev_dkk",
            ),
            _t(
                "s08_k3",
                date(2026, 11, 1),
                "47.20",
                cur="EUR",
                cred="Ørn Klatreklub",
                desc="Ørn Klatreklub",
            ),
            _t(
                "s08_pl1",
                date(2026, 5, 15),
                "120.00",
                cur="PLN",
                cred="Łódź Telekom",
                desc="Łódź Telekom",
                acc="acc_rev_pln",
            ),
            _t(
                "s08_pl2",
                date(2026, 8, 15),
                "120.00",
                cur="PLN",
                cred="Łódź Telekom",
                desc="Łódź Telekom",
                acc="acc_rev_pln",
            ),
            _t(
                "s08_pl3",
                date(2026, 11, 15),
                "120.00",
                cur="PLN",
                cred="Łódź Telekom",
                desc="Łódź Telekom",
                acc="acc_rev_pln",
            ),
        ]
        act = _active_only(detect_option_c(txns, date(2026, 11, 20), FxTable()))
        assert any("LEBARA" in s.merchant_key and s.occurrence_count == 3 for s in act)
        assert any(
            "KLATREKLUB" in s.merchant_key and s.occurrence_count == 3 for s in act
        )
        assert any(
            "LODZ" in s.merchant_key and s.periodicity == "QUARTERLY" for s in act
        )

    def test_s09_own_transfers_and_topups_zero_fp(self) -> None:
        txns: list[Txn] = []
        for m in (8, 9, 10, 11):
            txns += [
                _t(
                    f"s09_out_{m}",
                    date(2026, m, 13),
                    "1200.00",
                    direction="DBIT",
                    cred="Own User",
                    desc="Transfer to Own",
                    is_transfer=True,
                    btc="TRANSFER",
                ),
                _t(
                    f"s09_in_{m}",
                    date(2026, m, 13),
                    "1200.00",
                    direction="CRDT",
                    debt="Own User",
                    desc="Transfer from Own",
                    is_transfer=True,
                    btc="TRANSFER",
                    bank="Banco Santander",
                ),
                _t(
                    f"s09_top_{m}",
                    date(2026, m, 5),
                    "200.00",
                    direction="DBIT",
                    cred="Revolut**1111",
                    desc="Revolut**1111",
                    is_transfer=True,
                    bank="Banco Santander",
                ),
                _t(
                    f"s09_topin_{m}",
                    date(2026, m, 5),
                    "200.00",
                    direction="CRDT",
                    desc="Apple Pay Top-Up",
                    is_transfer=True,
                    btc="TOPUP",
                ),
            ]
        assert _visible(detect_option_c(txns, date(2026, 11, 20), FxTable())) == []

    def test_s10_pdng_refunds_and_zero_auths(self) -> None:
        txns = [
            _t(
                "s10_p1",
                date(2026, 9, 10),
                "15.00",
                cred="GhostHold",
                desc="GhostHold",
                status="PDNG",
            ),
            _t(
                "s10_p2",
                date(2026, 10, 10),
                "15.00",
                cred="GhostHold",
                desc="GhostHold",
                status="PDNG",
            ),
            _t(
                "s10_p3",
                date(2026, 11, 10),
                "15.00",
                cred="GhostHold",
                desc="GhostHold",
                status="PDNG",
            ),
            _t(
                "s10_z1",
                date(2026, 9, 5),
                "0.00",
                cred="ZeroCheck",
                desc="ZeroCheck",
            ),
            _t(
                "s10_z2",
                date(2026, 10, 5),
                "0.00",
                cred="ZeroCheck",
                desc="ZeroCheck",
            ),
            _t(
                "s10_z3",
                date(2026, 11, 5),
                "0.00",
                cred="ZeroCheck",
                desc="ZeroCheck",
            ),
            _t(
                "s10_r1",
                date(2026, 10, 1),
                "165.00",
                cur="DKK",
                desc="Annual Card Fee",
                btc="CCRD-CHRG",
            ),
            _t(
                "s10_r1c",
                date(2026, 10, 3),
                "165.00",
                cur="DKK",
                direction="CRDT",
                desc="Annual Card Fee",
                btc="MDOP-CHRG",
            ),
            _t(
                "s10_r2",
                date(2026, 11, 1),
                "165.00",
                cur="DKK",
                desc="Annual Card Fee",
                btc="CCRD-CHRG",
            ),
            _t(
                "s10_r2c",
                date(2026, 11, 3),
                "165.00",
                cur="DKK",
                direction="CRDT",
                desc="Annual Card Fee",
                btc="MDOP-CHRG",
            ),
            _t(
                "s10_ok1",
                date(2026, 9, 10),
                "9.99",
                cred="StreamPlus",
                desc="StreamPlus",
            ),
            _t(
                "s10_ok2",
                date(2026, 10, 10),
                "9.99",
                cred="StreamPlus",
                desc="StreamPlus",
            ),
            _t(
                "s10_ok3",
                date(2026, 11, 12),
                "9.99",
                cred="StreamPlus",
                desc="StreamPlus",
                status="BOOK",
            ),
        ]
        vis = _visible(detect_option_c(txns, date(2026, 11, 20), FxTable()))
        assert len(vis) == 1
        assert "STREAMPLUS" in vis[0].merchant_key
        assert vis[0].status == "active"

    def test_s11_recurring_incomes_crdt(self) -> None:
        txns = [
            _t(
                "s11_sal1",
                date(2026, 11, 25),
                "4100.50",
                cur="DKK",
                direction="CRDT",
                debt="Eksempel A/S",
                desc="Transfer of salary from Eksempel A/S",
                bank="Danske Bank",
                btc="RCDT-DMCT",
            ),
            _t(
                "s11_sal2",
                date(2026, 12, 22),
                "13900.75",
                cur="DKK",
                direction="CRDT",
                debt="Eksempel A/S",
                desc="Transfer of salary from Eksempel A/S",
                bank="Danske Bank",
                btc="RCDT-DMCT",
            ),
            _t(
                "s11_inc1",
                date(2026, 10, 19),
                "21.49",
                direction="CRDT",
                desc="LIQUIDACION POR BONIFICACION DE CAMPANA",
                bank="Banco Santander",
                btc=None,
            ),
            _t(
                "s11_inc2",
                date(2026, 11, 19),
                "21.49",
                direction="CRDT",
                desc="LIQUIDACION POR BONIFICACION DE CAMPANA",
                bank="Banco Santander",
                btc=None,
            ),
            _t(
                "s11_inc3",
                date(2026, 12, 21),
                "21.49",
                direction="CRDT",
                desc="LIQUIDACION POR BONIFICACION DE CAMPANA",
                bank="Banco Santander",
                btc=None,
            ),
            _t(
                "s11_bw1",
                date(2026, 11, 6),
                "300.00",
                direction="CRDT",
                debt="Client Studio",
                desc="Invoice Retainer",
                btc="TRANSFER",
            ),
            _t(
                "s11_bw2",
                date(2026, 11, 20),
                "300.00",
                direction="CRDT",
                debt="Client Studio",
                desc="Invoice Retainer",
                btc="TRANSFER",
            ),
            _t(
                "s11_bw3",
                date(2026, 12, 4),
                "300.00",
                direction="CRDT",
                debt="Client Studio",
                desc="Invoice Retainer",
                btc="TRANSFER",
            ),
            _t(
                "s11_bw4",
                date(2026, 12, 18),
                "300.00",
                direction="CRDT",
                debt="Client Studio",
                desc="Invoice Retainer",
                btc="TRANSFER",
            ),
        ]
        vis = [
            s
            for s in _visible(detect_option_c(txns, date(2026, 12, 29), FxTable()))
            if s.direction == "CRDT"
        ]
        assert any("EKSEMPEL" in s.merchant_key for s in vis)
        assert any("BONIFICACION" in s.merchant_key for s in vis)
        assert any(
            "CLIENT" in s.merchant_key and s.periodicity == "BIWEEKLY" for s in vis
        )

    def test_s12_extended_periodicities_and_cold_start_hints(self) -> None:
        txns = [
            *[
                _t(
                    f"s12_bw_{i}",
                    date(2026, 9, 1) + timedelta(days=14 * i),
                    "60.00",
                    cred="Fisio Center",
                    desc="Fisio Center",
                )
                for i in range(5)
            ],
            _t(
                "s12_bm_1",
                date(2026, 6, 10),
                "42.00",
                cred="Gas Norte",
                desc="Gas Norte",
            ),
            _t(
                "s12_bm_2",
                date(2026, 8, 10),
                "42.00",
                cred="Gas Norte",
                desc="Gas Norte",
            ),
            _t(
                "s12_bm_3",
                date(2026, 10, 10),
                "42.00",
                cred="Gas Norte",
                desc="Gas Norte",
            ),
            _t(
                "s12_q_1",
                date(2026, 4, 15),
                "95.00",
                cred="HostCloud EU",
                desc="HostCloud EU",
            ),
            _t(
                "s12_q_2",
                date(2026, 7, 15),
                "95.00",
                cred="HostCloud EU",
                desc="HostCloud EU",
            ),
            _t(
                "s12_q_3",
                date(2026, 10, 15),
                "95.00",
                cred="HostCloud EU",
                desc="HostCloud EU",
            ),
            _t(
                "s12_sa_1",
                date(2026, 4, 20),
                "180.00",
                cred="CarSafe Insure",
                desc="CarSafe Insure",
            ),
            _t(
                "s12_sa_2",
                date(2026, 10, 20),
                "180.00",
                cred="CarSafe Insure",
                desc="CarSafe Insure",
            ),
            _t(
                "s12_an_1",
                date(2025, 10, 25),
                "49.90",
                cred="Prime Yearly",
                desc="Prime Yearly",
            ),
            _t(
                "s12_an_2",
                date(2026, 10, 25),
                "49.90",
                cred="Prime Yearly",
                desc="Prime Yearly",
            ),
            _t(
                "s12_cs_stdo",
                date(2026, 10, 28),
                "550.00",
                cred="Landlord Trust",
                desc="Monthly Rent",
                btc="PMNT-ICDT-STDO",
            ),
            _t(
                "s12_cs_plan",
                date(2026, 10, 26),
                "6.49",
                desc="Gold Repricing 2 plan fee",
                btc="CHARGE",
            ),
            _t(
                "s12_cs_noise",
                date(2026, 10, 27),
                "45.00",
                cred="Zara Store",
                desc="Zara Store",
                mcc="5651",
            ),
        ]
        res = detect_option_c(txns, date(2026, 11, 5), FxTable())
        vis = _visible(res)
        pers = {s.periodicity for s in vis}
        assert {"BIWEEKLY", "BIMONTHLY", "QUARTERLY", "SEMIANNUAL", "ANNUAL"} <= pers

        linked_ids = {tid for s in res for tid in s.transaction_ids}
        hints = detect_cold_start_hints(txns, linked_ids)
        hint_ids = {h.txn_id for h in hints}
        assert "s12_cs_stdo" in hint_ids
        assert "s12_cs_plan" in hint_ids
        assert "s12_cs_noise" not in hint_ids

    def test_s13_installments_and_previous_purchases_are_one_series(self) -> None:
        txns = [
            _t(
                "s13_pre1",
                date(2026, 1, 10),
                "100.00",
                cred="TechStore",
                desc="TechStore",
            ),
            _t(
                "s13_pre2",
                date(2026, 2, 10),
                "100.00",
                cred="TechStore",
                desc="TechStore",
            ),
            _t(
                "s13_i1",
                date(2026, 3, 10),
                "100.00",
                cred="TechStore",
                desc="TechStore",
            ),
            _t(
                "s13_i2",
                date(2026, 4, 10),
                "100.00",
                cred="TechStore",
                desc="TechStore",
            ),
            _t(
                "s13_i3",
                date(2026, 5, 10),
                "100.00",
                cred="TechStore",
                desc="TechStore",
            ),
        ]
        res = detect_option_c(txns, date(2026, 5, 15), FxTable())
        assert len(res) == 1
        # Which ones belong to the plan: test_s13_* in test_user_decisions.py
        assert res[0].occurrence_count == 5

    def test_s14_silent_cancellation(self) -> None:
        txns = [
            _t(
                "s14_1",
                date(2026, 1, 5),
                "12.40",
                cred="SilentCancel App",
                desc="SilentCancel App",
            ),
            _t(
                "s14_2",
                date(2026, 2, 5),
                "12.40",
                cred="SilentCancel App",
                desc="SilentCancel App",
            ),
            _t(
                "s14_3",
                date(2026, 3, 5),
                "12.40",
                cred="SilentCancel App",
                desc="SilentCancel App",
            ),
            _t(
                "s14_4",
                date(2026, 4, 5),
                "12.40",
                cred="SilentCancel App",
                desc="SilentCancel App",
            ),
        ]
        fx = FxTable()
        r_active = detect_option_c(txns, date(2026, 5, 8), fx)
        r_overdue = detect_option_c(txns, date(2026, 5, 15), fx)
        r_ended = detect_option_c(txns, date(2026, 6, 15), fx)
        assert r_active[0].status == "active"
        assert r_overdue[0].status == "overdue"
        assert r_ended[0].status == "ended"

        # Pause and rejection: test_s14_* in test_user_decisions.py

    def test_s15_price_hike_and_periodicity_switch(self) -> None:
        txns = [
            _t("s15_n1", date(2026, 1, 15), "12.99", cred="Netflix", desc="Netflix"),
            _t("s15_n2", date(2026, 2, 15), "12.99", cred="Netflix", desc="Netflix"),
            _t("s15_n3", date(2026, 3, 15), "12.99", cred="Netflix", desc="Netflix"),
            _t("s15_n4", date(2026, 4, 15), "12.99", cred="Netflix", desc="Netflix"),
            _t("s15_n5", date(2026, 5, 15), "15.99", cred="Netflix", desc="Netflix"),
            _t("s15_n6", date(2026, 6, 15), "15.99", cred="Netflix", desc="Netflix"),
            _t("s15_p1", date(2025, 1, 20), "9.99", cred="NotePro", desc="NotePro"),
            _t("s15_p2", date(2025, 2, 20), "9.99", cred="NotePro", desc="NotePro"),
            _t("s15_p3", date(2025, 3, 20), "9.99", cred="NotePro", desc="NotePro"),
            _t("s15_p4", date(2025, 4, 20), "9.99", cred="NotePro", desc="NotePro"),
            _t("s15_p5", date(2025, 5, 20), "99.00", cred="NotePro", desc="NotePro"),
            _t("s15_p6", date(2026, 5, 20), "99.00", cred="NotePro", desc="NotePro"),
        ]
        vis = _visible(detect_option_c(txns, date(2026, 6, 25), FxTable()))
        nf = [s for s in vis if "NETFLIX" in s.merchant_key]
        np = [s for s in vis if "NOTEPRO" in s.merchant_key]
        assert len(nf) == 1
        assert nf[0].occurrence_count == 6
        assert nf[0].expected_amount == Decimal("15.99")
        assert nf[0].price_changed is True
        assert nf[0].previous_amount == Decimal("12.99")
        assert nf[0].price_changed_at == date(2026, 5, 15)
        assert len(np) == 1
        assert np[0].periodicity == "ANNUAL"
        assert np[0].expected_amount == Decimal("99.00")


class TestAutoConfirmation:
    """Active without asking: three payments or more, and a confidence of 0.76."""

    @pytest.mark.parametrize(
        ("dates", "periodicity"),
        [
            ([date(2026, 1, 12), date(2026, 4, 13)], "QUARTERLY"),
            ([date(2026, 1, 12), date(2026, 7, 13)], "SEMIANNUAL"),
            ([date(2025, 4, 13), date(2026, 4, 13)], "ANNUAL"),
        ],
    )
    @pytest.mark.parametrize("code", ["CARD_PAYMENT", "PMNT-ICDT-STDO"])
    def test_two_payments_are_only_a_suggestion(
        self, dates: list[date], periodicity: str, code: str
    ) -> None:
        txns = [
            _t(str(i), d, "15.00", cred="Taller Inventado", btc=code)
            for i, d in enumerate(dates)
        ]
        [series] = detect_option_c(txns, dates[-1] + timedelta(days=2), FxTable())
        assert series.periodicity == periodicity
        assert series.status == "suggested"

    def test_two_payments_by_standing_order_are_only_a_suggestion(self) -> None:
        txns = [
            _t(str(m), date(2026, m, 5), "650.00", cred="Casa Ficticia", btc="STDO")
            for m in (5, 6)
        ]
        [series] = detect_option_c(txns, date(2026, 6, 10), FxTable())
        assert series.confidence >= 0.76
        assert series.status == "suggested"

    def test_four_payments_below_the_confidence_are_only_a_suggestion(self) -> None:
        txns = [
            _t(str(i), d, amount, cred="Tienda Inventada")
            for i, (d, amount) in enumerate(
                [
                    (date(2026, 1, 3), "20.00"),
                    (date(2026, 2, 3), "29.00"),
                    (date(2026, 3, 6), "22.00"),
                    (date(2026, 4, 9), "33.00"),
                ]
            )
        ]
        [series] = detect_option_c(txns, date(2026, 4, 15), FxTable())
        assert series.occurrence_count == 4
        assert 0.72 <= series.confidence < 0.76
        assert series.status == "suggested"


class TestCalendarRule:
    @pytest.mark.parametrize(
        ("paid_on", "periodicity", "anchor_type", "anchor", "mode", "expected"),
        [
            # Due on Sunday 1 February, paid on the Friday before.
            (date(2026, 1, 30), "MONTHLY", "FIXED_DOM", 1, "before", date(2026, 2, 27)),
            (date(2026, 1, 30), "MONTHLY", "FIXED_DOM", 2, "none", date(2026, 3, 2)),
            (date(2026, 1, 30), "QUARTERLY", "FIXED_DOM", 1, "none", date(2026, 5, 1)),
            # On time, a few days early inside the month, and late.
            (date(2026, 2, 2), "MONTHLY", "FIXED_DOM", 1, "none", date(2026, 3, 1)),
            (date(2026, 1, 10), "MONTHLY", "FIXED_DOM", 15, "none", date(2026, 2, 15)),
            (date(2026, 1, 21), "MONTHLY", "FIXED_DOM", 1, "none", date(2026, 2, 1)),
            # Due on the 30th, paid on 2 March.
            (date(2026, 3, 2), "MONTHLY", "FIXED_DOM", 30, "none", date(2026, 3, 30)),
            (
                date(2026, 1, 31),
                "MONTHLY",
                "END_OF_MONTH",
                31,
                "none",
                date(2026, 2, 28),
            ),
            (
                date(2026, 1, 30),
                "MONTHLY",
                "LAST_BUSINESS_DAY",
                0,
                "none",
                date(2026, 2, 27),
            ),
            (
                date(2026, 1, 30),
                "ANNUAL",
                "FIXED_MONTH_DAY",
                201,
                "none",
                date(2027, 2, 1),
            ),
            (date(2026, 1, 6), "WEEKLY", "FIXED_DOW", 0, "none", date(2026, 1, 12)),
        ],
    )
    def test_next_date_belongs_to_the_next_cycle(
        self,
        paid_on: date,
        periodicity: str,
        anchor_type: str,
        anchor: int,
        mode: str,
        expected: date,
    ) -> None:
        assert (
            compute_next_date_from_rule(paid_on, periodicity, anchor_type, anchor, mode)
            == expected
        )

    def test_salary_brought_forward_by_a_weekend_is_not_expected_again(self) -> None:
        dates = [
            date(2025, 10, 1),
            date(2025, 10, 31),
            date(2025, 12, 1),
            date(2026, 1, 1),
            date(2026, 1, 30),
        ]
        txns = [
            _t(
                str(i),
                d,
                "2000.00",
                direction="CRDT",
                desc="NOMINA EMPRESA FICTICIA",
                debt="Empresa Ficticia",
            )
            for i, d in enumerate(dates)
        ]
        [series] = detect_option_c(txns, date(2026, 2, 10), FxTable())
        assert series.next_expected_date == date(2026, 2, 27)
        assert series.status == "active"


@pytest.mark.parametrize(
    ("days_late", "suggested", "active"),
    [
        (0, "suggested", "active"),
        (9, "suggested", "overdue"),
        (18, "suggested", "overdue"),
        (19, "ended", "overdue"),
        (35, "ended", "ended"),
    ],
)
def test_a_suggestion_is_never_overdue(
    days_late: int, suggested: str, active: str
) -> None:
    due = date(2026, 3, 5)
    today = due + timedelta(days=days_late)
    assert apply_lifecycle_status("suggested", "MONTHLY", due, today) == suggested
    assert apply_lifecycle_status("active", "MONTHLY", due, today) == active


@pytest.mark.parametrize(
    ("refund", "refunded"),
    [
        ("DEVOLUCION COMPRA EN TIENDA INVENTADA", "shop"),
        ("TIENDA INVENTADA DEVOLUCION", "shop"),
        ("REFUND CINE FICTICIO", "cinema"),
        ("CINE FICTICIO", "cinema"),
        ("DEVOLUCION COMPRA EN OTRO COMERCIO", None),
        # Without a name, either of the two could be the one
        ("DEVOLUCION RECIBO", None),
        ("DEVOLUCION CASHBACK CINE FICTICIO", None),
    ],
)
def test_a_refund_gives_back_only_the_charge_of_who_it_names(
    refund: str, refunded: str | None
) -> None:
    """Two merchants with the same price: M17."""
    txns = [
        _t("old", date(2026, 10, 20), "9.99", desc="CINE FICTICIO"),
        _t("cinema", date(2026, 11, 10), "9.99", desc="CINE FICTICIO"),
        _t("shop", date(2026, 11, 12), "9.99", desc="COMPRA EN TIENDA INVENTADA"),
        _t("back", date(2026, 11, 18), "9.99", desc=refund, direction="CRDT"),
    ]
    _, excluded = net_refunds_and_reversals(txns)
    assert excluded == ({refunded, "back"} if refunded else set())


def test_a_refund_without_a_name_gives_back_the_only_charge_it_can() -> None:
    txns = [
        _t("only", date(2026, 11, 10), "9.99", desc="CINE FICTICIO"),
        _t("back", date(2026, 11, 18), "9.99", desc="DEVOLUCION", direction="CRDT"),
    ]
    _, excluded = net_refunds_and_reversals(txns)
    assert excluded == {"only", "back"}


@pytest.mark.parametrize(
    ("ours", "theirs"),
    [
        ((5, 5, 5, 5), (5, 5, 5, 5)),
        # Each one is a day late once.
        ((5, 5, 6, 5), (5, 6, 5, 5)),
        # The second one starts a month later.
        ((5, 5, 5, 5), (None, 5, 5, 5)),
    ],
    ids=["same-days", "late-once", "starts-later"],
)
@pytest.mark.parametrize("mixed", range(16))
def test_two_accounts_with_the_same_charge_are_two_series(
    mixed: int, ours: tuple[int, ...], theirs: tuple[int | None, ...]
) -> None:
    """Whatever the order of the ids, which are random."""
    txns = [
        _t(
            f"{month}{(account == 'b') ^ (mixed >> month & 1)}",
            date(2026, month + 1, day),
            "9.99",
            desc="TELECOM FICTICIA",
            cred="TELECOM FICTICIA",
            acc=account,
        )
        for account, days in (("a", ours), ("b", theirs))
        for month, day in enumerate(days)
        if day is not None
    ]
    found = detect_option_c(txns, date(2026, 4, 10), FxTable())

    account = {t.id: t.account_id for t in txns}
    assert sorted("".join(account[i] for i in s.transaction_ids) for s in found) == [
        "a" * 4,
        "b" * sum(day is not None for day in theirs),
    ]


def test_a_series_goes_on_when_it_is_paid_from_another_account() -> None:
    txns = [
        _t(
            str(month),
            date(2026, month, 5),
            "9.99",
            desc="TELECOM FICTICIA",
            cred="TELECOM FICTICIA",
            acc="a" if month < 4 else "b",
        )
        for month in range(1, 7)
    ]
    [series] = detect_option_c(txns, date(2026, 6, 10), FxTable())
    assert series.occurrence_count == 6
