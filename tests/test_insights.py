"""Insights: descriptive numbers checked against independently written totals.

All data is synthetic. ``NOW`` is Wednesday 14 October 2026, 15:00, so the
running week began on Monday 12 October at 03:00.
"""
from datetime import date, datetime, timedelta

import pytest

from jobtracker.core.models import Session
from jobtracker.services import insights

NOW = datetime(2026, 10, 14, 15, 0)
MONDAY = datetime(2026, 10, 12)
HOUR = 3600


def add(service, subject, start, hours):
    service.add_session(subject.id, start, start + timedelta(hours=hours))


def week(back, weekday=0, hour=9, minute=0):
    return MONDAY - timedelta(weeks=back) + timedelta(days=weekday, hours=hour, minutes=minute)


def anchor(service, subject, back):
    """One session on the Monday ``back`` weeks ago: history starts with a full week."""
    add(service, subject, week(back, hour=8), 1)


def running(service, subject, start):
    service.active_session = Session(id=None, task_id=subject.id, start_time=start.isoformat(), end_time=None,
                                     duration_seconds=0)


def test_equal_windows_shares_and_changes(service, subject):
    other = service.add_subject("Reading", "#F59E0B", "")
    for back in range(1, 5):
        add(service, subject, week(back), 3)
        add(service, other, week(back, 1), 1)
    for back in range(5, 9):
        add(service, subject, week(back), 1)
        add(service, other, week(back, 1), 2)
    view = insights.build(service, 4, NOW)
    assert view["ready"] and view["current"]["seconds"] == 16 * HOUR and view["previous"]["seconds"] == 12 * HOUR
    assert (view["current"]["start_day"], view["current"]["end_day"]) == ("2026-09-14", "2026-10-11")
    assert (view["previous"]["start_day"], view["previous"]["end_day"]) == ("2026-08-17", "2026-09-13")
    assert [(r["name"], r["seconds"], r["previous_seconds"], r["share"]) for r in view["subjects"]] == [
        ("Physics", 12 * HOUR, 4 * HOUR, 0.75), ("Reading", 4 * HOUR, 8 * HOUR, 0.25)]
    assert view["summary"] == [
        "16.0h recorded in the last 4 full weeks (14 Sep to 11 Oct), 4.0h more than in the 4 weeks before.",
        "Largest increase: Physics, 2.0h a week more. Largest decrease: Reading, 1.0h a week less.",
    ]


def test_totals_match_the_weekly_graph(service, subject):
    other = service.add_subject("Reading", "#F59E0B", "")
    for back in range(1, 9):
        for weekday in range(7):
            add(service, subject, week(back, weekday, 22 + weekday % 3), 0.5 + weekday / 4)  # some after midnight
            add(service, other, week(back, weekday, 22), 1 + back / 8)                        # overlapping
    view = insights.build(service, 4, NOW)
    for window in (view["current"], view["previous"]):
        bars = service.get_subject_breakdown(grouping="weekly", days=None, start_date=date.fromisoformat(window["start_day"]),
                                             end_date=date.fromisoformat(window["end_day"]))
        assert len(bars) == 4 and window["seconds"] == sum(bar["total_seconds"] for bar in bars)
    assert sum(r["seconds"] for r in view["subjects"]) == view["current"]["seconds"]
    assert sum(r["share"] for r in view["subjects"]) == pytest.approx(1)


def test_week_edge_follows_the_logical_day(service, subject):
    anchor(service, subject, 1)
    add(service, subject, MONDAY + timedelta(hours=2, minutes=30), 1)  # Monday 02:30 is still Sunday
    add(service, subject, MONDAY + timedelta(hours=3), 2)              # Monday 03:00 is this week
    view = insights.build(service, 1, NOW)
    assert view["current"]["seconds"] == 2 * HOUR and view["current"]["recorded_days"] == 2
    assert view["running_week"]["recorded_seconds"] == 2 * HOUR


def test_planned_and_open_sessions_are_not_history(service, subject):
    anchor(service, subject, 1)
    add(service, subject, NOW - timedelta(hours=1), 2)      # still going at NOW
    add(service, subject, NOW + timedelta(days=1), 5)       # planned
    view = insights.build(service, 1, NOW)
    assert view["current"]["seconds"] == HOUR
    assert view["running_week"]["recorded_seconds"] == 0 and view["running_week"]["running_seconds"] == 0


def test_without_enough_history_nothing_is_claimed(service, subject):
    empty = insights.build(service, 4, NOW)
    assert not empty["ready"] and empty["running_week"] is None and empty["summary"] == [] and empty["quiet"] == []

    add(service, subject, week(2, weekday=2), 1)  # history starts on a Wednesday: only one full week
    add(service, subject, week(1, weekday=2), 2)
    four = insights.build(service, 4, NOW)
    assert not four["ready"] and four["weekdays"] is None
    assert four["running_week"]["usual_seconds"] is None and four["running_week"]["compared_weeks"] == 0
    one = insights.build(service, 1, NOW)
    assert one["ready"] and one["previous"] is None and one["subjects"][0]["previous_seconds"] is None
    assert one["summary"] == ["2.0h recorded in the last full week (5 Oct to 11 Oct). "
                              "There is no equal earlier period to compare with yet."]


