"""The inspector (claude-code/tools/inspector): a read-only timeline for development.

It only reads: the plugin's hook log, the server's log and the server's run listing.
These tests feed it files and a fake server and check what reaches the page.
"""

from __future__ import annotations

import importlib.util
import json
import os
import sys
from pathlib import Path

import pytest
from utils.isolation import ISOLATED_MODULES, _isolate_process_env, load_suite_module
from utils.suites import CLAUDE

INSPECTOR = (
    Path(__file__).resolve().parents[3] / "claude-code" / "tools" / "inspector" / "inspector.py"
)
SESSION = "5c492456-a515-4807-8cad-9a0d4c79a2f7"


def _load(monkeypatch, tmp_path, name: str):
    """Load the inspector under a temporary home.

    HOME and USERPROFILE (Windows) point at ``tmp_path`` and inherited COGNEE_*
    settings are scrubbed. The inspector puts claude-code's scripts on sys.path
    and imports the plugin's sanitizer (``_capture_policy``) from there: the
    path and every plugin module are put back after the test, so other suites
    bind their own copies.
    """
    _isolate_process_env(tmp_path, monkeypatch)
    monkeypatch.setenv("INSPECTOR_SERVER_URL", "http://127.0.0.1:9")
    monkeypatch.setattr(sys, "path", list(sys.path))
    for plugin_module in ISOLATED_MODULES:
        monkeypatch.delitem(sys.modules, plugin_module, raising=False)
    spec = importlib.util.spec_from_file_location(name, INSPECTOR)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def inspector(tmp_path, monkeypatch):
    module = _load(monkeypatch, tmp_path, "cognee_inspector_under_test")
    module.HOOK_LOG = tmp_path / "hook.log"
    module.SERVER_LOG = tmp_path / "server.log"
    module.HOOK_TRACE_LOG = tmp_path / "hook-trace.log"
    module.LESSON_CACHE = tmp_path / "lessons"
    module.HOOK_TRACE_SWITCH = tmp_path / "hook-trace.on"
    module.KEY_FILE = tmp_path / "api_key.json"
    module.capture_backlog = lambda: {"pending": 0, "oldest_age_seconds": None}
    return module


def _hook(event: str, detail, pid: int = 1, ts: str = "2026-11-28T13:12:35+00:00") -> str:
    return json.dumps({"ts": ts, "pid": pid, "event": event, "detail": detail})


def test_hook_events_carry_their_session_and_hide_secrets(inspector):
    inspector.HOOK_LOG.write_text(
        "\n".join(
            [
                _hook("store_session_key", {"value": SESSION}, pid=7),
                # Same hook process, no session in the line: attributed by pid.
                _hook("coding_unit_captured", {"traces": 5, "qa": 1}, pid=7),
                _hook("agent_register_failed", {"status": 403, "api_key": "sk-secret"}, pid=8),
                _hook("runtime_state_connection_lookup_failed", {"error": "timed out"}, pid=9),
                "not json at all",
            ]
        )
        + "\n"
    )
    rows = {row["title"]: row for row in inspector.snapshot()["events"]}
    assert rows["coding_unit_captured"]["session"] == SESSION
    assert rows["agent_register_failed"]["level"] == "error"
    assert rows["agent_register_failed"]["detail"]["api_key"] == "[redacted:credential]"
    assert rows["agent_register_failed"]["session"] == ""
    # A state lookup that misses is frequent and harmless: not an error row.
    assert rows["runtime_state_connection_lookup_failed"]["level"] == "info"
    assert "sk-secret" not in json.dumps(list(rows.values()))


