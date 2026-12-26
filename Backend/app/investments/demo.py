"""Synthetic Interactive Brokers account for the sandbox mode and the tests.

The account is simulated day by day from ``START``, always with the same seed, and
then cropped to the requested dates. So any two statements agree on the days they
share. Prices are invented; the names only make the demo recognisable.
"""

import math
import random
from collections import defaultdict
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import Decimal
from xml.etree import ElementTree

from app.investments.exceptions import error_for_code

START = date(2024, 1, 2)
ACCOUNT_ID = "DU0000001"
BASE_CURRENCY = "EUR"
MONTHLY_DEPOSIT = Decimal(500)

_SEED = 720
_MARKET_START = 130.0
_ZERO = Decimal(0)
_CENT = Decimal("0.01")
_FOUR_PLACES = Decimal("0.0001")
_COMMISSION = {"EUR": Decimal("-1.00"), "USD": Decimal("-0.35")}


@dataclass(frozen=True)
class _Instrument:
    conid: str
    symbol: str
    description: str
    sub_category: str
    isin: str
    currency: str
    country: str
    exchange: str
    start_price: float
    volatility: float
    dividend_yield: float = 0.0
    dividend_months: tuple[int, ...] = ()
    withholding: Decimal = _ZERO


_CORE = _Instrument(
    "900000001", "VWCE", "VANGUARD FTSE ALL-WORLD ACC", "ETF",
    "IE00BK5BQT80", "EUR", "IE", "IBIS2", 105.0, 0.002,
)  # fmt: skip
_SP500 = _Instrument(
    "900000002", "VUSA", "VANGUARD S&P 500 DIST", "ETF",
    "IE00B3XXRP09", "EUR", "IE", "AEB", 84.0, 0.003, 0.012, (3, 6, 9, 12),
)  # fmt: skip
_AAPL = _Instrument(
    "900000003", "AAPL", "APPLE INC", "COMMON",
    "US0378331005", "USD", "US", "NASDAQ", 185.0, 0.012, 0.006, (2, 5, 8, 11),
    Decimal("0.15"),
)  # fmt: skip
_MSFT = _Instrument(
    "900000004", "MSFT", "MICROSOFT CORP", "COMMON",
    "US5949181045", "USD", "US", "NASDAQ", 371.0, 0.011, 0.008, (3, 6, 9, 12),
    Decimal("0.15"),
)  # fmt: skip
_KO = _Instrument(
    "900000005", "KO", "COCA-COLA CO", "COMMON",
    "US1912161007", "USD", "US", "NYSE", 59.0, 0.007, 0.03, (1, 4, 7, 10),
    Decimal("0.15"),
)  # fmt: skip
_SAN = _Instrument(
    "900000006", "SAN", "BANCO SANTANDER SA", "COMMON",
    "ES0113900J37", "EUR", "ES", "BM", 3.8, 0.012, 0.04, (4, 10),
    Decimal("0.19"),
)  # fmt: skip
_ASML = _Instrument(
    "900000007", "ASML", "ASML HOLDING NV", "COMMON",
    "NL0010273215", "EUR", "NL", "AEB", 660.0, 0.014, 0.009, (2, 5, 8, 11),
    Decimal("0.15"),
)  # fmt: skip
_INTC = _Instrument(
    "900000008", "INTC", "INTEL CORP", "COMMON",
    "US4581401001", "USD", "US", "NASDAQ", 47.0, 0.018,
)  # fmt: skip

_INSTRUMENTS = (_CORE, _SP500, _AAPL, _MSFT, _KO, _SAN, _ASML, _INTC)
# Every month buys the core fund and the next one of these.
_ROTATION = (_AAPL, _INTC, _SAN, _MSFT, _ASML, _KO, _SP500)
# (year, month) → what is sold, and which part of it.
_SALES = {(2025, 3): (_INTC, Decimal(1)), (2026, 5): (_MSFT, Decimal("0.5"))}


@dataclass
class _Holding:
    quantity: Decimal = _ZERO
    cost: Decimal = _ZERO


@dataclass
class _Accrual:
    instrument: _Instrument
    ex_date: date
    pay_date: date
    quantity: Decimal
    rate: Decimal
    gross: Decimal
    tax: Decimal


@dataclass
class _Day:
    """What one day adds to the statement, as XML attributes."""

    day: date
    usd_rate: Decimal
    # Level of the market that moves every price.
    market: Decimal
    cash: Decimal = _ZERO
    stock: Decimal = _ZERO
    accruals: Decimal = _ZERO
    deposited: Decimal = _ZERO
    trades: list[dict[str, str]] = field(default_factory=list)
    movements: list[dict[str, str]] = field(default_factory=list)

    @property
    def total(self) -> Decimal:
        return self.cash + self.stock + self.accruals


