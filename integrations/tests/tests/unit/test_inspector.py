"""The inspector (claude-code/tools/inspector): a read-only timeline for development.

It only reads: the plugin's hook log, the server's log and the server's run listing.
These tests feed it files and a fake server and check what reaches the page.
"""

from __future__ import annotations

import importlib.util
import json
import os
import sys
import urllib.parse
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
    module.LESSON_CACHE = tmp_path / "lessons"
    module.KEY_FILE = tmp_path / "api_key.json"
    module.capture_backlog = lambda: {"pending": 0, "oldest_age_seconds": None}
    # Every page asks the server's /health. Nothing listens on the test server's
    # port, and on Windows a connection to a closed port can wait for its whole
    # timeout, so the tests answer it here; the read-only test puts the real
    # one back and checks the request it sends.
    module.unstubbed_server_health = module.server_health
    module.server_health = lambda: {"status": "ready"}
    return module


def _hook(event: str, detail, pid: int = 1, ts: str = "2026-11-28T13:12:35+00:00") -> str:
    return json.dumps({"ts": ts, "pid": pid, "event": event, "detail": detail})


def _run(pid: int, ended: str, **detail) -> str:
    """The record the hook runner writes when a run ends (``hook_run``)."""
    detail.setdefault("outcome", "ok")
    record = {"ts": ended, "pid": pid, "event": "hook_run", "event_name": "runner.hook_run"}
    return json.dumps(dict(record, event_schema=2, detail=detail))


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


