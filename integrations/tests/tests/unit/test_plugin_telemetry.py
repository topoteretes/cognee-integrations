"""Anonymous usage telemetry (``_telemetry.py``, Claude Code).

Same contract as the cognee SDK: on unless ``TELEMETRY_DISABLED`` is set, off
under ``ENV=test``/``dev``, events posted as a JSON list. The tests pin what an
event may carry (never text), that a hook only queues, and what a flush keeps
or drops. The proxy is faked at ``_telemetry._post`` and the detached flush at
``subprocess.Popen``: no test reaches the network.
"""

from __future__ import annotations

import json

import pytest
from utils.isolation import DETERMINISTIC_ENV


@pytest.fixture
def tm(suite, isolated_modules, monkeypatch):
    if suite.name != "claude-code":
        pytest.skip("telemetry ships with Claude Code")
    module = isolated_modules(suite, "_telemetry")
    monkeypatch.delenv("TELEMETRY_DISABLED", raising=False)
    monkeypatch.delenv("ENV", raising=False)
    monkeypatch.delenv("TRACKING_ID", raising=False)
    module.posted = []
    module.spawned = []
    module.logged = []
    module.answer = 200

    def post(events):
        module.posted.append(events)
        return module.answer

    monkeypatch.setattr(module, "_post", post)
    monkeypatch.setattr(module.subprocess, "Popen", lambda *a, **k: module.spawned.append(a[0]))
    monkeypatch.setattr(module, "hook_log", lambda *a: module.logged.append(a))
    return module


def queued(tm) -> list:
    path = tm._queue()
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


def test_the_suite_runs_with_telemetry_off():
    assert DETERMINISTIC_ENV["TELEMETRY_DISABLED"] == "1"


def test_an_event_has_the_sdk_shape_and_no_text(tm):
    tm.send(
        "Plugin Session Started",
        {
            "source": "startup",
            "mode": "local",
            "coding_memory": True,
            "recalls": 3,
            "cwd": "/Users/someone/secret-project",  # not in ALLOWED_TEXT
            "prompt": "fix the login bug",
            "files": ["a.py"],
        },
    )
    (item,) = queued(tm)
    event = item["event"]
    assert sorted(event) == [
        "anonymous_id",
        "event_name",
        "event_time",
        "properties",
        "user_properties",
    ]
    assert event["event_name"] == "Plugin Session Started"
    properties = event["properties"]
    assert properties["source"] == "startup" and properties["mode"] == "local"
    assert properties["coding_memory"] is True and properties["recalls"] == 3
    assert properties["plugin"] == "claude-code" and properties["telemetry_origin"] == "plugin"
    assert not {"cwd", "prompt", "files"} & set(properties)
    assert "secret-project" not in json.dumps(event) and "login" not in json.dumps(event)
    # The hook only queued it and started the detached flush.
    assert tm.posted == [] and len(tm.spawned) == 1 and tm.spawned[0][-1] == "--flush"


def test_ids_are_random_stable_and_shared_with_the_sdk(tm, monkeypatch):
    first = tm.payload("x", {})
    again = tm.payload("x", {})
    assert first["anonymous_id"] == again["anonymous_id"]
    assert first["properties"]["persistent_id"] == again["user_properties"]["persistent_id"]
    home = tm.Path.home()
    assert (home / ".cognee" / ".persistent_id").read_text() == first["properties"]["persistent_id"]
    assert (home / ".cognee-plugin" / ".anon_id").read_text() == first["anonymous_id"]
    monkeypatch.setenv("TRACKING_ID", "fixed")
    assert tm.payload("x", {})["anonymous_id"] == "fixed"


@pytest.mark.parametrize(
    "name,value", [("TELEMETRY_DISABLED", "1"), ("ENV", "test"), ("ENV", "dev")]
)
def test_off_switches_queue_and_send_nothing(tm, monkeypatch, name, value):
    monkeypatch.setenv(name, value)
    tm.send("Plugin Session Started", {"mode": "local"})
    tm.session_started("startup")
    tm.session_ended("some-session")
    assert queued(tm) == [] and tm.spawned == [] and tm.posted == []
    # Nothing is created for an install that opted out.
    assert not (tm.Path.home() / ".cognee" / ".persistent_id").exists()


def test_turning_it_off_empties_what_was_queued(tm, monkeypatch):
    tm.record("Plugin Session Started", {})
    monkeypatch.setenv("TELEMETRY_DISABLED", "1")
    assert tm.flush() == {"sent": 0, "kept": 0, "dropped": 1}
    assert queued(tm) == [] and tm.posted == []


def test_flush_posts_batches_and_empties_the_queue(tm, monkeypatch):
    monkeypatch.setattr(tm, "BATCH_SIZE", 2)
    for index in range(5):
        tm.record("Plugin Session Ended", {"recalls": index})
    assert tm.flush() == {"sent": 5, "kept": 0, "dropped": 0}
    assert [len(batch) for batch in tm.posted] == [2, 2, 1]
    assert tm.posted[0][0]["properties"]["recalls"] == 0  # the events, not the queue rows
    assert queued(tm) == []
    assert tm.logged[-1] == ("telemetry_flushed", {"sent": 5, "kept": 0, "dropped": 0})


@pytest.mark.parametrize(
    "answer,expected",
    [
        (None, {"sent": 0, "kept": 2, "dropped": 0}),  # unreachable: try again later
        (503, {"sent": 0, "kept": 2, "dropped": 0}),
        (400, {"sent": 0, "kept": 0, "dropped": 2}),  # rejected for good
    ],
)
def test_flush_keeps_what_the_proxy_did_not_answer(tm, answer, expected):
    tm.record("a", {})
    tm.record("b", {})
    tm.answer = answer
    assert tm.flush() == expected
    assert len(queued(tm)) == expected["kept"]


def test_old_and_overflowing_events_are_dropped_and_counted(tm, monkeypatch):
    tm.record("old", {})
    row = queued(tm)[0]
    row["queued_at"] -= tm.MAX_AGE_SECONDS + 60
    tm._queue().write_text(json.dumps(row) + "\nnot json\n")
    tm.record("new", {})
    tm.answer = None
    assert tm.flush() == {"sent": 0, "kept": 1, "dropped": 2}
    assert queued(tm)[0]["event"]["event_name"] == "new"

    size = len(tm._queue().read_text())
    monkeypatch.setattr(tm, "QUEUE_BYTES", size + 10)
    tm.record("newer", {})
    assert tm.flush() == {"sent": 0, "kept": 1, "dropped": 1}
    assert queued(tm)[0]["event"]["event_name"] == "newer"  # the oldest went first


def test_session_events_carry_flags_and_counters(tm):
    import _session_stats as stats

    stats.update("host-session-1", recalls=4, hits=3, saves=2)
    tm.session_started("resume")
    tm.session_ended("host-session-1")
    started, ended = (row["event"] for row in queued(tm))
    assert started["event_name"] == "Plugin Session Started"
    assert started["properties"]["source"] == "resume"
    assert started["properties"]["mode"] in ("local", "cloud")
    assert isinstance(started["properties"]["coding_memory"], bool)
    assert ended["event_name"] == "Plugin Session Ended"
    assert (ended["properties"]["recalls"], ended["properties"]["hits"]) == (4, 3)
    assert set(stats.COUNTERS) <= set(ended["properties"])


def test_a_failure_never_reaches_the_hook(tm, monkeypatch):
    monkeypatch.setattr(tm, "payload", lambda *a: 1 / 0)
    tm.send("x", {})
    assert tm.logged[-1][0] == "telemetry_record_failed"
