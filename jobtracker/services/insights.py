"""Descriptive summaries of recorded time for the Insights page.

Every number is a plain count, sum, median or quartile of finished sessions.
Nothing is forecast, scored or sent anywhere, and overlapping sessions count
separately, as they do in the graphs. Windows are complete Monday weeks of
logical days; the running week is only compared with the same moment in earlier
weeks. Date math stays in ``core.timeutils``.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from statistics import median
from typing import Optional, Sequence

from ..core import timeutils

WEEK_CHOICES = (1, 4, 12)
PATTERN_WEEKS = 12       # weekday pattern and quiet subjects
PACE_WEEKS = 8           # "a usual week" for the running week
MIN_WEEKS = 4            # fewer complete weeks is not called usual
QUIET_DAYS = 14
QUIET_MIN_WEEKS = 5
QUIET_LIMIT = 5
LONG_SECONDS = 3600
_MONTHS = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()
_WEEK = timedelta(weeks=1)


@dataclass(frozen=True)
class _Entry:
    subject_id: int
    start: datetime
    seconds: int
    day: date


def quantile(values: Sequence[float], fraction: float) -> float:
    """Linear interpolation at sorted index ``(n - 1) * fraction``."""
    items = sorted(values)
    position = (len(items) - 1) * fraction
    low = int(position)
    high = min(low + 1, len(items) - 1)
    return items[low] + (items[high] - items[low]) * (position - low)


def _day_text(day: date) -> str:
    return f"{day.day} {_MONTHS[day.month - 1]}"


def _hours(seconds: float) -> str:
    return f"{abs(seconds) / 3600:.1f}h"


def _window(entries: list[_Entry], start: date, end: date) -> list[_Entry]:
    return [entry for entry in entries if start <= entry.day < end]


def _describe(entries: list[_Entry], start: date, end: date) -> dict:
    seconds = [entry.seconds for entry in entries]
    total = sum(seconds)
    return {
        "start_day": start.isoformat(),
        "end_day": (end - timedelta(days=1)).isoformat(),
        "days": (end - start).days,
        "recorded_days": len({entry.day for entry in entries}),
        "sessions": len(entries),
        "seconds": total,
        "median_seconds": round(median(seconds)) if seconds else None,
        "q25_seconds": round(quantile(seconds, 0.25)) if seconds else None,
        "q75_seconds": round(quantile(seconds, 0.75)) if seconds else None,
        # Share of recorded time, not of sessions.
        "long_share": sum(s for s in seconds if s >= LONG_SECONDS) / total if total else None,
    }


def _subject_rows(service, subjects: dict, current: list[_Entry], previous: Optional[list[_Entry]]) -> list[dict]:
    now_totals: dict[int, int] = defaultdict(int)
    old_totals: dict[int, int] = defaultdict(int)
    for entry in current:
        now_totals[entry.subject_id] += entry.seconds
    for entry in previous or ():
        old_totals[entry.subject_id] += entry.seconds
    total = sum(now_totals.values())
    rows = []
    for subject_id in set(now_totals) | set(old_totals):
        subject = subjects[subject_id]
        seconds = now_totals.get(subject_id, 0)
        before = old_totals.get(subject_id, 0) if previous is not None else None
        rows.append({
            "subject_id": subject_id,
            "name": subject.name,
            "color": subject.color,
            "archived": bool(subject.is_archived),
            "seconds": seconds,
            "share": seconds / total if total else 0.0,
            "previous_seconds": before,
        })
    rows.sort(key=lambda row: (-row["seconds"], -(row["previous_seconds"] or 0), row["name"].casefold()))
    return rows


def _running_week(service, entries: list[_Entry], monday: date, first_week: date, now: datetime, day_start: time) -> dict:
    """This week so far against the same weekday and time in earlier weeks."""
    opened, _ = timeutils.logical_day_bounds(monday, day_start)
    elapsed = now - opened
    recorded = sum(entry.seconds for entry in entries if entry.day >= monday)
    running = 0
    active = service.active_session
    started = timeutils.parse_iso(active.start_time) if active else None
    if started is not None and opened <= started <= now:
        running = timeutils.duration_seconds(started, now)
    so_far, totals = [], []
    for back in range(1, PACE_WEEKS + 1):
        start = monday - back * _WEEK
        if start < first_week:
            break
        week = _window(entries, start, start + _WEEK)
        moment = timeutils.logical_day_bounds(start, day_start)[0] + elapsed
        # A session that was still going at that moment counts up to it, like the running timer.
        so_far.append(sum(min(entry.seconds, timeutils.duration_seconds(entry.start, moment)) for entry in week))
        totals.append(sum(entry.seconds for entry in week))
    usual = len(so_far) >= MIN_WEEKS
    return {
        "start_day": monday.isoformat(),
        "recorded_seconds": recorded,
        "running_seconds": running,
        "compared_weeks": len(so_far) if usual else 0,
        "usual_seconds": round(median(so_far)) if usual else None,
        "usual_low_seconds": round(quantile(so_far, 0.25)) if usual else None,
        "usual_high_seconds": round(quantile(so_far, 0.75)) if usual else None,
        "usual_total_seconds": round(median(totals)) if usual else None,
    }


def _weekdays(entries: list[_Entry], monday: date, first_week: date, day_start: time) -> Optional[dict]:
    weeks = min(PATTERN_WEEKS, (monday - first_week).days // 7)
    if weeks < MIN_WEEKS:
        return None
    start = monday - weeks * _WEEK
    totals: dict[date, int] = defaultdict(int)
    first: dict[date, float] = {}
    last: dict[date, float] = {}
    for entry in _window(entries, start, monday):
        hour = timeutils.agenda_hour(entry.start, day_start)
        totals[entry.day] += entry.seconds
        first[entry.day] = min(hour, first.get(entry.day, hour))
        last[entry.day] = max(hour + entry.seconds / 3600, last.get(entry.day, 0.0))
    return {
        "weeks": weeks,
        # A date without records counts as zero hours here.
        "seconds": [round(median(totals.get(start + timedelta(days=7 * week + weekday), 0) for week in range(weeks)))
                    for weekday in range(7)],
        "first_start_hour": median(first.values()) if first else None,
        "last_end_hour": median(last.values()) if last else None,
    }


def _quiet(service, subjects: dict, entries: list[_Entry], monday: date, today: date) -> list[dict]:
    """Regular subjects without a record while other subjects did have one."""
    if not entries:
        return []
    reference = max(entry.day for entry in entries)
    active = service.active_session
    since = monday - PATTERN_WEEKS * _WEEK
    weekly: dict[int, dict[date, int]] = defaultdict(lambda: defaultdict(int))
    last: dict[int, date] = {}
    for entry in entries:
        if entry.day < since:
            continue
        last[entry.subject_id] = max(entry.day, last.get(entry.subject_id, entry.day))
        weekly[entry.subject_id][timeutils.week_start(entry.day)] += entry.seconds
    rows = []
    for subject_id, weeks in weekly.items():
        subject = subjects[subject_id]
        if (subject.is_archived or len(weeks) < QUIET_MIN_WEEKS
                or (active and active.subject_id == subject_id)
                or (reference - last[subject_id]).days < QUIET_DAYS):
            continue
        rows.append({
            "subject_id": subject_id,
            "name": subject.name,
            "color": subject.color,
            "last_day": last[subject_id].isoformat(),
            "days_ago": (today - last[subject_id]).days,
            "usual_week_seconds": round(median(weeks.values())),
        })
    rows.sort(key=lambda row: (-row["usual_week_seconds"], row["name"].casefold()))
    return rows[:QUIET_LIMIT]


def _summary(current: dict, previous: Optional[dict], rows: list[dict], weeks: int) -> list[str]:
    span = "the last full week" if weeks == 1 else f"the last {weeks} full weeks"
    period = f"{_day_text(date.fromisoformat(current['start_day']))} to {_day_text(date.fromisoformat(current['end_day']))}"
    if previous is None:
        return [f"{_hours(current['seconds'])} recorded in {span} ({period}). There is no equal earlier period to compare with yet."]
    before = "the week before" if weeks == 1 else f"the {weeks} weeks before"
    change = current["seconds"] - previous["seconds"]
    if abs(change) < 360:  # under 0.1h
        text = f"about the same as in {before}"
    else:
        text = f"{_hours(change)} {'more' if change > 0 else 'less'} than in {before}"
    lines = [f"{_hours(current['seconds'])} recorded in {span} ({period}), {text}."]
    days, old_days = current["recorded_days"], previous["recorded_days"]
    if abs(days - old_days) >= max(2, round(current["days"] * 0.1)):
        text = f"There are records on {days} of {current['days']} days, against {old_days} of {previous['days']} before"
        # Only a gap in the same direction can account for the change in hours.
        explains = abs(change) >= 360 and (change > 0) == (days > old_days)
        lines.append(text + (", so days without records can explain part of the difference." if explains else "."))
    changes = [(row["seconds"] - row["previous_seconds"], row["name"]) for row in rows]
    up, down = max(changes, default=(0, "")), min(changes, default=(0, ""))
    parts = []
    each = "" if weeks == 1 else " a week"
    if up[0] >= 1800 * weeks:
        parts.append(f"Largest increase: {up[1]}, {_hours(up[0] / weeks)}{each} more.")
    if down[0] <= -1800 * weeks:
        parts.append(f"Largest decrease: {down[1]}, {_hours(down[0] / weeks)}{each} less.")
    if parts:
        lines.append(" ".join(parts))
    return lines


def build(service, weeks: int = 4, now: Optional[datetime] = None) -> dict:
    """The whole Insights page. ``subject_id`` values are local row IDs."""
    if weeks not in WEEK_CHOICES:
        raise ValueError(f"weeks must be one of {', '.join(map(str, WEEK_CHOICES))}")
    now = now or datetime.now()
    day_start = service.get_day_start()
    today = timeutils.logical_day(now, day_start)
    monday = timeutils.week_start(today)
    subjects = {s.id: s for s in service.get_all_subjects_including_archived() if s.id is not None}
    result = {"weeks": weeks, "ready": False, "summary": [], "current": None, "previous": None, "subjects": [],
              "running_week": None, "weekdays": None, "quiet": []}

    earliest = timeutils.logical_day_of_iso(service.db.get_earliest_session_date(), day_start)
    if earliest is None:
        return result
    # The first recorded week is only complete when recording began on its Monday.
    first_week = timeutils.week_start(earliest + timedelta(days=6))

    since, _ = timeutils.logical_day_bounds(monday - 2 * max(WEEK_CHOICES) * _WEEK, day_start)
    entries = []
    for session in service.db.get_all_closed_sessions_in_range(since.isoformat(), now.isoformat()):
        start, end = timeutils.parse_iso(session.start_time), timeutils.parse_iso(session.end_time)
        # Sessions planned ahead are not history yet.
        if start is None or end is None or end > now or session.duration_seconds <= 0 or session.subject_id not in subjects:
            continue
        entries.append(_Entry(session.subject_id, start, session.duration_seconds, timeutils.logical_day(start, day_start)))

    result["running_week"] = _running_week(service, entries, monday, first_week, now, day_start)
    result["weekdays"] = _weekdays(entries, monday, first_week, day_start)
    result["quiet"] = _quiet(service, subjects, entries, monday, today)

    start = monday - weeks * _WEEK
    if start < first_week:
        return result
    current_entries = _window(entries, start, monday)
    comparable = start - weeks * _WEEK >= first_week
    previous_entries = _window(entries, start - weeks * _WEEK, start) if comparable else None
    result["ready"] = True
    result["current"] = _describe(current_entries, start, monday)
    if previous_entries is not None:
        result["previous"] = _describe(previous_entries, start - weeks * _WEEK, start)
    result["subjects"] = _subject_rows(service, subjects, current_entries, previous_entries)
    result["summary"] = _summary(result["current"], result["previous"], result["subjects"], weeks)
    return result
