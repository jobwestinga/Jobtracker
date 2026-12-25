"""JSON backup export/import round trip and duplicate-import idempotency."""

from datetime import datetime

import pytest

from jobtracker.core.database import Database
from jobtracker.services.tracker_service import TrackerService


def _seed(service):
    s = service.add_subject("Physics", "#3B82F6", "core notes")
    service.add_session(s.id, datetime(2026, 6, 20, 9, 0), datetime(2026, 6, 20, 10, 0))
    service.add_session(s.id, datetime(2026, 6, 20, 11, 0), datetime(2026, 6, 20, 12, 30))
    service.add_todo_task("Write report", "", "2026-07-01")
    return s


def test_export_shape(service):
    _seed(service)
    data = service.export_data()
    assert set(data.keys()) == {
        "subjects", "sessions", "todo_tasks", "milestones", "goal_templates",
        "settings", "weights", "weight_aliases",
    }
    assert len(data["subjects"]) == 1
    assert len(data["sessions"]) == 2
    assert len(data["todo_tasks"]) == 1
    assert data["weights"] == []
    assert data["weight_aliases"] == []


def test_round_trip_into_fresh_db(service, tmp_path):
    _seed(service)
    data = service.export_data()

    other = Database(tmp_path / "restore.db")
    other.import_data(data)

    assert len(other.get_all_subjects_including_archived()) == 1
    restored_subject = other.get_all_subjects_including_archived()[0]
    assert restored_subject.name == "Physics"
    assert len(other.get_sessions_for_subject(restored_subject.id)) == 2
    assert other.get_incomplete_todo_count() == 1
    other.connection.close()


def test_duplicate_import_is_idempotent(service, tmp_path):
    _seed(service)
    data = service.export_data()

    other = Database(tmp_path / "restore.db")
    other.import_data(data)
    other.import_data(data)  # second import of the same backup

    subjects = other.get_all_subjects_including_archived()
    assert len(subjects) == 1  # no duplicate subject
    assert len(other.get_sessions_for_subject(subjects[0].id)) == 2  # no duplicate sessions
    assert other.get_incomplete_todo_count() == 1  # no duplicate todo
    other.connection.close()


def test_goals_milestones_templates_round_trip(service, tmp_path):
    g = service.add_todo_task("Become FIDE master", "outcome goal", None)
    service.add_milestone(g.id, "Reach 2000", "Build a stable rating first.")
    service.add_milestone(g.id, "Reach 2200")
    service.add_goal_template(
        "Weekly routine",
        "",
        "weekly",
        [
            {"title": "Cube", "note": "Practice lookahead."},
            {"title": "Chess", "note": "Review one serious game."},
        ],
        recurrence_day=3,
    )

    data = service.export_data()
    other = Database(tmp_path / "restore.db")
    other.import_data(data)

    goals = other.get_all_todo_tasks()
    assert len(goals) == 1
    restored_milestones = other.get_milestones(goals[0].id)
    assert len(restored_milestones) == 2
    assert restored_milestones[0].note == "Build a stable rating first."
    templates = other.get_goal_templates()
    assert len(templates) == 1
    assert templates[0].recurrence == "weekly"
    assert templates[0].recurrence_day == 3
    assert "Practice lookahead." in templates[0].milestones_json
    other.connection.close()


def test_restore_preserves_repeated_generated_goals_and_template_links(service, tmp_path):
    template = service.add_goal_template("Daily routine", "", "daily", ["Cube"])
    first_id = service.generate_due_goal_instances(
        now=datetime(2026, 6, 20, 10, 0)
    )[0]
    second_id = service.generate_due_goal_instances(
        now=datetime(2026, 6, 21, 10, 0)
    )[0]
    assert first_id != second_id

    data = service.export_data()
    other = Database(tmp_path / "generated_restore.db")
    other.import_data(data)
    restored = other.get_all_todo_tasks()
    assert len(restored) == 2
    assert all(g.template_id is not None for g in restored)
    assert {g.template_id for g in restored} == {other.get_goal_templates()[0].id}

    # Re-importing the same backup remains idempotent.
    other.import_data(data)
    assert len(other.get_all_todo_tasks()) == 2
    assert len(other.get_goal_templates()) == 1
    other.connection.close()


