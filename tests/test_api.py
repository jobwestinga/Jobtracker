"""The server API: auth, idempotent operations, the change feed, and the rule
that local integer ids never leave the machine.

The server is just ``TrackerService`` over SQLite, so it runs in-process here —
no network, no running server, no fixtures pointing at real data.
"""

import hashlib
import json
import re
import uuid
from datetime import date, timedelta
from pathlib import Path

import pytest

fastapi_testclient = pytest.importorskip(
    "fastapi.testclient", reason="server extras not installed"
)

from jobtracker.core import sync_policy  # noqa: E402
from server import app as app_module  # noqa: E402
from server import auth  # noqa: E402

TestClient = fastapi_testclient.TestClient


from tests.support.api import api, do, result_of, make_subject

# ── auth ────────────────────────────────────────────────────────────────


def test_health_needs_no_token(api):
    api.headers.pop("Authorization")
    assert api.get("/health").status_code == 200


def test_requests_without_a_token_are_rejected(api):
    api.headers.pop("Authorization")
    assert api.get("/api/snapshot").status_code == 401
    assert api.post("/ops", json={"ops": []}).status_code in (401, 422)


def test_a_wrong_token_is_rejected(api):
    api.headers.update({"Authorization": "Bearer not-the-real-token"})
    assert api.get("/api/snapshot").status_code == 401


def test_a_revoked_token_stops_working(api, tmp_path, monkeypatch):
    assert api.get("/api/snapshot").status_code == 200
    auth.revoke_token("test-device")
    assert api.get("/api/snapshot").status_code == 401


def test_tokens_are_stored_hashed_never_in_the_clear(tmp_path, monkeypatch):
    monkeypatch.setenv("JOBTRACKER_TOKENS_PATH", str(tmp_path / "tokens.json"))
    token = auth.issue_token("macbook")
    stored = (tmp_path / "tokens.json").read_text()
    assert token not in stored
    assert auth.hash_token(token) in stored


# ── the identity invariant ──────────────────────────────────────────────


def _assert_no_integer_ids(payload, path="root"):
    """No response may carry a local row id, under any key ending in _id or 'id'.

    Two machines mint the same integer ids independently, so an id that escapes
    here is how they would eventually disagree about which row is which.
    """
    if isinstance(payload, dict):
        for key, value in payload.items():
            assert key != "id", f"integer id leaked at {path}"
            if key.endswith("_id") and key not in ("device_id", "op_id"):
                assert not isinstance(value, int), f"local id leaked at {path}.{key}"
            _assert_no_integer_ids(value, f"{path}.{key}")
    elif isinstance(payload, list):
        for i, item in enumerate(payload):
            _assert_no_integer_ids(item, f"{path}[{i}]")


def test_no_endpoint_leaks_a_local_row_id(api):
    subject_uid = make_subject(api)
    goal = result_of(do(api, "add_goal", {"name": "Pass the exam"}))["goal"]
    do(api, "add_milestone", {"goal_uid": goal["uid"], "title": "Chapter 1"})
    do(
        api,
        "add_session",
        {
            "subject_uid": subject_uid,
            "start_time": "2026-06-01T10:00:00",
            "end_time": "2026-06-01T11:00:00",
        },
    )

    for path in (
        "/api/snapshot",
        "/api/active",
        "/sync/pull?since=0",
        "/sync/integrity",
        "/api/graphs/breakdown",
        "/api/sessions/day/2026-06-01",
    ):
        response = api.get(path)
        assert response.status_code == 200, path
        _assert_no_integer_ids(response.json(), path)


def test_foreign_keys_travel_as_uids(api):
    subject_uid = make_subject(api)
    session = result_of(
        do(
            api,
            "add_session",
            {
                "subject_uid": subject_uid,
                "start_time": "2026-06-01T10:00:00",
                "end_time": "2026-06-01T11:00:00",
            },
        )
    )["session"]
    assert session["subject_uid"] == subject_uid
    assert "task_id" not in session


# ── idempotency: the anti-duplicate guarantee ───────────────────────────


