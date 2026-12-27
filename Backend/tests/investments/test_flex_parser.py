"""Tests for the Flex XML reader, over a small statement with awkward details."""

import re
from dataclasses import fields
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from app.investments.exceptions import FlexParseError, FlexQueryIncompleteError
from app.investments.flex_parser import (
    ParsedAccount,
    ParsedCashMovement,
    ParsedDividendAccrual,
    ParsedFxRate,
    ParsedNav,
    ParsedPosition,
    ParsedTrade,
    parse_statement,
)

FIXTURE = (Path(__file__).parent / "fixtures" / "statement.xml").read_bytes()


def _replace(old: str, new: str) -> bytes:
    """Return the fixture with a change, making sure there was something to change."""
    assert old.encode() in FIXTURE
    return FIXTURE.replace(old.encode(), new.encode())


def _without_section(tag: str) -> bytes:
    content, removed = re.subn(rf"(?s)<{tag}>.*?</{tag}>".encode(), b"", FIXTURE)
    assert removed == 1
    return content


def _with_empty_section(tag: str) -> bytes:
    content, emptied = re.subn(
        rf"(?s)<{tag}>.*?</{tag}>".encode(), f"<{tag} />".encode(), FIXTURE
    )
    assert emptied == 1
    return content


def test_reads_every_section() -> None:
    [st] = parse_statement(FIXTURE)

    assert st.account == ParsedAccount(
        external_account_id="U0000001",
        alias="Principal",
        account_type="Individual",
        base_currency="EUR",
        date_opened=date(2024, 1, 10),
    )
    assert (st.from_date, st.to_date) == (date(2026, 12, 1), date(2026, 12, 3))
    assert [n.total for n in st.navs] == [Decimal(1000), Decimal(1110), Decimal(1120)]
    assert st.reported_twr == Decimal("1.9")
    assert st.fx_rates[0] == ParsedFxRate(
        date(2026, 12, 1), "USD", "EUR", Decimal("0.92")
    )
    assert len(st.fx_rates) == 3
    assert st.positions[0] == ParsedPosition(
        report_date=date(2026, 12, 3),
        conid="265598",
        symbol="AAPL",
        description="APPLE INC",
        asset_class="STK",
        sub_category="COMMON",
        isin="US0378331005",
        currency="USD",
        issuer_country="US",
        listing_exchange="NASDAQ",
        quantity=Decimal("2.5"),
        multiplier=Decimal(1),
        mark_price=Decimal(300),
        position_value=Decimal(750),
        cost_basis=Decimal("700.35"),
        unrealized_pnl=Decimal("49.65"),
        fx_rate_to_base=Decimal("0.92"),
    )
    assert st.trades[0] == ParsedTrade(
        external_id="9000000001",
        report_date=date(2026, 12, 2),
        traded_at=datetime(2026, 12, 2, 10, 30),
        conid="265598",
        symbol="AAPL",
        description="APPLE INC",
        asset_class="STK",
        side="BUY",
        quantity=Decimal(1),
        price=Decimal("299.1"),
        currency="USD",
        proceeds=Decimal("-299.1"),
        commission=Decimal("-0.35"),
        commission_currency="USD",
        taxes=Decimal(0),
        realized_pnl=Decimal(0),
        fx_rate_to_base=Decimal("0.92"),
    )
    assert st.accruals == (
        ParsedDividendAccrual(
            conid="265598",
            symbol="AAPL",
            description="APPLE INC",
            ex_date=date(2026, 12, 2),
            pay_date=date(2026, 12, 15),
            quantity=Decimal("2.5"),
            gross_amount=Decimal("0.68"),
            tax=Decimal("0.1"),
            net_amount=Decimal("0.58"),
            currency="USD",
            fx_rate_to_base=Decimal("0.92"),
        ),
    )
    assert st.empty_sections == ()


def test_reads_cash_movements() -> None:
    [st] = parse_statement(FIXTURE)

    assert [(m.kind, m.amount, m.currency) for m in st.cash_movements] == [
        ("deposit_withdrawal", Decimal(100), "EUR"),
        ("dividend", Decimal("0.68"), "USD"),
        ("withholding_tax", Decimal("-0.1"), "USD"),
        ("other", Decimal("1234.5"), "EUR"),
        ("asset_transfer", Decimal(50), "EUR"),
    ]
    dividend = st.cash_movements[1]
    assert (dividend.symbol, dividend.issuer_country) == ("AAPL", "US")
    assert dividend.fx_rate_to_base == Decimal("0.92")