def test_merge_reopens_completed_goal_with_a_new_unchecked_milestone(service, tmp_path):
    from jobtracker.services.tracker_service import TrackerService

    goal = service.add_todo_task("Ship report", "", None)
    assert service.complete_goal(goal.id)
    older_backup = service.export_data()
    service.add_milestone(goal.id, "Check the appendix")
    newer_backup = service.export_data()

    database = Database(tmp_path / "milestone_merge.db")
    try:
        restored = TrackerService(database, recover=False)
        restored.import_data(older_backup)
        restored_id = restored.get_completed_goals()[0].id
        with pytest.raises(ValueError, match="valid measurement date"):
            restored.import_data({**newer_backup, "weights": [{}]})
        assert restored.get_goal(restored_id).is_completed
        assert restored.get_goal_progress(restored_id) == (0, 0)

        for _ in range(2):
            restored.import_data(newer_backup)
            assert restored.get_goal_progress(restored_id) == (0, 1)
            assert not restored.get_goal(restored_id).is_completed
            assert not restored.can_complete_goal(restored_id)
    finally:
        database.connection.close()


def test_restore_preserves_archive_and_open_session_heartbeat(service, tmp_path):
    subject = service.add_subject("Archived", "#123456", "")
    service.archive_subject(subject.id)
    session = service.db.start_session(subject.id)
    heartbeat = datetime(2026, 6, 20, 12, 0).isoformat()
    service.db.touch_active_session(session.id, heartbeat)

    other = Database(tmp_path / "state_restore.db")
    other.import_data(service.export_data())
    restored_subject = other.get_subject_by_name("Archived")
    restored_open = other.get_open_session()
    assert restored_subject.is_archived == 1
    assert restored_open.last_active_at == heartbeat

    # NULL end times must also deduplicate on repeated import.
    other.import_data(service.export_data())
    assert len(other.get_open_sessions()) == 1
    other.connection.close()


def test_restore_preserves_settings(service, tmp_path):
    service.set_day_start("05:30")
    service.db.set_setting("theme_palette", "Forest")

    other = Database(tmp_path / "settings_restore.db")
    other.import_data(service.export_data())
    assert other.get_setting("day_start_time") == "05:30"
    assert other.get_setting("theme_palette") == "Forest"
    other.connection.close()


def test_malformed_import_rolls_back_all_rows(service, tmp_path):
    service.add_subject("Inserted before failure", "#654321", "")
    payload = service.export_data()
    payload["subjects"].append(
        {
            "id": 999,
            "name": "Would otherwise be inserted",
            "color": "#123456",
            "sort_order": {"invalid": "sqlite binding"},
        }
    )

    other = Database(tmp_path / "rollback.db")
    with pytest.raises(Exception):
        other.import_data(payload)
    assert other.get_all_subjects_including_archived() == []
    assert other.get_all_todo_tasks() == []
    other.connection.close()


def test_import_legacy_tasks_key(service, tmp_path):
    # Older backups stored subjects under a "tasks" key; import must still map them.
    legacy = {
        "tasks": [{"id": 5, "name": "Legacy Subject", "color": "#EF4444", "notes": ""}],
        "sessions": [
            {
                "task_id": 5,
                "start_time": "2026-06-20T09:00:00",
                "end_time": "2026-06-20T10:00:00",
                "duration_seconds": 3600,
            }
        ],
        "todo_tasks": [],
    }
    other = Database(tmp_path / "legacy.db")
    other.import_data(legacy)
    subjects = other.get_all_subjects_including_archived()
    assert len(subjects) == 1
    assert subjects[0].name == "Legacy Subject"
    assert len(other.get_sessions_for_subject(subjects[0].id)) == 1
    other.connection.close()


