"""Totals, graphs and the agenda around a running timer, the edges of a day and the edges of a range.

Written on 25 December 2026 after a run with small mistakes on purpose: 133 of 358 in the time and statistics rules went unnoticed.
The clock stands still at Wednesday 11 March 2026, 10:00.
"""

from datetime import date, datetime, time, timedelta

import pytest

from jobtracker.core import timeutils as tu
from jobtracker.core.models import Session
from jobtracker.services import analytics_service, session_service

NOW = datetime(2026, 3, 11, 10, 0)
START = time(3, 0)


@pytest.fixture(autouse=True)
def still_clock(monkeypatch):
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return NOW

    monkeypatch.setattr(analytics_service, "datetime", Clock)
    monkeypatch.setattr(session_service, "datetime", Clock)


def add(service, subject, day, start, end, days=0):
    begin = datetime.combine(day, time.fromisoformat(start))
    return service.add_session(subject.id, begin, datetime.combine(day + timedelta(days=days), time.fromisoformat(end)))


def run_timer(service, subject, start):
    service.active_session = Session(id=999, task_id=subject.id, start_time=start.isoformat() if start else "no time", end_time=None, duration_seconds=0)


def test_the_filters_of_a_card(service, subject):
    today = NOW.date()
    add(service, subject, today, "02:59", "03:29")                      # before 03:00: still yesterday
    add(service, subject, today, "03:00", "04:00")
    add(service, subject, today - timedelta(days=7), "09:59", "10:59")  # one minute too old for seven days
    add(service, subject, today - timedelta(days=6), "10:00", "11:00")
    add(service, subject, today - timedelta(days=30), "09:59", "10:59")
    add(service, subject, today - timedelta(days=29), "10:00", "11:00")
    hours = {f: service.get_subject_stats(subject.id, f) / 3600 for f in ("Today", "Last 7 days", "Last 30 days", "Total")}
    assert hours == {"Today": 1, "Last 7 days": 2.5, "Last 30 days": 4.5, "Total": 5.5}
    assert all(service.get_subject_stats_map(f) == {subject.id: h * 3600} for f, h in hours.items())


def test_a_running_timer_counts_where_it_started(service, subject):
    other = service.add_subject("Maths", "#000000", "")
    run_timer(service, subject, NOW - timedelta(minutes=30))
    assert service.get_subject_stats(subject.id, "Today") == 1800 and service.get_subject_stats(other.id, "Today") == 0
    assert service.get_subject_stats_map("Total") == {subject.id: 1800}
    day = service.get_subject_breakdown("daily", 1, START)[-1]
    assert (day["date"], day["total_seconds"], [s["seconds"] for s in day["segments"]]) == ("2026-03-11", 1800, [1800])
    [agenda] = service.get_agenda_data(NOW.date(), NOW.date(), START)[1]
    assert (agenda["session_id"], agenda["start_h"], agenda["end_h"], agenda["duration_seconds"]) == (None, 9.5, 10.0, 1800)
    [row] = service.get_sessions_for_logical_day(NOW.date(), START)
    assert (row["session_id"], row["subject_name"], row["end_time"], row["duration_seconds"]) == (None, "Physics", None, 1800)
    assert service.get_sessions_for_logical_day(NOW.date() - timedelta(days=1), START) == []
    # Started before 03:00: that is yesterday, also for "Today".
    run_timer(service, subject, datetime(2026, 3, 11, 2, 0))
    assert service.get_subject_stats(subject.id, "Today") == 0 and service.get_subject_stats(subject.id) == 8 * 3600
    assert service.get_agenda_data(NOW.date(), NOW.date(), START)[1] == []
    assert [d["date"] for d in service.get_subject_breakdown("daily", None, START)] == ["2026-03-10", "2026-03-11"]


