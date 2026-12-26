"""Cheaper service reads: equal results and bounded work, never a time limit."""

from __future__ import annotations

import math
import random
from datetime import datetime, timedelta
from itertools import groupby
from types import SimpleNamespace

import pytest

from jobtracker.core import colors, weight_plot
from jobtracker.desktop import commands, dto, protocol


@pytest.fixture
def goals(service):
    """Active and completed goals with shuffled, partly ticked milestones."""
    created = []
    template = service.add_goal_template("Daily", "", "daily", ["a"])
    service.generate_due_goal_instances()
    assert template is not None
    for index in range(12):
        goal = service.add_todo_task(f"Goal {index}", "notes", None)
        milestones = [service.add_milestone(goal.id, f"Step {step}") for step in range(index % 4)]
        if len(milestones) > 1:
            service.set_milestone_order(goal.id, [m.id for m in reversed(milestones)])
        for milestone in milestones[: len(milestones) if index % 2 else 1]:
            service.set_milestone_done(milestone.id, True)
        if index % 2:
            assert service.complete_goal(goal.id)
        created.append(goal)
    return created


def statements(database, action):
    seen: list[str] = []
    database.connection.set_trace_callback(seen.append)
    try:
        result = action()
    finally:
        database.connection.set_trace_callback(None)
    return result, seen


def listed(service, completed):
    return commands.REGISTRY["goals.list"].handler(SimpleNamespace(service=service), {"completed": completed})


@pytest.mark.parametrize("completed", [False, True])
def test_goal_list_equals_goal_by_goal(service, goals, completed):
    rows = service.get_completed_goals() if completed else service.get_active_goals()
    assert rows
    expected = []
    for row in rows:
        item = dto.goal(service, row)
        milestones = service.get_goal_milestones(row.id)
        assert [m["uid"] for m in item["milestones"]] == [m.uid for m in milestones]
        assert item["progress"] == list(service.get_goal_progress(row.id))
        assert item["can_complete"] is service.can_complete_goal(row.id)
        expected.append(item)
    assert listed(service, completed) == {"completed": completed, "goals": expected}


@pytest.mark.parametrize("completed", [False, True])
def test_goal_list_reads_all_milestones_in_one_statement(service, goals, completed):
    listed(service, completed)  # the first active read may store the manual order
    result, seen = statements(service.db, lambda: listed(service, completed))
    assert sum("FROM milestones" in sql for sql in seen) == 1
    # One more goal adds no statement unless it came from a template.
    templated = sum(1 for item in result["goals"] if item["template_uid"])
    extra = service.add_todo_task("One more", "", None)
    if completed:
        assert service.complete_goal(extra.id)
    after, again = statements(service.db, lambda: listed(service, completed))
    assert len(after["goals"]) == len(result["goals"]) + 1
    assert sum(1 for item in after["goals"] if item["template_uid"]) == templated
    assert len(again) == len(seen)


def test_milestones_for_more_goals_than_one_chunk(database):
    with database.atomic():
        ids = [database.add_todo_task(f"Goal {index}", "", None).id for index in range(501)]
        for goal_id in (ids[0], ids[-1]):
            database.add_milestone(goal_id, "second")
            database.add_milestone(goal_id, "first")
    grouped, seen = statements(database, lambda: database.get_milestones_for_goals(ids))
    assert len(seen) == 2
    assert grouped == {goal_id: database.get_milestones(goal_id) for goal_id in ids}
    assert database.get_milestones_for_goals([]) == {}


def _suggest_by_rescanning(existing_colors, palette, count):
    """The definition: every pick maximises its nearest distance to all occupied colours."""
    existing = [rgb for c in existing_colors if (rgb := colors._hex_to_rgb(c)) is not None]
    occupied = [colors._oklab(rgb) for rgb in existing]
    candidates = {}
    for color in palette:
        rgb = colors._hex_to_rgb(color)
        if rgb is not None and rgb not in existing:
            candidates.setdefault(rgb, (color, colors._oklab(rgb)))
    picks = []
    while candidates and len(picks) < count:
        rgb = max(candidates, key=lambda key: colors._nearest_distance(candidates[key][1], occupied))
        color, lab = candidates.pop(rgb)
        picks.append(color)
        occupied.append(lab)
    return picks


