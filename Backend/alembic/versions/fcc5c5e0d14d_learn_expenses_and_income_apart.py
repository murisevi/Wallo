"""Learn the expenses and the income of a merchant apart, by its whole name.

What the previous version learned stays in merchant_mappings as it was, with its ids,
and the corrections keep the merchant that it gave them: going back leaves both the
same. It learns nothing from this version, and only doubts what this one contradicts.
"""

import re
import unicodedata
from collections import defaultdict
from collections.abc import Iterable

import sqlalchemy as sa
from alembic import op

revision = "fcc5c5e0d14d"
down_revision = "aee3af5c15ae"
branch_labels = None
depends_on = None

# Who, which merchant, and whether it is about its income.
_Taught = tuple[object, str, bool]

_MOVEMENT = """
    movement.description, movement.creditor_name, movement.debtor_name,
    movement.bank_transaction_code, movement.merchant_category_code,
    movement.amount > 0 AS is_income
"""


def upgrade() -> None:
    op.create_table(
        "learned_categories",
        sa.Column(
            "user_id",
            sa.Uuid(),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("merchant_key", sa.String(100), primary_key=True),
        sa.Column("is_income", sa.Boolean(), primary_key=True),
        sa.Column(
            "category_id",
            sa.Uuid(),
            sa.ForeignKey("categories.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("is_ambiguous", sa.Boolean(), nullable=False, server_default="false"),
    )
    for column in (
        sa.Column("merchant_key", sa.String(100), nullable=True),
        sa.Column("previous_method", sa.String(20), nullable=True),
        sa.Column("is_one_off", sa.Boolean(), nullable=False, server_default="false"),
    ):
        op.add_column("category_corrections", column)
    op.alter_column("category_corrections", "cleaned_merchant", nullable=True)
    op.alter_column("category_corrections", "corrected_category_id", nullable=True)

    connection = op.get_bind()
    learned, of_old_rule = _read_the_corrections(connection)
    _translate_the_old_rules(connection, learned, of_old_rule)
    for (user_id, merchant, is_income), (*others, last) in learned.items():
        connection.execute(
            sa.text(
                """
                INSERT INTO learned_categories
                    (user_id, merchant_key, is_income, category_id, is_ambiguous)
                VALUES (:user_id, :merchant, :is_income, :category_id, :is_ambiguous)
                """
            ),
            {
                "user_id": user_id,
                "merchant": merchant,
                "is_income": is_income,
                "category_id": last,
                "is_ambiguous": bool(set(others) - {last}),
            },
        )


def downgrade() -> None:
    connection = op.get_bind()
    # Only this version leaves its corrections without cleaned_merchant. What the user
    # decided with it keeps its mark, although the category is the one that it had.
    op.execute(
        """
        DELETE FROM category_backups AS backup USING category_corrections AS correction
        WHERE backup.table_name = 'transactions'
          AND backup.row_id = correction.transaction_id
          AND backup.previous ? 'is_manually_corrected'
          AND correction.cleaned_merchant IS NULL
        """
    )
    _doubt_the_old_rules(connection)
    # Without its merchant: the previous version did not make it. That one can not
    # leave a correction for a single movement, which keeps what the user chose.
    op.execute("DELETE FROM category_corrections WHERE cleaned_merchant IS NULL")
    op.alter_column("category_corrections", "corrected_category_id", nullable=False)
    op.alter_column("category_corrections", "cleaned_merchant", nullable=False)
    for column in ("is_one_off", "previous_method", "merchant_key"):
        op.drop_column("category_corrections", column)
    op.drop_table("learned_categories")


def _read_the_corrections(
    connection: sa.Connection,
) -> tuple[dict[_Taught, list], dict[tuple, dict[_Taught, set]]]:
    """What they teach: the categories of each merchant, the last one at the end.

    Also what comes from the corrections of each merchant of the previous version.
    """
    rows = connection.execute(
        sa.text(
            f"""
            SELECT correction.id, correction.user_id, correction.transaction_id,
                   correction.cleaned_merchant, correction.corrected_category_id,
                   category.type = 'income' AS is_category_of_income, {_MOVEMENT}
            FROM category_corrections AS correction
            JOIN categories AS category ON category.id = corrected_category_id
            JOIN transactions AS movement ON movement.id = correction.transaction_id
            ORDER BY correction.created_at, correction.id
            """  # noqa: S608
        )
    )
    # Only the last choice of each movement counts, also if it teaches nothing.
    last: dict[object, tuple[_Taught, object]] = {}
    of_old_rule: dict[tuple, dict[_Taught, set]] = defaultdict(lambda: defaultdict(set))
    for row in rows.mappings().all():
        merchant = _merchant_of(row)
        # Some refunds have a category of expenses: that is only about them.
        teaches = bool(merchant) and row["is_income"] == row["is_category_of_income"]
        connection.execute(
            sa.text(
                "UPDATE category_corrections "
                "SET merchant_key = :merchant, is_one_off = :is_one_off WHERE id = :id"
            ),
            {"id": row["id"], "merchant": merchant or None, "is_one_off": not teaches},
        )
        last.pop(row["transaction_id"], None)
        if not teaches:
            continue
        taught = (row["user_id"], merchant, row["is_income"])
        category_id = row["corrected_category_id"]
        last[row["transaction_id"]] = (taught, category_id)
        of_old_rule[row["user_id"], row["cleaned_merchant"]][taught].add(category_id)
    learned: dict[_Taught, list] = defaultdict(list)
    for taught, category_id in last.values():
        learned[taught].append(category_id)
    still = {
        rule: {taught: said for taught, said in each.items() if taught in learned}
        for rule, each in of_old_rule.items()
    }
    return learned, still


def _translate_the_old_rules(
    connection: sa.Connection,
    learned: dict[_Taught, list],
    of_old_rule: dict[tuple, dict[_Taught, set]],
) -> None:
    """Add what is no longer in the corrections, which go away with their movement.

    Two rules can be about what now is the same merchant. If they do not agree, none of
    them wins: it is ambiguous.
    """
    query = """
        SELECT rule.user_id, rule.merchant_name, rule.category_id,
               rule.is_ambiguous, category.type = 'income' AS is_income
        FROM merchant_mappings AS rule
        JOIN categories AS category ON category.id = rule.category_id
        ORDER BY rule.updated_at, rule.id
    """
    rules = connection.execute(sa.text(query)).mappings().all()
    movements = _merchants_of_the_movements(
        connection, {rule["user_id"] for rule in rules}
    )
    translated: dict[_Taught, list] = defaultdict(list)
    # What the rules with corrections said of the merchants without any.
    said: dict[_Taught, set] = defaultdict(set)
    for rule in rules:
        user_id, name, is_income = (
            rule["user_id"],
            rule["merchant_name"],
            rule["is_income"],
        )
        taught = of_old_rule.get((user_id, name), {})
        if taught and rule["is_ambiguous"]:
            if len(set().union(*taught.values())) == 1:
                # The one that contradicted these is gone, but it did.
                for each in taught:
                    learned[each].insert(0, None)
            continue
        merchants = movements.get((user_id, name, is_income)) or {_specific(name)}
        for merchant in merchants - {""}:
            each = (user_id, merchant, is_income)
            if not taught:
                doubt = [None] if rule["is_ambiguous"] else []
                translated[each] += [*doubt, rule["category_id"]]
            elif each not in taught:
                said[each].add(rule["category_id"])
    for each, categories in translated.items():
        learned[each] = categories + learned[each]
    for each, categories in said.items():
        if each in learned:
            learned[each] = [*categories, *learned[each]]


def _merchants_of_the_movements(
    connection: sa.Connection, user_ids: set
) -> dict[tuple, set[str]]:
    """The merchants that the previous version took for each one of its own."""
    merchants: dict[tuple, set[str]] = defaultdict(set)
    for user_id in user_ids:
        rows = connection.execute(
            sa.text(
                f"""
                SELECT DISTINCT {_MOVEMENT}
                FROM transactions AS movement WHERE movement.user_id = :user_id
                """  # noqa: S608
            ),
            {"user_id": user_id},
        )
        for row in rows.mappings():
            old = (user_id, _old_merchant_of(row), row["is_income"])
            merchants[old].add(_merchant_of(row))
    return merchants


def _doubt_the_old_rules(connection: sa.Connection) -> None:
    """Make ambiguous the ones that this version could contradict, and only that.

    What is a merchant changes from one version to the other. A rule made from the ones
    of now could give a merchant the category of another one, and a gap is better.
    """
    query = f"""
        SELECT correction.id, correction.user_id, correction.merchant_key,
               correction.corrected_category_id, correction.is_one_off, {_MOVEMENT}
        FROM category_corrections AS correction
        JOIN transactions AS movement ON movement.id = correction.transaction_id
        WHERE correction.cleaned_merchant IS NULL
          AND (NOT correction.is_one_off OR correction.merchant_key IS NULL)
    """  # noqa: S608
    # What the user taught with this version, and all that it says of the merchants of
    # each user: None if it does not know.
    taught: set[_Taught] = set()
    said: dict[object, dict[tuple[str, bool], set]] = defaultdict(
        lambda: defaultdict(set)
    )
    # What they chose for a movement of each old name, also if for this version it is of
    # no merchant and it could not learn from that.
    chosen: dict[tuple, set] = defaultdict(set)
    for row in connection.execute(sa.text(query)).mappings().all():
        name = _old_merchant_of(row)
        chosen[row["user_id"], name].add(row["corrected_category_id"])
        if row["is_one_off"]:
            continue
        connection.execute(
            sa.text(
                "UPDATE category_corrections SET cleaned_merchant = :name "
                "WHERE id = :id"
            ),
            {"id": row["id"], "name": name},
        )
        merchant = (row["merchant_key"], row["is_income"])
        taught.add((row["user_id"], *merchant))
        said[row["user_id"]][merchant].add(row["corrected_category_id"])
    for now in connection.execute(sa.text("SELECT * FROM learned_categories")):
        category_id = None if now.is_ambiguous else now.category_id
        said[now.user_id][now.merchant_key, now.is_income].add(category_id)

    query = """
        SELECT rule.id, rule.user_id, rule.merchant_name, rule.category_id,
               category.type = 'income' AS is_income
        FROM merchant_mappings AS rule
        JOIN categories AS category ON category.id = rule.category_id
        WHERE NOT rule.is_ambiguous
    """
    rules = connection.execute(sa.text(query)).all()
    movements = _merchants_of_the_movements(
        connection, {rule.user_id for rule in rules}
    )
    for rule in rules:
        user_id, name = rule.user_id, rule.merchant_name
        if chosen[user_id, name] - {rule.category_id} or any(
            categories - {rule.category_id}
            # The previous version told the expenses from the income by the category.
            and (
                is_income == rule.is_income or (user_id, merchant, is_income) in taught
            )
            and (
                merchant in movements.get((user_id, name, is_income), ())
                or _could_be_called(merchant, name)
            )
            for (merchant, is_income), categories in said[user_id].items()
        ):
            connection.execute(
                sa.text(
                    "UPDATE merchant_mappings SET is_ambiguous = true, confidence = 0 "
                    "WHERE id = :id"
                ),
                {"id": rule.id},
            )


# ── How this version reads a merchant ────────────────────────────────────────
# As in app.categories.merchant_name when this was written. It is a copy so that this
# migration always does the same.

_WALLET = re.compile(r"^(?:MOBILE ?PAY|VIPPS|SWISH|BIZUM|TWINT|MB WAY|BLIK)\b")
_MONEY_SENDING_MCC: frozenset[str] = frozenset({"4829", "6012", "6051", "6538", "6540"})

_TYPE_BY_CODE: list[tuple[re.Pattern[str], str]] = [
    (re.compile(pattern), tx_type)
    for pattern, tx_type in (
        (r"^CARD_REFUND|^CHARGE_REFUND", "refund"),
        (r"^CARD_|^CARD$", "card"),
        (r"^ATM|CWDL|CDPT", "cash"),
        (r"^CHARGE|^FEE|CHRG|FEES|COMM", "fee"),
        (r"^TOPUP", "top_up"),
        (r"INTEREST|INTR", "interest"),
        (r"POSD|POSP|POSC|CCRD|MCRD|OPCD", "card"),
        (r"PMDD|ESDD|BBDD|RDDT|IDDT", "direct_debit"),
        (r"SALA|PAYR", "payroll"),
        (r"^TRANSFER|RCDT|ICDT|IRCT|RRCT|DMCT|ESCT|XBCT|BOOK", "transfer"),
    )
]

_TYPE_BY_SENTENCE: list[tuple[re.Pattern[str], str]] = [
    (re.compile(pattern), tx_type)
    for pattern, tx_type in (
        (
            r"\bRETIRADA DE EFECTIVO\b|\bCAJERO\b|\bGELDAUTOMAT|\bBARGELD|^RETRAIT\b"
            r"|\bPRELIEVO\b|\bGELDOPNAME\b|\bHAEVEAUTOMAT\b|\bKONTANTUDTAG"
            r"|\bBANKOMAT\b|\bWYPLATA\b|\bLEVANTAMENTO\b|\bCASH WITHDRAWAL\b"
            r"|\bATM\b|^UTTAK\b|\bUTTAG\b|\bKASEAUTOMAAT|\bNOSTO\b",
            "cash",
        ),
        (
            r"^(?:ANULACION |COMPENSACION |DEVOLUCION )?"
            r"(?:PAGO MOVIL|COMPRA|PAGO CON TARJ)"
            r"|^KARTENZAHLUNG|KARTENZAHLUNG$|^LASTSCHRIFT KARTE|^BEZAHLUNG KARTE"
            r"|^VISA DEBITKARTE|^PAIEMENT (?:PAR )?C(?:ARTE|B)\b|^CARTE \d"
            r"|^BANCONTACT|^PAGAMENTO POS\b|^PAG\. DEL|^POS\b|^POS\d|^VDP-"
            r"|^BETAALPAS|^BEA\b|^DANKORT|^VISA/DANKORT|^VISA (?:DEBIT|KOB|VARE)"
            r"|^KORT(?:KOB|KJOP|KOP|TIOSTO)|^VAREKJOP"
            r"|^ZAKUP|^PLATNOSC KARTA|^TRANSAKCJA KARTA"
            r"|^NAKUP KARTOU|^PLATBA KARTOU|^COMPRAS? (?:C|EM)\b"
            r"|^PURCHASE\b|^CARD (?:PAYMENT|PURCHASE|TRANSACTION)",
            "card",
        ),
        (
            r"^RECIBO\b|\bADEUDO\b|^RENTING\b|\bLASTSCHRIFT\b|^PRLV\b"
            r"|^PRELEVEMENT\b|^DOMICILIATION|\bINCASSO\b|\bADDEBITO (?:SDD|DIRETTO)"
            r"|^BETALINGSSERVICE|^AUTOGIRO|^AVTALEGIRO|^E-LASKU|^DEBITO DIRETO"
            r"|^DIRECT DEBIT|^DD\b|^D/D\b|^POLECENIE ZAPLATY|^INKASO",
            "direct_debit",
        ),
        (
            r"^TRANSFERENCIA\b|^TRANSF\b|^TRF\b|^TRANSFER\b|^SEPA CREDIT"
            r"|^FASTER PAYMENT|^VIREMENT\b|^VIR\b|^UE?BERWEISUNG|^BONIFICO"
            r"|^OVERBOEKING|^OVERFOR(?:SEL|ING)|^PRZELEW|\bTILISIIRTO\b",
            "transfer",
        ),
        (
            r"^LIQUIDACION\b|^BONIFICACION\b|^COMISION\b"
            r"|\bCARD FEE\b|\bPLAN FEE\b",
            "fee",
        ),
    )
]

_LETTERS = str.maketrans(
    {
        "ø": "o",
        "Ø": "O",
        "æ": "ae",
        "Æ": "AE",
        "œ": "oe",
        "Œ": "OE",
        "ß": "ss",
        "ẞ": "SS",
        "ł": "l",
        "Ł": "L",
        "đ": "d",
        "Đ": "D",
        "ð": "d",
        "Ð": "D",
        "þ": "th",
        "Þ": "TH",
        "ı": "i",  # noqa: RUF001
        "ħ": "h",
        "’": "'",  # noqa: RUF001
        "`": "'",
        "´": "'",  # noqa: RUF001
    }
)

_PREFIX = re.compile(
    "^(?:"
    + "|".join(
        (
            r"(?:ANULACION |COMPENSACION |DEVOLUCION )?"
            r"(?:PAGO MOVIL EN|COMPRA INTERNET EN|COMPRA BIZUM|COMPRA EN"
            r"|(?:COMPRA|PAGO) (?:CON )?TARJ(?:ETA)?\.?(?: [\d*X]+)?(?: EN)?"
            r"|COMPRA)\s+",
            r"RECIBO (?:DOMICILIADO )?",
            r"ADEUDO (?:DIRECTO )?(?:SEPA )?",
            r"BIZUM (?:A FAVOR DE |DE )?",
            r"TRANSFERENCIA (?:INMEDIATA |EMITIDA |RECIBIDA )?(?:A FAVOR DE |DE |A )?",
            r"RETIRADA DE EFECTIVO (?:EN )?(?:CAJERO (?:AUTOMATICO )?)?",
            r"KARTENZAHLUNG(?: GIROCARD)?\s+",
            r"(?:SEPA[- ])?LASTSCHRIFT\s+",
            r"BEZAHLUNG KARTE\s+(?:\S*/\d+\s+)?",
            r"VISA DEBITKARTE\s+",
            r"PAIEMENT (?:PAR )?(?:CARTE|CB)(?: X?\d{4})?\s+"
            r"(?:DU )?(?:\d{2}[/ ]?\d{2}(?:[/ ]?\d{2,4})?\s+)?(?:A \w+ - )?",
            r"CARTE \d{2}/\d{2}(?:/\d{2,4})?\s+",
            r"CB\s+",
            r"PRLV(?: SEPA)?\s+",
            r"PRELEVEMENT(?: SEPA)?(?: DE)?\s+",
            r"DOMICILIATION\s+",
            r"PAGAMENTO POS\s+(?:\d{2}/\d{2}(?:/\d{2,4})?\s+)?(?:\d{2}[:.]\d{2}\s+)?",
            r"PAG\. DEL .{0,30}?PRESSO:\s*",
            r"ADDEBITO (?:SDD|DIRETTO)(?: CORE)?\s+",
            r"BETAALPAS\s+",
            r"BEA,?\s+(?:(?:BETAALPAS|APPLE PAY|GOOGLE PAY)\s+)?",
            r"SEPA INCASSO(?: ALGEMEEN DOORLOPEND)?\s+"
            r"(?:INCASSANT: \S+\s+)?(?:NAAM: )?",
            r"BANCONTACT\s+",
            r"(?:VISA/)?DANKORT(?:-KOB)?\s+",
            r"VISA (?:DEBIT|KOB)\s+",
            r"VISA VARE\s+(?:\d{2}\.\d{2}\s+)?",
            r"KORTKOB\s+",
            r"KORTKJOP\s+(?:\d{2}\.\d{2}\s+)?",
            r"KORTKOP\s+(?:\d{6}\s+)?",
            r"VAREKJOP\s+",
            r"VDP-",
            r"BETALINGSSERVICE\s+",
            r"AUTOGIRO\s+",
            r"AVTALEGIRO\s+",
            r"E-LASKU\s+",
            r"ZAKUP(?: PRZY UZYCIU KARTY| KARTA)?\s+",
            r"PLATNOSC KARTA\s+(?:\d{2}\.\d{2}\.\d{4}\s+)?",
            r"TRANSAKCJA KARTA(?: \w+)?,\s*",
            r"POLECENIE ZAPLATY\s+",
            r"NAKUP KARTOU\s+",
            r"PLATBA KARTOU\s+",
            r"INKASO\s+",
            r"COMPRA \d{4}\s+",
            r"COMPRAS? (?:C\.?DEB|EM|CARTAO)?\s*",
            r"DEBITO DIRETO\s+",
            r"CARD TRANSACTION OF [\d.,]+ [A-Z]{3} ISSUED BY\s+",
            r"(?:CARD )?PURCHASE\s+(?:AT )?",
            r"CARD PAYMENT(?: TO)?\s+",
            r"DIRECT DEBIT(?: TO)?\s+",
            r"(?:TRANSFER|PAYMENT) (?:TO|FROM)\s+",
            r"DD\s+",
            r"D/D\s+",
            r"POS\s+\d{3,4}\s+K\d+\s+\d{2}\.\d{2}\.?\s+\d{2}[:.]\d{2}\s+(?:O\s+)?",
            r"POS\d{2}[A-Z]{3}\s+",
            r"POS\s+",
        )
    )
    + ")"
)

_TAIL = re.compile(
    r",?\s*\bTARJ(?:ETA)?\b[\s.:*]*[\d*]*.*$"
    r"|,?\s*\bCONCEPTO\b.*$"
    r"|,?\s*N[O°]?\s*\.?\s*RECIBO\b.*$"
    r"|,?\s*REF\.?\s*MANDATO\b.*$"
    r"|,?\s*COMISION\s+\d.*$"
    r"|,\s*ADEUDO\b.*$"
    r"|\s+(?:PASVOLGNR|TRANSACTIE|KENMERK|MACHTIGING|OMSCHRIJVING|IBAN|MANDAT|ICS|RUM"
    r"|CREDITOR ID|END[- ]TO[- ]END|EREF|MREF|CRED|NOTA(?:NR)?|CARTA|KARTA|KARTE)\b.*$"
    r"|\s+KARTENZAHLUNG$|\s+DATO \d.*$|,\s*PAS\d+.*$"
    r"|//.*$|\\.*$"
)

_GATEWAY = re.compile(
    r"^(?:PAYPAL\s*[_*]+|PAYPAL\s+(?!EUROPE\b|\()|SUMUP\s*\*+|SUMUP\s"
    r"|(?:I?ZETTLE|IZ)\s*[_*]+|I?ZETTLE\s|SQUARE\s*\*+"
    r"|(?:KLARNA|STRIPE|MOLLIE|ADYEN|VIPPS)\s*[*:]+|FLATPAY\s*[*:]*"
    r"|(?:PP|SQ|SP|CCV|NYX|TST|BUT)\s*\*+"
    r"|(?:MOBILEPAY\s*[*:]*\s*){1,2})\s*"
)
_GATEWAY_WORDS: frozenset[str] = frozenset(
    "ADYEN CIE EUROPE FLATPAY IZETTLE KLARNA MOBILEPAY MOLLIE PAYPAL SQUARE STRIPE"
    " SUMUP VIPPS ZETTLE".split()
)
_VAGUE_KEYS: frozenset[str] = frozenset(
    {"CAMPANA", "CAMPANA CONTRATO", "SAN JUAN", "SERVICIOS"}
)

_KINDS_OF_SHOP: frozenset[str] = frozenset(
    "ALIMENTACION ASADOR AUTOESCUELA BAGERI BAKERY BAKKERIJ BAR BARBER BARBERIA"
    " BAZAR BISTRO BODEGA BOULANGERIE BRASSERIE CAFE CAFETERIA CARNICERIA CERVECERIA"
    " CHURRERIA CINE CLINICA COIFFEUR DENTAL DENTISTA DROGUERIA ESTANCO FARMACIA"
    " FERRETERIA FLORISTERIA FRISEUR FRISOR FRUTERIA GASOLINERA GIMNASIO GRILL GYM"
    " HELADERIA HOSTAL HOTEL IMBISS JOYERIA KEBAB KIOSCO KIOSK KIOSKO KIOSQUE LIBRERIA"
    " LOTERIA MARKET MERCADO MERCERIA MESON MINIMARKET MUSEO OPTICA PANADERIA PAPELERIA"
    " PARKING PASTELERIA PELUQUERIA PESCADERIA PHARMACIE PHARMACY PIZZA PIZZABAR"
    " PIZZERIA APOTEK APOTHEEK APOTHEKE RESTAURANT RESTAURANTE RISTORANTE SALON SHOP"
    " STORE SUPERMARKET SUPERMARKT SUPERMERCADO SUSHI TABAC TABACOS TABERNA TALLER TAXI"
    " TEATRO TIENDA TRATTORIA VETERINARIA VETERINARIO ZAPATERIA".split()
)

_LEGAL_FORM = re.compile(
    r"\b(?:S\.?\s?A\.?\s?R\.?\s?L|S\.?\s?A\.?\s?U|S\.?\s?L\.?\s?U|S\.?\s?C\.?\s?A"
    r"|S\.?\s?A\.?\s?S|S\.?\s?P\.?\s?A|S\.?\s?R\.?\s?L|S\.\s?A|S\.\s?L|SA|SL"
    r"|GMBH|MBH|AG|KG|OHG|UG|A/S|APS|I/S|B\.?V|N\.?V|LTD|LIMITED|PLC|INC|LLC|OYJ?"
    r"|AB|ASA|SP\.?\s?Z\.?\s?O\.?\s?O|LDA|ET CIE|COOP"
    r"|SOCIEDAD (?:ANONIMA|LIMITADA))\b\.?"
)
_NOISE = re.compile(
    r"\b[A-Z]{2}\d{2}(?:\s?[A-Z0-9]{4}){3,8}\b"
    r"|\b\d{4}\s*[*X]{2,}\s*\d{0,4}\b|\*+\s*\d{3,4}\b"
    r"|\b\d{1,2}[/.-]\d{1,2}[/.-]\d{2,4}\b|\b\d{1,2}[:.]\d{2}\b"
    r"|\bWWW\.|\bHTTPS?:"
)
_DOMAIN = re.compile(
    r"\b([A-Z0-9-]{2,})\.(?:COM|NET|ORG|ES|DK|DE|FR|IT|NL|BE|SE|NO|FI|PL|PT|EU|IO|CO|UK"
    r"|AT|CH|IE|CZ|GR|APP|AI|SHOP|TV|ME)\b(?:\.UK)?"
)
_PUNCTUATION = re.compile(r"[*_,;:()\[\]|¦\"/#+]+|\.(?=\s|$)|(?<=\s)-(?=\s)")

_WORD = re.compile(r"[^\W\d_]+(?:'[^\W\d_]+)?|\d+[^\W\d_]+|\d+")
_EMPTY_WORDS: frozenset[str] = frozenset(
    "THE DE LA EL LOS LAS DEL AL EN Y I DER DIE DAS UND LE LES DU DES ET IL LO GLI E DI"
    " DA OG AF I/S AND OF AT VAN HET EEN AS TO FROM".split()
)


def _fold(text: str) -> str:
    """Uppercase and without accents. Keeps other alphabets, like the Greek one."""
    split = unicodedata.normalize("NFKD", text.translate(_LETTERS))
    return "".join(c for c in split if not unicodedata.combining(c)).upper().strip()


def _kind_of_movement(
    description: str, bank_code: str | None = None, mcc: str | None = None
) -> str:
    """What kind of movement it is: by the code of the bank, or else by its words."""
    text = _fold(description)
    code = (bank_code or "").upper()
    is_shop = bool(mcc) and mcc not in _MONEY_SENDING_MCC
    if _WALLET.search(text) and not is_shop:
        return "person"
    if code:
        for pattern, tx_type in _TYPE_BY_CODE:
            if pattern.search(code):
                return tx_type
    if is_shop:
        return "card"
    for pattern, tx_type in _TYPE_BY_SENTENCE:
        if pattern.search(text):
            return tx_type
    return "other"


def _find_name(text: str) -> str:
    """The part of the text with the name, still with its numbers."""
    folded = _fold(text)
    name = _PREFIX.sub("", folded, count=1)
    has_prefix = name != folded
    name = _TAIL.sub("", name).strip()
    if has_prefix:
        name = name.partition(",")[0]  # After the comma goes the city
    return name


def _clean(name: str) -> str:
    name = _GATEWAY.sub("", name) or name
    name = _NOISE.sub(" ", _DOMAIN.sub(r"\1", name))
    without_form = _LEGAL_FORM.sub(" ", name)
    if re.search(r"\w{2}", without_form):
        name = without_form
    name = re.sub(r"\s+", " ", _PUNCTUATION.sub(" ", name)).strip(" .-'&")
    return _drop_codes(name)[:100].strip()


def _drop_codes(name: str) -> str:
    """Without shop numbers or references: "LIDL246KBH 0012" is "LIDL KBH"."""
    first, *others = name.split() or [""]
    if re.fullmatch(r"\d{4,}", first) and others:
        first, *others = others
    elif re.fullmatch(r"\d{5,}", first):
        return ""
    first = re.sub(r"^0+\d*-", "", first)
    first = re.sub(r"^([A-Z]{3,})\d{2,}(?:[A-Z]\d+)?(?=[A-Z]|$)", r"\1 ", first).strip()
    kept = [
        word
        for word in others
        if not re.fullmatch(r"\d{5,}|0\d+", word)
        and not (
            len(word) >= 6
            and len(re.findall(r"\d", word)) >= 2
            and re.search(r"[A-Z]", word)
        )
    ]
    return " ".join([first, *kept]).strip()


def _words_of(name: str) -> list[str]:
    """The words of a clean name that mean something, without repeating them."""
    words = _WORD.findall(name)
    useful = [
        word
        for word in words
        if word not in _EMPTY_WORDS and not word.isdigit() and len(word) > 1
    ]
    return list(dict.fromkeys(useful))


def _key_of(name: str) -> str:
    """What identifies a clean name: all its words that mean something.

    It has no shop numbers, so that a merchant keeps its key in another branch.
    """
    words = _words_of(name)
    if not words:
        words = [word for word in _WORD.findall(name) if len(word) > 1]
    return " ".join(words)[:100].strip()


def _is_specific(key: str) -> bool:
    """Whether a merchant key always means the same merchant.

    "FARMACIA" does not: every town has another one.
    """
    words = key.split()
    return (
        key not in _VAGUE_KEYS
        and any(len(word) > 2 for word in words)
        and not _GATEWAY_WORDS.issuperset(words)
        and not _KINDS_OF_SHOP.issuperset(words)
    )


def _merchant_of(movement: sa.RowMapping) -> str:
    """The key of a movement, or "" if nothing identifies who was paid."""
    description = movement["description"] or ""
    kind = _kind_of_movement(
        description,
        movement["bank_transaction_code"],
        movement["merchant_category_code"],
    )
    is_income = movement["is_income"]
    text = description
    if not (kind == "cash" or (is_income and kind in ("card", "refund"))):
        side = "debtor_name" if is_income else "creditor_name"
        text = movement[side] or description
    return _specific(text)


def _specific(text: str) -> str:
    key = _key_of(_clean(_find_name(text)))
    return key if _is_specific(key) else ""


# ── How the previous version read it ─────────────────────────────────────────

_OLD_PREFIXES: list[str] = [
    r"^ANULACION\s+PAGO\s+MOVIL\s+EN\s+",
    r"^PAGO\s+MOVIL\s+EN\s+",
    r"^COMPRA\s+INTERNET\s+EN\s+",
    r"^COMPRA\s+BIZUM\s+",
    r"^COMPRA\s+EN\s+",
    r"^COMPRA\s+(?:CON\s+)?TARJ(?:ETA)?\.?\s*",
    r"^COMPRA\s+",
    r"^BIZUM\s+A\s+FAVOR\s+DE\s+",
    r"^BIZUM\s+DE\s+",
    r"^BIZUM\s+",
    r"^TRANSFERENCIA\s+INMEDIATA\s+DE\s+",
    r"^TRANSFERENCIA\s+(?:DE|A|EMITIDA|RECIBIDA)\s+",
    r"^TRANSFERENCIA\s+",
    r"^RECIBO\s+(?:DOMICILIADO\s+)?",
    r"^ADEUDO\s+(?:DIRECTO\s+)?(?:SEPA\s+)?",
    r"^RETIRADA\s+DE\s+EFECTIVO\s+(?:EN\s+)?(?:CAJERO\s+(?:AUTOMATICO\s+)?)?",
    r"^LIQUIDACION\s+(?:POR\s+)?(?:BONIFICACION\s+)?",
    r"^PAGO\s+(?:EN\s+)?COMERCIO\s+",
    r"^PAGO\s+(?:CON\s+)?TARJ(?:ETA)?\s+",
]


_OLD_TAILS: list[str] = [
    r",\s*TARJ(?:ETA)?[\s.,:*].*$",
    r",\s*TARJ\.?\s*$",
    r",\s*[\w\s]{2,30}(?:\s+ES|ES)\s*,.*$",
    r",\s*[\w\s]{2,30}(?:\s+ES|ES)\s*$",
    r",?\s*COMISION\s+[\d.,]+.*$",
    r",?\s*N[O\s]?\s*RECIBO\s+\S+.*$",
    r",?\s*CONCEPTO[:\s].*$",
    r",\s+[A-Z][A-Z\s]{2,}\s*$",
    r"\s*-?CRDT-?[\d.].*$",
]


_OLD_NOISE: list[str] = [
    r"\b\d{4}\s*\*{4,}\s*\d{4}\b",
    r"\b\d{2}[/-]\d{2}[/-]\d{2,4}\b",
    r"\b\d{2}\.\d{2}\.\d{2,4}\b",
    r"\bREF[\s.:]*\w+\b",
    r"\bN[OÃ]?\s*\d+\b",
    r"\b[A-Z]{2}\d{2}\s?\d{4}\s?\d{4}\s?\d{4}\s?\d{4}\s?\d{4}\b",
    r"\bES\d{18,22}\b",
    r"\bCOM\.\s*\d+[.,]\d+\b",
    r"\b\d{6,}\b",
    r"\bOFICINA\s+\d+\b",
    r"\bSUCURSAL\s+\d+\b",
    r"\bS\.?A\.?R\.?L\.?\b",
    r"\bET\s+CIE\b",
    r"\bS\.A\.U?\.?",
    r"\bS\.L\.U?\.?",
    r"\bS\.C\.?A?\.?\b",
    r"\bCOOP\.?",
]


_OLD_SUFFIXES: list[str] = [
    r"\s+S\.?A\.?R\.?L\.?$",
    r"\s+S\.?A\.?U?\.?$",
    r"\s+S\.?L\.?U?\.?$",
    r"\s+S\.?C\.?$",
    r"\s+SOCIEDAD\s+\w+$",
    r"\s+COOP\.?$",
    r"\s+ET\s+CIE\.?$",
]

_OLD_SKIPPED: frozenset[str] = frozenset(
    {"EN", "DE", "LA", "EL", "LOS", "LAS", "DEL", "AL", "UN", "UNA", "A", "Y", "O"}
)


def _old_merchant_of(movement: sa.RowMapping) -> str:
    """The key that the previous version gives to a movement."""
    parts = (
        "description",
        "creditor_name",
        "debtor_name",
        "bank_transaction_code",
        "merchant_category_code",
    )
    return _old_name_of(
        " ".join(movement[part].strip() for part in parts if movement[part])
    )


def _with_lost_letters(words: Iterable[str]) -> re.Pattern[str]:
    """To find any of them as the previous version had it.

    It lost letters like Ø, Æ or ß, and it did not take apart LUZZO246 nor LUZZO&CO.
    """
    found = "|".join(
        re.sub(
            "AE|OE|SS|TH|[OLDIH']",
            lambda lost: "".join(f"{letter}?" for letter in lost[0]),
            re.escape(word),
        )
        for word in words
    )
    return re.compile(rf"(?:.*[^A-Z])?(?=[A-Z\d]{{3}})(?:{found})(?:[^A-Z].*)?")


# What the bank or the gateway say before the name. Two of them are shops too.
_IS_WORD_BEFORE = _with_lost_letters(
    set(re.findall(r"[A-Z]{3,}", _PREFIX.pattern + _GATEWAY.pattern))
    - {"APPLE", "GOOGLE"}
)


def _could_be_called(merchant: str, old_name: str) -> bool:
    """Whether the previous version could give that name to one of its movements.

    It took the first two words of the text: they can be from the bank, or only one of
    them from the merchant. It also says yes to some that only look like it.
    """
    words = [word for word in old_name.split() if not word.isdigit()]
    first = _old_name_of(merchant).partition(" ")[0]
    is_first = _with_lost_letters([first])
    return all(_IS_WORD_BEFORE.fullmatch(word) for word in words) or (
        first != "" and any(is_first.fullmatch(word) for word in words)
    )


def _old_name_of(text: str) -> str:
    text = _ascii(text)
    for pattern in _OLD_PREFIXES:
        without = re.sub(pattern, "", text, count=1)
        if without != text:
            text = without.strip()
            break
    for pattern in _OLD_TAILS:
        text = re.sub(pattern, "", text).strip()
    for pattern in _OLD_NOISE + _OLD_SUFFIXES:
        text = re.sub(pattern, "", text)
    text = re.sub(r"[*/#\-_.,;:()\[\]]+", " ", text)
    words = [
        word for word in text.split() if len(word) > 2 and word not in _OLD_SKIPPED
    ]
    return " ".join(words[:2])


def _ascii(text: str) -> str:
    split = unicodedata.normalize("NFKD", text)
    return split.encode("ASCII", "ignore").decode("ASCII").upper().strip()