def test_replaying_an_op_id_does_not_apply_it_twice(api):
    subject_uid = make_subject(api)
    op_id = str(uuid.uuid4())
    params = {
        "subject_uid": subject_uid,
        "start_time": "2026-06-01T10:00:00",
        "end_time": "2026-06-01T11:00:00",
    }

    first = result_of(do(api, "add_session", params, op_id=op_id))
    second = result_of(do(api, "add_session", params, op_id=op_id))

    assert first["session"]["uid"] == second["session"]["uid"]
    assert second["replayed"] is True
    assert len(api.get("/api/snapshot").json()["sessions"]) == 1


def test_a_retried_batch_after_a_timeout_creates_nothing_extra(api):
    """The exact offline-queue failure: client sends, connection dies before the
    response arrives, client retries the same queue."""
    subject_uid = make_subject(api)
    batch = {
        "ops": [
            {
                "op_id": "op-fixed-1",
                "op": "add_session",
                "params": {
                    "subject_uid": subject_uid,
                    "start_time": "2026-06-01T10:00:00",
                    "end_time": "2026-06-01T11:00:00",
                },
            },
            {"op_id": "op-fixed-2", "op": "add_goal", "params": {"name": "Read a book"}},
        ]
    }
    api.post("/ops", json=batch)
    api.post("/ops", json=batch)
    api.post("/ops", json=batch)

    snapshot = api.get("/api/snapshot").json()
    assert len(snapshot["sessions"]) == 1
    assert len(snapshot["goals"]) == 1


def test_a_failed_op_stops_the_batch_and_reports_where(api):
    subject_uid = make_subject(api)
    response = api.post(
        "/ops",
        json={
            "ops": [
                {"op_id": str(uuid.uuid4()), "op": "add_goal", "params": {"name": "First"}},
                {
                    "op_id": str(uuid.uuid4()),
                    "op": "add_session",
                    "params": {
                        "subject_uid": "does-not-exist",
                        "start_time": "2026-06-01T10:00:00",
                        "end_time": "2026-06-01T11:00:00",
                    },
                },
                {"op_id": str(uuid.uuid4()), "op": "add_goal", "params": {"name": "Third"}},
            ]
        },
    )
    assert response.status_code == 404
    body = response.json()
    assert body["failed_index"] == 1
    assert len(body["applied"]) == 1
    # The operation after the failure must NOT have been applied.
    names = {g["name"] for g in api.get("/api/snapshot").json()["goals"]}
    assert names == {"First"}


def test_unknown_operation_is_refused(api):
    assert do(api, "drop_everything", {}).status_code == 400


# ── business rules run on the server ────────────────────────────────────


def test_milestone_gate_is_enforced_server_side(api):
    """The rule holds. It is reported in the result rather than as an HTTP error,
    so a queued completion cannot jam a client's outbox behind it."""
    goal = result_of(do(api, "add_goal", {"name": "Pass the exam"}))["goal"]
    do(api, "add_milestone", {"goal_uid": goal["uid"], "title": "Chapter 1"})

    refused = result_of(do(api, "complete_goal", {"goal_uid": goal["uid"]}))
    assert refused["completed"] is False
    assert refused["goal"]["is_completed"] == 0

    milestone = api.get("/api/snapshot").json()["milestones"][0]
    do(api, "set_milestone_done", {"milestone_uid": milestone["uid"], "done": True})
    allowed = result_of(do(api, "complete_goal", {"goal_uid": goal["uid"]}))
    assert allowed["completed"] is True


def test_device_local_settings_are_refused(api):
    assert do(api, "set_setting", {"key": "theme_fx", "value": "Glow"}).status_code == 400
    assert (
        do(api, "set_setting", {"key": "day_start_time", "value": "04:00"}).status_code
        == 200
    )


def test_starting_a_second_timer_is_refused(api):
    """Still refused — reported in the result, so it cannot jam an outbox."""
    first = make_subject(api, "Physics")
    second = make_subject(api, "Maths")
    assert result_of(do(api, "start_subject", {"subject_uid": first}))["started"] is True
    blocked = result_of(do(api, "start_subject", {"subject_uid": second}))
    assert blocked["started"] is False
    assert api.get("/api/active").json()["subject_uid"] == first