def test_color_suggestions_equal_a_full_rescan():
    generator = random.Random(7)
    palette = colors.DEFAULT_SUGGESTION_PALETTE
    for used in (0, 1, 3, 8, 20, 60):
        existing = [f"#{generator.randrange(0x1000000):06X}" for _ in range(used)]
        existing += generator.sample(palette, min(used, 5))
        for count in (1, 4, 9):
            assert colors.suggest_colors(existing, count=count) == _suggest_by_rescanning(existing, palette, count)
    small = palette[:3]
    assert colors.suggest_colors([], palette=small, count=9) == _suggest_by_rescanning([], small, 9)


def test_color_suggestions_compare_each_new_pick_once(monkeypatch):
    existing = [f"#{value:06X}" for value in range(0x101010, 0x101010 + 40)]
    candidates = len({colors._hex_to_rgb(c) for c in colors.DEFAULT_SUGGESTION_PALETTE})
    calls = []
    distance = colors._distance
    monkeypatch.setattr(colors, "_distance", lambda a, b: calls.append(1) or distance(a, b))
    assert len(colors.suggest_colors(existing, count=4)) == 4
    assert len(calls) == candidates * len(existing) + sum(candidates - pick for pick in (1, 2, 3))


def _points(count, seed):
    generator = random.Random(seed)
    return [weight_plot.WeightPoint(738000 + day + generator.random() / 2, 80 + math.sin(day / 9) + generator.random())
            for day in range(count)]


def test_a_repeated_weight_fit_is_reused_and_equal():
    weight_plot._fit_local_lines.cache_clear()
    points = _points(200, 1)
    first = weight_plot.loess(points, 0.1)
    kept = list(first)
    first.clear()  # callers own their list
    assert weight_plot.loess(points, 0.1) == kept
    assert weight_plot._fit_local_lines.cache_info()[:2] == (1, 1)
    weight_plot._fit_local_lines.cache_clear()
    assert weight_plot.loess(points, 0.1) == kept


def test_changed_weights_or_span_are_fitted_again():
    weight_plot._fit_local_lines.cache_clear()
    points = _points(200, 2)
    base = weight_plot.loess(points, 0.1)
    edited = [*points[:-1], weight_plot.WeightPoint(points[-1].x, points[-1].y + 1)]
    assert weight_plot.loess(edited, 0.1) != base
    assert weight_plot.loess(points, 0.3) != base
    assert weight_plot._fit_local_lines.cache_info().hits == 0


def test_the_chart_keeps_order_and_time_and_fits_years_of_sessions(service):
    subjects = [service.add_subject(name, color, "") for name, color in (("Reading", "#112233"), ("Writing", "#445566"), ("Mathematics", "#778899"))]
    start = datetime(2021, 1, 4, 9)
    rows = []
    for index in range(12000):
        begin = start + timedelta(days=index // 7, minutes=60 * (index % 7))
        rows.append((subjects[(index // 2) % 3].id, begin.isoformat(), (begin + timedelta(minutes=40)).isoformat(), 2400, f"seed-{index}"))
    service.db.connection.executemany(
        "INSERT INTO sessions (task_id, start_time, end_time, duration_seconds, uid) VALUES (?, ?, ?, ?, ?)", rows)
    service.db.connection.commit()
    end = (start + timedelta(days=12000 // 7)).date()
    for grouping in ("daily", "weekly", "monthly"):
        source = service.get_subject_breakdown(grouping=grouping, days=None, start_date=start.date(), end_date=end)
        codec = SimpleNamespace(uid_for_id=lambda table, key: f"{key:036d}")
        sent = [dto.breakdown_bucket(codec, bucket) for bucket in source]
        for before, after in zip(source, sent, strict=True):
            runs = [(f"{key:036d}", sum(seg["seconds"] for seg in group))
                    for key, group in groupby(before["segments"], key=lambda seg: seg["subject_id"])]
            assert [(seg["subject_uid"], seg["seconds"]) for seg in after["segments"]] == runs
            assert after["total_seconds"] == sum(seg["seconds"] for seg in after["segments"])
        assert len(protocol.encode({"buckets": sent})) < protocol.MAX_FRAME_BYTES
