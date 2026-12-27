"""Tests for the financial maths. Expected values come from outside this code."""

from collections.abc import Sequence
from datetime import date, timedelta
from decimal import Decimal

import pytest
from pytest import approx

from app.investments.metrics import (
    DailyReturn,
    NavPoint,
    annualise,
    attach_flows,
    benchmark_equivalent,
    compare_to_benchmark,
    concentration,
    daily_returns,
    max_drawdown,
    money_weighted_return,
    monthly_returns,
    sharpe,
    sortino,
    time_weighted_return,
    value_at_risk_95,
    volatility,
)

START = date(2026, 1, 1)
PORTFOLIO = [0.01, -0.02, 0.015, 0.0, -0.005]
BENCHMARK = [0.008, -0.015, 0.012, 0.001, -0.004]


def _returns(values: Sequence[float]) -> list[DailyReturn]:
    return [
        DailyReturn(START + timedelta(days=i), value)
        for i, value in enumerate(values, start=1)
    ]


def _points(*values: tuple[int, int] | int) -> list[NavPoint]:
    """One point per day. A tuple is (value, flow of that day)."""
    points = []
    for i, item in enumerate(values):
        value, flow = item if isinstance(item, tuple) else (item, 0)
        day = START + timedelta(days=i)
        points.append(NavPoint(day, Decimal(value), Decimal(flow)))
    return points


# ── Returns ───────────────────────────────────────────────────────────────────


def test_twr_matches_the_ibkr_white_paper() -> None:
    points = [
        NavPoint(date(2011, 10, 1), Decimal("4549863.44")),
        NavPoint(date(2011, 10, 3), Decimal("4629129.14")),
        NavPoint(date(2011, 10, 4), Decimal("4197829.64"), Decimal("-225000")),
        NavPoint(date(2011, 10, 5), Decimal("4278627.55")),
        NavPoint(date(2011, 10, 6), Decimal("4249124.71")),
        NavPoint(date(2011, 10, 7), Decimal("4417916.19"), Decimal("81500")),
    ]
    assert time_weighted_return(points) == approx(0.001399, abs=1e-6)


def test_bad_timing_makes_mwr_lower_than_twr() -> None:
    points = [
        NavPoint(date(2026, 1, 1), Decimal(1000)),
        NavPoint(date(2026, 7, 1), Decimal(1200)),
        NavPoint(date(2026, 7, 2), Decimal(2200), Decimal(1000)),
        NavPoint(date(2026, 12, 31), Decimal(1980)),
    ]
    assert time_weighted_return(points) == approx(0.08)
    assert money_weighted_return(points) == approx(-0.013318, abs=1e-5)


def test_mwr_equals_the_gain_without_flows() -> None:
    points = [
        NavPoint(date(2025, 1, 1), Decimal(1000)),
        NavPoint(date(2025, 4, 1), Decimal(1100)),
    ]
    assert money_weighted_return(points) == approx(0.1, abs=1e-6)


@pytest.mark.parametrize(
    ("points", "expected"),
    [
        (_points(100, 101), 0.01),
        (_points(100, 1), -0.99),
        (_points(100, (151, 50)), 0.01),
        (_points(100, (1050, 50)), 9.0),
        (_points(100, (160, 50), 176), 0.21),
        (_points(100, (100, 50), 50), -0.75),
        (_points(100, (150, 50), 150), 0.0),
        (_points(100, (60, -50), 66), 0.21),
        (_points(0, (100, 100), 110), 0.21),
    ],
)
def test_short_mwr_is_the_period_return(
    points: list[NavPoint], expected: float
) -> None:
    assert money_weighted_return(points) == approx(expected)


def test_mwr_without_solution_is_none() -> None:
    assert money_weighted_return(_points(0, 0, 0)) is None
    assert money_weighted_return(_points(0, (100, 100))) is None
    assert money_weighted_return(_points(100, (20, 50))) is None
    assert money_weighted_return([NavPoint(START, Decimal(100))] * 2) is None


def test_flow_of_the_first_day_is_the_starting_point() -> None:
    assert time_weighted_return(_points((1000, 1000), 1100)) == approx(0.1)