def test_running_week_is_compared_at_the_same_moment(service, subject):
    for back, hours in ((1, 1), (2, 2), (3, 3), (4, 4), (5, 5)):
        add(service, subject, week(back), hours)
        add(service, subject, week(back, 2, 14), 3)    # Wednesday 14:00: one hour done by 15:00
        add(service, subject, week(back, 4), 6)        # Friday: later than this moment
    add(service, subject, week(0), 1.5)
    running(service, subject, NOW - timedelta(minutes=30))
    pace = insights.build(service, 4, NOW)["running_week"]
    assert pace["recorded_seconds"] == 1.5 * HOUR and pace["running_seconds"] == 0.5 * HOUR
    assert pace["compared_weeks"] == 5
    assert (pace["usual_low_seconds"], pace["usual_seconds"], pace["usual_high_seconds"]) == (3 * HOUR, 4 * HOUR, 5 * HOUR)
    assert pace["usual_total_seconds"] == 12 * HOUR


def test_a_timer_left_running_since_last_week_is_not_this_week(service, subject):
    anchor(service, subject, 1)
    running(service, subject, MONDAY + timedelta(hours=2))
    assert insights.build(service, 1, NOW)["running_week"]["running_seconds"] == 0


def test_weekday_medians_count_empty_dates_and_late_ends(service, subject):
    anchor(service, subject, 4)
    for back in range(1, 5):
        add(service, subject, week(back, 1, 10), 2)
        add(service, subject, week(back, 1, 23), 3)     # ends 02:00, still Tuesday
    for back in range(1, 3):
        add(service, subject, week(back, 5), 4)         # two of four Saturdays
    pattern = insights.build(service, 4, NOW)["weekdays"]
    assert pattern["weeks"] == 4
    assert pattern["seconds"] == [0, 5 * HOUR, 0, 0, 0, 2 * HOUR, 0]
    assert pattern["first_start_hour"] == 10 and pattern["last_end_hour"] == 26


def test_typical_session_and_long_share(service, subject):
    for minutes in (10, 20, 30, 40, 100):
        add(service, subject, week(1, minute=0) + timedelta(minutes=minutes), minutes / 60)  # overlaps stay separate
    current = insights.build(service, 1, NOW)["current"]
    assert (current["q25_seconds"], current["median_seconds"], current["q75_seconds"]) == (1200, 1800, 2400)
    assert current["long_share"] == 0.5 and current["sessions"] == 5


def test_quiet_lists_regular_subjects_only(service, subject):
    def weekly(name, weeks_ago):
        added = service.add_subject(name, "#22C55E", "")
        for back in weeks_ago:
            add(service, added, week(back), 2)
        return added

    for back in range(0, 10):
        add(service, subject, week(back), 1)
    stopped = weekly("Stopped", range(3, 9))
    weekly("Now and then", (4, 8))
    weekly("Recent", range(1, 8))
    service.archive_subject(weekly("Finished course", range(3, 9)).id)
    resumed = weekly("Running now", range(3, 9))
    running(service, resumed, NOW - timedelta(minutes=5))
    assert insights.build(service, 4, NOW)["quiet"] == [{
        "subject_id": stopped.id, "name": "Stopped", "color": "#22C55E",
        "last_day": "2026-09-21", "days_ago": 23, "usual_week_seconds": 2 * HOUR}]


def test_a_break_from_recording_marks_nothing_as_quiet(service, subject):
    other = service.add_subject("Reading", "#F59E0B", "")
    for back in range(4, 11):
        add(service, subject, week(back), 1)
        add(service, other, week(back, 1), 1)
    assert insights.build(service, 4, NOW)["quiet"] == []


@pytest.mark.parametrize("hours, explained", [(1, True), (9, False)])
def test_missing_dates_are_reported_and_only_explain_a_matching_change(service, subject, hours, explained):
    for back in range(5, 9):
        for weekday in range(5):
            add(service, subject, week(back, weekday), 1)
    for back in range(1, 5):
        for weekday in range(3):
            add(service, subject, week(back, weekday), hours)
    line = insights.build(service, 4, NOW)["summary"][1]
    assert line.startswith("There are records on 12 of 28 days, against 20 of 28 before")
    assert ("can explain part of the difference" in line) is explained


def test_archived_subjects_keep_their_history(service, subject):
    add(service, subject, week(1), 2)
    service.archive_subject(subject.id)
    row = insights.build(service, 1, NOW)["subjects"][0]
    assert row["name"] == "Physics" and row["archived"] and row["seconds"] == 2 * HOUR


def test_only_listed_periods_are_supported(service):
    with pytest.raises(ValueError):
        insights.build(service, 2, NOW)
