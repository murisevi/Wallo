"""Reads IBKR Activity Flex statements into Wallo's own types.

This is the only module that imports ibflex. The rest of the domain depends on the
``Parsed*`` types, so another broker would only need another reader.
"""

import logging
import warnings
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Literal
from xml.etree import ElementTree

from ibflex import Types
from ibflex.parser import FlexParserError, parse_element

from app.investments.exceptions import FlexParseError, FlexQueryIncompleteError

logger = logging.getLogger(__name__)

CashKind = Literal[
    "deposit_withdrawal",
    "dividend",
    "payment_in_lieu",
    "withholding_tax",
    "interest_paid",
    "interest_received",
    "fee",
    "asset_transfer",
    "other",
]


@dataclass(frozen=True, slots=True)
class ParsedAccount:
    external_account_id: str
    alias: str | None
    account_type: str | None
    base_currency: str
    date_opened: date | None


@dataclass(frozen=True, slots=True)
class ParsedNav:
    report_date: date
    total: Decimal
    cash: Decimal
    stocks: Decimal
    funds: Decimal
    bonds: Decimal
    options: Decimal
    crypto: Decimal
    accruals: Decimal
    other: Decimal


@dataclass(frozen=True, slots=True)
class ParsedPosition:
    report_date: date
    conid: str
    symbol: str
    description: str
    asset_class: str
    sub_category: str | None
    isin: str | None
    currency: str
    issuer_country: str | None
    listing_exchange: str | None
    quantity: Decimal
    multiplier: Decimal
    mark_price: Decimal
    position_value: Decimal
    cost_basis: Decimal
    unrealized_pnl: Decimal
    fx_rate_to_base: Decimal


@dataclass(frozen=True, slots=True)
class ParsedTrade:
    external_id: str | None
    report_date: date
    traded_at: datetime | None
    conid: str
    symbol: str
    description: str
    asset_class: str
    side: Literal["BUY", "SELL"]
    quantity: Decimal
    price: Decimal
    currency: str
    proceeds: Decimal
    commission: Decimal
    commission_currency: str
    taxes: Decimal
    realized_pnl: Decimal
    fx_rate_to_base: Decimal


@dataclass(frozen=True, slots=True)
class ParsedCashMovement:
    external_id: str | None
    report_date: date
    kind: CashKind
    amount: Decimal
    currency: str
    fx_rate_to_base: Decimal
    conid: str | None
    symbol: str | None
    description: str | None
    issuer_country: str | None


@dataclass(frozen=True, slots=True)
class ParsedDividendAccrual:
    conid: str
    symbol: str
    description: str
    ex_date: date | None
    pay_date: date | None
    quantity: Decimal
    gross_amount: Decimal
    tax: Decimal
    net_amount: Decimal
    currency: str
    fx_rate_to_base: Decimal


@dataclass(frozen=True, slots=True)
class ParsedFxRate:
    rate_date: date
    currency: str
    base_currency: str
    rate: Decimal


@dataclass(frozen=True, slots=True)
class ParsedStatement:
    account: ParsedAccount
    from_date: date
    to_date: date
    navs: tuple[ParsedNav, ...]
    positions: tuple[ParsedPosition, ...]
    trades: tuple[ParsedTrade, ...]
    cash_movements: tuple[ParsedCashMovement, ...]
    accruals: tuple[ParsedDividendAccrual, ...]
    fx_rates: tuple[ParsedFxRate, ...]
    # Percentage as IBKR sends it: 1.9 means 1.9 %.
    reported_twr: Decimal | None
    # Sections the query does not include, by their name in Client Portal.
    empty_sections: tuple[str, ...]


_ACCOUNT = "Account Information"
_NAV = "Net Asset Value (NAV) Summary in Base"
_POSITIONS = "Open Positions"
_TRADES = "Trades"
_CASH = "Cash Transactions"
_TRANSFERS = "Transfers"
_ACCRUALS = "Open Dividend Accruals"
_RATES = "Currency Conversion Rates"