def test_account_emptied_and_refunded() -> None:
    points = _points(1000, (0, -1000), 0, (1000, 1000), 1010)
    assert time_weighted_return(points) == approx(0.01)


def test_cents_left_after_emptying_are_not_a_total_loss() -> None:
    points = [
        NavPoint(date(2026, 1, 1), Decimal(1000)),
        NavPoint(date(2026, 1, 2), Decimal(0), Decimal("-999.99")),
        NavPoint(date(2026, 1, 3), Decimal(500), Decimal(500)),
        NavPoint(date(2026, 1, 4), Decimal(505)),
    ]
    assert time_weighted_return(points) == approx(0.01)


@pytest.mark.parametrize("points", [[], _points(1000), _points(0, 0)])
def test_too_few_values_have_no_return(points: list[NavPoint]) -> None:
    assert time_weighted_return(points) is None
    assert money_weighted_return(points) is None


def test_flow_on_weekend_moves_to_next_day() -> None:
    friday, monday = date(2026, 1, 2), date(2026, 1, 5)
    points = attach_flows(
        {monday: Decimal(1500), friday: Decimal(1000)},
        [
            (date(2026, 1, 3), Decimal(300)),
            (monday, Decimal(200)),
            (date(2026, 1, 6), Decimal(999)),  # no value for it yet
        ],
    )
    assert points == [
        NavPoint(friday, Decimal(1000), Decimal(0)),
        NavPoint(monday, Decimal(1500), Decimal(500)),
    ]


@pytest.mark.parametrize(
    ("days", "expected"), [(364, None), (365, 0.21), (730, 0.1), (1095, 0.065602)]
)
def test_annualise_only_from_one_year(days: int, expected: float | None) -> None:
    result = annualise(0.21, days)
    assert result == (None if expected is None else approx(expected, abs=1e-6))


def test_monthly_returns_are_chained() -> None:
    returns = [
        DailyReturn(date(2026, 1, 30), 0.1),
        DailyReturn(date(2026, 1, 31), 0.1),
        DailyReturn(date(2026, 2, 2), -0.05),
    ]
    result = monthly_returns(returns)
    assert [(m.year, m.month) for m in result] == [(2026, 1), (2026, 2)]
    assert [m.value for m in result] == approx([0.21, -0.05])


# ── Risk ──────────────────────────────────────────────────────────────────────


def test_risk_ratios() -> None:
    returns = _returns(PORTFOLIO)
    assert volatility(returns, min_obs=2) == approx(0.217371, abs=1e-6)
    assert sharpe(returns, 0.02, min_obs=2) == approx(-0.091104, abs=1e-6)
    assert sortino(returns, 0.02, min_obs=2) == approx(-0.134686, abs=1e-6)


def test_benchmark_statistics() -> None:
    stats = compare_to_benchmark(
        _returns(PORTFOLIO), _returns(BENCHMARK), 0.02, min_obs=2
    )
    assert stats is not None
    assert stats.beta == approx(1.291184, abs=1e-6)
    assert stats.correlation == approx(0.999258, abs=1e-6)
    assert stats.tracking_error == approx(0.049695, abs=1e-6)
    assert stats.alpha == approx(-0.124385, abs=1e-6)
    # Mean daily gap of -0.0004 by 252 trading days ÷ tracking error.
    assert stats.information_ratio == approx(-0.1008 / 0.049695, abs=1e-3)


def test_benchmark_only_compares_common_days() -> None:
    extra = DailyReturn(date(2030, 1, 1), 5.0)
    stats = compare_to_benchmark(
        [*_returns(PORTFOLIO), extra], _returns(BENCHMARK), 0.02, min_obs=5
    )
    assert stats is not None
    assert stats.beta == approx(1.291184, abs=1e-6)
    assert (
        compare_to_benchmark(
            _returns(PORTFOLIO), _returns(BENCHMARK[:4]), 0.02, min_obs=5
        )
        is None
    )


