"""The rare moments of a sync: an edit during a download, odd answers of the server, and drift that a count cannot see.

Written on 25 December 2026 after a run with small mistakes on purpose: 60 of 144 in engine.py and integrity.py went unnoticed.
"""

import uuid
from datetime import datetime, timedelta

import pytest

pytest.importorskip("fastapi.testclient", reason="server extras not installed")

from jobtracker.sync import integrity, state  # noqa: E402
from jobtracker.sync.client import SyncError  # noqa: E402
from jobtracker.sync.engine import SyncResult  # noqa: E402
from tests.support.sync import server_add_subject, world  # noqa: E402,F401


def names(w):
    return [r[0] for r in w.mirror.connection.execute("SELECT name FROM tasks ORDER BY name")]


def queue(w, name):
    state.enqueue(w.mirror.connection, "add_goal", {"name": name})


def during(w, call, action):
    """Run ``action`` once, after the answer of ``call`` and before the mirror uses it."""
    real, done = getattr(w.client, call), []

    def wrapped(*args, **kwargs):
        answer = real(*args, **kwargs)
        if not done:
            done.append(1)
            action()
        return answer

    setattr(w.client, call, wrapped)


def test_an_edit_during_the_download_postpones_it(world):
    server_add_subject(world, "Physics")
    before = state.last_seq(world.mirror.connection)
    during(world, "pull", lambda: queue(world, "Precious"))

    result = world.engine.sync()

    assert result.ok and result.pending == 1 and result.applied == 0
    assert "new local edits are waiting; pull postponed" in result.messages
    assert names(world) == [] and state.last_seq(world.mirror.connection) == before
    # The next pass sends the edit first and then brings everything in.
    result = world.engine.sync()
    assert (result.ok, result.pushed, result.pending) == (True, 1, 0)
    assert names(world) == ["Physics"]


@pytest.mark.parametrize("moment", ["before", "during"])
def test_an_edit_postpones_a_full_download_too(world, moment):
    server_add_subject(world, "Physics")
    world.engine.sync()
    if moment == "before":
        queue(world, "Precious")
    else:
        during(world, "snapshot", lambda: queue(world, "Precious"))
    result = SyncResult()
    assert world.engine.full_resync(result) is False
    assert result.repaired is False and names(world) == ["Physics"]
    assert any("postponed" in m for m in result.messages)
    assert state.pending_count(world.mirror.connection) == 1


@pytest.mark.parametrize("applied", [
    "text", None, [{}], [{"op_id": "another"}], ["text"], "too many",
])
def test_an_odd_acknowledgement_drops_nothing(world, applied):
    queue(world, "One")
    op_id = state.pending(world.mirror.connection)[0]["op_id"]
    answer = [{"op_id": op_id}, {"op_id": op_id}] if applied == "too many" else applied
    world.client.send_ops = lambda ops, device_id="": {"applied": answer}

    result = world.engine.sync()

    assert result.ok is False and result.pushed == 0 and result.pending == 1
    assert "acknowledge" in result.error and result.summary().startswith("Stuck: server")
    assert state.pending(world.mirror.connection)[0]["op_id"] == op_id


def test_half_an_acknowledgement_keeps_the_other_half(world):
    queue(world, "One")
    queue(world, "Two")
    first, second = (o["op_id"] for o in state.pending(world.mirror.connection))
    world.client.send_ops = lambda ops, device_id="": {"applied": [{"op_id": first}]}
    result = world.engine.sync()
    assert (result.ok, result.pushed, result.pending) == (False, 1, 1)
    assert [o["op_id"] for o in state.pending(world.mirror.connection)] == [second]


def test_the_last_change_of_a_row_counts_in_whatever_order_it_comes(world):
    uid = server_add_subject(world, "Physics")
    real = world.client.pull(0)
    table = next(c["table"] for c in real["changes"] if c["uid"] == uid)
    row = next(c["row"] for c in real["changes"] if c["uid"] == uid)
    page = [{"seq": s, "table": table, "uid": uid, "op": "upsert", "row": {**row, "name": n}} for s, n in ((3, "Newest"), (1, "Oldest"), (2, "Middle"))]
    result = SyncResult()
    world.client.pull = lambda since, limit=5000: {"changes": page, "seq": 3, "head": 3, "more": False}
    assert world.engine.pull(result) is True
    assert names(world) == ["Newest"] and (result.applied, result.deleted) == (1, 0)


