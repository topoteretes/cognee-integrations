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
    module.LESSON_CACHE = tmp_path / "lessons"
    module.KEY_FILE = tmp_path / "api_key.json"
    module.capture_backlog = lambda: {"pending": 0, "oldest_age_seconds": None}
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
    assert seen == [("http://127.0.0.1:9/api/v1/activity/pipeline-runs?limit=100&offset=0", "k")]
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


def test_a_prompts_hook_row_carries_the_turns_capture_counts(inspector):
    """The line a prompt's hook shows says what the last turn saved and held
    back. The counts are read from it; a line without them gives none."""
    ended = "2026-11-28T13:12:36+00:00"
    healthy = "Cognee memory: recall 1 memory; saved last turn 1 prompt / 3 trace / 1 answer"
    outage = (
        "Cognee memory: recall skipped (server unreachable); "
        "saved last turn 0 prompt / 0 trace / 0 answer; "
        "buffered last turn 6 trace / 1 answer (not saved yet); 637 awaiting replay, oldest 20h"
    )
    lookup = {"hook": "UserPromptSubmit", "script": "session-context-lookup.py", "duration_ms": 9}
    inspector.HOOK_LOG.write_text(
        "\n".join(
            [
                _run(1, ended, **lookup, shown=healthy),
                _run(2, ended, **lookup, shown=outage),
                # Not shown to the user, only added for Claude (Codex joins with a dot).
                _run(3, ended, **lookup, added_for_claude=healthy.replace("; ", " · ")),
                _run(4, ended, **lookup, shown="Cognee · recalled 2 memories"),
                _run(5, ended, hook="Stop", script="send-unit.py", duration_ms=9, silent=True),
            ]
        )
        + "\n"
    )
    captures = {row["pid"]: row["captures"] for row in inspector.snapshot()["events"]}
    assert captures == {
        1: {"saved": 5, "held_back": 0, "backlog": 0},
        2: {"saved": 0, "held_back": 7, "backlog": 637},
        3: {"saved": 5, "held_back": 0, "backlog": 0},
        4: None,
        5: None,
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
    it. An automatic improve adds its reason; failed fires are linked too."""
    other = "0b0b0b0b-1111-4222-8333-444444444444"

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
        ("2026-11-28T13:10:00", ""): None,
    }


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
    found = inspector.events(query={"src": ["plugin"], "session": [SESSION]})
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
    monkeypatch.setattr(inspector.urllib.request, "urlopen", fake_urlopen)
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
