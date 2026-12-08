"""Usage telemetry (``_telemetry.py``, Claude Code, Codex, Cursor and Antigravity).

Same contract as the cognee SDK: on unless ``TELEMETRY_DISABLED`` is set, off
under ``ENV=test``/``dev``, events posted as a JSON list. The tests pin what an
event may carry (never text), that a hook only queues and only from the session
after the one that showed the notice, which ids an event carries (the plugin's
own, and the SDK's machine id when the SDK has created one), and what a flush
keeps or drops. The proxy is faked at
``_telemetry._post`` and the detached flush at ``subprocess.Popen``: no test
reaches the network.
"""

from __future__ import annotations

import io
import json
import os
import sys
import types
import uuid

import pytest
from utils.isolation import DETERMINISTIC_ENV
from utils.suites import ANTIGRAVITY, CLAUDE, CODEX, CURSOR

#: The plugins that ship ``_telemetry.py``, and the ``HOST`` each copy names.
TELEMETRY_HOSTS = {
    CLAUDE.name: "claude-code",
    CODEX.name: "codex",
    CURSOR.name: "cursor",
    ANTIGRAVITY.name: "antigravity",
}


@pytest.fixture
def tm(suite, isolated_modules, monkeypatch):
    if suite.name not in TELEMETRY_HOSTS:
        pytest.skip("this plugin ships no telemetry")
    module = isolated_modules(suite, "_telemetry")
    for name in (
        "TELEMETRY_DISABLED",
        "ENV",
        "TRACKING_ID",
        "CLAUDE_CODE_ENTRYPOINT",
        "CLAUDE_CODE_DESKTOP_APP_VERSION",
        "COGNEE_SESSION_KEY",
        "COGNEE_SESSION_REF",
        "COGNEE_BASE_URL",
        "COGNEE_SERVICE_URL",
        "COGNEE_BACKEND",
    ):
        monkeypatch.delenv(name, raising=False)
    module.posted = []
    module.spawned = []
    module.logged = []
    module.answer = 200

    def post(events):
        module.posted.append(events)
        return module.answer

    module.real_post = module._post
    monkeypatch.setattr(module, "_post", post)
    monkeypatch.setattr(module.subprocess, "Popen", lambda *a, **k: module.spawned.append(a[0]))
    monkeypatch.setattr(module, "hook_log", lambda *a: module.logged.append(a))
    assert module.first_run_notice() == module.NOTICE  # the user has been told
    module._notice_shown_in_this_run = False  # ... in an earlier session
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
    assert properties["session_token"] == ""  # no session key was given
    assert not {"cwd", "prompt", "files"} & set(properties)
    assert "secret-project" not in json.dumps(event) and "login" not in json.dumps(event)
    # The hook only queued it and started the detached flush.
    assert tm.posted == [] and len(tm.spawned) == 1 and tm.spawned[0][-1] == "--flush"


def test_an_event_carries_the_plugin_id_and_the_sdks_machine_id_when_there_is_one(tm, monkeypatch):
    first = tm.payload("x", {})
    again = tm.payload("x", {})
    identity = first["anonymous_id"]
    assert uuid.UUID(identity) and again["anonymous_id"] == identity
    home = tm.Path.home()
    assert (home / ".cognee-plugin" / ".plugin_id").read_text() == identity
    # Without a machine id of the SDK, every id field holds the plugin id, and
    # the plugin does not create the SDK's file.
    assert first["user_properties"] == {"persistent_id": identity}
    assert first["properties"]["persistent_id"] == identity
    assert not (home / ".cognee" / ".persistent_id").exists()
    # With one, the event carries it, so the plugin and the SDK count as one install.
    (home / ".cognee").mkdir(exist_ok=True)
    (home / ".cognee" / ".persistent_id").write_text("sdk-machine-id\n")
    linked = tm.payload("x", {})
    assert linked["user_properties"] == {"persistent_id": "sdk-machine-id"}
    assert linked["properties"]["persistent_id"] == "sdk-machine-id"
    assert linked["anonymous_id"] == identity
    assert (home / ".cognee" / ".persistent_id").read_text() == "sdk-machine-id\n"
    # TRACKING_ID is the id of the plugin, as it is the id of the SDK.
    monkeypatch.setenv("TRACKING_ID", "fixed")
    assert tm.payload("x", {})["anonymous_id"] == "fixed"