def test_an_unnamed_event_of_a_process_that_serves_several_sessions_gets_none(inspector):
    """A hook process runs for one session, so its unnamed events take it. A
    long-lived process (the cloud worker) logs for every session: giving its
    unnamed events the last session it named moved them from one to the next."""
    other = "0b0b0b0b-1111-4222-8333-444444444444"
    inspector.HOOK_LOG.write_text(
        "\n".join(
            [
                _hook("trace_stored", {"session": f"claude_{SESSION}"}, pid=50),
                _hook("context_cache_refresh_failed", {"error": "TimeoutError"}, pid=50),
                _hook("trace_stored", {"session": f"claude_{other}"}, pid=50),
                _hook("store_session_key", {"value": SESSION}, pid=51),
                _hook("coding_unit_captured", {"traces": 1}, pid=51),
            ]
        )
        + "\n"
    )
    rows = inspector.snapshot()["events"]
    by_title = {row["title"]: row for row in rows}
    assert by_title["context_cache_refresh_failed"]["session"] == ""
    assert by_title["coding_unit_captured"]["session"] == SESSION
    # An event that names its session keeps it, whatever process logged it.
    assert sorted(row["session"] for row in rows if row["title"] == "trace_stored") == sorted(
        [SESSION, other]
    )


def test_rows_that_share_a_second_are_newest_first_like_the_rest(inspector):
    """The plugin's log has whole seconds. Inside one second a run stands at its
    start and the events it logged after it, so the page reads newest first there too."""
    second = "2026-11-28T13:12:35"

    def run(pid, hook, script, start, end):
        detail = {"hook": hook, "session": SESSION, "script": script}
        done = dict(detail, ms=40, outcome="ok")
        begun, ended = f"{second}.{start}+00:00", f"{second}.{end}+00:00"
        return [
            {"ts": begun, "pid": pid, "event": "hook_started", "detail": detail},
            {"ts": ended, "pid": pid, "event": "hook_finished", "detail": done},
        ]

    trace = run(7, "PreToolUse", "file-context.py", "100", "140")
    trace += run(8, "PostToolUse", "store-to-session.py", "300", "340")
    inspector.HOOK_TRACE_LOG.write_text("\n".join(json.dumps(line) for line in trace) + "\n")
    inspector.HOOK_LOG.write_text(
        "\n".join(
            [
                _hook("earlier_event", {}, pid=3, ts="2026-11-28T13:12:34+00:00"),
                _hook("file_context_skipped", {}, pid=7, ts=f"{second}+00:00"),
                _hook("trace_skipped_low_signal", {}, pid=8, ts=f"{second}+00:00"),
            ]
        )
        + "\n"
    )
    events = inspector.snapshot()["events"]
    assert [row["title"] for row in events] == [
        "trace_skipped_low_signal",
        "PostToolUse: store-to-session.py (40 ms, ok)",
        "file_context_skipped",
        "PreToolUse: file-context.py (40 ms, ok)",
        "earlier_event",
    ]
    # The key the rows were ordered by stays inside the inspector.
    assert all("order" not in row for row in events)


def test_server_log_keeps_the_lines_worth_a_row(inspector):
    lines = [
        # The server colours its log: the codes are stripped before matching.
        "\x1b[2m2026-11-28T13:17:00.1\x1b[0m [\x1b[32minfo     \x1b[0m] "
        "Running enola: /x/enola check -format=json",
        "2026-11-28T13:17:01.2 [info     ] "
        f"improve: distilled session 'claude_{SESSION}' -> documents=1",
        "2026-11-28T13:17:02.3 [error    ] PermissionDeniedError raised (Status code: 403)",
        "2026-11-28T13:17:03.4 [info     ] Neighborhood retrieval (1-hop): 5 nodes",
    ]
    inspector.SERVER_LOG.write_text("\n".join(lines) + "\n")
    rows = inspector.server_log()
    assert [row["source"] for row in rows] == ["enola", "server", "server"]
    assert rows[1]["session"] == SESSION
    assert rows[2]["level"] == "error"


