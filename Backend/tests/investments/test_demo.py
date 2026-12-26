"""Tests for the synthetic portfolio of the sandbox mode."""

from datetime import date
from decimal import Decimal

import pytest

from app.investments.demo import DemoFlexClient, build_demo_statement
from app.investments.exceptions import FlexNoDataError
from app.investments.flex_parser import ParsedStatement, parse_statement

JAN_1 = date(2026, 1, 1)
DEC_24 = date(2026, 12, 24)


def _demo(from_date: date, to_date: date) -> ParsedStatement:
    [statement] = parse_statement(build_demo_statement(from_date, to_date))
    return statement


def test_demo_is_deterministic_and_readable() -> None:
    content = build_demo_statement(JAN_1, DEC_24)
    assert content == build_demo_statement(JAN_1, DEC_24)

    [st] = parse_statement(content)
    assert (st.from_date, st.to_date) == (JAN_1, DEC_24)
    assert len(st.positions) >= 6
    assert {p.currency for p in st.positions} >= {"EUR", "USD"}
    assert {"dividend", "withholding_tax", "deposit_withdrawal", "fee"} <= {
        m.kind for m in st.cash_movements
    }
    assert {t.side for t in _demo(date(2025, 1, 1), DEC_24).trades} == {"BUY", "SELL"}
    assert st.accruals
    assert st.empty_sections == ()


def test_demo_windows_agree() -> None:
    year = {n.report_date: n for n in _demo(date(2025, 1, 1), date(2025, 12, 31)).navs}
    month = _demo(date(2025, 6, 1), date(2025, 6, 30)).navs

    assert len(month) == 21
    assert all(year[n.report_date] == n for n in month)


def test_demo_rows_stay_inside_the_window() -> None:
    start, end = date(2025, 6, 1), date(2025, 6, 30)
    st = _demo(start, end)

    days = [
        *(n.report_date for n in st.navs),
        *(t.report_date for t in st.trades),
        *(m.report_date for m in st.cash_movements),
        *(r.rate_date for r in st.fx_rates),
        *(p.report_date for p in st.positions),
    ]
    assert all(start <= day <= end for day in days)


def test_demo_value_is_cash_plus_positions() -> None:
    st = _demo(JAN_1, DEC_24)
    last = st.navs[-1]

    invested = sum(p.position_value * p.fx_rate_to_base for p in st.positions)
    assert {p.report_date for p in st.positions} == {last.report_date}
    assert last.stocks + last.funds == pytest.approx(invested, abs=Decimal("0.05"))
    assert last.other == 0


def test_demo_cash_matches_its_movements() -> None:
    # From the very first day, every cent in the account comes from a movement.
    st = _demo(date(2024, 1, 1), DEC_24)

    moved = sum(m.amount * m.fx_rate_to_base for m in st.cash_movements)
    traded = sum(
        (t.proceeds + t.commission + t.taxes) * t.fx_rate_to_base for t in st.trades
    )
    assert st.navs[-1].cash == pytest.approx(moved + traded, abs=Decimal("0.05"))
    assert all(n.cash >= 0 for n in st.navs)


def test_demo_receives_500_euros_every_month() -> None:
    st = _demo(JAN_1, DEC_24)

    deposits = [m for m in st.cash_movements if m.kind == "deposit_withdrawal"]
    assert [m.report_date.month for m in deposits] == list(range(1, 13))
    assert {m.amount for m in deposits} == {Decimal(500)}


def test_demo_ending_on_a_weekend_uses_friday() -> None:
    st = _demo(date(2026, 12, 1), date(2026, 12, 27))

    assert st.navs[-1].report_date == date(2026, 12, 25)
    assert {p.report_date for p in st.positions} == {date(2026, 12, 25)}


def test_demo_reports_the_return_of_the_window() -> None:
    # Two days, no deposits: the return is the plain change in value.
    before, after = _demo(date(2026, 6, 16), date(2026, 6, 17)).navs
    st = _demo(date(2026, 6, 17), date(2026, 6, 17))

    assert st.reported_twr is not None
    expected = (after.total / before.total - 1) * 100
    assert st.reported_twr == pytest.approx(expected, abs=Decimal("0.001"))


async def test_demo_client_works_like_the_real_one() -> None:
    client = DemoFlexClient()
    reference = await client.request_statement("1", "1", JAN_1, DEC_24, attempts=1)

    expected = build_demo_statement(JAN_1, DEC_24)
    assert await client.retrieve_statement("1", reference) == expected
    assert await client.fetch_statement("1", "1", JAN_1, DEC_24) == expected
    await client.close()


async def test_demo_client_has_no_data_before_the_account_existed() -> None:
    with pytest.raises(FlexNoDataError):
        await DemoFlexClient().fetch_statement(
            "1", "1", date(2023, 1, 1), date(2023, 12, 31)
        )