@pytest.mark.parametrize("broken", ["time", "subject", "just started"])
def test_a_timer_that_cannot_be_shown_breaks_nothing(service, subject, broken):
    run_timer(service, subject, {"time": None, "subject": NOW - timedelta(hours=1), "just started": NOW}[broken])
    if broken == "subject":
        service.active_session.task_id = 12345
    day = service.get_subject_breakdown("daily", 1, START)[-1]
    assert (day["total_seconds"], day["segments"]) == (0, [])
    if broken != "just started":
        assert service.get_agenda_data(NOW.date(), NOW.date(), START)[1] == []
        assert service.get_sessions_for_logical_day(NOW.date(), START) == []
    assert service.get_subject_stats(subject.id) == 0


def test_the_agenda_keeps_a_session_inside_its_day(service, subject):
    day = date(2026, 3, 9)
    add(service, subject, day, "23:00", "04:00", days=1)                 # past 03:00: cut at the edge of the day
    add(service, subject, day + timedelta(days=1), "02:00", "02:30")     # night, still the 9th
    add(service, subject, day, "09:00", "09:00:30")
    # An old import can hold a session without length: it stays visible, one minute high, and does not count in the graph.
    service.db.connection.execute("INSERT INTO sessions (task_id, start_time, end_time, duration_seconds) VALUES (?, '2026-03-09T12:00:00', '2026-03-09T12:00:00', 0)", (subject.id,))
    keys, rows = service.get_agenda_data(day, day, START)
    assert keys == ["2026-03-09"]
    assert [(r["start_h"], round(r["end_h"], 4)) for r in rows] == [(9.0, 9.0083), (12.0, 12.0167), (23.0, 27.0), (26.0, 26.5)]
    [total] = service.get_subject_breakdown("daily", None, START, day, day)
    assert (total["total_seconds"], total["period_days"], len(total["segments"])) == (5 * 3600 + 30 * 60 + 30, 1, 3)
    listed = service.get_sessions_for_logical_day(day, START)
    assert [(r["start_time"][11:16], r["subject_name"], r["duration_seconds"]) for r in listed] == [("09:00", "Physics", 30), ("12:00", "Physics", 0), ("23:00", "Physics", 18000), ("02:00", "Physics", 1800)]
    # The own hour at which a day starts is used when none is given.
    service.set_day_start(time(2, 0))
    assert [r["start_h"] for r in service.get_agenda_data(day, day)[1]] == [9.0, 12.0, 23.0]
    assert len(service.get_sessions_for_logical_day(day)) == 3


def test_ranges_are_whole_weeks_and_months(service, subject):
    window = lambda grouping, days: tuple(d.isoformat() for d in service._resolve_logical_window(START, days, None, None, grouping))
    today = "2026-03-11"
    assert [window("weekly", d) for d in (7, 8, 14)] == [("2026-03-09", today), ("2026-03-02", today), ("2026-03-02", today)]
    assert [window("monthly", d) for d in (30, 31, 90, 91)] == [("2026-03-01", today), ("2026-02-01", today), ("2026-01-01", today), ("2025-12-01", today)]
    assert [window("daily", d) for d in (0, 1, 10)] == [(today, today), (today, today), ("2026-03-02", today)]
    a, b = date(2026, 3, 2), date(2026, 3, 5)
    assert service._resolve_logical_window(START, 10, b, a) == (a, b) and service._resolve_logical_window(START, 1, a, None)[0] == NOW.date()
    assert len(service.get_daily_subject_breakdown()) == 10 and len(service.get_subject_breakdown()) == 10
    weeks = service.get_subject_breakdown("weekly", 14, START)
    assert [(w["date"], w["period_days"], w["threshold_days"]) for w in weeks] == [("2026-03-02", 7, 7), ("2026-03-09", 7, 3)]
    assert [(m["date"], m["period_days"], m["threshold_days"], m["threshold_factor"]) for m in service.get_subject_breakdown("monthly", 60, START)] == [("2026-02-01", 28, 28, 0.7), ("2026-03-01", 31, 11, 0.7)]
    assert service.get_subject_breakdown("daily", 1, START)[0]["threshold_factor"] == 1.0