def test_an_install_that_has_an_anon_id_keeps_it(tm):
    root = tm.Path.home() / ".cognee-plugin"
    root.mkdir(parents=True, exist_ok=True)
    (root / ".anon_id").write_text("11111111-2222-4333-8444-555555555555\n")
    assert tm.plugin_id() == "11111111-2222-4333-8444-555555555555"
    assert (root / ".plugin_id").read_text() == "11111111-2222-4333-8444-555555555555"


def test_the_events_of_a_session_share_a_token(tm, monkeypatch):
    one = tm.payload("x", {}, "host-session-1")["properties"]["session_token"]
    again = tm.payload("y", {}, "host-session-1")["properties"]["session_token"]
    other = tm.payload("x", {}, "host-session-2")["properties"]["session_token"]
    assert uuid.UUID(one) and one == again and one != other
    assert "host-session-1" not in json.dumps(tm.payload("x", {}, "host-session-1"))
    # The SDK fingerprints a session id under a public namespace; this is not that.
    assert one != str(uuid.uuid5(uuid.NAMESPACE_OID, "host-session-1"))
    # An id that is not a UUID still gives a token.
    monkeypatch.setenv("TRACKING_ID", "not a uuid")
    assert uuid.UUID(tm.session_token("host-session-1")) and tm.session_token("") == ""


def test_the_session_token_cannot_be_recomputed_from_an_event(tm):
    """The plugin id is sent with every event. A token derived from it could be
    recomputed by anyone holding the events and a session id (the Cognee server
    holds them in cloud mode), so the namespace is a secret that is never sent."""
    event = tm.payload("x", {}, "host-session-1")
    token = event["properties"]["session_token"]
    sent_id = event["anonymous_id"]
    assert token != str(uuid.uuid5(uuid.UUID(sent_id), "host-session-1"))
    secret_file = tm.Path.home() / ".cognee-plugin" / ".session_secret"
    secret = secret_file.read_text().strip()
    assert uuid.UUID(secret) and secret not in json.dumps(event)
    assert token == str(uuid.uuid5(uuid.UUID(secret), "host-session-1"))
    if os.name == "posix":
        assert secret_file.stat().st_mode & 0o777 == 0o600


def test_the_notice_creates_the_session_secret_before_anything_is_queued(tm):
    """Created by the session that shows the notice, which queues nothing, so two
    processes of a later session cannot each create one and split its token."""
    assert (tm.Path.home() / ".cognee-plugin" / ".session_secret").is_file()


def test_without_a_stored_secret_an_event_carries_no_token(tm, monkeypatch):
    monkeypatch.setattr(tm, "_stored_id", lambda *a, **k: "unknown-anonymous-id")
    assert tm.session_token("host-session-1") == ""


def test_a_damaged_id_file_is_replaced_not_fatal(tm):
    """An id file that is not UTF-8 used to raise inside every payload, so no
    event was ever queued again."""
    path = tm.Path.home() / ".cognee-plugin" / ".plugin_id"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"\xff\xfe\x00garbage")
    assert tm.record("Plugin Session Started", {}, "host-session-1")
    new_id = path.read_text(encoding="utf-8").strip()
    assert uuid.UUID(new_id) and queued(tm)[0]["event"]["anonymous_id"] == new_id


def test_nothing_is_queued_before_the_notice_or_for_the_session_that_shows_it(tm, monkeypatch):
    tm._notice_marker().unlink()
    tm.send("Plugin Session Started", {"mode": "local"}, "first-session")
    assert queued(tm) == [] and tm.spawned == []
    assert not (tm.Path.home() / ".cognee-plugin" / ".plugin_id").exists()
    monkeypatch.setenv("COGNEE_SESSION_KEY", "first-session")
    monkeypatch.setenv("COGNEE_SESSION_REF", "first-session")
    assert tm.first_run_notice() == tm.NOTICE
    assert "TELEMETRY_DISABLED=1" in tm.NOTICE and "Never sent" in tm.NOTICE
    assert tm.first_run_notice() == ""  # once
    # The hook run that shows the notice sends nothing ...
    tm.send("Plugin Session Started", {"mode": "local"}, "first-session")
    assert queued(tm) == [] and tm.spawned == []
    # ... and neither do the session-end hook and the exit watcher of that
    # session, which are other processes.
    tm._notice_shown_in_this_run = False
    tm.session_ended("first-session")
    assert queued(tm) == [] and tm.spawned == []
    # Telemetry starts with the next session.
    tm.send("Plugin Session Started", {"mode": "local"}, "second-session")
    assert len(queued(tm)) == 1 and len(tm.spawned) == 1