@pytest.mark.parametrize(
    ("ibkr_type", "kind"),
    [
        ("Deposits &amp; Withdrawals", "deposit_withdrawal"),
        ("Deposits/Withdrawals", "deposit_withdrawal"),
        ("Dividends", "dividend"),
        ("Payment In Lieu Of Dividends", "payment_in_lieu"),
        ("Withholding Tax", "withholding_tax"),
        ("Broker Interest Paid", "interest_paid"),
        ("Bond Interest Paid", "interest_paid"),
        ("Broker Interest Received", "interest_received"),
        ("Bond Interest Received", "interest_received"),
        ("Other Fees", "fee"),
        ("Advisor Fees", "fee"),
        ("Commission Adjustments", "fee"),
    ],
)
def test_cash_types_are_classified(ibkr_type: str, kind: str) -> None:
    [st] = parse_statement(_replace("Brand New Type", ibkr_type))

    assert st.cash_movements[3].kind == kind


def test_each_position_and_trade_counts_once() -> None:
    [st] = parse_statement(FIXTURE)

    assert len(st.positions) == 1
    assert st.positions[0].quantity == Decimal("2.5")
    assert len(st.trades) == 1


def test_rows_without_level_of_detail_are_kept() -> None:
    content = _replace('levelOfDetail="SUMMARY"', "").replace(
        b'levelOfDetail="EXECUTION"', b""
    )
    [st] = parse_statement(content)

    assert len(st.positions) == 1
    assert len(st.trades) == 1


@pytest.mark.parametrize("summary", [b"", b'levelOfDetail="SUMMARY"'])
def test_ambiguous_position_is_a_safe_query_error(summary: bytes) -> None:
    content = _replace('levelOfDetail="LOT"', "").replace(
        b'levelOfDetail="SUMMARY"', summary
    )
    with pytest.raises(FlexQueryIncompleteError) as exc:
        parse_statement(content)

    message = exc.value.user_message
    assert "Open Positions: Level of Detail" in message
    assert "Summary" in message
    assert "U0000001" not in message and "265598" not in message


def test_positions_of_the_same_instrument_on_distinct_dates_are_valid() -> None:
    content = _replace('levelOfDetail="LOT"', "").replace(
        b'reportDate="20261203" position=', b'reportDate="20261202" position=', 1
    )
    [statement] = parse_statement(content)
    assert [p.report_date.day for p in statement.positions] == [2, 3]


def test_nav_breakdown_always_adds_up() -> None:
    # 1120 total, 300 cash and 820 stock: 20 of the stock move to a component
    # without a column of its own, and 15 to accruals.
    content = _replace(
        'cash="300" stock="820" options="0" bonds="0" funds="0" '
        'dividendAccruals="0" interestAccruals="0"',
        'cash="300" stock="785" options="0" bonds="0" funds="0" '
        'dividendAccruals="10" interestAccruals="5" commodities="20"',
    )
    [st] = parse_statement(content)

    assert st.navs[-1] == ParsedNav(
        report_date=date(2026, 12, 3),
        total=Decimal(1120),
        cash=Decimal(300),
        stocks=Decimal(785),
        funds=Decimal(0),
        bonds=Decimal(0),
        options=Decimal(0),
        crypto=Decimal(0),
        accruals=Decimal(15),
        other=Decimal(20),
    )


@pytest.mark.parametrize("reported", ["50", "-50"])
@pytest.mark.parametrize(
    ("direction", "expected"), [("IN", Decimal(50)), ("OUT", Decimal(-50))]
)
def test_asset_transfer_is_a_signed_movement(
    direction: str, expected: Decimal, reported: str
) -> None:
    content = _replace('direction="IN"', f'direction="{direction}"').replace(
        b'positionAmountInBase="50"', f'positionAmountInBase="{reported}"'.encode()
    )
    [st] = parse_statement(content)

    # Already in base currency, so its rate is 1.
    assert st.cash_movements[-1] == ParsedCashMovement(
        external_id="9000000006",
        report_date=date(2026, 12, 1),
        kind="asset_transfer",
        amount=expected,
        currency="EUR",
        fx_rate_to_base=Decimal(1),
        conid="265598",
        symbol="AAPL",
        description="APPLE INC",
        issuer_country="US",
    )