def _business_days(start: date, end: date) -> Iterator[date]:
    day = start
    while day <= end:
        if day.weekday() < 5:
            yield day
        day += timedelta(days=1)


def _on_or_after(day: date) -> date:
    return next(_business_days(day, day + timedelta(days=3)))


def _decimal(value: float, places: int) -> Decimal:
    return Decimal(f"{value:.{places}f}")


def _ymd(day: date) -> str:
    return day.strftime("%Y%m%d")


class _Account:
    def __init__(self) -> None:
        # Not cryptography: the demo must always be the same.
        self._random = random.Random(_SEED)  # noqa: S311
        self._usd = 0.92
        self._market = _MARKET_START
        self._quotes = {i.conid: i.start_price for i in _INSTRUMENTS}
        self._cash = _ZERO
        self._next_id = 1
        self._holdings: defaultdict[str, _Holding] = defaultdict(_Holding)
        self.accruals: list[_Accrual] = []
        self.days: list[_Day] = []

    def run(self, until: date) -> None:
        business_day_of_month = 0
        month = 0
        for day in _business_days(START, until):
            business_day_of_month = (
                business_day_of_month + 1 if day.month == month else 1
            )
            month = day.month
            self._move_markets()
            today = _Day(day, self.rate("USD"), _decimal(self._market, 4))
            if business_day_of_month == 1:
                self._start_month(today)
            elif business_day_of_month == 2:
                self._trade(today)
            self._handle_dividends(today)
            today.cash = self._cash.quantize(_CENT)
            stock = sum((self.value(i) for i in _INSTRUMENTS), _ZERO)
            today.stock = stock.quantize(_CENT)
            pending = sum(
                (
                    (a.gross - a.tax) * self.rate(a.instrument.currency)
                    for a in self.accruals
                ),
                _ZERO,
            )
            today.accruals = pending.quantize(_CENT)
            self.days.append(today)

    def rate(self, currency: str) -> Decimal:
        return Decimal(1) if currency == BASE_CURRENCY else _decimal(self._usd, 5)

    def price(self, instrument: _Instrument) -> Decimal:
        return _decimal(self._quotes[instrument.conid], 4)

    def holding(self, instrument: _Instrument) -> _Holding:
        return self._holdings[instrument.conid]

    def value(self, instrument: _Instrument) -> Decimal:
        """Value in base currency."""
        quantity = self.holding(instrument).quantity
        return quantity * self.price(instrument) * self.rate(instrument.currency)

    def _move_markets(self) -> None:
        self._usd += 0.02 * (0.92 - self._usd) + self._random.gauss(0, 0.003)
        market = self._random.gauss(0.0007, 0.008)
        self._market *= math.exp(market)
        for instrument in _INSTRUMENTS:
            own = self._random.gauss(0, instrument.volatility)
            self._quotes[instrument.conid] *= math.exp(market + own)

    def _start_month(self, today: _Day) -> None:
        self._move_cash(
            today, "Deposits/Withdrawals", MONTHLY_DEPOSIT, "ELECTRONIC FUND TRANSFER"
        )
        today.deposited = MONTHLY_DEPOSIT
        if today.day.month % 3 == 0:
            self._move_cash(
                today, "Other Fees", Decimal("-1.50"), "MARKET DATA SUBSCRIPTION"
            )

    def _trade(self, today: _Day) -> None:
        year, month = today.day.year, today.day.month
        if (year, month) in _SALES:
            instrument, part = _SALES[year, month]
            quantity = (self.holding(instrument).quantity * part).quantize(_FOUR_PLACES)
            self._fill(today, instrument, -quantity)

        turn = (year - START.year) * 12 + month - START.month
        satellite = _ROTATION[turn % len(_ROTATION)]
        if satellite is _INTC and (year, month) >= (2025, 3):
            satellite = _SP500
        budget = self._cash * Decimal("0.48")
        for instrument in (_CORE, satellite):
            unit = self.price(instrument) * self.rate(instrument.currency)
            self._fill(today, instrument, (budget / unit).quantize(_FOUR_PLACES))

    def _fill(self, today: _Day, instrument: _Instrument, quantity: Decimal) -> None:
        """Execute an order. A negative quantity is a sale."""
        price = self.price(instrument)
        commission = _COMMISSION[instrument.currency]
        proceeds = (-quantity * price).quantize(_FOUR_PLACES)
        holding = self.holding(instrument)
        realized = _ZERO
        if quantity > 0:
            holding.cost += -proceeds - commission
        else:
            sold_cost = holding.cost * -quantity / holding.quantity
            holding.cost -= sold_cost
            realized = proceeds + commission - sold_cost
        holding.quantity += quantity
        fx_rate = self.rate(instrument.currency)
        self._cash += (proceeds + commission) * fx_rate
        today.trades.append(
            {
                **_describe(instrument),
                "fxRateToBase": str(fx_rate),
                "transactionID": self._new_id(),
                "reportDate": _ymd(today.day),
                "dateTime": f"{_ymd(today.day)};153000",
                "buySell": "BUY" if quantity > 0 else "SELL",
                "quantity": str(quantity),
                "tradePrice": str(price),
                "proceeds": str(proceeds),
                "taxes": "0",
                "ibCommission": str(commission),
                "ibCommissionCurrency": instrument.currency,
                "fifoPnlRealized": f"{realized:.4f}",
                "levelOfDetail": "EXECUTION",
            }
        )

    def _handle_dividends(self, today: _Day) -> None:
        for accrual in [a for a in self.accruals if a.pay_date <= today.day]:
            self.accruals.remove(accrual)
            instrument = accrual.instrument
            text = f"{instrument.symbol}({instrument.isin}) CASH DIVIDEND"
            self._move_cash(today, "Dividends", accrual.gross, text, instrument)
            if accrual.tax:
                self._move_cash(
                    today,
                    "Withholding Tax",
                    -accrual.tax,
                    f"{text} - {instrument.country} TAX",
                    instrument,
                )

        if today.day != _on_or_after(today.day.replace(day=10)):
            return
        for instrument in _INSTRUMENTS:
            quantity = self.holding(instrument).quantity
            if today.day.month not in instrument.dividend_months or not quantity:
                continue
            payments = len(instrument.dividend_months)
            per_share = instrument.dividend_yield / payments
            rate = _decimal(float(self.price(instrument)) * per_share, 4)
            gross = (quantity * rate).quantize(_CENT)
            next_month = today.day.replace(day=1) + timedelta(days=32)
            self.accruals.append(
                _Accrual(
                    instrument=instrument,
                    ex_date=today.day,
                    pay_date=_on_or_after(next_month.replace(day=5)),
                    quantity=quantity,
                    rate=rate,
                    gross=gross,
                    tax=(gross * instrument.withholding).quantize(_CENT),
                )
            )

    def _move_cash(
        self,
        today: _Day,
        kind: str,
        amount: Decimal,
        description: str,
        instrument: _Instrument | None = None,
    ) -> None:
        currency = instrument.currency if instrument else BASE_CURRENCY
        fx_rate = self.rate(currency)
        self._cash += amount * fx_rate
        today.movements.append(
            {
                "accountId": ACCOUNT_ID,
                "currency": currency,
                "fxRateToBase": str(fx_rate),
                "symbol": instrument.symbol if instrument else "",
                "description": description,
                "conid": instrument.conid if instrument else "",
                "issuerCountryCode": instrument.country if instrument else "",
                "dateTime": _ymd(today.day),
                "reportDate": _ymd(today.day),
                "amount": str(amount),
                "type": kind,
                "transactionID": self._new_id(),
                "levelOfDetail": "DETAIL",
            }
        )

    def _new_id(self) -> str:
        self._next_id += 1
        return str(700000000 + self._next_id)