def test_stopping_when_nothing_runs_is_a_no_op_not_an_error(api):
    """Two devices may both stop the same timer; the loser must not see a failure."""
    subject_uid = make_subject(api)
    do(api, "start_subject", {"subject_uid": subject_uid})
    assert result_of(do(api, "stop_active_subject"))["stopped"] is True
    assert result_of(do(api, "stop_active_subject"))["stopped"] is False


def test_active_timer_is_visible_to_every_client(api):
    subject_uid = make_subject(api)
    do(api, "start_subject", {"subject_uid": subject_uid})
    active = api.get("/api/active").json()
    assert active["active"] is not None
    assert active["subject_uid"] == subject_uid
    assert active["elapsed_seconds"] >= 0


# ── the change feed ─────────────────────────────────────────────────────


def test_feed_reports_creations_and_advances_the_cursor(api):
    start = api.get("/sync/pull?since=0").json()
    assert start["changes"] == [] or all(c["op"] == "upsert" for c in start["changes"])

    make_subject(api)
    after = api.get(f"/sync/pull?since={start['seq']}").json()

    tables = {c["table"] for c in after["changes"]}
    assert "subjects" in tables
    assert after["seq"] > start["seq"]


def test_feed_reports_a_delete_with_a_tombstone(api):
    subject_uid = make_subject(api)
    cursor = api.get("/sync/pull?since=0").json()["seq"]

    do(api, "delete_subject", {"subject_uid": subject_uid})
    changes = api.get(f"/sync/pull?since={cursor}").json()["changes"]

    deletes = [c for c in changes if c["op"] == "delete" and c["uid"] == subject_uid]
    assert deletes, "delete never reached the feed"
    assert "row" not in deletes[0]


def test_deleted_rows_are_archived_not_destroyed(api):
    subject_uid = make_subject(api, "Chemistry")
    do(api, "delete_subject", {"subject_uid": subject_uid})

    db = app_module._state["db"]
    row = db.connection.execute(
        "SELECT payload FROM deleted_rows WHERE row_uid = ?", (subject_uid,)
    ).fetchone()
    assert row is not None
    assert json.loads(row["payload"])["name"] == "Chemistry"


def test_feed_collapses_repeated_edits_to_one_current_row(api):
    subject_uid = make_subject(api)
    cursor = api.get("/sync/pull?since=0").json()["seq"]
    for name in ("A", "B", "C"):
        do(api, "update_subject", {"subject_uid": subject_uid, "name": name, "color": "#111111"})

    changes = api.get(f"/sync/pull?since={cursor}").json()["changes"]
    subject_changes = [c for c in changes if c["uid"] == subject_uid]
    assert len(subject_changes) == 1
    assert subject_changes[0]["row"]["name"] == "C"


def test_pull_since_head_is_empty(api):
    make_subject(api)
    head = api.get("/sync/pull?since=0").json()["seq"]
    assert api.get(f"/sync/pull?since={head}").json()["changes"] == []


# ── integrity check ─────────────────────────────────────────────────────


def test_integrity_hash_changes_when_data_changes(api):
    before = api.get("/sync/integrity?deep=1").json()
    make_subject(api)
    after = api.get("/sync/integrity?deep=1").json()

    assert before["tables"]["subjects"]["count"] == 0
    assert after["tables"]["subjects"]["count"] == 1
    assert before["tables"]["subjects"]["hash"] != after["tables"]["subjects"]["hash"]


def test_integrity_covers_every_synced_table(api):
    tables = api.get("/sync/integrity").json()["tables"]
    expected = {sync_policy.API_NAMES[t] for t in sync_policy.SYNCED_TABLES}
    assert set(tables) == expected


def test_snapshot_contains_every_table_and_the_head(api):
    make_subject(api)
    snapshot = api.get("/api/snapshot").json()
    for table in sync_policy.SYNCED_TABLES:
        assert sync_policy.API_NAMES[table] in snapshot
    assert isinstance(snapshot["head"], int)


# ── the phone app ───────────────────────────────────────────────────────