def test_unknown_cash_type_is_kept_as_other() -> None:
    [st] = parse_statement(FIXTURE)

    [other] = [m for m in st.cash_movements if m.kind == "other"]
    assert other.amount == Decimal("1234.5")


def test_personal_data_is_discarded() -> None:
    assert "name" not in {f.name for f in fields(ParsedAccount)}
    rendered = repr(parse_statement(FIXTURE))
    assert "@" not in rendered
    assert "Persona Inventada" not in rendered


@pytest.mark.parametrize(
    ("content", "missing"),
    [
        (
            _without_section("EquitySummaryInBase"),
            "Net Asset Value (NAV) Summary in Base",
        ),
        (
            re.sub(rb"<AccountInformation[^>]*/>", b"", FIXTURE),
            "Account Information",
        ),
    ],
    ids=["nav", "account"],
)
def test_missing_required_section_names_it(content: bytes, missing: str) -> None:
    with pytest.raises(FlexQueryIncompleteError) as info:
        parse_statement(content)

    assert info.value.missing == (missing,)
    assert missing in info.value.user_message


@pytest.mark.parametrize(
    ("old", "missing"),
    [
        (
            'fxRateToBase="0.92" symbol="AAPL" description="APPLE INC" '
            'conid="265598" isin',
            "Open Positions: FX Rate to Base",
        ),
        ('acctAlias="Principal" currency="EUR"', "Account Information: Currency"),
        ('ibCommission="-0.35"', "Trades: IB Commission"),
        ('amount="100"', "Cash Transactions: Amount"),
    ],
)
def test_missing_required_field_names_it(old: str, missing: str) -> None:
    kept = "conid" if "conid" in old else ""
    content = _replace(old, 'conid="265598" isin' if kept else "")

    with pytest.raises(FlexQueryIncompleteError) as info:
        parse_statement(content)

    assert info.value.missing == (missing,)


def test_everything_missing_is_reported_at_once() -> None:
    content = re.sub(rb' (fxRateToBase|total)="[^"]*"', b"", FIXTURE)

    with pytest.raises(FlexQueryIncompleteError) as info:
        parse_statement(content)

    assert info.value.missing == (
        "Net Asset Value (NAV) Summary in Base: Total",
        "Open Positions: FX Rate to Base",
        "Trades: FX Rate to Base",
        "Cash Transactions: FX Rate to Base",
        "Open Dividend Accruals: FX Rate to Base",
    )


@pytest.mark.parametrize(
    ("row", "missing"),
    [
        (rb'<OpenPosition [^>]*"SUMMARY" />', "Open Positions: Summary"),
        (rb"<Trade [^>]*/>", "Trades: Executions"),
    ],
)
def test_only_other_levels_asks_for_the_right_one(row: bytes, missing: str) -> None:
    content, removed = re.subn(row, b"", FIXTURE)
    assert removed == 1

    with pytest.raises(FlexQueryIncompleteError) as info:
        parse_statement(content)

    assert info.value.missing == (missing,)


def test_empty_optional_section_is_listed() -> None:
    [st] = parse_statement(_without_section("Trades"))

    assert st.trades == ()
    assert st.empty_sections == ("Trades",)


def test_selected_section_without_rows_is_not_listed() -> None:
    [st] = parse_statement(_with_empty_section("Trades"))

    assert st.trades == ()
    assert st.empty_sections == ()


@pytest.mark.parametrize(
    "content",
    [
        b"<html/>",
        b"<FlexQueryResponse",
        b"<FlexQueryResponse/>",
        b"",
        _replace('currency="USD"', 'currency="QQQ"'),
        _replace('total="1000"', 'total="mil"'),
    ],
    ids=["html", "cut", "bare", "empty", "unknown_currency", "bad_number"],
)
def test_unreadable_content_is_a_domain_error(content: bytes) -> None:
    with pytest.raises(FlexParseError):
        parse_statement(content)