def test_old_backup_with_session_notes_still_imports(tmp_path):
    """Backups written before notes were dropped must still restore cleanly."""
    from jobtracker.core.database import Database

    legacy_payload = {
        "subjects": [
            {
                "id": 1,
                "name": "Physics",
                "color": "#3B82F6",
                "notes": "subject notes survive",
                "sort_order": 1,
                "is_archived": 0,
                "created_at": "2026-06-01T10:00:00",
            }
        ],
        "sessions": [
            {
                "id": 5,
                "task_id": 1,
                "start_time": "2026-06-20T09:00:00",
                "end_time": "2026-06-20T10:00:00",
                "duration_seconds": 3600,
                "note": "a note from the old schema",
                "last_active_at": None,
            }
        ],
        "todo_tasks": [],
        "milestones": [],
        "goal_templates": [],
        "settings": [],
    }

    db = Database(tmp_path / "restored.db")
    try:
        db.import_data(legacy_payload)  # must not raise on the extra key
        subject = db.get_subject_by_name("Physics")
        assert subject is not None
        assert subject.notes == "subject notes survive"
        sessions = db.get_sessions_for_subject(subject.id)
        assert len(sessions) == 1
        assert sessions[0].duration_seconds == 3600
        assert not hasattr(sessions[0], "note")
    finally:
        db.connection.close()


def test_restoring_a_backup_after_edits_adds_nothing(service):
    """Moved, renamed and reordered rows are the same rows: no doubled hours, no reopened goal."""
    subject = _seed(service)
    first = service.db.get_sessions_for_subject(subject.id)[0]
    goal = service.add_todo_task("Ship report", "", None)
    milestones = [service.add_milestone(goal.id, title) for title in ("Draft", "Appendix")]
    template = service.add_goal_template("Daily routine", "", "daily", ["Cube"])
    service.start_subject(subject.id, datetime(2026, 6, 21, 9, 0))
    backup = service.export_data()
    service.stop_active_subject(datetime(2026, 6, 21, 10, 0))

    service.update_subject(subject.id, "Physics II", subject.color, subject.notes)
    service.update_session(first.id, subject.id, datetime(2026, 6, 20, 9, 15), datetime(2026, 6, 20, 10, 15))
    service.update_todo_task(goal.id, "Ship the report", "", "2026-08-01")
    service.set_milestone_order(goal.id, [m.id for m in reversed(milestones)])
    for milestone in milestones:
        service.set_milestone_done(milestone.id, True)
    assert service.complete_goal(goal.id)
    service.db.connection.execute("UPDATE goal_templates SET title = 'Every day' WHERE id = ?", (template.id,))
    edited = service.export_data()

    service.import_data(backup)
    after = service.export_data()
    for table in ("subjects", "sessions", "todo_tasks", "milestones", "goal_templates"):
        assert after[table] == edited[table], table
    assert service.get_goal(goal.id).is_completed


def test_a_row_deleted_since_the_backup_comes_back_once(service):
    subject = _seed(service)
    backup = service.export_data()
    service.delete_session(service.db.get_sessions_for_subject(subject.id)[0].id)
    for _ in range(2):
        service.import_data(backup)
        assert len(service.db.get_sessions_for_subject(subject.id)) == 2


def test_a_session_that_the_backup_finished_is_closed_once(service):
    """An older database with the session still open takes over its end, without a second row."""
    subject = _seed(service)
    service.start_subject(subject.id, datetime(2026, 6, 21, 9, 0))
    service.stop_active_subject(datetime(2026, 6, 21, 12, 0))
    backup = service.export_data()
    service.db.connection.execute(
        "UPDATE sessions SET end_time = NULL, duration_seconds = 0 WHERE start_time LIKE '2026-06-21%'"
    )
    for _ in range(2):
        service.import_data(backup)
        assert service.export_data()["sessions"] == backup["sessions"]


def test_a_running_timer_follows_an_import(service):
    subject = _seed(service)
    service.start_subject(subject.id, datetime(2026, 6, 21, 9, 0))
    running = service.export_data()
    service.import_data(running)
    assert service.active_session is not None, "an import without its end leaves the timer running"
    finished = {**running, "sessions": [
        {**s, "end_time": s["end_time"] or "2026-06-21T12:00:00", "duration_seconds": s["duration_seconds"] or 10800}
        for s in running["sessions"]
    ]}
    service.import_data(finished)
    assert service.active_session is None and service.active_subject is None