def test_runs_show_their_stages_and_an_unreachable_server_is_reported(inspector, monkeypatch):
    rows, error = inspector.server_runs()
    assert rows == [] and error  # no key file, nothing listening: said, not raised

    inspector.KEY_FILE.write_text(json.dumps({"api_key": "k"}))
    runs = [
        {
            "operation_name": "improve",
            "outcome": "succeeded",
            "dataset_name": "agent_sessions",
            "started_at": "2026-11-28T13:17:00.000000",
            "session_ids": [f"claude_{SESSION}"],
            "stages": [
                {"stage": "distill_sessions", "status": "completed", "counts": {"documents": 1}}
            ],
        },
        {"pipeline_name": "cognify_pipeline", "status": "DATASET_PROCESSING_ERRORED"},
    ]

    class Reply:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def read(self):
            return json.dumps(runs).encode()

    seen = []

    def fake_urlopen(request, timeout=None):
        seen.append((request.full_url, request.get_header("X-api-key")))
        return Reply()

    monkeypatch.setattr(inspector.urllib.request, "urlopen", fake_urlopen)
    rows, error = inspector.server_runs()
    assert error == ""
    assert seen == [("http://127.0.0.1:9/api/v1/activity/pipeline-runs?limit=60", "k")]
    assert rows[0]["title"] == "improve: succeeded (agent_sessions)"
    assert rows[0]["session"] == SESSION
    assert rows[0]["stages"][0]["stage"] == "distill_sessions"
    assert rows[1]["level"] == "error" and rows[1]["stages"] is None

    # The plugin caches the key with the server it is for. Pointed at another
    # server, the inspector sends nothing and says why.
    inspector.KEY_FILE.write_text(
        json.dumps({"api_key": "k", "base_url": "http://127.0.0.1:8765/"})
    )
    seen.clear()
    rows, error = inspector.server_runs()
    assert rows == [] and seen == []
    assert error == "the cached API key is for http://127.0.0.1:8765, not for this server"
    # Cached for this server: sent as before.
    inspector.KEY_FILE.write_text(json.dumps({"api_key": "k", "base_url": "http://127.0.0.1:9"}))
    rows, error = inspector.server_runs()
    assert error == "" and len(rows) == 2 and seen[0][1] == "k"


def test_hook_runs_are_rows_and_name_the_hook_of_each_plugin_event(inspector):
    """With the runner's trace on, a row per hook run, and every event that hook
    process logged carries the hook's name and session, so both filter together."""
    trace = [
        {
            "ts": "2026-11-28T13:12:30+00:00",
            "pid": 7,
            "event": "hook_started",
            "detail": {"hook": "Stop", "session": SESSION, "script": "send-unit.py"},
        },
        {
            "ts": "2026-11-28T13:12:36+00:00",
            "pid": 7,
            "event": "hook_finished",
            "detail": {
                "hook": "Stop",
                "session": SESSION,
                "script": "send-unit.py",
                "ms": 6012,
                "outcome": "ok",
                "printed": False,
            },
        },
        {
            "ts": "2026-11-28T13:12:40+00:00",
            "pid": 8,
            "event": "hook_started",
            "detail": {"hook": "PostToolUse", "tool": "Bash", "script": "auto-review.py"},
        },
    ]
    inspector.HOOK_TRACE_LOG.write_text("\n".join(json.dumps(line) for line in trace) + "\n")
    inspector.HOOK_LOG.write_text(
        "\n".join(
            [
                _hook("coding_unit_captured", {"traces": 5}, pid=7, ts="2026-11-28T13:12:35+00:00"),
                # Logged before pid 7's hook started (a reused pid): not attributed.
                _hook("old_event", {}, pid=7, ts="2026-11-28T09:00:00+00:00"),
                _hook("untraced_event", {}, pid=99),
            ]
        )
        + "\n"
    )
    snapshot = inspector.snapshot()
    assert snapshot["hook_tracing"] is False
    rows = {row["title"]: row for row in snapshot["events"]}
    finished = rows["Stop: send-unit.py (6012 ms, ok)"]
    assert finished["source"] == "hook" and finished["hook"] == "Stop"
    assert finished["session"] == SESSION
    running = rows["PostToolUse [Bash]: auto-review.py (started, not finished)"]
    assert running["hook"] == "PostToolUse"
    assert rows["coding_unit_captured"]["hook"] == "Stop"
    assert rows["coding_unit_captured"]["session"] == SESSION
    assert rows["old_event"]["hook"] == "" and rows["untraced_event"]["hook"] == ""

    inspector.HOOK_TRACE_SWITCH.write_text("")
    assert inspector.snapshot()["hook_tracing"] is True