def _describe(instrument: _Instrument) -> dict[str, str]:
    return {
        "accountId": ACCOUNT_ID,
        "currency": instrument.currency,
        "assetCategory": "STK",
        "subCategory": instrument.sub_category,
        "symbol": instrument.symbol,
        "description": instrument.description,
        "conid": instrument.conid,
        "isin": instrument.isin,
        "issuerCountryCode": instrument.country,
        "listingExchange": instrument.exchange,
        "multiplier": "1",
    }


def _period_return(previous: Decimal, days: list[_Day]) -> Decimal:
    """Time-weighted return in percent, with deposits at the start of the day."""
    growth = Decimal(1)
    for day in days:
        invested = previous + day.deposited
        if invested > 0:
            growth *= day.total / invested
        previous = day.total
    return (growth - 1) * 100


def build_demo_statement(from_date: date, to_date: date) -> bytes:
    account = _Account()
    account.run(to_date)
    days = [d for d in account.days if d.day >= from_date]
    before = [d for d in account.days if d.day < from_date]
    opening = before[-1].total if before else _ZERO

    report = ElementTree.Element("FlexQueryResponse", queryName="Wallo", type="AF")
    statements = ElementTree.SubElement(report, "FlexStatements", count="1")
    statement = ElementTree.SubElement(
        statements,
        "FlexStatement",
        accountId=ACCOUNT_ID,
        fromDate=_ymd(from_date),
        toDate=_ymd(to_date),
        period="",
        whenGenerated=datetime.combine(
            to_date + timedelta(days=1), datetime.min.time()
        ).strftime("%Y%m%d;%H%M%S"),
    )

    def section(name: str, row_name: str, rows: list[dict[str, str]]) -> None:
        parent = ElementTree.SubElement(statement, name)
        for row in rows:
            ElementTree.SubElement(parent, row_name, row)

    ElementTree.SubElement(
        statement,
        "AccountInformation",
        accountId=ACCOUNT_ID,
        acctAlias="Demostración",
        currency=BASE_CURRENCY,
        accountType="Individual",
        dateOpened=_ymd(START),
    )
    ElementTree.SubElement(
        statement,
        "ChangeInNAV",
        accountId=ACCOUNT_ID,
        fromDate=_ymd(from_date),
        toDate=_ymd(to_date),
        startingValue=str(opening),
        endingValue=str(days[-1].total if days else opening),
        depositsWithdrawals=str(sum((d.deposited for d in days), _ZERO)),
        twr=f"{_period_return(opening, days):.9f}",
    )
    section(
        "EquitySummaryInBase",
        "EquitySummaryByReportDateInBase",
        [
            {
                "accountId": ACCOUNT_ID,
                "reportDate": _ymd(d.day),
                "cash": str(d.cash),
                "stock": str(d.stock),
                "dividendAccruals": str(d.accruals),
                "total": str(d.total),
            }
            for d in days
        ],
    )
    section(
        "OpenPositions",
        "OpenPosition",
        _position_rows(account, days[-1].day) if days else [],
    )
    section("Trades", "Trade", [row for d in days for row in d.trades])
    section(
        "CashTransactions",
        "CashTransaction",
        [row for d in days for row in d.movements],
    )
    section("Transfers", "Transfer", [])
    section(
        "OpenDividendAccruals",
        "OpenDividendAccrual",
        [
            {
                **_describe(a.instrument),
                "fxRateToBase": str(account.rate(a.instrument.currency)),
                "exDate": _ymd(a.ex_date),
                "payDate": _ymd(a.pay_date),
                "quantity": str(a.quantity),
                "tax": str(a.tax),
                "fee": "0",
                "grossRate": str(a.rate),
                "grossAmount": str(a.gross),
                "netAmount": str(a.gross - a.tax),
            }
            for a in account.accruals
        ],
    )
    section(
        "ConversionRates",
        "ConversionRate",
        [
            {
                "reportDate": _ymd(d.day),
                "fromCurrency": "USD",
                "toCurrency": BASE_CURRENCY,
                "rate": str(d.usd_rate),
            }
            for d in days
        ],
    )
    content: bytes = ElementTree.tostring(report, encoding="utf-8")
    return content