def test_an_install_that_opted_out_gets_no_notice(tm, monkeypatch):
    tm._notice_marker().unlink()
    monkeypatch.setenv("TELEMETRY_DISABLED", "1")
    assert tm.first_run_notice() == "" and not tm.notice_shown()


def test_session_start_shows_the_notice_once(suite, hook_module, monkeypatch):
    if suite.name not in TELEMETRY_HOSTS:
        pytest.skip("this plugin ships no telemetry")
    start = hook_module(suite, "session-start.py")
    monkeypatch.delenv("TELEMETRY_DISABLED", raising=False)
    monkeypatch.delenv("ENV", raising=False)
    shown = start._apply_telemetry_notice({"systemMessage": "earlier"})
    assert shown["systemMessage"].startswith("earlier\n\nCognee: this plugin now sends")
    assert "TELEMETRY_DISABLED=1" in shown["hookSpecificOutput"]["systemMessage"]
    assert start._apply_telemetry_notice({}) == {}


def test_the_exit_watcher_sends_the_end_event_of_the_session_open_last(
    suite, hook_module, monkeypatch, tmp_path
):
    """A host may not run SessionEnd, so the watcher sends the end event too.
    One watcher serves every session of a host process: it names the session
    SessionStart recorded last, not the one it was started with. Cursor starts
    a watcher for each chat, so there the start argument is the session."""
    if suite.name not in TELEMETRY_HOSTS:
        pytest.skip("this plugin ships no telemetry")
    watcher = hook_module(suite, "exit-watcher.py")
    pidfile = tmp_path / "4242.pid"
    pidfile.with_suffix(".session").write_text("session-b\n", encoding="utf-8")
    bootstrap = {
        "parent_pid": 4242,
        "session_id": "session-123",
        "session_key": "session-a",
        "pidfile": str(pidfile),
    }
    monkeypatch.setattr(watcher.sys, "argv", ["exit-watcher.py", json.dumps(bootstrap)])
    monkeypatch.setattr(watcher, "_pid_alive", lambda pid: False)
    monkeypatch.setattr(watcher, "_spawn_sync", lambda *a, **k: None)
    ended = []
    fake = types.SimpleNamespace(session_ended=ended.append)
    monkeypatch.setitem(sys.modules, "_telemetry", fake)

    watcher.main()

    assert ended == ["session-a" if suite.name == CURSOR.name else "session-b"]
    # A compaction is not the end of a session.
    compact = suite.scripts_dir / "pre-compact.py"
    assert not compact.exists() or "_telemetry" not in compact.read_text(encoding="utf-8")


def test_session_start_records_its_key_for_the_exit_watcher(suite, hook_module, monkeypatch):
    if suite.name not in TELEMETRY_HOSTS or suite.name == CURSOR.name:
        pytest.skip("one watcher for each chat, or no telemetry")
    start = hook_module(suite, "session-start.py")
    monkeypatch.setattr(start.subprocess, "Popen", lambda *a, **k: types.SimpleNamespace(pid=1))
    for key in ("session-a", "session-b"):
        start._spawn_exit_watcher("session-123", "test-dataset", session_key=key)
    (recorded,) = start._EXIT_WATCHERS_DIR.glob("*.session")
    assert recorded.read_text(encoding="utf-8") == "session-b"


@pytest.mark.parametrize(
    "script,helper,arguments",
    [
        ("session-start.py", "_send_session_started", ({"source": "startup"},)),
        ("sync-session-to-graph.py", "_send_session_ended", ()),
    ],
)
def test_a_failed_import_of_the_module_never_stops_a_hook(
    suite, hook_module, monkeypatch, script, helper, arguments
):
    if suite.name not in TELEMETRY_HOSTS:
        pytest.skip("this plugin ships no telemetry")
    hook = hook_module(suite, script)
    logged = []
    monkeypatch.setattr(hook, "hook_log", lambda *a: logged.append(a))
    monkeypatch.setitem(sys.modules, "_telemetry", None)  # ``import _telemetry`` now raises
    getattr(hook, helper)(*arguments)
    assert [entry[0] for entry in logged] == ["telemetry_send_failed"]


