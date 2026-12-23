"""Native chart parity against synthetic scipy/statsmodels reference fits."""

import json
import math
from datetime import date
from pathlib import Path

import pytest

from jobtracker.core.weight_plot import (
    WeightPoint, loess, pchip, points_for, range_start, rolling_mean, trend_between, trend_for, year_ticks,
)

REFERENCE = json.loads((Path(__file__).parent / "mobile/fixtures/weight_math.json").read_text())


@pytest.mark.parametrize("case", REFERENCE["loess"], ids=lambda case: case["name"])
def test_native_loess_matches_original_reference(case):
    # A large ordinal tests the same subtraction used for real calendar dates.
    points = [WeightPoint(700000 + x, y) for x, y in zip(case["days"], case["weights"])]
    assert [point.y for point in loess(points, case["span"])] == pytest.approx(case["expected"], abs=1e-7)


@pytest.mark.parametrize("case", REFERENCE["pchip"], ids=lambda case: case["name"])
def test_native_historic_curve_matches_original_reference(case):
    points = [WeightPoint(x, y) for x, y in zip(case["days"], case["weights"])]
    assert [point.y for point in pchip(points, samples=case["samples"])] == pytest.approx(case["expected"], abs=1e-9)


def test_native_historic_bridge_matches_original_curve():
    case = REFERENCE["historic"]
    historic = [WeightPoint(x, y, {"source": "historic"}) for x, y in zip(case["historic_days"], case["historic_weights"])]
    dense = [WeightPoint(x, y, {"source": "scale"}) for x, y in zip(case["dense_days"], case["dense_weights"])]
    fitted = trend_for(historic + dense, span=case["span"])
    assert [point.y for point in fitted[:120]] == pytest.approx(case["expected"], abs=1e-9)
    assert [point.y for point in fitted[120:]] == pytest.approx(case["dense_expected"], abs=1e-9)


def test_native_chart_filters_calendar_days_not_logical_days():
    rows = [
        {"measured_at": "2026-10-10T01:00:00", "weight_kg": 80, "source": "manual"},
        {"measured_at": "2026-10-09T23:00:00", "weight_kg": 81, "source": "scale"},
        {"measured_at": "2026-10-10T02:00:00", "weight_kg": 60, "source": "historic"},
        {"measured_at": "invalid", "weight_kg": 80},
        {"measured_at": "2026-10-10T01:00:00Z", "weight_kg": 80},
        {"measured_at": "2026-10-10", "weight_kg": float("inf")},
    ]
    points = points_for(rows, start=date(2026, 10, 10), end=date(2026, 10, 10))
    assert [point.y for point in points] == [80]
    assert math.floor(points[0].x) == date(2026, 10, 10).toordinal()
    assert len(points_for(rows, historic=True)) == 3


def test_native_chart_keeps_reading_just_before_midnight_on_its_own_day():
    last = "2025-12-31T23:59:59.999999"
    points = points_for([
        {"measured_at": "2025-12-25T09:00:00", "weight_kg": 80, "source": "scale"},
        {"measured_at": last, "weight_kg": 82, "source": "scale"},
    ])
    assert math.floor(points[-1].x) == date(2025, 12, 31).toordinal()
    assert points[-1].row["measured_at"] == last
    assert year_ticks(points[0].x, points[-1].x) == []
    assert rolling_mean(points)[-1].y == 81


@pytest.mark.parametrize("span", [0.01, 0.04, 0.2, 1.0])
def test_long_irregular_history_preserves_a_linear_trend(span):
    # A local linear fit must reproduce a straight line at every point, even
    # with gaps, duplicate knots, large calendar ordinals and wide neighbourhoods.
    xs = [700000 + i + i // 7 * 2 + (i % 3) / 10 for i in range(1000)]
    points = [WeightPoint(x, 80 + (x - 700000) * 0.003) for x in xs]
    fitted = loess(list(reversed(points)) + points[::19], span)
    assert [p.x for p in fitted] == xs
    assert [p.y for p in fitted] == pytest.approx([p.y for p in points], rel=0, abs=1e-10)


def test_native_calendar_rolling_mean_ignores_missing_days_and_clock_spacing():
    points = [WeightPoint(10.99, 80), WeightPoint(11.01, 82), WeightPoint(16.99, 84), WeightPoint(50, 90)]
    assert [point.y for point in rolling_mean(points)] == pytest.approx([80, 81, 82, 90])


def test_duplicate_knots_single_points_and_empty_history_are_safe():
    duplicate = [WeightPoint(10, 80), WeightPoint(10, 82)]
    assert loess(duplicate) == [WeightPoint(10, 81)]
    assert pchip(duplicate) == [WeightPoint(10, 81)]
    assert trend_for([]) == []
    assert trend_for(duplicate, "none") == []
    assert pchip([WeightPoint(0, 80), WeightPoint(10, 82)], until=-1) == [WeightPoint(0, 80)]


def test_plot_ranges_include_both_ends_and_support_minimum_iso_date():
    assert range_start(date(2026, 10, 10), 30) == date(2026, 9, 11)
    assert range_start(date.min, 365) == date.min


def test_year_grid_uses_calendar_boundaries_and_inclusive_endpoints():
    ticks = year_ticks(date(2023, 12, 3).toordinal(), date(2026, 1, 1).toordinal())
    assert ticks == [(date(year, 1, 1).toordinal(), year) for year in (2024, 2025, 2026)]
    assert ticks[1][0] - ticks[0][0] == 366
    assert year_ticks(date(99, 12, 31).toordinal(), date(100, 1, 1).toordinal()) == [(date(100, 1, 1).toordinal(), 100)]
    assert year_ticks(date.min.toordinal(), date.min.toordinal()) == [(1, 1)]
    assert year_ticks(float("nan"), 10) == []
    assert year_ticks(10, 1) == []


def test_trend_between_slices_whole_history_without_refitting():
    full = [WeightPoint(10 + i, 80.0 + i * 0.1) for i in range(10)]
    sliced = trend_between(full, 13.0, 16.0)
    assert [point.x for point in sliced] == [13.0, 14.0, 15.0, 16.0]
    assert trend_between([], 10.0, 20.0) == []
    assert trend_between(full, float("nan"), 15.0) == []
    assert trend_between(full, 16.0, 13.0) == []


def test_trend_between_clips_inside_one_segment_without_extrapolating():
    trend = (WeightPoint(10, 80), WeightPoint(20, 90))
    assert trend_between(trend, 12, 14) == [WeightPoint(12, 82), WeightPoint(14, 84)]
    assert trend_between(trend, 19, 30) == [WeightPoint(19, 89), WeightPoint(20, 90)]
    assert trend_between(trend, 15, 15) == [WeightPoint(15, 85)]
    assert trend_between(trend, 21, 22) == []