# XML tag of each optional section → its name in Client Portal.
_OPTIONAL_SECTIONS = {
    "ChangeInNAV": "Change in NAV",
    "OpenPositions": _POSITIONS,
    "Trades": _TRADES,
    "OpenDividendAccruals": _ACCRUALS,
    "ConversionRates": _RATES,
}

# Fields without which a row cannot be used → their names in Client Portal.
_FX_FIELD = {"fxRateToBase": "FX Rate to Base"}
_NAV_FIELDS = {"reportDate": "Report Date", "total": "Total"}
_POSITION_FIELDS = {
    **_FX_FIELD,
    "currency": "Currency",
    "conid": "Conid",
    "reportDate": "Report Date",
    "position": "Quantity",
    "markPrice": "Mark Price",
    "positionValue": "Position Value",
    "costBasisMoney": "Cost Basis Money",
    "fifoPnlUnrealized": "FIFO Unrealized PNL",
}
_TRADE_FIELDS = {
    **_FX_FIELD,
    "currency": "Currency",
    "conid": "Conid",
    "reportDate": "Report Date",
    "buySell": "Buy/Sell",
    "quantity": "Quantity",
    "tradePrice": "Trade Price",
    "proceeds": "Proceeds",
    "ibCommission": "IB Commission",
    "fifoPnlRealized": "Realized PNL",
}
_CASH_FIELDS = {
    **_FX_FIELD,
    "currency": "Currency",
    "reportDate": "Report Date",
    "amount": "Amount",
    "type": "Type",
}
_TRANSFER_FIELDS = {
    "reportDate": "Report Date",
    "positionAmountInBase": "Position Amount in Base",
}
_ACCRUAL_FIELDS = {
    **_FX_FIELD,
    "currency": "Currency",
    "conid": "Conid",
    "grossAmount": "Gross Amount",
    "netAmount": "Net Amount",
}
_RATE_FIELDS = {
    "reportDate": "Report Date",
    "fromCurrency": "From Currency",
    "toCurrency": "To Currency",
    "rate": "Rate",
}

_CASH_KINDS: dict[str, CashKind] = {
    "Deposits & Withdrawals": "deposit_withdrawal",
    "Deposits/Withdrawals": "deposit_withdrawal",
    "Dividends": "dividend",
    "Payment In Lieu Of Dividends": "payment_in_lieu",
    "Withholding Tax": "withholding_tax",
    "Broker Interest Paid": "interest_paid",
    "Bond Interest Paid": "interest_paid",
    "Broker Interest Received": "interest_received",
    "Bond Interest Received": "interest_received",
    "Other Fees": "fee",
    "Advisor Fees": "fee",
    "Commission Adjustments": "fee",
}

_ZERO = Decimal(0)


def parse_statement(content: bytes) -> list[ParsedStatement]:
    """Read a Flex report. Returns one statement per account.

    Raises FlexParseError if it cannot be read, and FlexQueryIncompleteError if
    the user's query lacks something Wallo needs.
    """
    tags_by_statement, statements = _read_xml(content)
    return [
        _parse_one(statement, tags)
        for statement, tags in zip(statements, tags_by_statement, strict=True)
    ]


def _read_xml(content: bytes) -> tuple[list[set[str]], tuple[Any, ...]]:
    """Return the section tags of each statement, and what ibflex reads in them.

    ibflex reads an absent section and an empty one alike. The tags tell them apart.
    """
    try:
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            # Only source is IBKR, over TLS; ibflex uses the same reader.
            root = ElementTree.fromstring(content)  # noqa: S314
            report = parse_element(root)
    except (ElementTree.ParseError, FlexParserError, AssertionError) as exc:
        # "from None": the original message can quote the user's data.
        logger.warning("Unreadable Flex statement: %s", type(exc).__name__)
        raise FlexParseError() from None
    if caught:
        logger.info("Flex statement read with %d warnings", len(caught))
    if not isinstance(report, Types.FlexQueryResponse):
        raise FlexParseError()
    tags = [{child.tag for child in st} for st in root.iter("FlexStatement")]
    return tags, report.FlexStatements


