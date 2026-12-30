"""What a movement says about who was paid. Every name is made up."""

import pytest

from app.categories.keyword_rules import KEYWORD_RULES, match_keyword_rule
from app.categories.merchant_dictionary import KNOWN_MERCHANTS, match_known_merchant
from app.categories.merchant_name import (
    TransactionType,
    clean_name,
    detect_transaction_type,
    merchant_key,
    read_party,
)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        # Letters that are not a plain letter with an accent.
        ("GRØNTEX", "GRONTEX"),
        ("Łódź", "LODZ"),
        ("Straße", "STRASSE"),
        ("Café Ñandú", "CAFE NANDU"),
        ("Hækken’s", "HAEKKEN'S"),  # noqa: RUF001
        ("Καφές", "ΚΑΦΕΣ"),
        # Spain: the shop, the city and the card.
        ("PAGO MOVIL EN MERCADONA UNO, VILLANUBE ES, TARJ. :*554444", "MERCADONA UNO"),
        ("PAGO MOVIL EN LIDL JUAN DE AZ, SAN JUAN DE AES, TARJ.", "LIDL JUAN DE AZ"),
        ("COMPRA INTERNET EN GIMNASIO UNO, VILLANUBE DEES, TARJ.", "GIMNASIO UNO"),
        ("COMPRA KIOSKEX, Sevilla, TARJETA 5555444433332222", "KIOSKEX"),
        ("COMPRA KIOSKEX, COMISION 0.00", "KIOSKEX"),
        ("COMPRA TARJ 5555*****2222 KIOSKEX S.A. SEVILLA", "KIOSKEX SEVILLA"),
        ("RECIBO DOMICILIADO LUZ INVENTADA S.A.", "LUZ INVENTADA"),
        (
            "RECIBO LUZ INVENTADA, S.L.U. Nº RECIBO 0001 REF. MANDATO",
            "LUZ INVENTADA",
        ),
        ("ADEUDO DIRECTO SEPA LUZ INVENTADA", "LUZ INVENTADA"),
        # What the bank of each country writes before and after.
        ("Kartenzahlung Bäcker Eins GmbH", "BACKER EINS"),
        ("Dankort-køb Kiosk Et", "KIOSK ET"),
        ("PAIEMENT CARTE 0512 BOULANGERIE UN", "BOULANGERIE UN"),
        ("BEA, Betaalpas Winkel Een,PAS123", "WINKEL EEN"),
        ("PAGAMENTO POS 03/04 12:30 FORNO UNO", "FORNO UNO"),
        # Whoever takes the payment for the shop.
        ("SumUp *Bar Inventado", "BAR INVENTADO"),
        ("PAYPAL *TIENDAUNO", "TIENDAUNO"),
        ("Zettle_*Kiosk Et", "KIOSK ET"),
        ("SQ *CAFE UNO", "CAFE UNO"),
        ("PayPal (Europe) S.à r.l. et Cie, S.C.A.", "PAYPAL EUROPE"),
        ("SumUp *", "SUMUP"),
        # Codes, dates and addresses of the web.
        ("TGTG 221G16AZ0", "TGTG"),
        ("LIDL246KBHVALBY", "LIDL KBHVALBY"),
        ("4021 KIOSK ET", "KIOSK ET"),
        ("www.tiendauno.es", "TIENDAUNO"),
        ("TIENDA UNO 03/04/2025 ES9121000418450200051332", "TIENDA UNO"),
        # People: neither the kind of payment nor what they wrote.
        ("BIZUM A FAVOR DE ANA PEREZ CONCEPTO: Sin concepto", "ANA PEREZ"),
        ("BIZUM DE Ana Perez CONCEPTO b", "ANA PEREZ"),
        ("TRANSFERENCIA INMEDIATA A FAVOR DE ANA PEREZ CONCEPTO x", "ANA PEREZ"),
        ("TRANSFERENCIA DE PEREZ ANA, CONCEPTO test", "PEREZ ANA"),
        ("MobilePay Ana Perez", "ANA PEREZ"),
        # Nothing that identifies anybody.
        ("RETIRADA DE EFECTIVO EN CAJERO AUTOMATICO 0049737", ""),
        ("", ""),
    ],
)
def test_clean_name(text: str, expected: str) -> None:
    assert clean_name(text) == expected


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("MERCADONA", "MERCADONA"),
        # All of them: the last one can be the only one that tells two shops apart.
        ("NETTIX CALLE LARGA PRIMERA", "NETTIX CALLE LARGA PRIMERA"),
        ("EL CORTE INGLES", "CORTE INGLES"),
        ("BAR EL BAR UNO", "BAR UNO"),
        ("TIENDA 12 CENTRO", "TIENDA CENTRO"),
        ("7-ELEVEN", "ELEVEN"),
        ("365DISCOUNT", "365DISCOUNT"),
        ("TO ANA PEREZ", "ANA PEREZ"),
        ("", ""),
        ("X" * 300, "X" * 100),
    ],
)
def test_merchant_key(name: str, expected: str) -> None:
    assert merchant_key(name) == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("COMPRA TIENDA UNO, MADRID ES", "TIENDA UNO"),
        # A gateway alone, a town or two letters may be many shops.
        ("RECIBO PAYPAL EUROPE S.A.R.L. ET CIE S.C.A", ""),
        ("SumUp *", ""),
        ("COMPRA SAN JUAN, MADRID ES", ""),
        ("COMPRA K 2, MADRID ES", ""),
        ("RETIRADA DE EFECTIVO EN CAJERO AUTOMATICO 0049737", ""),
    ],
)
def test_only_what_identifies_somebody_is_a_key(text: str, expected: str) -> None:
    assert read_party(description=text).key == expected