def test_a_renamed_and_recoloured_subject_is_still_the_same(service):
    subject = _seed(service)
    backup = service.export_data()
    service.db.connection.execute("UPDATE tasks SET name = 'Physics II', color = '#EF4444' WHERE id = ?", (subject.id,))
    service.db.connection.execute("DELETE FROM sessions")
    service.import_data(backup)
    assert [s.name for s in service.db.get_all_subjects_including_archived()] == ["Physics II"]
    assert len(service.db.get_sessions_for_subject(subject.id)) == len(backup["sessions"])


@pytest.mark.parametrize("end, duration, closed", [
    ("2026-06-21T12:00:00", None, True),
    ("2026-06-21T12:00:00", -7200, True),
    ("2026-06-21T09:10:00", 600, False),        # before the last recorded activity
    ("2026-06-21T08:00:00", -3600, False),      # before the start
    ("2026-06-21T12:00:00Z", 10800, False),     # not a local time
    ("noon", 10800, False),
])
def test_only_a_usable_end_closes_a_running_session(service, end, duration, closed):
    subject = service.add_subject("Physics", "#3B82F6", "")
    service.start_subject(subject.id, datetime(2026, 6, 21, 9, 0))
    service.heartbeat_active_session(datetime(2026, 6, 21, 11, 0))
    backup = service.export_data()
    backup["sessions"][0].update(end_time=end, duration_seconds=duration)
    service.import_data(backup)
    row = service.export_data()["sessions"][0]
    if closed:
        assert (row["end_time"], row["duration_seconds"]) == (end, 10800)
        assert service.active_session is None
    else:
        assert row["end_time"] is None and service.active_session is not None


def test_an_idle_timer_shows_a_session_that_the_backup_left_running(tmp_path, service):
    subject = service.add_subject("Physics", "#3B82F6", "")
    service.start_subject(subject.id, datetime(2026, 6, 21, 9, 0))
    target = Database(tmp_path / "target.db")
    try:
        other = TrackerService(target, device_id=service.device_id)  # a timer of another device stays with that device
        other.import_data(service.export_data())
        assert other.active_session is not None and other.active_subject.name == "Physics"
    finally:
        target.connection.close()


def test_a_moved_session_does_not_lend_its_end_to_the_one_that_still_runs(service):
    """02:50 to 03:10, moved a day in the other copy, may not become a session of 24 hours."""
    subject = service.add_subject("Physics", "#3B82F6", "")
    service.start_subject(subject.id, datetime(2026, 6, 21, 2, 50))
    backup = service.export_data()
    backup["sessions"][0].update(start_time="2026-06-22T02:50:00", end_time="2026-06-22T03:10:00", duration_seconds=1200)
    service.import_data(backup)
    (row,) = service.export_data()["sessions"]
    assert (row["start_time"], row["end_time"]) == ("2026-06-21T02:50:00", None)


def test_an_import_does_not_swap_the_running_timer(tmp_path, service):
    physics = service.add_subject("Physics", "#3B82F6", "")
    service.start_subject(physics.id, datetime(2026, 6, 21, 11, 0))
    source = Database(tmp_path / "source.db")
    try:
        other = TrackerService(source, device_id=service.device_id)
        other.start_subject(other.add_subject("Maths", "#EF4444", "").id, datetime(2026, 6, 21, 12, 0))
        service.import_data(other.export_data())
    finally:
        source.connection.close()
    assert service.active_subject.name == "Physics"
    service.stop_active_subject(datetime(2026, 6, 21, 12, 30))
    ends = {row["start_time"]: row["end_time"] for row in service.export_data()["sessions"]}
    assert ends == {"2026-06-21T11:00:00": "2026-06-21T12:30:00", "2026-06-21T12:00:00": None}


def test_a_subject_without_a_colour_gets_the_default(service):
    service.import_data({"subjects": [{"id": 1, "name": "Physics", "color": None}]})
    assert [s.color for s in service.get_all_subjects()] == ["#3B82F6"]
