"""Historical FX coverage for commission totals and the benchmark."""

import uuid
from datetime import date, timedelta
from decimal import Decimal
from unittest.mock import AsyncMock, Mock

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.investments.benchmark import load_benchmark
from app.investments.fx import FxRates
from app.investments.portfolio import (
    Book,
    Need,
    Trade,
    build_costs,
    build_overview,
    build_performance,
)

START = date(2026, 1, 1)
END = date(2026, 12, 1)
DAY = timedelta(days=1)


def _book(fx: FxRates, *trades: Trade) -> Book:
    return Book(
        accounts=[],
        base_currency="EUR",
        values={START: Decimal(100), END: Decimal(110)},
        cash_by_day={END: Decimal(10)},
        movements=[],
        fx=fx,
        loaded=Need.ALL,
        _trades=trades,
    )


def test_missing_rates_only_exclude_unpriced_commissions() -> None:
    fx = FxRates("EUR")
    fx.add("USD", END, Decimal("0.90"))
    assert fx.last_known("USD", START) is None
    assert fx.last_known("USD", END - DAY) is None
    assert fx.last_known("EUR", START) == 1
    assert fx.last_known("USD", END + DAY) == Decimal("0.90")

    trade = Trade(
        START, "1", "GBP", Decimal(2), Decimal(-10), "USD", Decimal(-1), Decimal(0)
    )
    book = _book(
        fx,
        trade,
        trade._replace(report_date=END),
        trade._replace(commission=Decimal(0)),
        trade._replace(report_date=START - timedelta(days=60)),
    )
    costs = build_costs(book)

    assert costs.missing_commission_rates == 1
    assert costs.commissions == Decimal(9)
    assert costs.total_12m == Decimal(15)  # Known commission and all three taxes.
    assert costs.pct_of_average_value is None
    assert build_overview(book, "all").costs_12m_pct is None
    assert [m.month for m in costs.monthly if m.missing_commission_rates] == [
        date(2025, 11, 1),
        START,
    ]
    assert costs.monthly[-1].missing_commission_rates == 0


@pytest.mark.parametrize("delay", [0, 1, 2, (END - START).days])
@pytest.mark.parametrize("quote", [START - DAY, START])
async def test_only_the_opening_nav_can_use_the_next_days_rate(
    delay: int, quote: date
) -> None:
    fx = FxRates("EUR")
    fx.add("USD", START + delay * DAY, Decimal("0.80"))
    db = AsyncMock(spec=AsyncSession)
    result = Mock()
    result.all.return_value = [
        (quote, Decimal(100), "USD"),
        (START + DAY, Decimal(105), "USD"),
        (END, Decimal(110), "USD"),
    ]
    db.execute.return_value = result

    prices = await load_benchmark(db, uuid.uuid4(), "URTH", "EUR", START, END, fx)
    performance = build_performance(_book(fx), "all", prices)
    if delay <= 1:
        assert prices[START] == 80
        assert performance.benchmark is not None
        assert performance.benchmark.twr == pytest.approx(0.10)
    else:
        assert prices == {END: Decimal(88)}
        assert performance.benchmark is None
        assert all(p.benchmark is None for p in performance.series)
    if delay:
        assert fx.last_known("USD", START) is None