@pytest.mark.parametrize(
    ("values", "name", "is_person"),
    [
        # The other side is who receives an expense and who sends an income.
        (
            {"description": "x", "creditor": "Tienda Uno", "debtor": "Eva Titular"},
            "TIENDA UNO",
            False,
        ),
        (
            {
                "description": "To Ana Perez",
                "creditor": "Ana Perez",
                "debtor": "Eva Titular",
                "bank_code": "TRANSFER",
            },
            "ANA PEREZ",
            True,
        ),
        (
            {
                "description": "x",
                "creditor": "Eva Titular",
                "debtor": "Ana Perez",
                "bank_code": "TRANSFER",
                "is_income": True,
            },
            "ANA PEREZ",
            True,
        ),
        # Banks do not agree on which side they put the shop of a refund.
        (
            {
                "description": "Tienda Uno",
                "creditor": "Eva Titular",
                "debtor": "Tienda Uno SL",
                "bank_code": "CARD_REFUND",
                "is_income": True,
            },
            "TIENDA UNO",
            False,
        ),
        (
            {"description": "x", "creditor": "Pisos Uno SL", "bank_code": "TRANSFER"},
            "PISOS UNO",
            False,
        ),
        ({"description": "BIZUM A FAVOR DE ANA PEREZ"}, "ANA PEREZ", True),
        ({"description": "Kiosk Et", "mcc": "5411"}, "KIOSK ET", False),
    ],
)
def test_the_other_side_of_a_movement(values: dict, name: str, is_person: bool) -> None:
    party = read_party(**values)

    assert (party.name, party.is_person) == (name, is_person)
    assert "TITULAR" not in party.key


@pytest.mark.parametrize(
    ("name", "is_person"),
    [
        ("Inventada, S.L.", False),
        ("INVENTADA SA", False),
        ("Inventada GmbH", False),
        ("Inventada A/S", False),
        ("Inventada ApS", False),
        ("Ana Salas Slim", True),
        # What the user writes about the payment is not part of the name.
        ("TRANSFERENCIA A FAVOR DE ANA CONCEPTO: factura Inventada SL", True),
    ],
)
def test_companies_are_not_people(name: str, is_person: bool) -> None:
    assert read_party(description=name, bank_code="TRANSFER").is_person is is_person


@pytest.mark.parametrize(
    ("table", "match"),
    [(KNOWN_MERCHANTS, match_known_merchant), (KEYWORD_RULES, match_keyword_rule)],
)
def test_the_tables_understand_clean_names(table: dict, match) -> None:
    lost = {
        word: found
        for word, category in table.items()
        if (found := match(clean_name(f"COMPRA EN {word}, MADRID ES"))) is None
        or found[0] != category
    }

    assert lost == {}


@pytest.mark.parametrize(
    ("description", "code", "mcc", "expected"),
    [
        # The code of the bank wins over what the sentence seems to say.
        ("Cajero Inventado", "CARD_PAYMENT", None, "card"),
        ("Ana Inventada", "TRANSFER", None, "transfer"),
        ("Ana Inventada", "RCDT-DMCT", None, "transfer"),
        ("Tienda", "CARD_REFUND", None, "refund"),
        ("Tienda", "CCRD-POSD", None, "card"),
        ("Tienda", "CCRD-CWDL", None, "cash"),
        ("Tienda", "RDDT-PMDD", None, "direct_debit"),
        ("Tienda", "MDOP-CHRG", None, "fee"),
        ("Apple Pay top-up by *1111", "TOPUP", None, "top_up"),
        # A code that says nothing leaves it to the shop code, or to the words.
        ("Tienda", "NTAV-NTAV", "5411", "card"),
        ("Kartenzahlung Tienda", "NTAV-NTAV", None, "card"),
        ("Tienda", "NTAV-NTAV", None, "other"),
        # An app to pay people, unless the code is that of a shop.
        ("MobilePay Ana", "CCRD-POSD", None, "person"),
        ("MobilePay Ana", "CCRD-POSD", "6012", "person"),
        ("MobilePay Tienda", "CCRD-POSD", "5411", "card"),
        # Without a code, only the words are left.
        ("BIZUM A FAVOR DE ANA CONCEPTO: Sin concepto", None, None, "person"),
        ("BIZUM DE Ana CONCEPTO b", None, None, "person"),
        ("PAGO MOVIL EN TIENDA, VILLANUBE ES, TARJ. :*4444", None, None, "card"),
        ("COMPRA INTERNET EN TIENDA, MADRID ES, TARJ.", None, None, "card"),
        ("COMPRA BIZUM TIENDA", None, None, "card"),
        ("ANULACION PAGO MOVIL EN TIENDA, SEVILLA ES, TARJ.", None, None, "card"),
        ("Dankort-køb Kiosk", None, None, "card"),
        ("RECIBO PayPal Europe S.a.r.l. et Cie S.C.A", None, None, "direct_debit"),
        ("ADEUDO DIRECTO SEPA TIENDA", None, None, "direct_debit"),
        ("SEPA-Lastschrift Laden", None, None, "direct_debit"),
        ("TRANSFERENCIA DE ANA, CONCEPTO test", None, None, "transfer"),
        ("Overførsel til Ana", None, None, "transfer"),
        ("Überweisung Ana", None, None, "transfer"),
        ("RETIRADA DE EFECTIVO EN CAJERO AUTOMATICO 0049737", None, None, "cash"),
        ("Hæveautomat Torvet", None, None, "cash"),
        ("LIQUIDACION CUENTA", None, None, "other"),
        ("Tienda", None, None, "other"),
    ],
)
def test_kind_of_movement(
    description: str, code: str | None, mcc: str | None, expected: TransactionType
) -> None:
    assert detect_transaction_type(description, code, mcc) == expected