def _parse_one(st: Any, tags: set[str]) -> ParsedStatement:
    missing: list[str] = []

    account = st.AccountInformation
    if account is None:
        missing.append(_ACCOUNT)
    elif not account.currency:
        missing.append(f"{_ACCOUNT}: Currency")
    if "EquitySummaryInBase" not in tags:
        missing.append(_NAV)
    # Both sections feed net contributions. An empty tag confirms zero flows,
    # whereas a missing tag makes the period's returns impossible to verify.
    if "CashTransactions" not in tags:
        missing.append(_CASH)
    if "Transfers" not in tags:
        missing.append(_TRANSFERS)

    navs = st.EquitySummaryInBase
    positions = _at_level(
        st.OpenPositions, "SUMMARY", f"{_POSITIONS}: Summary", missing
    )
    trades = _at_level(
        st.Trades, "EXECUTION", f"{_TRADES}: Executions", missing, only=Types.Trade
    )
    movements = _at_level(st.CashTransactions, "DETAIL", f"{_CASH}: Detail", missing)
    transfers = st.Transfers
    accruals = st.OpenDividendAccruals
    rates = st.ConversionRates

    for section, rows, required in (
        (_NAV, navs, _NAV_FIELDS),
        (_POSITIONS, positions, _POSITION_FIELDS),
        (_TRADES, trades, _TRADE_FIELDS),
        (_CASH, movements, _CASH_FIELDS),
        (_TRANSFERS, transfers, _TRANSFER_FIELDS),
        (_ACCRUALS, accruals, _ACCRUAL_FIELDS),
        (_RATES, rates, _RATE_FIELDS),
    ):
        missing.extend(_missing_fields(section, rows, required))
    if missing:
        raise FlexQueryIncompleteError(tuple(missing))

    # Without Level of Detail, a lot can look identical to the summary.
    # Validate the account's position keys before any window is replaced.
    if len({(row.reportDate, row.conid) for row in positions}) != len(positions):
        raise FlexQueryIncompleteError(
            (f"{_POSITIONS}: Level of Detail (selecciona solo Summary, sin Lot)",)
        )

    base_currency: str = account.currency
    return ParsedStatement(
        account=ParsedAccount(
            external_account_id=st.accountId,
            alias=account.acctAlias,
            account_type=account.accountType,
            base_currency=base_currency,
            date_opened=account.dateOpened,
        ),
        from_date=st.fromDate,
        to_date=st.toDate,
        navs=tuple(_nav(row) for row in navs),
        positions=tuple(_position(row) for row in positions),
        trades=tuple(_trade(row) for row in trades),
        cash_movements=(
            *(_cash_movement(row) for row in movements),
            *(_asset_transfer(row, base_currency) for row in transfers),
        ),
        accruals=tuple(_accrual(row) for row in accruals),
        fx_rates=tuple(
            ParsedFxRate(row.reportDate, row.fromCurrency, row.toCurrency, row.rate)
            for row in rates
        ),
        reported_twr=st.ChangeInNAV.twr if st.ChangeInNAV else None,
        empty_sections=tuple(
            name for tag, name in _OPTIONAL_SECTIONS.items() if tag not in tags
        ),
    )


def _at_level(
    rows: Iterable[Any],
    level: str,
    label: str,
    missing: list[str],
    only: type[Any] = object,
) -> list[Any]:
    """Keep one level of detail, so nothing counts twice.

    A query can also include lots, orders and subtotals of the same rows. If it
    includes only those, the level Wallo needs is added to ``missing``.
    """
    rows = list(rows)
    kept = [
        row
        for row in rows
        if isinstance(row, only) and (row.levelOfDetail or level).upper() == level
    ]
    if rows and not kept:
        missing.append(label)
    return kept


def _missing_fields(
    section: str, rows: Iterable[Any], required: Mapping[str, str]
) -> list[str]:
    rows = list(rows)
    return [
        f"{section}: {label}"
        for field, label in required.items()
        if any(getattr(row, field) is None for row in rows)
    ]


def _text(value: Any) -> str:
    """ibflex returns an enum for known values and a plain string for new ones."""
    return str(getattr(value, "value", value) or "")