def test_a_cursor_that_does_not_move_stops_the_pull(world):
    for answer in ({"changes": [], "seq": 0, "more": True}, {"changes": [], "seq": -1, "more": False}):
        world.client.pull = lambda since, limit=5000, a=answer: a
        with pytest.raises(SyncError, match="non-advancing"):
            world.engine.pull(SyncResult())


def test_the_same_number_of_other_rows_is_found_by_the_tenth_quiet_pass(world):
    server_add_subject(world, "Physics")
    world.engine.sync()
    world.mirror.connection.execute("UPDATE tasks SET uid = ?", (str(uuid.uuid4()),))
    world.mirror.connection.commit()

    passes = [world.engine.sync() for _ in range(10)]

    repaired = [n for n, r in enumerate(passes, start=2) if r.repaired]
    assert repaired == [10], "the first pass was before the damage, so the tenth pass reads every uid"
    assert "subjects: same row count, different rows" in passes[8].messages
    assert world.engine.verify(SyncResult(), deep=True) is True
    assert names(world) == ["Physics"]


def test_a_broken_counter_of_quiet_passes_starts_again(world):
    state.set_value(world.mirror.connection, state.QUIET_PASSES, "text")
    assert world.engine._due_for_periodic_check(every=2) is False
    assert world.engine._due_for_periodic_check(every=2) is True
    assert world.engine._due_for_periodic_check(every=2) is False


def test_a_snapshot_with_a_row_without_identity_changes_nothing(world):
    server_add_subject(world, "Physics")
    world.engine.sync()
    real = world.client.snapshot()
    table = next(k for k, v in real.items() if isinstance(v, list) and v)
    for uid in (None, "", 7):
        world.client.snapshot = lambda u=uid: {**real, table: [{**real[table][0], "uid": u}]}
        with pytest.raises(SyncError, match="without an identity"):
            world.engine.full_resync(SyncResult())
        assert names(world) == ["Physics"]
    world.client.snapshot = lambda: {k: v for k, v in real.items() if k != table}
    with pytest.raises(SyncError, match="incomplete"):
        world.engine.full_resync(SyncResult())
    assert names(world) == ["Physics"]


@pytest.mark.parametrize("seconds, warned", [(0, False), (299, False), (300, False), (301, True), (-301, True)])
def test_the_clock_may_differ_five_minutes(seconds, warned):
    now, result = datetime(2026, 12, 25, 8), SyncResult()
    integrity.check_clock({"server_time": (now + timedelta(seconds=seconds)).isoformat()}, result, clock=lambda: now)
    assert result.messages == (["server clock is 5 min from this machine's; sessions will be recorded at the wrong time"] if warned else [])


@pytest.mark.parametrize("stamp", [None, "", "no time"])
def test_a_missing_clock_is_no_complaint(stamp):
    result = SyncResult()
    integrity.check_clock({"server_time": stamp}, result)
    assert result.messages == []


def test_a_table_this_version_does_not_know_is_no_drift(world):
    report = world.client.integrity(deep=True)
    report["tables"]["future_things"] = {"count": 5, "hash": "x"}
    world.client.integrity = lambda deep=False: report
    assert world.engine.verify(SyncResult(), deep=True) is True


@pytest.mark.parametrize("fields, text", [
    ({"offline": True}, "Offline"),
    ({"offline": True, "pending": 2}, "Offline — 2 change(s) waiting"),
    ({"blocked_reason": "no such subject", "error": "x"}, "Stuck: no such subject"),
    ({"error": "disk full"}, "Sync failed: disk full"),
    ({}, "Sync failed: unknown error"),
    ({"ok": True}, "Up to date"),
    ({"ok": True, "pending": 1}, "1 change(s) waiting"),
    ({"ok": True, "pushed": 1, "applied": 2, "deleted": 3, "repaired": True}, "Up to date (sent 1, updated 2, removed 3, re-downloaded)"),
])
def test_the_line_in_settings(fields, text):
    assert SyncResult(**fields).summary() == text