def test_context_reports_the_servers_logical_day(api):
    """The phone must not work out "today" itself: the logical day starts at
    03:00, and a second implementation is a second thing that can disagree."""
    body = api.get("/api/context").json()
    assert body["day_start"] == "03:00"
    assert len(body["today"]) == 10  # YYYY-MM-DD
    assert body["server_time"]


def test_context_follows_a_changed_day_start(api):
    do(api, "set_setting", {"key": "day_start_time", "value": "06:00"})
    assert api.get("/api/context").json()["day_start"] == "06:00"


def test_the_phone_app_is_served(api):
    for path, expected in (
        ("/", "text/html"),
        ("/app.js", "javascript"),
        ("/styles.css", "css"),
        ("/manifest.webmanifest", "json"),
    ):
        response = api.get(path)
        assert response.status_code == 200, path
        assert expected in response.headers.get("content-type", ""), path


def test_static_files_do_not_require_a_token(api):
    """The page has to load before it can ask for a token."""
    api.headers.pop("Authorization")
    assert api.get("/").status_code == 200
    assert api.get("/app.js").status_code == 200
    # The data behind it still does.
    assert api.get("/api/snapshot").status_code == 401


def test_mounting_the_app_did_not_shadow_the_api(api):
    """A mount at "/" swallows every route registered after it."""
    for path in ("/health", "/api/context", "/api/snapshot", "/sync/integrity", "/ops/known"):
        assert api.get(path).status_code == 200, path


def test_agenda_places_sessions_at_their_clock_position(api):
    subject_uid = make_subject(api)
    today = api.get("/api/context").json()["today"]
    do(api, "add_session", {
        "subject_uid": subject_uid,
        "start_time": f"{today}T10:00:00",
        "end_time": f"{today}T12:30:00",
    })
    body = api.get("/api/graphs/agenda?days=3").json()

    assert today in body["days"]
    assert body["day_start_hour"] == 3.0
    placed = [s for s in body["sessions"] if s["day"] == today]
    assert placed and placed[0]["start_h"] == 10.0 and placed[0]["end_h"] == 12.5
    assert placed[0]["subject_uid"] == subject_uid


def test_after_midnight_work_belongs_to_the_previous_day(api):
    """01:00 is hour 25 of yesterday, not hour 1 of today — the same rule the
    desktop agenda uses, so the two cannot disagree."""
    subject_uid = make_subject(api)
    today = api.get("/api/context").json()["today"]
    tomorrow = (date.fromisoformat(today) + timedelta(days=1)).isoformat()
    do(api, "add_session", {
        "subject_uid": subject_uid,
        "start_time": f"{tomorrow}T01:00:00",
        "end_time": f"{tomorrow}T02:00:00",
    })
    body = api.get("/api/graphs/agenda?days=3").json()

    placed = [s for s in body["sessions"] if s["start_h"] >= 24]
    assert placed, "after-midnight session was not mapped past hour 24"
    assert placed[0]["day"] == today
    assert placed[0]["start_h"] == 25.0


def test_the_service_worker_is_served_from_the_root(api):
    """A worker served from a subpath can only control that subpath, so it must
    sit at / to cover the whole app."""
    response = api.get("/sw.js")
    assert response.status_code == 200
    assert "javascript" in response.headers.get("content-type", "")
    assert "jobtracker-v" in response.text


def test_the_service_worker_names_the_release_the_same_for_get_and_head(api):
    web = Path(app_module.__file__).resolve().parents[1] / "web"
    source = (web / "sw.js").read_text(encoding="utf-8")
    version, digests = app_module.web_release(web)
    got, head = api.get("/sw.js"), api.head("/sw.js")
    filled = [f'const VERSION = "{version}";', f"const DIGESTS = {json.dumps(digests)};"]
    assert all(line in got.text for line in filled)
    assert got.text == source.replace('const VERSION = "jobtracker-source";', filled[0]).replace("const DIGESTS = {};", filled[1])
    assert (head.status_code, head.content) == (200, b"")
    assert head.headers == got.headers