def _nav(row: Any) -> ParsedNav:
    components = {
        "cash": row.cash or _ZERO,
        "stocks": row.stock or _ZERO,
        "funds": row.funds or _ZERO,
        "bonds": row.bonds or _ZERO,
        "options": row.options or _ZERO,
        "crypto": row.crypto or _ZERO,
        "accruals": (row.dividendAccruals or _ZERO) + (row.interestAccruals or _ZERO),
    }
    return ParsedNav(
        report_date=row.reportDate,
        total=row.total,
        # Whatever has no column of its own, so the breakdown always adds up.
        other=row.total - sum(components.values(), _ZERO),
        **components,
    )


def _position(row: Any) -> ParsedPosition:
    symbol = row.symbol or row.conid
    return ParsedPosition(
        report_date=row.reportDate,
        conid=row.conid,
        symbol=symbol,
        description=row.description or symbol,
        asset_class=_text(row.assetCategory),
        sub_category=row.subCategory,
        isin=row.isin,
        currency=row.currency,
        issuer_country=row.issuerCountryCode,
        listing_exchange=row.listingExchange,
        quantity=row.position,
        multiplier=row.multiplier or Decimal(1),
        mark_price=row.markPrice,
        position_value=row.positionValue,
        cost_basis=row.costBasisMoney,
        unrealized_pnl=row.fifoPnlUnrealized,
        fx_rate_to_base=row.fxRateToBase,
    )


def _trade(row: Any) -> ParsedTrade:
    symbol = row.symbol or row.conid
    return ParsedTrade(
        external_id=row.transactionID,
        report_date=row.reportDate,
        traded_at=row.dateTime,
        conid=row.conid,
        symbol=symbol,
        description=row.description or symbol,
        asset_class=_text(row.assetCategory),
        # A cancellation, "BUY (Ca.)", keeps its side and has the opposite signs.
        side="SELL" if "SELL" in _text(row.buySell) else "BUY",
        quantity=row.quantity,
        price=row.tradePrice,
        currency=row.currency,
        proceeds=row.proceeds,
        commission=row.ibCommission,
        commission_currency=row.ibCommissionCurrency or row.currency,
        taxes=row.taxes or _ZERO,
        realized_pnl=row.fifoPnlRealized,
        fx_rate_to_base=row.fxRateToBase,
    )


def _cash_movement(row: Any) -> ParsedCashMovement:
    return ParsedCashMovement(
        external_id=row.transactionID,
        report_date=row.reportDate,
        kind=_CASH_KINDS.get(_text(row.type), "other"),
        amount=row.amount,
        currency=row.currency,
        fx_rate_to_base=row.fxRateToBase,
        conid=row.conid,
        symbol=row.symbol,
        description=row.description,
        issuer_country=row.issuerCountryCode,
    )


def _asset_transfer(row: Any, base_currency: str) -> ParsedCashMovement:
    """Securities moved in or out: they change the value without being a gain."""
    amount = row.positionAmountInBase
    direction = _text(row.direction)
    if direction in ("IN", "OUT"):
        amount = abs(amount) if direction == "IN" else -abs(amount)
    return ParsedCashMovement(
        external_id=row.transactionID,
        report_date=row.reportDate,
        kind="asset_transfer",
        amount=amount,
        currency=base_currency,
        fx_rate_to_base=Decimal(1),
        conid=row.conid,
        symbol=row.symbol,
        description=row.description,
        issuer_country=row.issuerCountryCode,
    )


def _accrual(row: Any) -> ParsedDividendAccrual:
    symbol = row.symbol or row.conid
    return ParsedDividendAccrual(
        conid=row.conid,
        symbol=symbol,
        description=row.description or symbol,
        ex_date=row.exDate,
        pay_date=row.payDate,
        quantity=row.quantity or _ZERO,
        gross_amount=row.grossAmount,
        tax=row.tax or _ZERO,
        net_amount=row.netAmount,
        currency=row.currency,
        fx_rate_to_base=row.fxRateToBase,
    )