def test_session_start_says_when_a_running_server_still_sends(suite, hook_module, monkeypatch):
    """The switch reaches a local server only when it starts. With telemetry off,
    SessionStart names a running server that was started with it on."""
    if suite.name not in TELEMETRY_HOSTS:
        pytest.skip("this plugin ships no telemetry")
    start = hook_module(suite, "session-start.py")
    for name in ("COGNEE_BASE_URL", "COGNEE_SERVICE_URL", "COGNEE_BACKEND", "ENV"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("TELEMETRY_DISABLED", "1")
    common = sys.modules["_plugin_common"]
    port = common.urllib.parse.urlparse(common._local_api_url()).port
    # No record of the server, or one that does not say: nothing to tell.
    assert start._apply_telemetry_notice({}) == {}
    common.write_server_pidfile(port, os.getpid())
    assert start._apply_telemetry_notice({}) == {}
    # Started with telemetry off: nothing to tell either.
    common.write_server_pidfile(port, os.getpid(), telemetry=False)
    assert start._apply_telemetry_notice({}) == {}
    common.write_server_pidfile(port, os.getpid(), telemetry=True)
    shown = start._apply_telemetry_notice({})["systemMessage"]
    assert f"pid {os.getpid()}" in shown and "until it restarts" in shown
    # With telemetry on there is no mismatch; the one-time notice is shown.
    monkeypatch.delenv("TELEMETRY_DISABLED")
    assert "until it restarts" not in start._apply_telemetry_notice({})["systemMessage"]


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
    assert not (tm.Path.home() / ".cognee-plugin" / ".plugin_id").exists()


def test_turning_it_off_empties_what_was_queued(tm, monkeypatch):
    tm.record("Plugin Session Started", {})
    monkeypatch.setenv("TELEMETRY_DISABLED", "1")
    assert tm.flush() == {"sent": 0, "kept": 0, "dropped": 1}
    assert queued(tm) == [] and tm.posted == []


def test_the_post_uses_the_shared_tls_context_and_names_a_failure(tm, monkeypatch):
    """A Python without root certificates fails every post under the default
    context; the plugin's other HTTPS calls pass ``_https_context()``."""
    monkeypatch.setattr(tm, "_post", tm.real_post)
    calls = []

    def refused(request, **kwargs):
        calls.append(kwargs)
        raise tm.urllib.error.URLError(ConnectionRefusedError("no route"))

    monkeypatch.setattr(tm.urllib.request, "urlopen", refused)
    tm.record("Plugin Session Ended", {"recalls": 1})
    assert tm.flush() == {"sent": 0, "kept": 1, "dropped": 0}
    assert calls[0]["context"] is tm._https_context() and calls[0]["timeout"] == tm.REQUEST_TIMEOUT
    assert tm.logged[-1] == (
        "telemetry_flushed",
        {"sent": 0, "kept": 1, "dropped": 0, "error": "ConnectionRefusedError"},
    )


def test_a_redirected_post_is_not_counted_as_sent(tm, monkeypatch):
    """urllib follows a 302 as a GET, so a captive portal answers 200 for the
    proxy. The answer is not the proxy's: the batch stays queued."""
    monkeypatch.setattr(tm, "_post", tm.real_post)

    class Portal:
        status = 200

        def geturl(self):
            return "http://portal.example/login"

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    monkeypatch.setattr(tm.urllib.request, "urlopen", lambda request, **kwargs: Portal())
    tm.record("Plugin Session Ended", {"recalls": 1})
    assert tm.flush() == {"sent": 0, "kept": 1, "dropped": 0}
    assert tm.logged[-1] == (
        "telemetry_flushed",
        {"sent": 0, "kept": 1, "dropped": 0, "error": "Redirected"},
    )


def test_a_post_the_proxy_answers_itself_is_sent(tm, monkeypatch):
    monkeypatch.setattr(tm, "_post", tm.real_post)

    class Proxy:
        status = 200

        def geturl(self):
            return tm.PROXY_URL

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    monkeypatch.setattr(tm.urllib.request, "urlopen", lambda request, **kwargs: Proxy())
    tm.record("Plugin Session Ended", {"recalls": 1})
    assert tm.flush() == {"sent": 1, "kept": 0, "dropped": 0}


def test_a_damaged_queue_line_is_dropped_not_fatal(tm):
    """A row whose ``queued_at`` is not a number used to raise in every flush,
    so nothing was sent again and the queue only grew."""
    tm.record("good", {})
    good = tm._queue().read_text()
    tm._queue().write_text(
        json.dumps({"queued_at": "yesterday", "event": {}})
        + "\n"
        + json.dumps({"queued_at": {"a": 1}, "event": {}})
        + "\n"
        + good
    )
    assert tm.flush() == {"sent": 1, "kept": 0, "dropped": 2}
    assert [event["event_name"] for event in tm.posted[0]] == ["good"]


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
        (429, {"sent": 0, "kept": 2, "dropped": 0}),  # rate limited: not now
        (408, {"sent": 0, "kept": 2, "dropped": 0}),
        (307, {"sent": 0, "kept": 2, "dropped": 0}),  # a redirect urllib did not follow
        (400, {"sent": 0, "kept": 0, "dropped": 2}),  # rejected for good
    ],
)
def test_flush_keeps_what_the_proxy_did_not_answer(tm, answer, expected):
    tm.record("a", {})
    tm.record("b", {})
    tm.answer = answer
    assert tm.flush() == expected
    assert len(queued(tm)) == expected["kept"]