def _position_rows(account: _Account, day: date) -> list[dict[str, str]]:
    rows = []
    for instrument in _INSTRUMENTS:
        holding = account.holding(instrument)
        if not holding.quantity:
            continue
        price = account.price(instrument)
        value = holding.quantity * price
        rows.append(
            {
                **_describe(instrument),
                "fxRateToBase": str(account.rate(instrument.currency)),
                "reportDate": _ymd(day),
                "position": str(holding.quantity),
                "markPrice": str(price),
                "positionValue": f"{value:.4f}",
                "costBasisMoney": f"{holding.cost:.4f}",
                "fifoPnlUnrealized": f"{value - holding.cost:.4f}",
                "levelOfDetail": "SUMMARY",
            }
        )
    return rows


class DemoFlexClient:
    """Same methods as FlexClient. Accepts any credentials and uses no network."""

    async def request_statement(
        self,
        token: str,
        query_id: str,
        from_date: date,
        to_date: date,
        *,
        attempts: int = 3,
    ) -> str:
        del token, query_id, attempts
        if to_date < START:
            raise error_for_code(1003)
        return f"{_ymd(from_date)}{_ymd(to_date)}"

    async def retrieve_statement(self, token: str, reference_code: str) -> bytes:
        del token
        from_date, to_date = (
            date(int(text[:4]), int(text[4:6]), int(text[6:]))
            for text in (reference_code[:8], reference_code[8:])
        )
        return build_demo_statement(from_date, to_date)

    async def fetch_statement(
        self, token: str, query_id: str, from_date: date, to_date: date
    ) -> bytes:
        reference_code = await self.request_statement(
            token, query_id, from_date, to_date
        )
        return await self.retrieve_statement(token, reference_code)

    async def close(self) -> None:
        return None


class DemoBenchmarkProvider:
    """The market of the demo account, without the noise of each security."""

    currency = "USD"

    async def fetch(
        self, symbol: str, start: date, end: date
    ) -> list[tuple[date, Decimal]]:
        del symbol
        account = _Account()
        account.run(end)
        return [(d.day, d.market) for d in account.days if d.day >= start]

    async def close(self) -> None:
        return None