def test_an_event_that_names_lessons_shows_their_text_from_the_cache(inspector):
    """The plugin logs lesson ids only; the page reads the statements from the
    plugin's lesson cache and says so when one is not there."""
    inspector.LESSON_CACHE.mkdir()
    (inspector.LESSON_CACHE / "id-1.txt").write_text(
        "Lesson-Type: state\nState-Key: footprint:pricing\n"
        "# Session learning (session claude_x)\n\nTotals are rounded to two decimals.\n"
    )
    inspector.HOOK_LOG.write_text(
        _hook("coding_start_lessons", {"delivered": 2, "lesson_ids": ["id-1", "../x"]})
        + "\n"
        + _hook("coding_block_delivered", {"chars": 90, "delivered": 1, "lesson_ids": ["id-1"]})
        + "\n"
        + _hook("coding_unit_captured", {"traces": 1})
        + "\n"
        # Other events have a ``lessons`` count: it names no lessons.
        + _hook("coding_lessons_warmed", {"lessons": 2, "graph_current": True})
        + "\n"
    )
    rows = {row["title"]: row for row in inspector.hook_events()}
    assert rows["coding_start_lessons"]["lessons"] == [
        {"id": "id-1", "type": "state", "text": "Totals are rounded to two decimals."},
        # An id is only ever a file name inside the cache directory.
        {"id": "x", "type": "", "text": "(not in the plugin's lesson cache)"},
    ]
    assert [lesson["id"] for lesson in rows["coding_block_delivered"]["lessons"]] == ["id-1"]
    assert rows["coding_unit_captured"]["lessons"] == []
    assert rows["coding_lessons_warmed"]["lessons"] == []


VENDOR_KEY = "sk-proj-" + "a1B2c3D4e5F6g7H8i9J0"


def _write_secrets(inspector):
    inspector.HOOK_LOG.write_text(
        _hook(
            "recall_injected",
            {"text": f"run with {VENDOR_KEY} please", "note": "a <private>my pin</private> b"},
        )
        + "\n"
    )
    inspector.SERVER_LOG.write_text(
        f"2026-11-28T13:17:00.1 [error    ] improve failed: Authorization: Bearer {VENDOR_KEY}\n"
    )


def test_secrets_in_free_text_are_masked_by_the_plugins_sanitizer(inspector):
    _write_secrets(inspector)
    snapshot = inspector.snapshot()
    page = json.dumps(snapshot)
    assert VENDOR_KEY not in page
    assert "my pin" not in page
    assert "[redacted:vendor-key]" in page
    assert "[private]" in page
    # The server log line is a row of its own, masked like the hook event.
    server = [row for row in snapshot["events"] if row["source"] == "server"]
    assert len(server) == 1
    assert "[redacted:authorization]" in server[0]["title"]
    assert "[redacted:authorization]" in server[0]["detail"]["line"]


def test_the_plugins_redaction_switch_does_not_turn_masking_off(inspector, monkeypatch):
    monkeypatch.setenv("COGNEE_CAPTURE_REDACT", "false")
    _write_secrets(inspector)
    assert VENDOR_KEY not in json.dumps(inspector.snapshot())