def test_moving_and_copying_keeps_the_history_right(service, subject):
    session = add(service, subject, date(2026, 3, 9), "01:00", "02:00")   # logical day 8 March
    copy = lambda **k: service.duplicate_session(session.id, **k).start_time
    assert copy(to="today").startswith("2026-03-12T01:00") and copy(to="next_day").startswith("2026-03-10T01:00")
    assert service.duplicate_session(session.id, to="elsewhere") is None and service.duplicate_session(4711) is None
    assert service.shift_session(session.id, -3600).start_time.startswith("2026-03-09T00:00")
    assert service.shift_session(session.id, 10 ** 15) is None and service.shift_session(4711, 60) is None
    begin = datetime(2026, 3, 9, 1)
    assert service.update_session(session.id, subject.id, begin, begin + timedelta(seconds=29)) is None
    assert service.update_session(session.id, subject.id, begin, begin + timedelta(seconds=30)).duration_seconds == 30
    for wrong in ((4711, subject.id, begin, NOW), (session.id, 4711, begin, NOW), (session.id, subject.id, NOW, begin), (session.id, subject.id, None, NOW), (session.id, subject.id, begin, None)):
        assert service.update_session(*wrong) is None
    for wrong in ((4711, begin, NOW), (subject.id, NOW, begin), (subject.id, None, NOW), (subject.id, begin, None)):
        assert service.add_session(*wrong) is None
    assert service.get_session(session.id).duration_seconds == 30


def test_deleting_the_running_session_stops_the_timer(service, subject):
    assert service.start_subject(subject.id)
    closed = add(service, subject, date(2026, 3, 9), "09:00", "10:00")
    service.delete_session(closed.id)
    assert service.active_session is not None
    service.delete_session(service.active_session.id)
    assert service.active_session is None


def test_what_disappears_with_a_subject(service, subject):
    assert service.get_subject_deletion_summary(subject.id) == {"session_count": 0, "total_seconds": 0, "earliest": None, "latest": None, "sessions": []}
    for day in (10, 8, 9):
        add(service, subject, date(2026, 3, day), "09:00", "10:00")
    summary = service.get_subject_deletion_summary(subject.id)
    assert (summary["session_count"], summary["total_seconds"], summary["earliest"][:10], summary["latest"][:10]) == (3, 10800, "2026-03-08", "2026-03-10")


def test_small_time_rules():
    day = date(2026, 3, 9)
    assert [tu.parse_day_start(v) for v in (time(4, 30), None, "", "05:15", " 05:15:30 ", "5 o'clock")] == [time(4, 30), START, START, time(5, 15), time(5, 15, 30), START]
    assert tu.logical_day_range(day, day) == [day] and tu.logical_day_range(day, day - timedelta(days=1)) == [day]
    assert [tu.clock_time_in_logical_day(day, c).day for c in (time(2, 59), time(3, 0), time(9, 0))] == [10, 9, 9]
    a, b = datetime(2026, 3, 9, 9), datetime(2026, 3, 9, 10)
    assert tu.resize_session_by_seconds(a, b, 600) == (a, b + timedelta(minutes=10))
    assert tu.graph_preset_window("months", date(2026, 3, 1)) == (date(2026, 2, 1), date(2026, 3, 1))
    assert [tu.grouping_for_span(day, day + timedelta(days=n)) for n in (31, 32, 180, 181, -181)] == ["daily", "weekly", "weekly", "monthly", "monthly"]
    assert tu.agenda_hour(datetime(2026, 3, 9, 6, 30, 36)) == pytest.approx(6.51)
    assert [tu.agenda_hour_label(h) for h in (0, 9, 23, 24, 25, 47, 48)] == ["00:00", "09:00", "23:00", "00:00 (+1)", "01:00 (+1)", "23:00 (+1)", "00:00 (+2)"]
    assert [tu.agenda_hour_window(*w) for w in ((-1, 5), (0, 48), (50, 60), (8, 8), (9, 3))] == [(0, 5), (0, 48), (47, 48), (8, 9), (9, 10)]
    split = tu.split_by_logical_day
    assert split(a, a) == [] and split(b, a) == [] and split(a, a + timedelta(milliseconds=500)) == [] and split(a, a + timedelta(seconds=1)) == [(day, 1)]
    assert split(datetime(2026, 3, 9, 23), datetime(2026, 3, 10, 4)) == [(day, 4 * 3600), (day + timedelta(days=1), 3600)]