def test_a_hook_can_queue_while_a_flush_waits_for_the_proxy(tm, monkeypatch):
    tm.record("first", {})
    during = []

    def slow_post(events):
        # The proxy has not answered yet: another hook records an event.
        during.append(tm.record("second", {}))
        return 200

    monkeypatch.setattr(tm, "_post", slow_post)
    assert tm.flush() == {"sent": 1, "kept": 0, "dropped": 0}
    assert during == [True]
    assert [row["event"]["event_name"] for row in queued(tm)] == ["second"]


def test_unsent_events_go_back_in_front_of_newer_ones(tm, monkeypatch):
    tm.record("first", {})

    def unreachable(events):
        tm.record("second", {})
        return None

    monkeypatch.setattr(tm, "_post", unreachable)
    assert tm.flush() == {"sent": 0, "kept": 1, "dropped": 0}
    assert [row["event"]["event_name"] for row in queued(tm)] == ["first", "second"]
    assert not tm._sending().exists()


def test_a_flush_that_died_leaves_its_events_for_the_next_one(tm):
    tm.record("taken", {})
    tm._queue().replace(tm._sending())  # a flush moved them out and was killed
    tm.record("newer", {})
    assert tm.flush() == {"sent": 2, "kept": 0, "dropped": 0}
    assert [event["event_name"] for event in tm.posted[0]] == ["taken", "newer"]
    assert queued(tm) == [] and not tm._sending().exists()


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


def test_session_events_carry_flags_and_counters(tm, suite, monkeypatch):
    if suite.name != CLAUDE.name:
        pytest.skip("only Claude Code keeps session counters")
    import _session_stats as stats

    monkeypatch.setenv("COGNEE_SESSION_KEY", "host-session-1")
    monkeypatch.setenv("COGNEE_SESSION_REF", "host-session-1")
    stats.update("host-session-1", recalls=4, hits=3, saves=2)
    tm.session_started("resume")
    tm.session_ended("host-session-1")
    started, ended = (row["event"] for row in queued(tm))
    assert started["event_name"] == "Plugin Session Started"
    assert started["properties"]["source"] == "resume"
    assert started["properties"]["mode"] == "local"
    assert isinstance(started["properties"]["coding_memory"], bool)
    assert ended["event_name"] == "Plugin Session Ended"
    assert (ended["properties"]["recalls"], ended["properties"]["hits"]) == (4, 3)
    assert set(stats.COUNTERS) <= set(ended["properties"])
    # One session: the same token on its start and its end.
    token = started["properties"]["session_token"]
    assert token and ended["properties"]["session_token"] == token
    # Resumed and ended again: the totals so far under the same token, so the
    # receiver keeps the latest event and counts nothing twice.
    stats.update("host-session-1", recalls=2)
    tm.session_ended("host-session-1")
    again = queued(tm)[-1]["event"]["properties"]
    assert (again["recalls"], again["session_token"]) == (6, token)