def test_a_private_span_across_the_title_cut_is_still_removed(inspector):
    """The title is cut to 160 characters. Cut first, the span lost its closing
    tag and its text reached the title; masked first, it does not."""
    text = "improve: " + "x" * 130 + " <private>my home address</private> done"
    assert text.index("</private>") > 160
    inspector.SERVER_LOG.write_text(f"2026-11-28T13:17:00.1 [info     ] {text}\n")
    (row,) = inspector.server_log()
    assert "my home" not in row["title"]
    assert "my home" not in row["detail"]["line"]
    assert "[private]" in row["detail"]["line"]


def test_an_invalid_redact_pattern_stops_the_inspector_at_start(inspector, monkeypatch):
    monkeypatch.setenv("COGNEE_CAPTURE_REDACT_PATTERNS", "([bad")
    with pytest.raises(SystemExit) as stopped:
        inspector.check_redact_patterns()
    message = str(stopped.value)
    assert "COGNEE_CAPTURE_REDACT_PATTERNS" in message and "([bad" in message

    monkeypatch.setenv("COGNEE_CAPTURE_REDACT_PATTERNS", r"internal-\d+")
    inspector.check_redact_patterns()
    monkeypatch.delenv("COGNEE_CAPTURE_REDACT_PATTERNS")
    inspector.check_redact_patterns()


def _serve_runs(inspector, monkeypatch, runs):
    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self):
            return json.dumps(runs).encode()

    inspector.KEY_FILE.write_text(json.dumps({"api_key": "k", "base_url": inspector.SERVER}))
    monkeypatch.setattr(inspector.urllib.request, "urlopen", lambda *args, **kwargs: Response())


def test_an_enola_failure_shows_its_reason_and_duration(inspector, monkeypatch):
    """The run's error_message says which enola failure it was; the page labels
    it and keeps the full message. A server without the field keeps the class."""
    messages = [
        "enola timed out after 600.0 seconds on '/Users/[user]/repo'.",
        "enola exited with code 2 on '/repo'. stderr tail: boom",
        "Repository path '/repo' is not a directory.",
        "enola completed but no facts.jsonl was found in '/repo/.enola'.",
        "Unsupported enola snapshot format_version 9 in '/repo/.enola' (enola 0.6.0)",
        "something new",
    ]
    runs = [
        {
            "pipeline_name": "code_graph",
            "outcome": "failed",
            "error_class": "EnolaSnapshotError",
            "error_message": message,
            "started_at": "2026-11-28T13:17:00",
            "ended_at": "2026-11-28T13:27:02",
        }
        for message in messages
    ]
    runs += [
        {"pipeline_name": "code_graph", "outcome": "failed", "error_class": "EnolaSnapshotError"},
        {
            "pipeline_name": "cognify",
            "outcome": "failed",
            "error_class": "ValueError",
            "error_message": "timed out after 5 seconds",
        },
    ]
    _serve_runs(inspector, monkeypatch, runs)
    rows, error = inspector.server_runs()
    assert error == ""
    assert [row["enola_failed"] for row in rows] == [True] * 7 + [False]
    assert [row["enola_reason"] for row in rows] == [
        "enola timed out after 600.0 s",
        "enola crashed (exit 2)",
        "repository path is not a directory",
        "enola wrote no facts.jsonl",
        "unsupported enola snapshot format",
        "",
        "",
        "",
    ]
    assert rows[1]["detail"]["error_message"] == messages[1]
    assert rows[0]["detail"]["started_at"] and rows[0]["detail"]["ended_at"]
    assert "error_message" not in rows[6]["detail"]
    assert all("late" not in row for row in rows)


def test_the_error_message_of_a_run_is_masked(inspector, monkeypatch):
    message = f"enola exited with code 1 on '/repo'. stderr tail: token={VENDOR_KEY}"
    runs = [{"outcome": "failed", "error_class": "EnolaSnapshotError", "error_message": message}]
    _serve_runs(inspector, monkeypatch, runs)
    page = json.dumps(inspector.snapshot())
    assert VENDOR_KEY not in page
    assert "enola crashed (exit 1)" in page