def test_a_phone_can_verify_every_file_it_saves(api):
    """Each answer must have the digest in the worker, otherwise no phone can install it."""
    worker = api.get("/sw.js").text
    digests = json.loads(re.search(r"const DIGESTS = (.+);", worker)[1])
    shell = re.findall(r'"(/[^"]*)"', re.search(r"const SHELL = \[([^\]]+)\]", worker)[1])
    assert len(shell) > 60
    for path in shell:
        assert digests[path] == hashlib.sha256(api.get(path).content).hexdigest()[:16], path


def test_the_release_name_follows_every_published_file(tmp_path, monkeypatch):
    """Phones keep their saved shell as long as this name stays the same, so it may
    not depend on a number that someone has to raise."""
    outside = tmp_path / "outside"
    outside.write_text("one")
    web = tmp_path / "web"
    (web / "shared").mkdir(parents=True)
    page, module = web / "index.html", web / "shared/a.js"
    page.write_text("page")
    module.write_text("one")
    seen = [app_module.web_release(web)[0]]
    assert set(app_module.web_release(web)[1]) == {"/", "/index.html", "/shared/a.js"}
    (web / ".DS_Store").write_text("Finder")
    (web / ".hidden").mkdir()
    (web / ".hidden/file.js").write_text("hidden")
    (web / "link.js").symlink_to(outside)
    (web / "folder").symlink_to(tmp_path, target_is_directory=True)
    assert app_module.web_release(web)[0] == seen[0]
    for change in (lambda: module.write_text("two"), lambda: module.rename(web / "shared/b.js"),
                   lambda: (web / "icon.png").write_bytes(b"\x89"), lambda: page.unlink(),
                   lambda: monkeypatch.setattr(app_module, "CONTENT_SECURITY_POLICY", "default-src 'none'")):
        change()
        seen.append(app_module.web_release(web)[0])
    assert len(set(seen)) == len(seen)


def test_the_offline_shell_is_cacheable_without_a_token(api):
    """The worker precaches these at install time, before any token exists."""
    api.headers.pop("Authorization")
    for path in ("/", "/index.html", "/app.js", "/api.js", "/styles.css",
                 "/manifest.webmanifest", "/icons/weight.png", "/sw.js"):
        assert api.get(path).status_code == 200, path


# ── grouping override over the API (the phone's "Group bars by" graph option) ──


@pytest.mark.parametrize("grouping", ["daily", "weekly", "monthly"])
def test_breakdown_accepts_every_bucket_size(api, grouping):
    subject_uid = make_subject(api)
    today = api.get("/api/context").json()["today"]
    do(api, "add_session", {
        "subject_uid": subject_uid,
        "start_time": f"{today}T10:00:00",
        "end_time": f"{today}T12:00:00",
    })
    body = api.get(f"/api/graphs/breakdown?grouping={grouping}&days=30").json()
    assert body["grouping"] == grouping
    assert sum(b["total_seconds"] for b in body["buckets"]) == 7200


def test_breakdown_refuses_a_bucket_size_it_does_not_know(api):
    assert api.get("/api/graphs/breakdown?grouping=hourly").status_code == 422


def test_breakdown_refuses_plot_windows_of_millennia_but_serves_long_history(api):
    huge = api.get("/api/graphs/breakdown?grouping=monthly&start_date=0001-01-01&end_date=9999-12-31")
    assert huge.status_code == 400
    assert "century" in huge.json()["detail"]
    decades = api.get("/api/graphs/breakdown?grouping=monthly&start_date=1990-01-01&end_date=2025-12-31")
    assert decades.status_code == 200
    assert len(decades.json()["buckets"]) == 36 * 12


