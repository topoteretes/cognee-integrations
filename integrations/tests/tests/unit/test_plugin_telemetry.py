"""Anonymous usage telemetry (``_telemetry.py``, Claude Code, Codex and Cursor).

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
from utils.suites import CLAUDE, CODEX, CURSOR

#: The plugins that ship ``_telemetry.py``, and the ``HOST`` each copy names.
TELEMETRY_HOSTS = {CLAUDE.name: "claude-code", CODEX.name: "codex", CURSOR.name: "cursor"}


@pytest.fixture
def tm(suite, isolated_modules, monkeypatch):
    if suite.name not in TELEMETRY_HOSTS:
        pytest.skip("telemetry ships with Claude Code, Codex and Cursor")
    module = isolated_modules(suite, "_telemetry")
    for name in (
        "TELEMETRY_DISABLED",
        "ENV",
        "TRACKING_ID",
        "CLAUDE_CODE_ENTRYPOINT",
        "CLAUDE_CODE_DESKTOP_APP_VERSION",
    ):
        monkeypatch.delenv(name, raising=False)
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
    assert properties["plugin"] == tm.HOST and properties["telemetry_origin"] == "plugin"
    assert properties["platform"] == tm.HOST and properties["entrypoint"] == ""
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


def test_session_events_carry_flags_and_counters(tm, suite):
    if suite.name != CLAUDE.name:
        pytest.skip("only Claude Code keeps session counters")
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


def test_hosts_without_counters_still_send_both_events(tm, suite):
    if suite.name == CLAUDE.name:
        pytest.skip("Claude Code keeps session counters")
    tm.session_started("startup")
    tm.session_ended("host-session-1")
    started, ended = (row["event"] for row in queued(tm))
    assert started["properties"]["source"] == "startup"
    assert started["properties"]["mode"] in ("local", "cloud")
    # Codex has the coding memory switch; Cursor does not, so it is left out.
    assert ("coding_memory" in started["properties"]) == (suite.name == CODEX.name)
    assert ended["event_name"] == "Plugin Session Ended"
    assert ended["properties"]["platform"] == tm.HOST
    assert "recalls" not in ended["properties"]
    assert not [entry for entry in tm.logged if entry[0] == "telemetry_send_failed"]


def test_each_plugin_names_its_own_host(tm, suite):
    assert tm.HOST == TELEMETRY_HOSTS[suite.name]
    assert tm.payload("x", {})["properties"]["plugin_version"]  # read from its plugin.json


@pytest.mark.parametrize(
    "entrypoint,desktop_version,platform,sent_entrypoint",
    [
        ("cli", "", "claude-code", "cli"),
        ("claude-vscode", "", "claude-code", "claude-vscode"),
        ("sdk-py", "", "claude-code", "sdk-py"),
        ("claude-desktop", "", "claude-desktop", "claude-desktop"),
        ("local-agent", "1.2.3", "claude-desktop", "local-agent"),
        ("", "", "claude-code", ""),
        ("Not A Name; /Users/someone", "", "claude-code", ""),  # not a short lowercase name
        ("x" * 40, "", "claude-code", ""),
    ],
)
def test_claude_code_reports_the_app_that_runs_it(
    tm, suite, monkeypatch, entrypoint, desktop_version, platform, sent_entrypoint
):
    if suite.name != CLAUDE.name:
        pytest.skip("Claude Code sets CLAUDE_CODE_ENTRYPOINT")
    monkeypatch.setenv("CLAUDE_CODE_ENTRYPOINT", entrypoint)
    if desktop_version:
        monkeypatch.setenv("CLAUDE_CODE_DESKTOP_APP_VERSION", desktop_version)
    properties = tm.payload("x", {})["properties"]
    assert (properties["platform"], properties["entrypoint"]) == (platform, sent_entrypoint)


def test_other_hosts_ignore_claude_code_variables(tm, suite, monkeypatch):
    if suite.name == CLAUDE.name:
        pytest.skip("Claude Code reads them")
    # A Codex or Cursor session started from a Claude Code terminal inherits these.
    monkeypatch.setenv("CLAUDE_CODE_ENTRYPOINT", "claude-desktop")
    monkeypatch.setenv("CLAUDE_CODE_DESKTOP_APP_VERSION", "1.2.3")
    properties = tm.payload("x", {})["properties"]
    assert (properties["platform"], properties["entrypoint"]) == (tm.HOST, "")


def test_an_event_property_cannot_override_the_platform(tm):
    properties = tm.payload("x", {"platform": "local", "entrypoint": "cloud"})["properties"]
    assert (properties["platform"], properties["entrypoint"]) == (tm.HOST, "")


def test_the_copies_differ_only_in_host():
    """One module, three copies: ``HOST`` is the only line that may differ."""
    copies = {
        name: (suite.scripts_dir / "_telemetry.py").read_text(encoding="utf-8")
        for name, suite in ((s.name, s) for s in (CLAUDE, CODEX, CURSOR))
    }
    normalized = {
        name: text.replace(f'HOST = "{TELEMETRY_HOSTS[name]}"', 'HOST = "<host>"', 1)
        for name, text in copies.items()
    }
    assert len(set(normalized.values())) == 1


def test_a_failure_never_reaches_the_hook(tm, monkeypatch):
    monkeypatch.setattr(tm, "payload", lambda *a: 1 / 0)
    tm.send("x", {})
    assert tm.logged[-1][0] == "telemetry_record_failed"
