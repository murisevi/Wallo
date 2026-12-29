"""Tests for bank description text cleaner.

The formats are those of the banks. The shops and the people are invented.
"""

import pytest

from app.recurring_charges.text_cleaner import (
    clean_bank_description,
    extract_merchant_key,
)

# ── clean_bank_description ────────────────────────────────────────────────────


class TestCleanBankDescription:
    """The formats of the banks."""

    @pytest.mark.parametrize(
        "raw, expected",
        [
            # ── PAGO MOVIL EN ──────────────────────────────────────────────
            (
                "PAGO MOVIL EN ZUNEXA NORTE, VILLANUBE ES, TARJ. :*554444",
                "ZUNEXA NORTE",
            ),
            (
                "PAGO MOVIL EN CAFE NUBIX, VILLANUBE ES, TARJ. :*554444",
                "CAFE NUBIX",
            ),
            (
                "PAGO MOVIL EN TRANVIA VILLANUBE, VILLANUBE ES, TARJ. :*554444",
                "TRANVIA VILLANUBE",
            ),
            (
                "PAGO MOVIL EN ZUNEXA PLAZA DE OL, VILLA NUBE DE AES, TARJ. :*554444",
                "ZUNEXA PLAZA DE OL",
            ),
            # ── COMPRA INTERNET EN ────────────────────────────────────────
            (
                "COMPRA INTERNET EN GIMNASIO VELTOR, VILLANUBE DEES, TARJ.",
                "GIMNASIO VELTOR",
            ),
            # ── COMPRA (generic) ──────────────────────────────────────────
            (
                "COMPRA TAHONIX, Villanube, TARJETA 5555555555554444, COMISION 0.00",
                "TAHONIX",
            ),
            (
                "COMPRA NUBIX.AI SUBSCRIPTION, PUERTO NUBE, TARJETA 5555555555554444",
                "NUBIX AI SUBSCRIPTION",
            ),
            # ── BIZUM A FAVOR DE ─────────────────────────────────────────
            (
                "BIZUM A FAVOR DE ADA UNO INVENTADA CONCEPTO: Sin concepto",
                "ADA UNO INVENTADA",
            ),
            (
                "BIZUM A FAVOR DE Leo Dos Inventado CONCEPTO: una nube",
                "LEO DOS INVENTADO",
            ),
            # ── BIZUM DE ─────────────────────────────────────────────────
            (
                "BIZUM DE Leo Tres Inventado CONCEPTO b",
                "LEO TRES INVENTADO",
            ),
            (
                "BIZUM DE ADA DEL CUATRO INVENTADA CONCEPTO Cosas",
                "ADA DEL CUATRO INVENTADA",
            ),
            # ── RECIBO ───────────────────────────────────────────────────
            (
                "RECIBO PayPal Europe S.a.r.l. et Cie S.C.A",
                "PAYPAL EUROPE",
            ),
            (
                "RECIBO DOMICILIADO ENDESA ENERGIA S.A.",
                "ENDESA ENERGIA",
            ),
            # ── TRANSFERENCIA ─────────────────────────────────────────────
            (
                "TRANSFERENCIA INMEDIATA DE PAYPAL, CONCEPTO INSTANT TRANSFER",
                "PAYPAL",
            ),
            (
                "TRANSFERENCIA DE INVENTADA CINCO ADA, CONCEPTO test",
                "INVENTADA CINCO ADA",
            ),
            # ── Legacy / other formats (kept working) ──────────────────
            (
                "COMPRA TARJ 4921*****1234 ZUNEXA S.A. VILLANUBE",
                "ZUNEXA VILLANUBE",
            ),
            (
                "ADEUDO DIRECTO SEPA NETFLIX",
                "NETFLIX",
            ),
        ],
    )
    def test_real_bank_formats(self, raw: str, expected: str) -> None:
        result = clean_bank_description(raw)
        assert result == expected, (
            f"\n  raw      = {raw!r}\n"
            f"  expected = {expected!r}\n"
            f"  got      = {result!r}"
        )

    def test_normalizes_accents(self) -> None:
        result = clean_bank_description("Café París")
        assert "CAFE" in result
        assert "PARIS" in result

    def test_pago_movil_no_leading_en(self) -> None:
        """The word 'EN' must not survive as the first word after cleaning."""
        result = clean_bank_description(
            "PAGO MOVIL EN ZUNEXA NORTE, VILLANUBE ES, TARJ. :*554444"
        )
        assert not result.startswith("EN "), f"Leading 'EN' not removed: {result!r}"

    def test_no_city_code_es(self) -> None:
        """City + 'ES' country codes must be stripped."""
        result = clean_bank_description(
            "PAGO MOVIL EN ZUNEXA NUBE AL, NUBE DEL AES, TARJ. :*554444"
        )
        assert "ES" not in result.split(), f"Country code 'ES' survived: {result!r}"

    def test_no_tarj_fragment(self) -> None:
        """TARJ / TARJETA fragments must be stripped."""
        result = clean_bank_description(
            "COMPRA zUnexa, Villanube, TARJETA 5555555555554444, COMISION 0.00"
        )
        assert "TARJ" not in result, f"TARJ fragment survived: {result!r}"

    def test_no_concepto(self) -> None:
        """CONCEPTO field must not appear in the cleaned output."""
        result = clean_bank_description("BIZUM DE Leo Tres Inventado CONCEPTO comida")
        assert "CONCEPTO" not in result, f"CONCEPTO survived: {result!r}"

    def test_no_commission(self) -> None:
        """COMISION amounts must be stripped."""
        result = clean_bank_description(
            "COMPRA zUnexa, Villanube, TARJETA 5555555555554444, COMISION 0.00"
        )
        assert "COMISION" not in result, f"COMISION survived: {result!r}"


# ── extract_merchant_key ──────────────────────────────────────────────────────


class TestExtractMerchantKey:
    def test_takes_first_two_significant_words(self) -> None:
        assert extract_merchant_key("ZUNEXA VILLANUBE DEL MONTE") == "ZUNEXA VILLANUBE"

    def test_skips_short_words(self) -> None:
        # "EL" and "CORTE" → "CORTE" is >2 chars, skip "EL"
        assert extract_merchant_key("EL CORTE INGLES VILLANUBE") == "CORTE INGLES"

    def test_skips_leading_prepositions(self) -> None:
        """Residual 'EN' or 'DE' after prefix removal must be skipped."""
        assert extract_merchant_key("EN ZUNEX NUBIX") == "ZUNEX NUBIX"
        assert extract_merchant_key("DE PAYPAL EUROPE") == "PAYPAL EUROPE"

    def test_single_word(self) -> None:
        assert extract_merchant_key("NETFLIX") == "NETFLIX"

    def test_pago_movil_result(self) -> None:
        """Full pipeline: PAGO MOVIL EN → clean → merchant key."""
        cleaned = clean_bank_description(
            "PAGO MOVIL EN ZUNEXA NORTE, VILLANUBE ES, TARJ. :*554444"
        )
        assert extract_merchant_key(cleaned) == "ZUNEXA NORTE"

    def test_compra_result(self) -> None:
        """Full pipeline: COMPRA → clean → merchant key."""
        cleaned = clean_bank_description(
            "COMPRA INTERNET EN GIMNASIO VELTOR, VILLANUBE DEES, TARJ."
        )
        assert extract_merchant_key(cleaned) == "GIMNASIO VELTOR"