def test_all_time_plot_keeps_the_last_century_when_a_session_is_dated_far_back(api):
    subject = api.post("/ops", json={"ops": [{"op_id": "a" * 16, "op": "add_subject", "params": {"name": "Odd"}}]}).json()
    uid = subject["applied"][0]["result"]["subject"]["uid"]
    for op_id, start in (("b" * 16, "0001-01-01T10:00:00"), ("c" * 16, "2010-01-01T10:00:00")):
        response = api.post("/ops", json={"ops": [{"op_id": op_id, "op": "add_session", "params": {
            "subject_uid": uid, "start_time": start, "end_time": start.replace("T10", "T11")}}]})
        assert response.status_code == 200, response.text
    body = api.get("/api/graphs/breakdown?all_time=true&grouping=monthly").json()
    assert sum(row["total_seconds"] for row in body["buckets"]) == 3600
    # About a century of months, not two millennia of them.
    assert body["buckets"][0]["date"] > "1920-01-01"
    assert len(body["buckets"]) < 1250


def test_a_month_can_be_shown_day_by_day(api):
    """The phone's Month+Days combination, end to end."""
    subject_uid = make_subject(api)
    today = date.fromisoformat(api.get("/api/context").json()["today"])
    for offset in range(20):
        day = (today - timedelta(days=offset)).isoformat()
        do(api, "add_session", {
            "subject_uid": subject_uid,
            "start_time": f"{day}T10:00:00",
            "end_time": f"{day}T11:00:00",
        })

    daily = api.get("/api/graphs/breakdown?grouping=daily&days=30").json()["buckets"]
    weekly = api.get("/api/graphs/breakdown?grouping=weekly&days=30").json()["buckets"]

    assert len(daily) == 30
    assert len(daily) > len(weekly)
    assert sum(b["total_seconds"] for b in daily) == 20 * 3600


def test_segments_carry_what_a_stacked_bar_needs(api):
    """The phone stacks by SUBJECT, so each segment must name its subject and
    colour. Summing them per subject has to reproduce the bucket total."""
    physics = make_subject(api, "Physics")
    maths = make_subject(api, "Maths")
    today = api.get("/api/context").json()["today"]
    for uid, start, end in ((physics, "09:00", "10:00"), (physics, "11:00", "12:00"),
                            (maths, "13:00", "15:00")):
        do(api, "add_session", {
            "subject_uid": uid,
            "start_time": f"{today}T{start}:00",
            "end_time": f"{today}T{end}:00",
        })

    bucket = [b for b in api.get("/api/graphs/breakdown?grouping=daily&days=2").json()["buckets"]
              if b["date"] == today][0]
    per_subject = {}
    for segment in bucket["segments"]:
        assert segment["color"].startswith("#")
        assert segment["subject_uid"]
        per_subject[segment["subject_name"]] = (
            per_subject.get(segment["subject_name"], 0) + segment["seconds"]
        )

    assert per_subject == {"Physics": 7200, "Maths": 7200}
    assert sum(per_subject.values()) == bucket["total_seconds"]


@pytest.mark.parametrize("last_day", [date(2026, 11, 3), date(2026, 1, 2), date(2024, 3, 1), date(2026, 11, 20)])
def test_a_long_bucket_returns_one_segment_per_session_not_per_subject(api, last_day):
    """Pins the shape the phone has to aggregate: the API deliberately returns
    a segment per session, which is why the phone sums them per subject before
    drawing. Without that, a month of many sessions rendered every bar the same
    height."""
    subject_uid = make_subject(api)
    for offset in range(5):
        day = (last_day - timedelta(days=offset)).isoformat()
        for hour in (9, 11, 14):
            do(api, "add_session", {
                "subject_uid": subject_uid,
                "start_time": f"{day}T{hour:02d}:00:00",
                "end_time": f"{day}T{hour + 1:02d}:00:00",
            })

    # days=30 with monthly grouping deliberately means the current whole
    # month, which excludes some of these rows near a month boundary. This
    # test targets segment identity, so pin the exact input window instead.
    buckets = api.get("/api/graphs/breakdown", params={
        "grouping": "monthly", "start_date": (last_day - timedelta(days=4)).isoformat(),
        "end_date": last_day.isoformat(),
    }).json()["buckets"]
    segments = [s for b in buckets for s in b["segments"]]
    assert len(segments) == 15
    assert len({s["subject_uid"] for s in segments}) == 1


def test_the_heatmap_endpoint_is_gone(api):
    """Removed on purpose; the bar chart and agenda cover the same ground."""
    assert api.get("/api/graphs/heatmap").status_code == 404