def test_drawdown() -> None:
    # Index: 100, 110, 99, 104.5, 121, 96.8
    returns = daily_returns(
        [
            NavPoint(START + timedelta(days=i), Decimal(value))
            for i, value in enumerate(["100", "110", "99", "104.5", "121", "96.8"])
        ]
    )
    drawdown = max_drawdown(returns)
    assert drawdown is not None
    assert drawdown.depth == approx(-0.20)
    assert drawdown.peak == START + timedelta(days=4)
    assert drawdown.trough == START + timedelta(days=5)
    assert drawdown.recovered is None
    assert drawdown.current == approx(-0.20)


def test_recovered_drawdown() -> None:
    # Index: 1, 0.8, 0.9, 1.08, 1.026
    drawdown = max_drawdown(_returns([-0.2, 0.125, 0.2, -0.05]))
    assert drawdown is not None
    assert drawdown.depth == approx(-0.2)
    assert drawdown.trough == START + timedelta(days=1)
    assert drawdown.recovered == START + timedelta(days=3)
    assert drawdown.current == approx(-0.05)


def test_withdrawal_is_not_a_drawdown() -> None:
    returns = daily_returns(_points(1000, (500, -500)))
    assert [r.value for r in returns] == [0]
    drawdown = max_drawdown(returns)
    assert drawdown is not None
    assert (drawdown.depth, drawdown.current) == (0, 0)


def test_value_at_risk_is_the_fifth_percentile() -> None:
    # 0, -1 %, … -100 %: 5 % of the days are worse than -95 %.
    returns = _returns([-i / 100 for i in range(101)])
    assert value_at_risk_95(returns, min_obs=100) == approx(-0.95)


def test_short_series_return_none() -> None:
    returns = _returns([0.01, -0.01] * 29 + [0.01])
    assert len(returns) == 59
    assert volatility(returns) is None
    assert sharpe(returns, 0.02) is None
    assert sortino(returns, 0.02) is None
    assert compare_to_benchmark(returns, returns, 0.02) is None
    assert value_at_risk_95(_returns([0.01] * 249)) is None
    assert max_drawdown([]) is None


def test_sixty_days_are_enough() -> None:
    returns = _returns([0.01, -0.01] * 30)
    assert volatility(returns) is not None
    assert sharpe(returns, 0.02) is not None
    assert sortino(returns, 0.02) is not None


def test_constant_series_has_no_sharpe() -> None:
    returns = _returns([0.001] * 60)
    assert volatility(returns) == 0
    assert sharpe(returns, 0.02) is None
    assert sortino(returns, 0.02) is None
    assert compare_to_benchmark(returns, returns, 0.02) is None


# ── Benchmark and concentration ───────────────────────────────────────────────


def test_benchmark_equivalent() -> None:
    points = _points(1000, (2100, 1000), 2000)
    prices = {
        point.day: Decimal(price)
        for point, price in zip(points, (100, 110, 105), strict=True)
    }
    # 1000/100 + 1000/110 shares, at 105.
    assert benchmark_equivalent(points, prices) == Decimal("2004.55")


def test_benchmark_uses_last_known_price() -> None:
    points = _points(1000, (2100, 1000), 2000)
    prices = {
        date(2025, 12, 31): Decimal(100),
        START + timedelta(days=1): Decimal(110),
    }
    # 1000/100 + 1000/110 shares, at 110.
    assert benchmark_equivalent(points, prices) == Decimal("2100.00")


def test_benchmark_without_a_starting_price_is_none() -> None:
    points = _points(1000, 1100)
    assert benchmark_equivalent(points, {points[1].day: Decimal(100)}) is None
    assert benchmark_equivalent(points, {}) is None


def test_concentration() -> None:
    result = concentration([0.5, 0.3, 0.2])
    assert result is not None
    assert result.hhi == approx(0.38)
    assert result.effective_positions == approx(2.631579, abs=1e-6)
    assert result.top5 == approx(1)


def test_concentration_takes_the_five_largest() -> None:
    result = concentration([0.05, 0.3, 0.05, 0.2, 0.15, 0.15, 0.1])
    assert result is not None
    assert result.top5 == approx(0.9)
    assert concentration([]) is None