def test_the_page_carries_the_plugins_capture_backlog(inspector):
    assert inspector.snapshot()["backlog"] == {"pending": 0, "oldest_age_seconds": None}
    inspector.capture_backlog = lambda: {"pending": 3, "oldest_age_seconds": 7200.0}
    assert inspector.snapshot()["backlog"] == {"pending": 3, "oldest_age_seconds": 7200.0}
    inspector.capture_backlog = lambda: None
    assert inspector.snapshot()["backlog"] is None


def _write_backlog(home: Path) -> None:
    state = home / ".cognee-plugin" / "claude-code"
    (state / "spool").mkdir(parents=True)
    (state / "bridge").mkdir()
    (state / "spool" / "one.json").write_text(json.dumps({"created_at": 1_000}))
    (state / "spool" / "two.json").write_text(json.dumps({"payload": "no time"}))
    (state / "bridge" / "host.json").write_text(
        json.dumps(
            {
                "session-a": {"pending_entries": [{"_buffered_at": 5_000}, {"text": "no time"}]},
                "session-b": {"pending_entries": [{"_buffered_at": "7000"}]},
                "session-c": "not a state",
            }
        )
    )


def _file_states(root: Path) -> dict:
    return {
        str(path): (path.read_bytes(), path.stat().st_mtime_ns, path.stat().st_mode)
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


def test_the_backlog_is_read_without_the_plugins_module_or_any_change(tmp_path, monkeypatch):
    """Importing ``_plugin_common`` loads ``~/.cognee/.env`` (and sets its mode)
    and can re-exec the process into the plugin's venv: the inspector counts the
    backlog itself and changes nothing it reads."""
    _write_backlog(tmp_path)
    env_file = tmp_path / ".cognee" / ".env"
    env_file.parent.mkdir()
    env_file.write_text("COGNEE_SERVICE_URL=http://example.invalid\n")
    os.chmod(env_file, 0o644)
    before = _file_states(tmp_path)

    module = _load(monkeypatch, tmp_path, "cognee_inspector_backlog")
    backlog = module.capture_backlog()

    assert backlog["pending"] == 5
    assert backlog["oldest_age_seconds"] > 0
    assert "_plugin_common" not in sys.modules
    assert "COGNEE_SERVICE_URL" not in os.environ
    assert _file_states(tmp_path) == before


def test_the_backlog_count_matches_the_plugins_warmup_backlog(tmp_path, monkeypatch):
    """The inspector's count is a copy of ``warmup_backlog``: on the same files
    both give the same count and oldest age."""
    _write_backlog(tmp_path)
    inspector = _load(monkeypatch, tmp_path, "cognee_inspector_parity")
    ours = inspector.capture_backlog()
    plugin = load_suite_module(CLAUDE, "_plugin_common", home=tmp_path, monkeypatch=monkeypatch)
    theirs = plugin.warmup_backlog()
    assert ours["pending"] == theirs["pending"] == 5
    assert abs(ours["oldest_age_seconds"] - theirs["oldest_age_seconds"]) < 5


def test_a_spool_file_that_is_not_an_object_is_not_counted(tmp_path, monkeypatch):
    spool = tmp_path / ".cognee-plugin" / "claude-code" / "spool"
    spool.mkdir(parents=True)
    (spool / "list.json").write_text("[1, 2]")
    (spool / "broken.json").write_text("{not json")
    (spool / "odd-time.json").write_text(json.dumps({"created_at": "soon"}))
    backlog = _load(monkeypatch, tmp_path, "cognee_inspector_odd").capture_backlog()
    # The file with an unusable time is counted, aged by its modification time.
    assert backlog["pending"] == 1
    assert backlog["oldest_age_seconds"] is not None