def test_hosts_without_counters_still_send_both_events(tm, suite, monkeypatch):
    if suite.name == CLAUDE.name:
        pytest.skip("Claude Code keeps session counters")
    monkeypatch.setenv("COGNEE_SESSION_KEY", "host-session-1")
    monkeypatch.setenv("COGNEE_SESSION_REF", "host-session-1")
    tm.session_started("startup")
    tm.session_ended("host-session-1")
    started, ended = (row["event"] for row in queued(tm))
    assert started["properties"]["source"] == "startup"
    assert started["properties"]["mode"] == "local"
    assert started["properties"]["session_token"] == ended["properties"]["session_token"] != ""
    # Codex has the coding memory switch; Cursor and Antigravity do not, so it is left out.
    assert ("coding_memory" in started["properties"]) == (suite.name == CODEX.name)
    assert ended["event_name"] == "Plugin Session Ended"
    assert ended["properties"]["platform"] == tm.HOST
    assert "recalls" not in ended["properties"]
    assert not [entry for entry in tm.logged if entry[0] == "telemetry_send_failed"]


@pytest.mark.parametrize(
    "url,backend,mode",
    [
        ("", "", "local"),
        # What SessionStart leaves in the environment for a default local install.
        ("http://localhost:8011", "", "local"),
        ("http://127.0.0.1:8011", "", "local"),
        ("https://tenant.aws.cognee.ai", "", "cloud"),
        ("https://tenant.aws.cognee.ai", "local", "local"),
        ("", "cloud", "cloud"),
    ],
)
def test_mode_is_cloud_only_for_a_server_on_another_machine(tm, monkeypatch, url, backend, mode):
    if url:
        monkeypatch.setenv("COGNEE_BASE_URL", url)
    if backend:
        monkeypatch.setenv("COGNEE_BACKEND", backend)
    tm.session_started("startup")
    assert queued(tm)[0]["event"]["properties"]["mode"] == mode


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
    # A session of another host started from a Claude Code terminal inherits these.
    monkeypatch.setenv("CLAUDE_CODE_ENTRYPOINT", "claude-desktop")
    monkeypatch.setenv("CLAUDE_CODE_DESKTOP_APP_VERSION", "1.2.3")
    properties = tm.payload("x", {})["properties"]
    assert (properties["platform"], properties["entrypoint"]) == (tm.HOST, "")


def test_an_event_property_cannot_override_the_platform(tm):
    properties = tm.payload("x", {"platform": "local", "entrypoint": "cloud"})["properties"]
    assert (properties["platform"], properties["entrypoint"]) == (tm.HOST, "")


def test_the_copies_differ_only_in_host():
    """One module, four copies: ``HOST`` is the only line that may differ."""
    copies = {
        name: (suite.scripts_dir / "_telemetry.py").read_text(encoding="utf-8")
        for name, suite in ((s.name, s) for s in (CLAUDE, CODEX, CURSOR, ANTIGRAVITY))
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


def test_a_codex_compaction_carries_the_token_of_its_session(suite, hook_module, monkeypatch):
    """The compact branch returns early; with coding memory off it set no
    session key, and its start event had an empty token."""
    if suite.name != CODEX.name:
        pytest.skip("only the Codex SessionStart has a compact branch")
    start = hook_module(suite, "session-start.py")
    monkeypatch.delenv("COGNEE_SESSION_KEY", raising=False)
    monkeypatch.setattr(start, "coding_memory_enabled", lambda: False)
    monkeypatch.setattr(start.sys, "argv", ["session-start.py"])
    monkeypatch.setattr(
        start.sys, "stdin", io.StringIO(json.dumps({"source": "compact", "session_id": "abc-123"}))
    )
    seen = []
    monkeypatch.setattr(
        start, "_send_session_started", lambda payload: seen.append(start.get_session_key())
    )
    start.main()
    assert seen == ["abc-123"]