def test_a_run_stands_at_its_start_and_its_events_after_it(inspector):
    """The runner records a run when it ends, with its duration. The page puts
    the run where it started (the record's time less the duration), so the events
    it logged come after it and the page reads newest first inside a second too."""
    ended = "2026-11-28T13:12:36+00:00"
    inspector.HOOK_LOG.write_text(
        "\n".join(
            [
                _hook("earlier_event", {}, pid=3, ts="2026-11-28T13:12:34+00:00"),
                _hook("file_context_skipped", {}, pid=7),
                _hook("trace_skipped_low_signal", {}, pid=8),
                # Started 13:12:34.500 and 13:12:35.600.
                _run(7, ended, hook="PreToolUse", script="file-context.py", duration_ms=1500),
                _run(8, ended, hook="PostToolUse", script="store-to-session.py", duration_ms=400),
            ]
        )
        + "\n"
    )
    events = inspector.snapshot()["events"]
    assert [row["title"] for row in events] == [
        "trace_skipped_low_signal",
        "PostToolUse: store-to-session.py (400 ms, ok)",
        "file_context_skipped",
        "PreToolUse: file-context.py (1500 ms, ok)",
        "earlier_event",
    ]
    assert [row["ts"] for row in events if row["source"] == "hook"] == [
        "2026-11-28T13:12:35",
        "2026-11-28T13:12:34",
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


def test_runs_are_rows_and_an_unreachable_server_is_reported(inspector, monkeypatch):
    rows, error = inspector.server_runs()[:2]
    assert rows == [] and error  # no key file, nothing listening: said, not raised

    inspector.KEY_FILE.write_text(json.dumps({"api_key": "k", "base_url": "http://127.0.0.1:9"}))
    runs = [
        {
            "operation_name": "improve",
            "outcome": "succeeded",
            "dataset_name": "agent_sessions",
            "started_at": "2026-11-28T13:17:00.000000",
            "session_ids": [f"claude_{SESSION}"],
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

    def fake_open(request, timeout=None):
        seen.append((request.full_url, request.get_header("X-api-key")))
        return Reply()

    monkeypatch.setattr(inspector, "_open_with_key", fake_open)
    rows, error = inspector.server_runs()[:2]
    assert error == ""
    assert seen == [("http://127.0.0.1:9/api/v1/activity/pipeline-runs?limit=100&offset=0", "k")]
    assert rows[0]["title"] == "improve: succeeded (agent_sessions)"
    assert rows[0]["session"] == SESSION
    assert rows[1]["level"] == "error"

    # The plugin caches the key with the server it is for. Pointed at another
    # server, the inspector sends nothing and says why.
    inspector.KEY_FILE.write_text(
        json.dumps({"api_key": "k", "base_url": "http://127.0.0.1:8765/"})
    )
    seen.clear()
    rows, error = inspector.server_runs()[:2]
    assert rows == [] and seen == []
    assert error == "the cached API key is for http://127.0.0.1:8765, not for this server"
    # Cached for this server: sent as before.
    inspector.KEY_FILE.write_text(json.dumps({"api_key": "k", "base_url": "http://127.0.0.1:9"}))
    rows, error = inspector.server_runs()[:2]
    assert error == "" and len(rows) == 2 and seen[0][1] == "k"
    # A cache that does not say which server the key is for: not sent anywhere.
    inspector.KEY_FILE.write_text(json.dumps({"api_key": "k"}))
    seen.clear()
    rows, error = inspector.server_runs()[:2]
    assert rows == [] and seen == []
    assert error == "the cached API key names no server, so it is not sent"


def test_hook_runs_are_rows_and_name_the_hook_of_each_plugin_event(inspector):
    """A row per ``hook_run`` record, and every event that hook process logged
    while the run lasted carries the hook's name and session, so both filter together."""
    inspector.HOOK_LOG.write_text(
        "\n".join(
            [
                # Logged before pid 7's hook started (a reused pid): not attributed.
                _hook("old_event", {}, pid=7, ts="2026-11-28T09:00:00+00:00"),
                _hook("coding_unit_captured", {"traces": 5}, pid=7, ts="2026-11-28T13:12:35+00:00"),
                _run(
                    7,
                    "2026-11-28T13:12:36+00:00",
                    hook="Stop",
                    session=SESSION,
                    script="send-unit.py",
                    args=["--final"],
                    duration_ms=6012,
                    silent=True,
                ),
                # Logged after that run ended (the pid again): not attributed.
                _hook("late_event", {}, pid=7, ts="2026-11-28T13:20:00+00:00"),
                _hook("unrecorded_event", {}, pid=99),
            ]
        )
        + "\n"
    )
    snapshot = inspector.snapshot()
    assert "hook_tracing" not in snapshot
    rows = {row["title"]: row for row in snapshot["events"]}
    # The record itself is the hook row, not a plugin event as well.
    assert "hook_run" not in rows and "runner.hook_run" not in rows
    run = rows["Stop: send-unit.py --final (6012 ms, ok)"]
    assert run["source"] == "hook" and run["hook"] == "Stop" and run["level"] == "info"
    assert run["session"] == SESSION
    assert run["ts"] == "2026-11-28T13:12:29"
    assert run["detail"]["silent"] is True and run["detail"]["duration_ms"] == 6012
    assert rows["coding_unit_captured"]["hook"] == "Stop"
    assert rows["coding_unit_captured"]["session"] == SESSION
    for title in ("old_event", "late_event", "unrecorded_event"):
        assert rows[title]["hook"] == "", title


def test_a_hook_row_carries_what_the_user_saw_and_what_claude_was_given(inspector):
    """The line shown and the text added for Claude reach the page, masked like
    everything else; an exit and a crash say how the run ended."""
    ended = "2026-11-28T13:12:36+00:00"
    inspector.HOOK_LOG.write_text(
        "\n".join(
            [
                _run(
                    7,
                    ended,
                    hook="UserPromptSubmit",
                    script="session-context-lookup.py",
                    duration_ms=900,
                    shown="Cognee · recalled 2 memories",
                    added_chars=61,
                    added_for_claude=f"## Memory\nrun with {VENDOR_KEY} <private>my pin</private>",
                ),
                _run(
                    8,
                    ended,
                    hook="PreToolUse",
                    tool="Read",
                    script="file-context.py",
                    duration_ms=30,
                    outcome="exit",
                    exit_code=2,
                    decision="deny",
                ),
                _run(
                    9,
                    ended,
                    hook="Stop",
                    script="send-unit.py",
                    duration_ms=12,
                    outcome="crash",
                    error="ValueError: boom",
                ),
                # The canonical event name, as COGNEE_LOG_EVENT_SCHEMA=2 writes it.
                json.dumps(
                    {
                        "ts": ended,
                        "pid": 10,
                        "event": "runner.hook_run",
                        "legacy_event": "hook_run",
                        "detail": {"hook": "SessionEnd", "script": "sync.py", "duration_ms": 5},
                    }
                ),
            ]
        )
        + "\n"
    )
    rows = {row["title"]: row for row in inspector.snapshot()["events"]}
    assert all(row["source"] == "hook" for row in rows.values()) and len(rows) == 4
    prompt = rows["UserPromptSubmit: session-context-lookup.py (900 ms, ok)"]
    assert prompt["detail"]["shown"] == "Cognee · recalled 2 memories"
    added = prompt["detail"]["added_for_claude"]
    assert added.startswith("## Memory") and "[redacted:vendor-key]" in added
    assert VENDOR_KEY not in added and "my pin" not in added
    assert rows["PreToolUse [Read]: file-context.py (30 ms, exit 2)"]["level"] == "info"
    crashed = rows["Stop: send-unit.py (12 ms, crashed)"]
    assert crashed["level"] == "error" and crashed["detail"]["error"] == "ValueError: boom"
    assert "SessionEnd: sync.py (5 ms)" in rows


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


def test_a_reviewers_run_is_one_row_with_its_problems_first(inspector):
    """The review of the whole change (SDK-2028): ``reviewer_returned`` carries the
    problems the reviewer proved, its counts and how long it ran."""
    returned = {
        "prompt_id": "p-1",
        "reviewer": "behaviour",
        "agent_id": "ab11",
        "list": True,
        "held": True,
        "late": False,
        "took_s": 41.5,
        "problems": ["retries stop after the first failure", "empty batches are sent"],
        "problem": 2,
        "passed": 3,
        "unchecked": 1,
    }
    silent = {**returned, "reviewer": "security", "list": False, "late": True, "took_s": None}
    silent.update(problems=[], problem=0, passed=0, unchecked=0)
    inspector.HOOK_LOG.write_text(
        _hook("reviewer_started", {"prompt_id": "p-1", "reviewer": "behaviour"})
        + "\n"
        + _hook("reviewer_returned", returned, ts="2026-11-28T13:13:20+00:00")
        + "\n"
        + _hook("reviewer_returned", silent, ts="2026-11-28T13:13:25+00:00")
        + "\n"
    )
    rows = sorted(inspector.hook_events(), key=lambda row: row["ts"])

    assert "review" not in rows[0]
    assert rows[1]["review"] == {
        "reviewer": "behaviour",
        "problems": ["retries stop after the first failure", "empty batches are sent"],
        "passed": 3,
        "unchecked": 1,
        "no_list": False,
        "late": False,
    }
    assert rows[1]["took_ms"] == 41500
    assert rows[1]["level"] == "info"
    assert rows[2]["review"] == {
        "reviewer": "security",
        "problems": [],
        "passed": 0,
        "unchecked": 0,
        "no_list": True,
        "late": True,
    }
    assert "took_ms" not in rows[2]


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
    monkeypatch.setattr(inspector, "_open_with_key", lambda *args, **kwargs: Response())


def test_an_improve_lists_the_runs_it_started_as_its_stages(inspector, monkeypatch):
    """The server lists each run an improve starts as a row of its own, naming the
    improve's ``pipeline_run_id`` as its ``parent_operation_id`` (a pipeline run
    writes a row as it starts and another as it ends). The improve's row lists
    them, oldest first, and they are not rows of their own; a run whose parent
    was not fetched stays a row."""
    improve_id = "11111111-0000-4000-8000-000000000001"
    memify_id = "22222222-0000-4000-8000-000000000002"
    runs = [
        {
            "id": "row-improve",
            "kind": "operation",
            "pipeline_run_id": improve_id,
            "operation_name": "improve",
            "outcome": "succeeded",
            "started_at": "2026-11-28T13:17:00.000000+00:00",
            "ended_at": "2026-11-28T13:17:30.000000+00:00",
            "session_ids": [f"claude_{SESSION}"],
        },
        {
            "id": "row-memify-started",
            "kind": "pipeline",
            "pipeline_run_id": memify_id,
            "pipeline_name": "memify_pipeline",
            "status": "DATASET_PROCESSING_STARTED",
            "parent_operation_id": improve_id,
            "started_at": "2026-11-28T13:17:01.000000+00:00",
        },
        {
            "id": "row-memify-ended",
            "kind": "pipeline",
            "pipeline_run_id": memify_id,
            "pipeline_name": "memify_pipeline",
            "status": "DATASET_PROCESSING_COMPLETED",
            "parent_operation_id": improve_id,
            "started_at": "2026-11-28T13:17:01.000000+00:00",
            "ended_at": "2026-11-28T13:17:21.500000+00:00",
        },
        {
            # Started inside the memify run: still the improve's stage.
            "id": "row-search",
            "kind": "operation",
            "pipeline_run_id": "33333333-0000-4000-8000-000000000003",
            "operation_name": "search",
            "outcome": "failed",
            "error_class": "SearchError",
            "parent_operation_id": memify_id,
            "started_at": "2026-11-28T13:17:05.000000+00:00",
            "ended_at": "2026-11-28T13:17:05.250000+00:00",
        },
        {
            "id": "row-orphan",
            "kind": "operation",
            "pipeline_run_id": "44444444-0000-4000-8000-000000000004",
            "operation_name": "recall",
            "outcome": "succeeded",
            "parent_operation_id": "99999999-0000-4000-8000-000000000009",
            "started_at": "2026-11-28T13:16:00.000000+00:00",
        },
    ]
    _serve_runs(inspector, monkeypatch, runs)
    rows = [row for row in inspector.events(query={"src": ["run"]})["events"]]
    assert [row["title"] for row in rows] == ["improve: succeeded", "recall: succeeded"]
    assert rows[0]["stages"] == [
        {
            "stage": "memify_pipeline",
            "status": "completed",
            "duration_ms": 20500,
            "error": "",
        },
        {"stage": "search", "status": "errored", "duration_ms": 250, "error": "SearchError"},
    ]
    assert rows[1]["stages"] is None
    # The search failed inside a successful improve: "Errors only" keeps the
    # improve, which names the stage and keeps its own level.
    assert (rows[0]["stage_failed"], rows[0]["level"]) == ("search", "info")
    assert rows[1]["stage_failed"] == ""
    errors = inspector.events(query={"src": ["run"], "errors": ["1"]})["events"]
    assert [row["title"] for row in errors] == ["improve: succeeded"]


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
    rows, error = inspector.server_runs()[:2]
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


def _load_runner():
    """The Claude Code plugin's hook runner, for what it records of a hook's output."""
    spec = importlib.util.spec_from_file_location(
        "cognee_hook_runner_for_inspector", CLAUDE.scripts_dir / "hook_runner.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_a_prompts_hook_row_carries_the_capture_counts_of_the_turn_before(
    inspector, tmp_path, monkeypatch
):
    """The recall hook's status line says what the turn before saved and held back.
    Built here with the plugin's own segments and notice, recorded by the real
    runner: the counts are read per kind from the line shown or the first line
    added for Claude (after a notice), and from a prompt's hook only."""
    plugin = load_suite_module(CLAUDE, "_plugin_common", home=tmp_path, monkeypatch=monkeypatch)
    runner = _load_runner()

    def recorded(saves, backlog=None, notice="", joiner="; ", body="## Relevant entities"):
        header = "Cognee memory: recall 1 memory" + joiner + plugin.saves_segment(saves)
        for segment in plugin.buffered_saves_segments(saves, backlog):
            header += joiner + segment
        output = plugin.with_base_url_notice(
            {
                "hookSpecificOutput": {
                    "hookEventName": "UserPromptSubmit",
                    "additionalContext": header + "\n" + body,
                    "systemMessage": header,
                }
            },
            "UserPromptSubmit",
            notice=notice,
        )
        return runner._output_fields(json.dumps(output), "UserPromptSubmit")

    healthy = {"prompt": 1, "trace": 3, "answer": 1}
    outage = {"prompt": 0, "trace": 0, "answer": 0, "trace_buffered": 6, "answer_buffered": 1}
    quoted = "Earlier: saved last turn 9 prompt / 9 trace / 9 answer"
    ended = "2026-11-28T13:12:36+00:00"
    lookup = {"hook": "UserPromptSubmit", "script": "session-context-lookup.py", "duration_ms": 9}
    inspector.HOOK_LOG.write_text(
        "\n".join(
            [
                _run(1, ended, **lookup, **recorded(healthy)),
                _run(2, ended, **lookup, **recorded(outage, {"pending": 637})),
                # A notice goes first, and is what the user is shown.
                _run(3, ended, **lookup, **recorded(healthy, notice="Cognee: server URL changed")),
                # Codex joins the segments with a dot.
                _run(4, ended, **lookup, **recorded(healthy, joiner=" · ")),
                # Recalled memory that quotes an old status line is not the status line.
                _run(5, ended, **lookup, added_for_claude=f"Cognee memory: recall 0\n{quoted}"),
                _run(6, ended, hook="SessionStart", script="s.py", added_for_claude=quoted),
            ]
        )
        + "\n"
    )
    captures = {row["pid"]: row["captures"] for row in inspector.snapshot()["events"]}
    saved = {"prompt": 1, "trace": 3, "answer": 1}
    none_held = {"trace": 0, "answer": 0}
    assert captures == {
        1: {"saved": saved, "held_back": none_held, "backlog": 0},
        2: {
            "saved": {"prompt": 0, "trace": 0, "answer": 0},
            "held_back": {"trace": 6, "answer": 1},
            "backlog": 637,
        },
        3: {"saved": saved, "held_back": none_held, "backlog": 0},
        4: {"saved": saved, "held_back": none_held, "backlog": 0},
        5: None,
        6: None,
    }


def test_a_code_graph_question_is_an_enola_row_with_the_answers_time(inspector):
    """The plugin asks the server's code graph on a file read. The three events
    that record a question that was sent become enola rows, with the time the
    answer took; a lookup that asked nothing stays a plugin event."""
    inspector.HOOK_LOG.write_text(
        "\n".join(
            [
                _hook("file_context_injected", {"code": 8, "code_ms": 1045, "elapsed_ms": 1300}),
                _hook("file_context_skipped", {"reason": "empty", "code_ms": 310}),
                _hook("file_context_error", {"stage": "code", "error": "x", "elapsed_ms": 2001}),
                # Asked nothing, or failed elsewhere: not questions to the code graph.
                _hook("file_context_skipped", {"reason": "no_lane"}, pid=2),
                _hook("file_context_error", {"stage": "graph", "elapsed_ms": 9}, pid=3),
                # An answer from the knowledge graph only carries no code_ms.
                _hook("file_context_injected", {"graph": 2, "graph_ms": 40}, pid=4),
                # The canonical name, as COGNEE_LOG_EVENT_SCHEMA=2 writes it.
                json.dumps(
                    {
                        "ts": "2026-11-28T13:12:35+00:00",
                        "pid": 5,
                        "event": "file_context.injected",
                        "legacy_event": "file_context_injected",
                        "detail": {"code_ms": 77},
                    }
                ),
            ]
        )
        + "\n"
    )
    rows = inspector.snapshot()["events"]
    asked = [
        (row["title"], row["took_ms"], row["level"]) for row in rows if row["source"] == "enola"
    ]
    assert sorted(asked) == [
        ("file_context.injected", 77, "info"),
        ("file_context_error", 2001, "error"),
        ("file_context_injected", 1045, "info"),
        ("file_context_skipped", 310, "info"),
    ]
    rest = [row for row in rows if row["source"] == "plugin"]
    assert len(rest) == 3 and all("took_ms" not in row for row in rest)
    # The names used to recognise the events stay inside the inspector.
    assert all("names" not in row and "operation" not in row for row in rows)


def test_an_improve_run_says_what_started_it(inspector, monkeypatch):
    """The plugin logs improve_fired once the server has answered, so the event
    belongs to the latest improve run of its session that started at or before
    it. An automatic improve adds its reason. A fire that failed is linked only
    to a run that failed: a busy or unreachable server ran nothing, and the
    succeeded run before it was not started by it."""
    other = "0b0b0b0b-1111-4222-8333-444444444444"
    third = "0c0c0c0c-1111-4222-8333-444444444444"

    def improve(started, session, outcome="succeeded"):
        return {
            "operation_name": "improve",
            "outcome": outcome,
            "started_at": started,
            "session_ids": [f"claude_{session}"],
        }

    runs = [
        improve("2026-11-28T13:10:00", SESSION),
        improve("2026-11-28T13:20:00", SESSION),
        improve("2026-11-28T13:30:00", SESSION, outcome="failed"),
        improve("2026-11-28T13:10:00", other),
        improve("2026-11-28T09:00:00", third),
        {"operation_name": "recall", "started_at": "2026-11-28T13:10:00"},
    ]
    _serve_runs(inspector, monkeypatch, runs)

    def fired(ts, session, trigger, ok=True, pid=1):
        detail = {"session": f"claude_{session}", "trigger": trigger, "ok": ok}
        return _hook("improve_fired", detail, pid=pid, ts=f"{ts}+00:00")

    inspector.HOOK_LOG.write_text(
        "\n".join(
            [
                # Before any run of its session started: linked to none.
                fired("2026-11-28T13:05:00", SESSION, "final"),
                fired("2026-11-28T13:10:40", SESSION, "auto", pid=7),
                _hook(
                    "auto_improve_fired",
                    {"reason": "idle", "session": f"claude_{SESSION}"},
                    pid=7,
                    ts="2026-11-28T13:10:40+00:00",
                ),
                fired("2026-11-28T13:21:00", SESSION, "final"),
                # A second event for the same run: the first one keeps it.
                fired("2026-11-28T13:22:00", SESSION, "auto", pid=8),
                fired("2026-11-28T13:31:00", SESSION, "final", ok=False),
                # The next improve of a session whose last run succeeded failed:
                # it ran nothing on the server, and labels no run.
                fired("2026-11-28T10:05:00", third, "final", ok=False),
            ]
        )
        + "\n"
    )
    rows = inspector.snapshot()["events"]
    started_by = {
        (row["ts"], row["session"]): row["detail"].get("started_by")
        for row in rows
        if row["source"] == "run"
    }
    assert started_by == {
        ("2026-11-28T13:10:00", SESSION): "auto (idle)",
        ("2026-11-28T13:20:00", SESSION): "final",
        ("2026-11-28T13:30:00", SESSION): "final",
        ("2026-11-28T13:10:00", other): None,
        ("2026-11-28T09:00:00", third): None,
        ("2026-11-28T13:10:00", ""): None,
    }


def test_an_improve_run_lists_the_lessons_it_stored_and_rejected(inspector, monkeypatch):
    """cognee #7094 returns the lessons an improve run stored and rejected on its
    row. The details count them and the run carries them, masked; a run of a server
    without the field, or one that did not distill in coding mode, has none."""
    lessons = {
        "stored": [
            {
                "session_id": f"claude_{SESSION}",
                "data_id": "d1",
                "statement": "Run `uv sync` before the tests, because the lock file pins them.",
                "lesson_type": "pitfall",
            }
        ],
        "rejected": [
            {"session_id": f"claude_{SESSION}", "statement": "Solution: retry.", "reason": "x"},
            {"session_id": "s2", "statement": f"Use {VENDOR_KEY}.", "reason": "names_nothing"},
            "not a lesson",
        ],
    }
    runs = [
        {"id": "a", "operation_name": "improve", "outcome": "succeeded", "lessons": lessons},
        {"id": "b", "operation_name": "improve", "outcome": "succeeded", "lessons": None},
        {"id": "c", "operation_name": "improve", "outcome": "succeeded"},
    ]
    _serve_runs(inspector, monkeypatch, runs)
    rows = {row["detail"]["id"]: row for row in inspector.snapshot()["events"]}

    coding = rows["a"]
    assert coding["level"] == "info"
    assert coding["detail"]["lessons stored"] == 1
    assert coding["detail"]["lessons rejected"] == 2
    assert coding["run_lessons"]["stored"] == [
        {
            "type": "pitfall",
            "text": "Run `uv sync` before the tests, because the lock file pins them.",
            "session": SESSION,
            "source": "",
        }
    ]
    rejected = coding["run_lessons"]["rejected"]
    assert [(lesson["reason"], lesson["session"]) for lesson in rejected] == [
        ("x", SESSION),
        ("names_nothing", "s2"),
    ]
    assert VENDOR_KEY not in json.dumps(rejected)
    for plain in (rows["b"], rows["c"]):
        assert plain["run_lessons"] is None
        assert "lessons stored" not in plain["detail"]


def test_a_first_lessons_run_lists_its_lessons_with_their_file(inspector, monkeypatch):
    """cognee #7094 returns the lessons written after cognify() on their own
    ``first_lessons`` run: each stored one names the Markdown file it came from and
    no session. A skipped run sends null and lists none."""
    lessons = {
        "stored": [
            {
                "data_id": "d1",
                "statement": "Run `make lint` before a commit, because CI runs it.",
                "lesson_type": "convention",
                "source_file": "CLAUDE.md",
            }
        ],
        "rejected": [{"statement": "The shop sells things.", "reason": "names_nothing"}],
    }
    runs = [
        {"id": "f", "operation_name": "first_lessons", "outcome": "succeeded", "lessons": lessons},
        {"id": "s", "operation_name": "first_lessons", "outcome": "succeeded", "lessons": None},
    ]
    _serve_runs(inspector, monkeypatch, runs)
    rows = {row["detail"]["id"]: row for row in inspector.snapshot()["events"]}

    first = rows["f"]
    assert first["title"].startswith("first_lessons: succeeded")
    assert first["detail"]["lessons stored"] == 1
    assert first["detail"]["lessons rejected"] == 1
    assert first["run_lessons"] == {
        "stored": [
            {
                "type": "convention",
                "text": "Run `make lint` before a commit, because CI runs it.",
                "session": "",
                "source": "CLAUDE.md",
            }
        ],
        "rejected": [{"reason": "names_nothing", "text": "The shop sells things.", "session": ""}],
    }
    assert rows["s"]["run_lessons"] is None
    assert "lessons stored" not in rows["s"]["detail"]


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


# -- Paging: a time cursor over every row the logs hold -------------------------


def _events(count: int, start: int = 0, pid: int = 1, name: str = "event") -> str:
    """``count`` plugin events, one per second from 10:00:``start``."""
    return "".join(
        _hook(
            f"{name}_{i}", {"i": i}, pid=pid, ts=f"2026-11-28T10:{i // 60:02d}:{i % 60:02d}+00:00"
        )
        + "\n"
        for i in range(start, start + count)
    )


def _titles(payload) -> list[str]:
    return [row["title"] for row in payload["events"]]


def _walk_older(inspector, **query):
    """Every page from the newest to the oldest, as lists of titles."""
    pages = [inspector.events(query=query)]
    while pages[-1]["page"]["older"]:
        cursor = inspector._cursor(json.dumps(pages[-1]["page"]["older"]))
        pages.append(inspector.events(before=cursor, query=query))
    return pages


def test_pages_reach_every_row_once_newest_first(inspector, monkeypatch):
    monkeypatch.setattr(inspector, "PAGE_ROWS", 3)
    inspector.HOOK_LOG.write_text(_events(8))
    pages = _walk_older(inspector)
    assert [_titles(page) for page in pages] == [
        ["event_7", "event_6", "event_5"],
        ["event_4", "event_3", "event_2"],
        ["event_1", "event_0"],
    ]
    assert pages[0]["page"]["live"] is True
    assert [page["page"]["live"] for page in pages[1:]] == [False, False]
    # The cursor travels with the page, not with its rows.
    assert all("order" not in row for page in pages for row in page["events"])


def test_a_cursor_finds_its_place_without_the_key_argument_of_python_3_10(inspector):
    """Python 3.9 has no ``key`` argument to ``bisect_left``; the inspector runs
    under the hooks' ``python3``, which can be 3.9. Its own search finds the first
    row not older than the cursor: on a row, between rows, and past either end."""
    orders = [
        ("a", "", 1, (1, 0)),
        ("b", "", 1, (1, 5)),
        ("b", "", 1, (1, 9)),
        ("c", "", 3, ("run", "x")),
    ]
    rows = [{"order": order} for order in orders]
    assert [inspector._first_not_older(rows, order) for order in orders] == [0, 1, 2, 3]
    assert inspector._first_not_older(rows, ("0",)) == 0
    assert inspector._first_not_older(rows, ("b", "", 1, (1, 7))) == 2
    assert inspector._first_not_older(rows, ("d",)) == 4
    assert inspector._first_not_older([], ("a",)) == 0


def test_a_cursor_names_the_same_row_while_the_log_grows(inspector, monkeypatch):
    monkeypatch.setattr(inspector, "PAGE_ROWS", 2)
    inspector.HOOK_LOG.write_text(_events(4))
    older = inspector._cursor(json.dumps(inspector.events()["page"]["older"]))
    with inspector.HOOK_LOG.open("a") as log:
        log.write(_events(3, start=4))
    assert _titles(inspector.events(before=older)) == ["event_1", "event_0"]
    assert _titles(inspector.events()) == ["event_6", "event_5"]


def test_paging_goes_on_into_the_rotated_log_and_survives_a_rotation(inspector, monkeypatch):
    monkeypatch.setattr(inspector, "PAGE_ROWS", 4)
    rotated = inspector.HOOK_LOG.with_name("hook.log.1")
    rotated.write_text(_events(3))
    inspector.HOOK_LOG.write_text(_events(3, start=3))
    pages = _walk_older(inspector)
    assert sum((_titles(page) for page in pages), []) == [f"event_{i}" for i in range(5, -1, -1)]
    # The plugin rotates: the log becomes .1 (the old .1 is gone), a new log starts.
    rotated.unlink()
    inspector.HOOK_LOG.rename(rotated)
    inspector.HOOK_LOG.write_text(_events(2, start=6))
    pages = _walk_older(inspector)
    assert sum((_titles(page) for page in pages), []) == [f"event_{i}" for i in range(7, 2, -1)]
    # A log rewritten from the start (not appended to) is read again from scratch.
    inspector.HOOK_LOG.write_text(_events(1, start=40, name="fresh"))
    assert _titles(inspector.events())[0] == "fresh_40"
    assert "event_6" not in _titles(inspector.events())


def test_filters_are_applied_before_the_page_is_cut(inspector, monkeypatch):
    """A filtered page holds the rows that match, however far apart they are."""
    monkeypatch.setattr(inspector, "PAGE_ROWS", 2)
    lines = [_hook("sync_failed", {"n": 0}, ts="2026-11-28T09:00:00+00:00")]
    lines += [_events(30, start=1)]
    lines += [_hook("sync_failed", {"n": 1}, ts="2026-11-28T11:00:00+00:00")]
    lines += [_hook("sync_failed", {"n": 2}, ts="2026-11-28T11:00:01+00:00")]
    inspector.HOOK_LOG.write_text("\n".join(line.rstrip("\n") for line in lines) + "\n")
    pages = _walk_older(inspector, src=["plugin"], errors=["1"])
    assert [[row["detail"]["n"] for row in page["events"]] for page in pages] == [[2, 1], [0]]
    # A source left out shows nothing of it; routine events can be hidden.
    assert inspector.events(query={"src": ["server"]})["events"] == []
    inspector.HOOK_LOG.write_text(
        _hook("store_session_key", {"value": SESSION}) + "\n" + _hook("prompt_stored", {}) + "\n"
    )
    assert _titles(inspector.events(query={"src": ["plugin"], "quiet": ["1"]})) == ["prompt_stored"]
    # The session filter takes the session a process named for its unnamed events.
    # The page sends a session's opaque value, not its id.
    chosen = inspector._session_token(SESSION)
    found = inspector.events(query={"src": ["plugin"], "session": [chosen]})
    assert _titles(found) == ["prompt_stored", "store_session_key"]


def test_a_text_filter_matches_the_masked_row_never_a_secret(inspector):
    _write_secrets(inspector)
    everything = {"src": ["hook,plugin,run,enola,server"]}
    assert _titles(inspector.events(query=dict(everything, q=["redacted:vendor"])))
    assert inspector.events(query=dict(everything, q=[VENDOR_KEY[:14]]))["events"] == []
    assert inspector.events(query=dict(everything, q=["my pin"]))["events"] == []
    assert _titles(inspector.events(query=dict(everything, q=["RUN WITH"]))) == ["recall_injected"]


def test_a_text_filter_that_runs_out_of_budget_says_where_it_stopped(inspector, monkeypatch):
    monkeypatch.setattr(inspector, "TEXT_CHECKS", 3)
    inspector.HOOK_LOG.write_text(_events(1, name="needle") + _events(5, start=1))
    first = inspector.events(query={"src": ["plugin"], "q": ["needle"]})
    assert first["events"] == [] and first["page"]["partial"] is True
    assert first["page"]["older"][0] == "2026-11-28T10:00:03"
    cursor = inspector._cursor(json.dumps(first["page"]["older"]))
    rest = inspector.events(before=cursor, query={"src": ["plugin"], "q": ["needle"]})
    assert _titles(rest) == ["needle_0"] and rest["page"]["partial"] is False


def test_a_cursor_that_is_not_a_rows_order_is_refused(inspector):
    with pytest.raises(ValueError):
        inspector._cursor('{"not": "a cursor"}')
    with pytest.raises(ValueError):
        inspector._cursor("[]")


def test_older_runs_are_fetched_when_a_page_reaches_back_past_them(inspector, monkeypatch):
    monkeypatch.setattr(inspector, "RUNS_NEWEST", 2)
    monkeypatch.setattr(inspector, "RUNS_PAGE", 2)
    monkeypatch.setattr(inspector, "PAGE_ROWS", 3)
    runs = [
        {
            "id": f"r{i}",
            "pipeline_name": f"run_{i}",
            "status": "ok",
            "started_at": f"2026-11-28T10:00:{i:02d}.5",
        }
        for i in range(9, -1, -1)
    ]
    asked = []

    class Reply:
        def __init__(self, body):
            self.body = body

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def read(self):
            return json.dumps(self.body).encode()

    def fake_urlopen(request, timeout=None):
        query = dict(part.split("=") for part in request.full_url.split("?")[1].split("&"))
        offset, limit = int(query["offset"]), int(query["limit"])
        asked.append((offset, limit))
        return Reply(runs[offset : offset + limit])

    inspector.KEY_FILE.write_text(json.dumps({"api_key": "k", "base_url": inspector.SERVER}))
    monkeypatch.setattr(inspector, "_open_with_key", fake_urlopen)
    pages = _walk_older(inspector, src=["run"])
    assert sum((_titles(page) for page in pages), []) == [f"run_{i}: ok" for i in range(9, -1, -1)]
    # The newest runs on every refresh, older ones only as far as the pages reached.
    assert asked[0] == (0, 2) and len(asked) < 20


def test_one_failure_logged_by_several_layers_is_one_row(inspector):
    """A server error is logged by each layer that re-raises it, then as a
    traceback whose exception line has no timestamp: one row, which names the
    exception, where it was raised and the request it failed."""
    site = "/venv/lib/python3.14/site-packages/cognee"
    lines = [
        "2026-12-08T14:04:45.102136 [warning  ] Search attempt on an empty knowledge graph",
        "2026-12-08T14:04:45.105773 [error    ] NoDataError raised (Status code: 404): "
        "The knowledge graph is empty. [cognee.shared.logging_utils]",
        "2026-12-08T14:04:45.106197 [error    ] NoDataError raised (Status code: 404): "
        "No searchable memory in dataset 'agent_sessions'. [cognee.shared.logging_utils]",
        "2026-12-08T14:04:45.112492 [error    ] Traceback (most recent call last):",
        f'  File "{site}/api/v1/recall/recall.py", line 894, in _search',
        "    return await authorized_search(",
        f'  File "{site}/modules/retrieval/graph.py", line 77, in get_context',
        "    raise NoDataError(",
        # cognee's exceptions repeat their class name in their message.
        "cognee.modules.retrieval.exceptions.exceptions.NoDataError: NoDataError: "
        "No searchable memory in dataset 'agent_sessions'.",
        "",
        'INFO:     127.0.0.1:51007 - "POST /api/v1/recall?top_k=5 HTTP/1.1" 404 Not Found',
        'INFO:     127.0.0.1:51012 - "POST /api/v1/remember/entry HTTP/1.1" 200 OK',
        "2026-12-08T14:04:49.806758 [error    ] PermissionDeniedError raised (Status code: 403)",
    ]
    inspector.SERVER_LOG.write_text("\n".join(lines) + "\n")
    rows = inspector.server_log()
    assert len(rows) == 2
    failure = rows[0]
    assert failure["ts"] == "2026-12-08T14:04:45" and failure["level"] == "error"
    assert failure["title"] == (
        "NoDataError: No searchable memory in dataset 'agent_sessions'. · POST /api/v1/recall → 404"
    )
    assert failure["detail"]["raised at"] == "cognee/modules/retrieval/graph.py:77 in get_context"
    assert failure["detail"]["messages"] == [
        "NoDataError raised (Status code: 404): The knowledge graph is empty.",
        "NoDataError raised (Status code: 404): No searchable memory in dataset 'agent_sessions'.",
    ]
    assert len(failure["detail"]["traceback"]) == 2
    # A later error is its own row; without a traceback its message is the title.
    assert rows[1]["title"] == "PermissionDeniedError raised (Status code: 403)"


def test_the_enola_failures_filter_keeps_only_runs_enola_failed(inspector, monkeypatch):
    runs = [
        {
            "id": "a",
            "pipeline_name": "code_graph",
            "outcome": "failed",
            "error_class": "EnolaSnapshotError",
            "started_at": "2026-11-28T13:17:00",
        },
        {
            "id": "b",
            "pipeline_name": "cognify",
            "outcome": "failed",
            "error_class": "ValueError",
            "started_at": "2026-11-28T13:18:00",
        },
    ]
    _serve_runs(inspector, monkeypatch, runs)
    inspector.HOOK_LOG.write_text(_hook("sync_failed", {}) + "\n")
    found = inspector.events(query={"enola": ["1"]})
    assert _titles(found) == ["code_graph: failed"]


def test_a_hook_filter_finds_the_events_a_run_logged_on_every_page(inspector, monkeypatch):
    """A run's record comes after the events it logged; they take its hook then,
    so the hook filter pages through them like any other filter."""
    monkeypatch.setattr(inspector, "PAGE_ROWS", 2)
    lines = [_hook(f"step_{i}", {}, pid=7, ts=f"2026-11-28T13:12:3{i}+00:00") for i in range(4)]
    lines += [_hook("other", {}, pid=8, ts="2026-11-28T13:12:35+00:00")]
    lines += [_run(7, "2026-11-28T13:12:36+00:00", hook="Stop", script="s.py", duration_ms=7000)]
    inspector.HOOK_LOG.write_text("\n".join(lines) + "\n")
    pages = _walk_older(inspector, hook=["Stop"])
    assert [_titles(page) for page in pages] == [
        ["step_3", "step_2"],
        ["step_1", "step_0"],
        ["Stop: s.py (7000 ms, ok)"],
    ]


# -- Review fixes (PR #687) -------------------------------------------------------


def _serve(handler_class):
    """An HTTP server on a free local port, serving in a thread; stopped by the caller."""
    import threading
    from http.server import ThreadingHTTPServer

    server = ThreadingHTTPServer(("127.0.0.1", 0), handler_class)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def _get(port: int, path: str, **headers) -> int:
    import http.client

    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    try:
        connection.request("GET", path, headers=headers)
        response = connection.getresponse()
        response.read()
        return response.status
    finally:
        connection.close()


def test_only_requests_addressed_to_this_machine_are_answered(inspector):
    """A page that points its own hostname at 127.0.0.1 (DNS rebinding) sends
    that hostname as Host; a page of another site sends its Origin. Both are
    refused on every route, before any routing."""
    server = _serve(inspector.Handler)
    port = server.server_address[1]
    try:
        for path in ("/api/events", "/api/status", "/", "/no-such-page"):
            assert _get(port, path, Host=f"evil.example:{port}") == 403, path
            assert _get(port, path, Host=f"127.0.0.1:{port}", Origin="http://evil.example") == 403
        assert _get(port, "/api/status", Host=f"127.0.0.1:{port}") == 200
        assert _get(port, "/api/status", Host=f"localhost:{port}") == 200
        assert _get(port, "/api/status", Host=f"[::1]:{port}") == 200
        assert _get(port, "/", Host=f"localhost:{port}", Origin=f"http://localhost:{port}") == 200
        assert _get(port, "/no-such-page", Host=f"127.0.0.1:{port}") == 404
        # A cursor that is not a row's order is refused with a 400, not a crash.
        bad = urllib.parse.quote(json.dumps({"not": "a cursor"}))
        assert _get(port, f"/api/events?before={bad}", Host=f"127.0.0.1:{port}") == 400
        # Another port on this machine is another site.
        assert _get(port, "/api/status", Host=f"127.0.0.1:{port + 1}") == 403
    finally:
        server.shutdown()
        server.server_close()


def test_the_api_key_is_not_sent_past_a_redirect(inspector):
    """urllib would follow a redirect and resend every header, the API key with
    it: the inspector stops at the redirect and says so."""
    from http.server import BaseHTTPRequestHandler

    received = []

    class Elsewhere(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            received.append(self.headers.get("X-Api-Key"))
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"[]")

    elsewhere = _serve(Elsewhere)

    class Redirecting(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            self.send_response(302)
            self.send_header("Location", f"http://127.0.0.1:{elsewhere.server_address[1]}/runs")
            self.end_headers()

    redirecting = _serve(Redirecting)
    try:
        inspector.SERVER = f"http://127.0.0.1:{redirecting.server_address[1]}"
        inspector.KEY_FILE.write_text(json.dumps({"api_key": "k-1", "base_url": inspector.SERVER}))
        rows, error = inspector.server_runs()[:2]
        assert rows == [] and "302" in error
        assert received == []
    finally:
        for server in (redirecting, elsewhere):
            server.shutdown()
            server.server_close()


def test_a_late_code_graph_question_is_one_row_marked_late(inspector, monkeypatch):
    """A question that ran out of time is logged as an error and then as the
    lookup's empty outcome with the same time: one row, marked late, and the only
    row "Late answers only" keeps. An answer inside the limit is not late.

    The error is the one the plugin's deadline really raises, and the question
    gets only what is left of the budget, so it stops short of 3000 ms."""
    import _deadlines

    monkeypatch.delenv("COGNEE_FILE_CONTEXT_BUDGET", raising=False)
    with pytest.raises(TimeoutError) as ran_out:
        _deadlines.bounded_call(lambda: None, 0)
    timeout = {"stage": "code", "error": str(ran_out.value)[:200], "elapsed_ms": 2960}
    # The same deadline on an earlier start: the error text is not one this
    # version knows, but the lookup as a whole took the budget.
    reworded = {"stage": "code", "error": "gave up", "elapsed_ms": 2930}

    def outcome(pid, ts, elapsed_ms):
        detail = {"reason": "empty", "code_ms": 2930, "elapsed_ms": elapsed_ms, "lanes": ["code"]}
        return _hook("file_context_skipped", detail, pid=pid, ts=ts)

    inspector.HOOK_LOG.write_text(
        "\n".join(
            [
                _hook("file_context_error", timeout, pid=1, ts="2026-11-28T13:12:35.100+00:00"),
                outcome(1, "2026-11-28T13:12:35.200+00:00", 2990),
                _hook("file_context_injected", {"code_ms": 400}, pid=2),
                # An answer that took the whole limit is late too.
                _hook("file_context_skipped", {"reason": "empty", "code_ms": 3000}, pid=3),
                _hook("file_context_error", reworded, pid=5, ts="2026-11-28T13:12:35.300+00:00"),
                outcome(5, "2026-11-28T13:12:35.400+00:00", 2995),
                # Failed fast (refused, not late): the lookup took far less than the budget.
                _hook(
                    "file_context_error",
                    {"stage": "code", "error": "HTTP Error 500", "elapsed_ms": 80},
                    pid=6,
                ),
            ]
        )
        + "\n"
    )
    rows = inspector.snapshot()["events"]
    questions = sorted(
        (row["pid"], row["title"], row.get("late", False))
        for row in rows
        if row["source"] == "enola"
    )
    assert questions == [
        (1, "file_context_error", True),
        (2, "file_context_injected", False),
        (3, "file_context_skipped", True),
        (5, "file_context_error", True),
        (6, "file_context_error", False),
    ]
    # The outcome that repeats the failed question stays a plain plugin event.
    assert [row["title"] for row in rows if row["pid"] == 1 and row["source"] == "plugin"] == [
        "file_context_skipped"
    ]
    late = inspector.events(query={"late": ["1"]})["events"]
    assert sorted(row["pid"] for row in late) == [1, 3, 5]
    # The limit is the plugin's setting.
    monkeypatch.setenv("COGNEE_FILE_CONTEXT_BUDGET", "0.3")
    inspector.HOOK_LOG.write_text(_hook("file_context_injected", {"code_ms": 400}, pid=4) + "\n")
    assert [row.get("late") for row in inspector.snapshot()["events"]] == [True]


def test_rows_inside_one_second_keep_their_milliseconds(inspector):
    """Since the runner stamps each line and each run's start to the millisecond,
    two hooks that run in the same second stand each above its own events."""
    lines = [
        _hook("event_a", {}, pid=1, ts="2026-11-28T13:12:35.120+00:00"),
        _hook("event_b", {}, pid=2, ts="2026-11-28T13:12:35.620+00:00"),
        json.dumps(
            {
                "ts": "2026-11-28T13:12:35.300+00:00",
                "pid": 1,
                "event": "hook_run",
                "detail": {
                    "hook": "PreToolUse",
                    "script": "a.py",
                    "duration_ms": 200,
                    "started_at": "2026-11-28T13:12:35.100+00:00",
                    "outcome": "ok",
                },
            }
        ),
        json.dumps(
            {
                "ts": "2026-11-28T13:12:35.800+00:00",
                "pid": 2,
                "event": "hook_run",
                "detail": {
                    "hook": "PostToolUse",
                    "script": "b.py",
                    "duration_ms": 200,
                    "started_at": "2026-11-28T13:12:35.600+00:00",
                    "outcome": "ok",
                },
            }
        ),
    ]
    inspector.HOOK_LOG.write_text("\n".join(lines) + "\n")
    assert _titles(inspector.snapshot()) == [
        "event_b",
        "PostToolUse: b.py (200 ms, ok)",
        "event_a",
        "PreToolUse: a.py (200 ms, ok)",
    ]


def test_a_hook_row_stands_where_the_real_runner_says_the_run_started(inspector, tmp_path):
    """The record and the event come from the plugin's runner and logger, so
    the reader and the writers cannot drift apart."""
    import subprocess

    script = tmp_path / "hook.py"
    script.write_text(
        "import json, os, sys, time\n"
        "sys.stdin.read()\n"
        "sys.path.insert(0, sys.argv[1])\n"
        "from _logfiles import log_stamp\n"
        "time.sleep(0.2)\n"
        "log = os.path.join(os.path.expanduser('~'), '.cognee-plugin', 'claude-code', 'hook.log')\n"
        "line = {'ts': log_stamp(), 'pid': os.getpid(), 'event': 'inside', 'detail': {}}\n"
        "with open(log, 'a') as f:\n"
        "    f.write(json.dumps(line) + '\\n')\n",
        encoding="utf-8",
    )
    env = {k: v for k, v in os.environ.items() if not k.startswith("COGNEE_")}
    env.update(HOME=str(tmp_path), USERPROFILE=str(tmp_path))
    (tmp_path / ".cognee-plugin" / "claude-code").mkdir(parents=True, exist_ok=True)
    result = subprocess.run(
        [
            sys.executable,
            str(CLAUDE.scripts_dir / "hook_runner.py"),
            str(script),
            str(CLAUDE.scripts_dir),
        ],
        input=json.dumps({"hook_event_name": "PreToolUse", "session_id": SESSION}).encode(),
        env=env,
        capture_output=True,
        timeout=60,
    )
    assert result.returncode == 0, result.stderr
    inspector.HOOK_LOG = tmp_path / ".cognee-plugin" / "claude-code" / "hook.log"
    record = next(
        json.loads(line)
        for line in inspector.HOOK_LOG.read_text().splitlines()
        if '"hook_run"' in line
    )
    rows = inspector.snapshot()["events"]
    assert [row["title"] for row in rows] == [
        "inside",
        f"PreToolUse: hook.py {CLAUDE.scripts_dir} ({record['detail']['duration_ms']} ms, ok)",
    ]
    assert rows[1]["ts"] == record["detail"]["started_at"][:19]
    assert rows[0]["hook"] == "PreToolUse" and rows[0]["session"] == SESSION


def test_code_graph_warnings_are_rows_only_when_asked_for(inspector):
    """While a repository is indexed, the code-graph logger warns about every
    import it cannot resolve, quoting the repository's paths, which can hold any
    word the page looks for. Its lines are told by the logger's name, at the end
    of the line or before the line's key=value fields, and are rows only with
    "Show code-graph warnings" on. Its errors are always rows."""
    # As cognee's console renderer writes them, colours included.
    unresolved = (
        "\x1b[2m2026-12-08T14:05:09.687805\x1b[0m [\x1b[33m\x1b[1mwarning  \x1b[0m] "
        "\x1b[1mSkipping relation 'imports' from "
        "'integrations/antigravity/scripts/_code_graph -> hashlib': "
        "target 'hashlib' is unresolved.\x1b[0m [\x1b[0m\x1b[1m\x1b[34mcode_graph\x1b[0m]\x1b[0m"
    )
    with_fields = (
        "2026-12-08T14:05:09.700000 [warning  ] Skipping relation 'calls' from "
        "'scripts/run_improve -> review': target 'review' is unresolved. "
        "[code_graph] repo=cognee-integrations"
    )
    lines = [
        unresolved,
        with_fields,
        "2026-12-09T17:05:55.121 [info     ] Applying code facts for repo [code_graph]",
        "2026-12-09T17:05:56.000 [info     ] Running enola: /x/enola check [cognee.code]",
        "2026-12-09T17:05:57.000 [error    ] code_graph: failed to load facts [code_graph]",
    ]
    inspector.SERVER_LOG.write_text("\n".join(lines) + "\n")
    server_only = {"src": ["server,enola"]}
    assert _titles(inspector.events(query=server_only)) == [
        "code_graph: failed to load facts",
        "Running enola: /x/enola check [cognee.code]",
    ]
    shown = _titles(inspector.events(query=dict(server_only, cg=["1"])))
    assert len(shown) == 5
    assert any("_code_graph -> hashlib" in title for title in shown)
    assert any("repo=cognee-integrations" in title for title in shown)


def test_failures_are_errors_and_routine_events_are_named_exactly(inspector):
    """A hook that exits with a status other than 0 and 2 is an error; exit 2 is a
    deliberate block. Start-up failures whose names do not say so are errors,
    and "Hide routine events" does not hide them; the same under schema 2."""
    ended = "2026-11-28T13:12:36.000+00:00"
    canonical = json.dumps(
        {
            "ts": ended,
            "pid": 20,
            "event": "bootstrap.server_unhealthy",
            "legacy_event": "bootstrap_server_unhealthy",
            "detail": {},
        }
    )
    routine_v2 = json.dumps(
        {
            "ts": ended,
            "pid": 21,
            "event": "store.session_key",
            "legacy_event": "store_session_key",
            "detail": {},
        }
    )
    harmless_v2 = json.dumps(
        {
            "ts": ended,
            "pid": 22,
            "event": "runtime.state_users_me_failed",
            "legacy_event": "runtime_state_users_me_failed",
            "detail": {},
        }
    )
    inspector.HOOK_LOG.write_text(
        "\n".join(
            [
                _run(
                    1, ended, hook="Stop", script="a.py", duration_ms=1, outcome="exit", exit_code=1
                ),
                _run(
                    2, ended, hook="Stop", script="b.py", duration_ms=1, outcome="exit", exit_code=0
                ),
                _run(
                    3,
                    ended,
                    hook="PreToolUse",
                    script="c.py",
                    duration_ms=1,
                    outcome="exit",
                    exit_code=2,
                ),
                _hook("bootstrap_server_unhealthy", {}, pid=10),
                _hook("bootstrap_main_exception", {"error": "x"}, pid=11),
                _hook("bootstrap_spawned", {}, pid=12),
                canonical,
                routine_v2,
                harmless_v2,
            ]
        )
        + "\n"
    )
    rows = {row["pid"]: row for row in inspector.events(query={"quiet": ["1"]})["events"]}
    assert (rows[1]["level"], rows[2]["level"], rows[3]["level"]) == ("error", "info", "info")
    assert rows[3]["blocked"] is True and rows[1]["blocked"] is False
    assert rows[10]["level"] == rows[11]["level"] == rows[20]["level"] == "error"
    # Routine bookkeeping is hidden by its exact name, under either schema.
    assert 12 not in rows and 21 not in rows
    assert rows.get(22) is None  # routine, and not an error
    everything = {row["pid"]: row for row in inspector.events()["events"]}
    assert everything[22]["level"] == "info"


# Every event the plugin logs that the page shows as info, reviewed: none of
# them is a failure. Every other name in ``event_names.EVENT_NAMES`` is an error.
REVIEWED_INFO_EVENTS = frozenset(
    """
    adhoc_allow_rules_removed agent_lifecycle_unsupported agent_register_result
    agent_unregister_result agent_unregister_skipped_no_auth
    agent_unregister_skipped_no_session_name already_running_for_parent asked
    auto_improve_fired auto_improve_skipped_no_auth auto_improve_throttled
    base_url_changed_mid_session bash_capture_decision boot_refused_server_present
    bootstrap_complete bootstrap_owns_ready bootstrap_registered bootstrap_spawned
    bootstrap_waiting_for_peer bridge_done bridge_skipped_no_auth bridge_target_switched
    capture_spooled check_asked claude_context_cleared clear_context_skipped_stop_hook_active
    cloud_capture_delivered cloud_work_expired cloud_work_retry cloud_worker_idle_exit
    code_autoindex code_index_offer_skipped code_index_offered code_lane_armed
    code_reingest_skipped code_reingest_skipped_server code_reingest_submitted
    code_reingest_unchanged coding_block_delivered coding_capture_no_session_key
    coding_cooldown_improve coding_lessons_warmed
    coding_memory_server_unsupported
    coding_server_mode_mismatch coding_state_locked coding_unit_captured
    coding_unit_drained cognee_extras_missing_at_newer cognee_extras_missing_at_pin
    cognee_install_ready cognee_install_skipped_at_pin cognee_install_skipped_newer
    cognify_poll_transient completion
    conn_state_unverified connection_reprobe_no_heal connection_self_healed
    context_cache_refresh_dropped context_lookup_empty context_lookup_hit
    context_lookup_machine_prompt_skipped context_lookup_missing_session_key
    context_lookup_session_key context_lookup_short_prompt credits_fetch_empty
    credits_payment_cleared credits_payment_required credits_refresh_skipped_no_tenant
    credits_tenant_not_in_overview credits_turn_refresh dataset_ensure_http_status
    dataset_ensured dataset_name_sanitized dataset_switched endpoint_mode_selected
    env_file_template_created exit_sync_deferred exit_target_switched
    exit_watcher_already_running exit_watcher_started exiting file_context_injected
    file_context_skipped final_sync_once_already_claimed final_sync_once_claimed
    final_sync_once_no_token final_sync_once_pruned final_sync_once_released hook_run
    host_python_too_old_for_venv https_context_no_ca_bundle idle_trigger
    idle_watcher_restarted improve_fired improve_incomplete_drain improve_throttled
    improve_unsupported launch_dataset_ids_skipped legacy_config_json_removed
    llm_key_check_inconclusive llm_key_check_skipped llm_key_not_set llm_key_ok
    managed_endpoint_boot_refused memory_credit missing_payload_session_id mode_decision
    no_session_id observer_applied observer_refused observer_skipped parent_exited
    pidfile_replaced plugin_agent_provisioned plugin_identity_reprovisioned
    plugin_identity_reverted plugin_identity_skipped plugin_provision_retry_after_update
    plugin_provision_skipped precompact_anchor precompact_empty
    precompact_missing_session_key precompact_start precompact_sync_deferred probe
    project_memory_prepared prompt_missing_session_key prompt_pending prompt_session_key
    recall_breaker_open recall_budget_exceeded recall_budget_reduced
    recall_context_trimmed recall_context_unparsed recall_graph_not_built
    recall_guidance_absent recall_mode_notice_shown recall_mode_set
    recall_skipped_not_ready retire runtime_state_connection_lookup_failed
    runtime_state_users_me_failed server_bootstrap_lock_acquired
    server_bootstrap_lock_released server_bootstrap_lock_stale_reaped
    server_bootstrap_warning server_console_capture_unavailable server_orphans_stopped
    server_unbound session_bridge_done
    session_resolved session_start_cloud_check shared_memory_opted_out
    shared_memory_refreshed
    shared_memory_resolved shared_memory_skipped shared_memory_wired signal
    signal_received skip_self_cognee_bash slow_streak_escalated started state_sweep
    statusline_configured statusline_evicted statusline_setup_skipped stop_sentinel_seen
    stop_stored stopped store_buffered_warming store_missing_session_key
    store_session_key switch_aborted_handle_cleanup switch_old_handle_released
    switch_sync_not_started switch_sync_queued switch_sync_result switch_sync_started
    switch_watcher_restarted sync_bridge_deferred_busy sync_bridge_done
    sync_deferred_to_shutdown_worker sync_detached_skipped_duplicate
    sync_missing_session_key sync_no_target_sessions sync_notice_shown sync_payload
    sync_retry_scheduled sync_session_key sync_skipped_no_auth sync_start
    sync_start_delayed sync_stopped_watcher telemetry_flushed trace_skipped_low_signal
    trace_store_noresult trace_stored update_check venv_reexec_skipped
    warmup_drain_backoff
    warmup_drain_budget_exceeded warmup_drain_skipped_locked warmup_drained
    warmup_verify_unavailable
    classified code_index_confirm_started held late line passed project_tag_chosen
    released skipped stopped
    read_without_lines refused summary unavailable
    coding_start_lessons coding_prompt_lessons coding_file_lessons
    coding_cross_project_lessons coding_lessons_used coding_lessons_unsupported
    coding_lessons_restated
    coding_lesson_learned coding_learning_signal coding_learning_started
    coding_learning_run coding_learning_skipped
    decided index_waited late_problems_given problem result reviewer_returned
    reviewer_started rewritten report_turn
    returned
    launched revised delivered waiting gone
    turn_numbers
    finding
    written
    """.split()
)


def test_every_event_the_plugin_logs_is_classed_on_purpose(inspector):
    """The page decides that an event is a failure from words in its name. Every
    name the plugin logs is run through that rule, under its legacy and its
    canonical name (COGNEE_LOG_EVENT_SCHEMA=2), and the ones it calls info are
    the reviewed list above: a new event fails here until it is classed."""
    import event_names

    info = set()
    for key, canonical in event_names.EVENT_NAMES.items():
        legacy = key.split(":", 1)[1]
        level = inspector._event_level((legacy, ""), legacy)
        assert inspector._event_level((canonical, legacy), legacy) == level, key
        if level == "info":
            info.add(legacy)
    assert sorted(info - REVIEWED_INFO_EVENTS) == [], "new info events: review them"
    assert sorted(REVIEWED_INFO_EVENTS - info) == [], "reviewed as info, now errors"


def test_using_the_page_changes_no_file_and_only_reads_the_server(inspector, monkeypatch, tmp_path):
    """SDK-2024: while the page is open and used, no file of the plugin changes and
    the server gets no request that writes. The page is loaded, refreshed, paged
    back to its oldest row and filtered through the real handler; every request the
    inspector sends the server is recorded."""
    import http.client

    monkeypatch.setattr(inspector, "PAGE_ROWS", 4)
    _write_backlog(tmp_path)
    inspector.LESSON_CACHE.mkdir()
    (inspector.LESSON_CACHE / "l1.txt").write_text("Lesson-Type: pitfall\n\nRun the tests.\n")
    inspector.HOOK_LOG.write_text(
        _events(10)
        + _hook("coding_prompt_lessons", {"lesson_ids": ["l1"]}, ts="2026-11-28T10:01:00+00:00")
        + "\n"
    )
    # Stamped as the server stamps its log, so it becomes a row: the error rows
    # (and the grouping of error lines) are read on this path too.
    inspector.SERVER_LOG.write_text("2026-11-28T10:00:05.123456 [error    ] boom\n")
    inspector.KEY_FILE.write_text(json.dumps({"api_key": "k", "base_url": inspector.SERVER}))
    sent = []

    class Reply:
        def __init__(self, body):
            self.body = body

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def read(self):
            return json.dumps(self.body).encode()

    def keyed(request, timeout=None):
        sent.append((request.get_method(), request.full_url.split("?")[0]))
        return Reply([{"id": "r", "operation_name": "improve", "outcome": "succeeded"}])

    def plain(url, timeout=None):
        # urlopen sends a bare URL as GET, and a Request by its own method.
        method = url.get_method() if hasattr(url, "get_method") else "GET"
        sent.append((method, str(getattr(url, "full_url", url))))
        return Reply({"status": "ready"})

    monkeypatch.setattr(inspector, "_open_with_key", keyed)
    monkeypatch.setattr(inspector.urllib.request, "urlopen", plain)
    monkeypatch.setattr(inspector, "server_health", inspector.unstubbed_server_health)
    before = _file_states(tmp_path)

    server = _serve(inspector.Handler)
    port = server.server_address[1]
    host = {"Host": f"127.0.0.1:{port}"}

    def fetch(path: str, method: str = "GET"):
        connection = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        try:
            connection.request(method, path, headers=host)
            response = connection.getresponse()
            return response.status, response.read()
        finally:
            connection.close()

    try:
        assert fetch("/")[0] == 200
        for _refresh in range(3):
            assert fetch("/api/status")[0] == 200
            status, body = fetch("/api/events")
            assert status == 200
        page, pages = json.loads(body), 1
        while page["page"]["older"]:
            cursor = urllib.parse.quote(json.dumps(page["page"]["older"]))
            status, body = fetch(f"/api/events?before={cursor}")
            assert status == 200
            page, pages = json.loads(body), pages + 1
        assert pages > 1
        chosen = inspector._session_token(SESSION)
        for query in ("errors=1", f"session={chosen}", "late=1", "q=boom", "src=run"):
            assert fetch(f"/api/events?{query}")[0] == 200
        for query in ("errors=1", "q=boom"):
            found = json.loads(fetch(f"/api/events?{query}")[1])["events"]
            assert [(row["source"], row["title"]) for row in found] == [("server", "boom")]
        # The page answers nothing but GET.
        assert fetch("/api/events", "POST")[0] == 501
    finally:
        server.shutdown()
        server.server_close()

    assert _file_states(tmp_path) == before
    assert sent, "the inspector asked the server nothing"
    assert ("GET", f"{inspector.SERVER}/health") in sent
    assert {method for method, _url in sent} == {"GET"}
    assert {url.removeprefix(inspector.SERVER) for _method, url in sent} <= {
        "/health",
        "/api/v1/activity/pipeline-runs",
    }


# -- Second review (PR #687) ------------------------------------------------------


def test_a_malformed_record_costs_its_own_row_not_every_request(inspector, tmp_path, monkeypatch):
    """A line the inspector cannot turn into a row (here a ``pid`` that is a
    list, which cannot key the process table) used to fail every request, and
    each retry added the lines before it again. It is skipped now, and so are a
    lesson file that is not UTF-8 and a bridge file whose ``pending_entries`` is
    not a list."""
    inspector.HOOK_LOG.write_text(
        "\n".join(
            [
                _hook("before_it", {}, pid=1, ts="2026-11-28T13:12:34+00:00"),
                json.dumps({"ts": "2026-11-28T13:12:35+00:00", "pid": [], "event": "bad"}),
                _hook("coding_prompt_lessons", {"lesson_ids": ["l1"]}, pid=2),
            ]
        )
        + "\n"
    )
    inspector.LESSON_CACHE.mkdir()
    (inspector.LESSON_CACHE / "l1.txt").write_bytes(b"Lesson-Type: pitfall\n\nRun \xff tests.\n")
    for _refresh in range(3):
        rows = inspector.events()["events"]
        assert _titles({"events": rows}) == ["coding_prompt_lessons", "before_it"]
    assert rows[0]["lessons"] == [{"id": "l1", "type": "pitfall", "text": "Run � tests."}]

    bridge = tmp_path / ".cognee-plugin" / "claude-code" / "bridge"
    bridge.mkdir(parents=True)
    (bridge / "host.json").write_text(
        json.dumps({"a": {"pending_entries": 5}, "b": {"pending_entries": [{"_buffered_at": 1}]}})
    )
    module = _load(monkeypatch, tmp_path, "cognee_inspector_bad_bridge")
    assert module.capture_backlog()["pending"] == 1


def test_a_server_that_does_not_answer_does_not_hold_up_the_page(inspector, monkeypatch):
    """The server's newest runs and its health are fetched in a thread of their
    own, and a page answers from what that thread last brought. A server that
    accepts connections and does not answer used to hold every page for about
    19 s: 8 s for its newest runs, 8 more for older ones, 3 for its health. Once
    the newest runs failed, no older ones are asked for."""
    import threading
    import time

    answer = threading.Event()
    asked = []

    def hung_runs(request, timeout=None):
        asked.append(request.full_url)
        answer.wait(10)
        raise TimeoutError("timed out")

    def hung_health():
        answer.wait(10)
        return {"status": "unreachable", "error": "TimeoutError"}

    inspector.KEY_FILE.write_text(json.dumps({"api_key": "k", "base_url": inspector.SERVER}))
    monkeypatch.setattr(inspector, "_open_with_key", hung_runs)
    monkeypatch.setattr(inspector, "server_health", hung_health)
    inspector.HOOK_LOG.write_text(_hook("prompt_stored", {}) + "\n")
    inspector._POLLER.start()
    try:
        started = time.monotonic()
        for _refresh in range(3):
            page = inspector.events()
            assert _titles(page) == ["prompt_stored"]
            assert page["health"] == {"status": "checking"}
        # Answered while the server still had not.
        assert not answer.is_set() and time.monotonic() - started < 5
        answer.set()
        deadline = time.monotonic() + 10
        while not inspector.status()["runs_error"] and time.monotonic() < deadline:
            time.sleep(0.02)
        page = inspector.events()
        assert page["runs_error"] == "TimeoutError: timed out"
        assert page["health"]["status"] == "unreachable"
        assert _titles(page) == ["prompt_stored"]
    finally:
        answer.set()
        inspector._POLLER.stop()
    assert asked and all("offset=0" in url for url in asked)


def test_a_live_refresh_carries_one_page_of_300_rows(inspector):
    """A live refresh sends every row with its whole detail, the text a hook
    added for Claude included (up to 64 KiB of it), every 2.5 s. With 8 KB added
    per hook run, 1,500 rows made an answer of 13 MB; a page of 300 rows makes
    about 2.6 MB."""
    added = "context " * 1024
    lines = [
        _run(
            i,
            f"2026-11-28T10:{i // 60:02d}:{i % 60:02d}+00:00",
            hook="UserPromptSubmit",
            script="session-context-lookup.py",
            duration_ms=5,
            added_for_claude=added,
        )
        for i in range(400)
    ]
    inspector.HOOK_LOG.write_text("\n".join(lines) + "\n")
    page = inspector.events()
    assert inspector.PAGE_ROWS == 300
    assert len(page["events"]) == 300 and page["page"]["older"]
    assert len(json.dumps(page)) < 3_000_000


def test_runs_of_another_key_leave_the_page_with_their_sessions(inspector, monkeypatch):
    """The runs on the page are the current key's. When the key or the server
    changes, the key is removed, or the server answers 401, the runs kept so far
    go, with the sessions only they named, and ``runs_generation`` counts up so
    the page drops its cursors and open rows. A timeout keeps them: a short
    outage does not empty the page. The count carries nothing of the key."""
    import urllib.error

    improve = {
        "id": "run-a",
        "operation_name": "improve",
        "outcome": "succeeded",
        "started_at": "2026-11-28T13:17:00",
        "session_ids": [f"claude_{SESSION}"],
    }
    answers = {"key-a": [improve], "key-b": []}

    class Reply:
        def __init__(self, body):
            self.body = body

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def read(self):
            return json.dumps(self.body).encode()

    def fake_open(request, timeout=None):
        answer = answers[request.get_header("X-api-key")]
        if isinstance(answer, Exception):
            raise answer
        return Reply(answer)

    def use_key(key):
        inspector.KEY_FILE.write_text(json.dumps({"api_key": key, "base_url": inspector.SERVER}))

    def page():
        found = inspector.events(query={"src": ["run"]})
        sessions = [label for _value, label, _ts in found["sessions"]]
        return _titles(found), sessions, found["runs_generation"], found["runs_error"]

    monkeypatch.setattr(inspector, "_open_with_key", fake_open)
    use_key("key-a")
    assert page() == (["improve: succeeded"], [SESSION[:8]], 0, "")
    answers["key-a"] = TimeoutError("timed out")
    assert page() == (["improve: succeeded"], [SESSION[:8]], 0, "TimeoutError: timed out")
    # Another user's key on the same server, whose first answer is empty.
    use_key("key-b")
    assert page() == ([], [], 1, "")
    answers["key-a"] = [improve]
    use_key("key-a")
    assert page() == (["improve: succeeded"], [SESSION[:8]], 2, "")
    inspector.KEY_FILE.unlink()
    titles, sessions, generation, error = page()
    assert (titles, sessions, generation) == ([], [], 3) and error
    use_key("key-a")
    assert page()[:3] == (["improve: succeeded"], [SESSION[:8]], 4)
    answers["key-a"] = urllib.error.HTTPError("url", 401, "Unauthorized", {}, None)
    for _refresh in range(2):  # counted once, not on every refresh
        assert page() == ([], [], 5, "HTTPError: HTTP Error 401: Unauthorized")
    assert "key-a" not in json.dumps(inspector.events())


def test_the_read_gates_timeout_for_the_code_index_is_a_late_question(inspector, monkeypatch):
    """The read gate asks enola's code index and waits a limited time; when the
    wait runs out, the plugin's own ``read_within_limit`` logs ``late``
    (``server.late`` under COGNEE_LOG_EVENT_SCHEMA=2) with ``what`` "the code
    index". That is a late question, with the wait as its duration. Memory
    recall logs the same event for "Cognee memory", which is not."""
    import time

    import _server_wait

    monkeypatch.setattr(_server_wait, "_HOOK_LOG", inspector.HOOK_LOG)

    def run_out(waited_for: str) -> None:
        answer = _server_wait.read_within_limit(
            lambda: time.sleep(1),
            session_id="",
            waited_for=waited_for,
            instead="this read went through unchanged",
            seconds=0.05,
        )
        assert answer.late

    run_out("the code index")
    monkeypatch.setenv("COGNEE_LOG_EVENT_SCHEMA", "2")
    run_out("the code index")
    run_out("Cognee memory")
    rows = inspector.events()["events"]
    assert sorted((row["title"], row["source"], bool(row.get("late"))) for row in rows) == [
        ("late", "enola", True),
        ("server.late", "enola", True),
        ("server.late", "plugin", False),
    ]
    late = inspector.events(query={"late": ["1"]})["events"]
    assert sorted(row["title"] for row in late) == ["late", "server.late"]
    assert all(40 <= row["took_ms"] < 1000 for row in late)


def test_a_fast_code_failure_is_not_late_for_the_graph_lookup_after_it(inspector, monkeypatch):
    """The file-read hook asks the code graph, then the knowledge graph when time
    is left (at least 0.3 s of the budget). Its outcome event gives the time of
    both lookups together: a code question that failed in 80 ms, followed by a
    slow graph lookup, was marked late for the graph's time."""
    monkeypatch.delenv("COGNEE_FILE_CONTEXT_BUDGET", raising=False)
    failed = {"stage": "code", "error": "HTTP Error 500", "elapsed_ms": 80}
    outcome = {"reason": "empty", "code_ms": 80, "graph_ms": 2890, "elapsed_ms": 2990}
    inspector.HOOK_LOG.write_text(
        "\n".join(
            [
                _hook("file_context_error", failed, pid=7, ts="2026-11-28T13:12:35.100+00:00"),
                _hook(
                    "file_context_skipped",
                    dict(outcome, lanes=["code", "graph"]),
                    pid=7,
                    ts="2026-11-28T13:12:38.100+00:00",
                ),
            ]
        )
        + "\n"
    )
    rows = inspector.events()["events"]
    assert [(row["title"], row.get("late", False)) for row in rows if row["source"] == "enola"] == [
        ("file_context_error", False)
    ]
    assert inspector.events(query={"late": ["1"]})["events"] == []


def test_a_run_of_two_sessions_is_found_under_each(inspector, monkeypatch):
    """Cognee can improve two sessions in one run and lists both in its
    ``session_ids``. The session filter took only the first, so the run seemed
    never to have happened for the second."""
    other = "0b0b0b0b-1111-4222-8333-444444444444"
    runs = [
        {
            "id": "both",
            "operation_name": "improve",
            "outcome": "succeeded",
            "started_at": "2026-11-28T13:17:00",
            "session_ids": [f"claude_{SESSION}", f"claude_{other}"],
        }
    ]
    _serve_runs(inspector, monkeypatch, runs)
    for session in (SESSION, other):
        chosen = inspector._session_token(session)
        assert _titles(inspector.events(query={"session": [chosen]})) == ["improve: succeeded"]
    elsewhere = inspector._session_token("0c0c0c0c-1111-4222-8333-444444444444")
    assert inspector.events(query={"session": [elsewhere]})["events"] == []
    choices = inspector.events()["sessions"]
    assert sorted(label for _value, label, _ts in choices) == sorted([SESSION[:8], other[:8]])


def test_clearing_every_source_shows_no_rows(inspector):
    """The page sends ``src=`` when every source chip is cleared. The query
    parser dropped blank values, and a missing ``src`` means every source, so
    every row came back. A blank ``before`` is no cursor: the newest rows."""
    import http.client

    inspector.HOOK_LOG.write_text(_hook("prompt_stored", {}) + "\n")
    server = _serve(inspector.Handler)
    port = server.server_address[1]

    def fetch(path: str) -> dict:
        connection = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        try:
            connection.request("GET", path, headers={"Host": f"127.0.0.1:{port}"})
            response = connection.getresponse()
            assert response.status == 200
            return json.loads(response.read())
        finally:
            connection.close()

    try:
        assert _titles(fetch("/api/events")) == ["prompt_stored"]
        assert fetch("/api/events?src=")["events"] == []
        assert _titles(fetch("/api/events?src=plugin&before=")) == ["prompt_stored"]
    finally:
        server.shutdown()
        server.server_close()


def test_a_session_a_masking_rule_hides_is_hidden_everywhere_and_still_selectable(
    inspector, monkeypatch
):
    """A custom masking rule can hide session ids. The picker sent its sessions
    as tuples, which the sanitizer returns unchanged, and the page chose a
    session by its id. Now the picker's labels are masked, a session is chosen
    by an opaque value, and two sessions that mask alike get a suffix from it."""
    other = "0b0b0b0b-1111-4222-8333-444444444444"
    monkeypatch.setenv("COGNEE_CAPTURE_REDACT_PATTERNS", '["[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f-]+"]')
    later = "2026-11-28T13:12:36+00:00"
    inspector.HOOK_LOG.write_text(
        "\n".join(
            [
                _hook("store_session_key", {"value": SESSION}, pid=1),
                _hook("prompt_stored", {}, pid=1),
                _hook("store_session_key", {"value": other}, pid=2, ts=later),
                _hook("prompt_stored", {}, pid=2, ts=later),
            ]
        )
        + "\n"
    )
    page = inspector.events()
    response = json.dumps(page)
    assert SESSION[:8] not in response and other[:8] not in response
    labels = [label for _value, label, _ts in page["sessions"]]
    assert len(set(labels)) == 2
    assert all(label.startswith("[redacted:custom] #") for label in labels)
    for value, _label, _ts in page["sessions"]:
        rows = inspector.events(query={"session": [value]})["events"]
        assert [row["title"] for row in rows] == ["prompt_stored", "store_session_key"]
        assert {(row["session"], row["session_key"]) for row in rows} == {
            ("[redacted:custom]", value)
        }


def test_masking_rules_in_the_plugins_config_file_apply_to_the_page(
    inspector, tmp_path, monkeypatch
):
    """The plugin README has users set COGNEE_CAPTURE_REDACT_PATTERNS in
    ~/.cognee/.env, which the hooks load. The inspector read only its own
    environment, so text that only such a rule hides reached the page. It now
    takes the setting from that file as the hooks do: a shell export wins, and
    an invalid pattern in the file stops it at start, naming the file."""
    name = "COGNEE_CAPTURE_REDACT_PATTERNS"
    # check_redact_patterns() sets it in this process: put back after the test.
    monkeypatch.setenv(name, "")
    monkeypatch.delenv(name)
    env_file = tmp_path / ".cognee" / ".env"
    env_file.parent.mkdir()
    env_file.write_text(f'{name}=["internal-[0-9]+"]\nCOGNEE_SERVICE_URL=http://x.invalid\n')
    before = _file_states(tmp_path / ".cognee")
    inspector.HOOK_LOG.write_text(_hook("recall_injected", {"text": "ticket internal-4711"}) + "\n")

    inspector.check_redact_patterns()
    page = json.dumps(inspector.events())
    assert "internal-4711" not in page and "ticket [redacted:custom]" in page
    # Only that setting is read, and the file is not changed.
    assert "COGNEE_SERVICE_URL" not in os.environ
    assert _file_states(tmp_path / ".cognee") == before

    monkeypatch.setenv(name, '["ticket"]')
    inspector.check_redact_patterns()
    assert "[redacted:custom] internal-4711" in json.dumps(inspector.events())

    monkeypatch.delenv(name)
    env_file.write_text(f'{name}=["([bad"]\n')
    with pytest.raises(SystemExit) as stopped:
        inspector.check_redact_patterns()
    assert str(env_file) in str(stopped.value) and "([bad" in str(stopped.value)


def test_a_failure_inside_the_inspector_is_an_answer_the_page_can_show(inspector, monkeypatch):
    """An exception inside a request dropped the connection, so the page could
    only say the inspector was not reachable. It now answers 500 with what
    failed, masked, and the page shows that status."""
    import http.client

    def broken(*args, **kwargs):
        raise RuntimeError(f"cannot read {VENDOR_KEY}")

    monkeypatch.setattr(inspector, "events", broken)
    server = _serve(inspector.Handler)
    port = server.server_address[1]
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    try:
        connection.request("GET", "/api/events", headers={"Host": f"127.0.0.1:{port}"})
        response = connection.getresponse()
        status, body = response.status, json.loads(response.read())
    finally:
        connection.close()
        server.shutdown()
        server.server_close()
    assert status == 500
    assert body == {"error": "RuntimeError: cannot read [redacted:vendor-key]"}


def test_a_run_whose_session_list_is_not_a_list_breaks_no_request(inspector, monkeypatch):
    """A run whose ``session_ids`` is not a list gets no session, and its detail
    shows what the server sent. Linking improves to what started them read that
    raw value: an improve with a number there raised TypeError on every request
    until the inspector restarted. It now reads the run's checked sessions."""
    runs = [
        {
            "id": "broken",
            "operation_name": "improve",
            "outcome": "succeeded",
            "started_at": "2026-11-28T13:17:00",
            "session_ids": 5,
        },
        {
            "id": "named",
            "operation_name": "improve",
            "outcome": "succeeded",
            "started_at": "2026-11-28T13:10:00",
            "session_ids": [f"claude_{SESSION}"],
        },
    ]
    _serve_runs(inspector, monkeypatch, runs)
    fired = {"session": f"claude_{SESSION}", "trigger": "final", "ok": True}
    inspector.HOOK_LOG.write_text(
        _hook("improve_fired", fired, ts="2026-11-28T13:18:00+00:00") + "\n"
    )
    for _refresh in range(2):
        rows = inspector.events(query={"src": ["run"]})["events"]
        by_id = {row["detail"]["id"]: row for row in rows}
        assert by_id["broken"]["session"] == ""
        assert by_id["broken"]["detail"]["session_ids"] == 5
        assert "started_by" not in by_id["broken"]["detail"]
        assert by_id["named"]["detail"]["started_by"] == "final"


def test_a_failure_in_the_poller_is_printed(inspector, monkeypatch, capsys):
    """The thread that asks the server dropped any exception of the inspector's
    own without a word, so a request that then failed gave no clue why. It now
    prints the traceback, as a failed request does, and tries again next round."""

    def broken():
        inspector._POLLER.stopped.set()  # one round only
        raise RuntimeError("a fault of the inspector's own")

    monkeypatch.setattr(inspector, "poll_server", broken)
    inspector._POLLER.wanted.set()
    inspector._POLLER._loop()
    assert "RuntimeError: a fault of the inspector's own" in capsys.readouterr().err


def test_the_paging_cursor_carries_no_run_id_or_session_id(inspector, monkeypatch):
    """A page's ``older`` cursor is a row's order, which the page sends back
    unchanged, so it is not masked. A run's order ended with the run's id, or,
    for a run without one, with a string that held its session ids: a masking
    rule that hides ids did not hide them in the cursor. The order now ends with
    a digest of the run's identity, and paging still reaches every run once."""
    monkeypatch.setenv("COGNEE_CAPTURE_REDACT_PATTERNS", '["[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f-]+"]')
    monkeypatch.setattr(inspector, "PAGE_ROWS", 2)
    run_ids = [f"7e57000{i}-0000-4000-8000-00000000000{i}" for i in range(4)]
    runs = [
        {
            # The first page's cursor stops on the run without an id, the
            # second page's on a run with one.
            "id": "" if i == 2 else run_ids[i],
            "operation_name": "improve",
            "outcome": "succeeded",
            "started_at": f"2026-11-28T13:17:0{i}",
            "dataset_name": f"set{i}",
            "session_ids": [f"claude_{SESSION}"],
        }
        for i in range(4)
    ]
    _serve_runs(inspector, monkeypatch, runs)
    pages = _walk_older(inspector, src=["run"])
    assert [_titles(page) for page in pages] == [
        ["improve: succeeded (set3)", "improve: succeeded (set2)"],
        ["improve: succeeded (set1)", "improve: succeeded (set0)"],
        [],
    ]
    response = json.dumps(pages)
    assert SESSION[:8] not in response
    assert not [run_id for run_id in run_ids if run_id[:8] in response]


def test_the_header_says_when_the_inspector_restarted(inspector, tmp_path, monkeypatch):
    """The page chooses a session by a value made with a key drawn at each start.
    After a restart the session chosen before matched no row, and the page showed
    an empty list without saying why. The header now carries ``start_id``, drawn
    at each start too: when it changes, the page drops the chosen session."""
    log = _hook("store_session_key", {"value": SESSION}) + "\n" + _hook("prompt_stored", {})
    inspector.HOOK_LOG.write_text(log + "\n")
    page = inspector.events()
    [[value, _label, _ts]] = page["sessions"]
    assert len(inspector.events(query={"session": [value]})["events"]) == 2
    start_id = page["start_id"]
    assert start_id and inspector.status()["start_id"] == start_id
    assert inspector.events()["start_id"] == start_id

    restarted = _load(monkeypatch, tmp_path, "cognee_inspector_after_restart")
    restarted.HOOK_LOG = inspector.HOOK_LOG
    restarted.SERVER_LOG = inspector.SERVER_LOG
    restarted.KEY_FILE = inspector.KEY_FILE
    restarted.capture_backlog = inspector.capture_backlog
    restarted.server_health = inspector.server_health
    page = restarted.events()
    assert page["start_id"] != start_id
    assert restarted.events(query={"session": [value]})["events"] == []
    [[new_value, _label, _ts]] = page["sessions"]
    assert len(restarted.events(query={"session": [new_value]})["events"]) == 2
