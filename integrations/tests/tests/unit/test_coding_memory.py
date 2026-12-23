"""Coding memory mode (COGNEE_CODING_MEMORY=true, SDK-1336).

Capture at the end of each request, one lessons block per session, git tags and
the failure behaviour, for the Claude Code and Codex plugins (``_coding_memory``
is shared verbatim between them, so most tests run on Claude Code only).
"""

from __future__ import annotations

import importlib
import json
import os
import urllib.error
from pathlib import Path

import pytest
from utils.coding_memory import (
    SESSION_KEY,
    claude_transcript,
    codex_item,
    codex_prompt,
    entry_spec,
    git,
    lesson,
    record_sent,
    require_coding,
)

# -- Transcripts --------------------------------------------------------------------


def _codex_transcript(path: Path) -> Path:
    command = {"type": "CommandExecution", "status": "completed"}
    records = [
        codex_prompt("Fix it", "2026-11-05T10:00:00.000Z"),
        codex_item(
            {
                **command,
                "id": "exec-1",
                "command": ["/bin/zsh", "-lc", "ls src"],
                "aggregated_output": "app.py\n",
                "exit_code": 0,
            },
            "2026-11-05T10:00:05.000Z",
        ),
        codex_item(
            {
                **command,
                "id": "exec-2",
                "command": ["/bin/zsh", "-lc", "pytest -q"],
                "aggregated_output": "1 failed",
                "exit_code": 1,
                "status": "failed",
            },
            "2026-11-05T10:00:09.000Z",
        ),
        codex_item(
            {
                "type": "FileChange",
                "id": "fc-1",
                "changes": {
                    "src/app.py": {
                        "type": "update",
                        "unified_diff": "@@ -1 +1 @@\n-x = 1\n+x = 2\n",
                        "move_path": None,
                    }
                },
                "status": "completed",
            },
            "2026-11-05T10:00:12.000Z",
        ),
        {
            "timestamp": "2026-11-05T10:01:00.000Z",
            "type": "event_msg",
            "payload": {"type": "task_complete", "last_agent_message": "Fixed."},
        },
    ]
    path.write_text("\n".join(json.dumps(r) for r in records) + "\n")
    return path


def _transcript(cm, tmp_path: Path, calls=None) -> Path:
    if cm.agent() == "codex":
        return _codex_transcript(tmp_path / "rollout.jsonl")
    calls = calls or [
        ("t1", "Bash", {"command": "ls src"}, "app.py", False),
        ("t2", "Read", {"file_path": "src/app.py"}, "x = 1", False),
        ("t3", "Edit", {"file_path": "src/app.py"}, "String to replace not found", True),
    ]
    return claude_transcript(tmp_path / "session.jsonl", calls)


# -- Setting --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "env, on",
    [
        ({}, True),  # local mode: on by default
        ({"COGNEE_BACKEND": "local", "COGNEE_BASE_URL": "https://example.invalid"}, True),
        ({"COGNEE_BASE_URL": "https://example.invalid"}, False),  # cloud mode: off by default
        # A URL on this machine is local mode: the plugin starts and owns that server.
        ({"COGNEE_BASE_URL": "http://localhost:8011"}, True),
        ({"COGNEE_BASE_URL": "127.0.0.1:9000"}, True),
        ({"COGNEE_BASE_URL": "http://[::1]:8011"}, True),
        ({"COGNEE_BASE_URL": "http://localhost:8011", "COGNEE_CODING_MEMORY": "false"}, False),
        ({"COGNEE_BASE_URL": "http://localhost:8011", "COGNEE_BACKEND": "cloud"}, False),
        ({"COGNEE_BACKEND": "cloud"}, False),
        ({"COGNEE_CODING_MEMORY": "false"}, False),
        ({"COGNEE_CODING_MEMORY": "true", "COGNEE_BASE_URL": "https://example.invalid"}, True),
        ({"COGNEE_CODING_MEMORY": "maybe"}, True),  # an unknown value is as unset
        # The address the hooks use when no base URL is set.
        ({"COGNEE_LOCAL_API_URL": "https://team.example.com"}, False),
        ({"COGNEE_LOCAL_API_URL": "http://localhost:8011"}, True),
        (
            {
                "COGNEE_BASE_URL": "http://localhost:8011",
                "COGNEE_LOCAL_API_URL": "https://team.example.com",
            },
            True,
        ),
        # Asking for an area does not turn coding memory on in cloud mode.
        ({"COGNEE_BASE_URL": "https://example.invalid", "COGNEE_CODING_EDITS": "true"}, False),
        ({"COGNEE_CODING_MEMORY": "false", "COGNEE_CODING_REVIEW": "true"}, False),
    ],
)
def test_coding_memory_is_on_by_default_in_local_mode_only(
    suite, isolated_modules, monkeypatch, env, on
):
    require_coding(suite)
    if suite.name == "codex":
        # Only Claude Code turns it on by default; in Codex only an explicit setting does.
        on = env.get("COGNEE_CODING_MEMORY") == "true"
    config = isolated_modules(suite, "config")  # loading clears the COGNEE_ variables
    light = isolated_modules(suite, "_edit_area") if suite.name == "claude-code" else None
    monkeypatch.delenv("COGNEE_CODING_MEMORY", raising=False)  # the harness pins it off
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    assert config.coding_memory_enabled() is on
    if light is not None:
        assert light.is_coding_memory_on() is on


def test_coding_memory_off_keeps_every_hook_as_before(
    suite, hook_module, isolated_modules, monkeypatch
):
    require_coding(suite)
    config = isolated_modules(suite, "config")
    send_unit = hook_module(suite, "send-unit.py")  # loading clears the COGNEE_ variables
    monkeypatch.setenv("COGNEE_CODING_MEMORY", "false")
    assert config.coding_memory_enabled() is False
    # Codex hands the payload to a detached child (_handoff -> _spawn), Claude
    # captures inline: every way out must stay unused while the setting is off.
    for name in ("_capture", "_handoff", "_spawn", "_run_detached"):
        monkeypatch.setattr(send_unit, name, lambda *a, _n=name: pytest.fail(f"{_n} while off"))
    monkeypatch.setattr(
        send_unit._coding_memory, "warm_lessons", lambda *a: pytest.fail("warmed while off")
    )
    for argv in (["send-unit.py"], ["send-unit.py", "--run", "x"], ["send-unit.py", "--warm"]):
        monkeypatch.setattr("sys.argv", argv)
        monkeypatch.setattr("sys.stdin", __import__("io").StringIO('{"session_id": "x"}'))
        send_unit.main()  # exits before reading anything


def test_hooks_register_the_stop_capture_and_codex_compaction(suite):
    require_coding(suite)
    hooks = json.loads(suite.hooks_json.read_text())["hooks"]
    stop = [h["command"] for group in hooks["Stop"] for h in group["hooks"]]
    assert any("send-unit.py" in c for c in stop)
    if suite.name == "codex":
        assert "compact" in hooks["SessionStart"][0]["matcher"].split("|")


# -- Capture -------------------------------------------------------------------------


def test_capture_sends_every_call_including_failures_and_reads(
    host_cm, tmp_path, repo, monkeypatch
):
    # Host-dependent: parse_transcript dispatches on agent().
    cm = host_cm
    sent = record_sent(cm, monkeypatch)
    path = _transcript(cm, tmp_path)
    request = "Fix it" if cm.agent() == "codex" else "Fix the parser"
    # The prompt hook runs a second after the transcript's prompt record.
    monkeypatch.setattr(cm, "now_iso", lambda: "2026-11-05T10:00:01+00:00")
    cm.begin_turn(SESSION_KEY, request, str(repo))
    head = git(repo, "rev-parse", "HEAD")
    (repo / "src" / "app.py").write_text("x = 2\n")
    git(repo, "commit", "-qam", "second")
    end = git(repo, "rev-parse", "HEAD")

    cm.capture({"transcript_path": str(path), "cwd": str(repo), "last_assistant_message": "Done."})

    traces = [e for e in sent if e["type"] == "trace"]
    qa = [e for e in sent if e["type"] == "qa"]
    if cm.agent() == "codex":
        assert [t["origin_function"] for t in traces] == ["Bash", "Bash", "Edit"]
        assert [t["status"] for t in traces] == ["success", "error", "success"]
        assert traces[0]["method_params"]["command"] == "ls src"
        assert traces[1]["status"] == "error" and "exit code 1" in traces[1]["error_message"]
    else:
        assert [t["origin_function"] for t in traces] == ["Bash", "Read", "Edit"]
        assert traces[2]["status"] == "error"
        assert "not found" in traces[2]["error_message"]
    assert all(t["time"].endswith("+00:00") for t in traces)
    assert len(qa) == 1
    assert qa[0]["question"] == request and qa[0]["answer"] == "Done."
    assert qa[0]["prompt_time"] and qa[0]["time"]
    context = json.loads(qa[0]["context"])
    assert context["start_commit"] == head and context["end_commit"] == end
    assert context["branch"] == "main" and context["date"] == qa[0]["prompt_time"][:10]
    assert context["transcript_path"] == str(path) and context["cwd"] == str(repo)


def test_the_start_commit_is_found_by_its_own_prompt_only(cm, repo):
    first = git(repo, "rev-parse", "HEAD")
    cm.begin_turn(SESSION_KEY, "first", str(repo), prompt_id="p-1")
    (repo / "src" / "app.py").write_text("x = 2\n")
    git(repo, "commit", "-qam", "second")
    cm.begin_turn(SESSION_KEY, "second", str(repo), prompt_id="p-2")
    cm.begin_turn(SESSION_KEY, "no id", str(repo))  # a host that names no prompt

    assert cm.start_commit_of(SESSION_KEY, "p-1") == first
    assert cm.start_commit_of(SESSION_KEY, "p-2") == git(repo, "rev-parse", "HEAD") != first
    assert cm.start_commit_of(SESSION_KEY, "p-3") == ""
    assert cm.start_commit_of(SESSION_KEY, "") == ""
    assert "prompt_id" not in cm.read_state(SESSION_KEY)["turns"][-1]


def test_subagent_calls_are_read_from_their_own_files(cm, sent, tmp_path, repo):
    path = claude_transcript(
        tmp_path / "s.jsonl", [("t1", "Agent", {"prompt": "look"}, "ok", False)]
    )
    sub = tmp_path / "s" / "subagents"
    sub.mkdir(parents=True)
    claude_transcript(
        sub / "agent-a1.jsonl", [("s1", "Grep", {"pattern": "def"}, "app.py", False)], answer="sub"
    )
    cm.capture({"transcript_path": str(path), "cwd": str(repo), "last_assistant_message": "Done."})
    names = [e["origin_function"] for e in sent if e["type"] == "trace"]
    assert names == ["Agent", "Grep"] or sorted(names) == ["Agent", "Grep"]


def test_secrets_and_private_spans_are_removed(cm, sent, tmp_path, repo):
    calls = [("t1", "Bash", {"command": "echo <private>hunter2</private>"}, "ok", False)]
    prompt = "token <private>s3cret</private> please"
    path = claude_transcript(tmp_path / "s.jsonl", calls, request=prompt)
    cm.begin_turn(SESSION_KEY, prompt, str(repo))
    cm.capture({"transcript_path": str(path), "cwd": str(repo), "last_assistant_message": "ok"})
    text = json.dumps(sent)
    assert "hunter2" not in text and "s3cret" not in text and "[private]" in text


def test_plugin_invocations_are_never_sent(cm, sent, tmp_path, repo):
    command = "bash ~/.claude/plugins/cognee/scripts/cognee-search.sh foo"
    path = claude_transcript(
        tmp_path / "s.jsonl",
        [
            ("t1", "Bash", {"command": command}, "x", False),
            ("t2", "Bash", {"command": "pwd"}, "/x", False),  # control: is sent
        ],
    )
    cm.capture({"transcript_path": str(path), "cwd": str(repo), "last_assistant_message": "ok"})
    traces = [e for e in sent if e["type"] == "trace"]
    assert [t["method_params"]["command"] for t in traces] == ["pwd"]


def test_capture_is_off_when_the_server_is_too_old(cm, sent, tmp_path, repo, monkeypatch):
    monkeypatch.setattr(cm, "server_supported", lambda: False)
    path = _transcript(cm, tmp_path)
    assert cm.capture({"transcript_path": str(path), "cwd": str(repo)}) == {
        "skipped": "server_unsupported"
    }
    assert sent == []


def test_cloud_mode_spools_and_local_mode_buffers(host_cm, suite, isolated_modules, monkeypatch):
    # Host-dependent: only Claude Code ships the cloud worker _cloud_spool reads.
    cm = host_cm
    common = isolated_modules(suite, "_plugin_common")
    buffered, spooled = [], []
    monkeypatch.setattr(common, "append_warmup_entry", lambda d, s, e: buffered.append(e))
    entries = [{"type": "trace", "origin_function": "Bash"}, {"type": "qa", "question": "q"}]
    monkeypatch.setattr(cm, "_cloud_spool", lambda: False)
    cm._deliver("agent_sessions", "claude_s1", entries)
    assert buffered == entries
    assert common.read_turn_count("claude_s1") == len(entries)  # once per entry
    if suite.name != "claude-code":
        return
    worker = isolated_modules(suite, "_cloud_worker")
    monkeypatch.setattr(
        worker, "enqueue", lambda d, s, e, kind, coding=False: spooled.append((kind, coding))
    )
    monkeypatch.setattr(cm, "_cloud_spool", lambda: True)
    cm._deliver("agent_sessions", "claude_s1", entries)
    assert spooled == [("trace", True), ("answer", True)]


def test_server_support_reads_the_entry_schemas(cm, suite, isolated_modules, monkeypatch):
    common = isolated_modules(suite, "_plugin_common")

    def replying(spec):
        monkeypatch.setattr(common, "_json_http_request", lambda *a, **k: spec)

    replying(entry_spec())
    assert cm.check_server_support(refresh=True)["ok"] is True
    # Both schemas present, the times missing: a real old server.
    replying({"components": {"schemas": {"QAEntry": {"properties": {}}, "TraceEntry": {}}}})
    assert cm.check_server_support(refresh=True)["ok"] is False
    replying(entry_spec(qa=("question",)))
    assert cm.check_server_support(refresh=True)["ok"] is False
    replying(entry_spec(trace=()))
    assert cm.check_server_support(refresh=True)["ok"] is False

    def down(*a, **k):
        raise OSError("refused")

    monkeypatch.setattr(common, "_json_http_request", down)
    # A failed forced check says "could not tell"; the cached verdict stays for
    # the callers within its hour.
    result = cm.check_server_support(refresh=True)
    assert result["ok"] is None and "refused" in result["reason"]
    assert cm.check_server_support()["ok"] is False


# -- Selection -----------------------------------------------------------------------


def _newest_first(lessons):
    return sorted(
        lessons, key=lambda item: (item["session_date"], item["created_at"]), reverse=True
    )


def test_only_the_newest_baseline_and_the_two_newest_pitfalls_are_used(cm):
    baselines = [
        lesson(f"Tests: {n} pass.", kind="state", key="test-baseline", date=f"2026-11-0{n}")
        for n in (1, 3)
    ]
    pitfalls = [
        lesson(
            f"Pitfall {n} → use: x", kind="pitfall", key=f"pitfall:Bash:{n}", date=f"2026-11-0{n}"
        )
        for n in (1, 2, 3)
    ]
    chosen = cm.select_lessons(_newest_first(baselines + pitfalls), "")
    assert [item["body"] for item in chosen] == [
        "Tests: 3 pass.",
        "Pitfall 3 → use: x",
        "Pitfall 2 → use: x",
    ]


def test_recalled_lessons_follow_in_recall_order_and_duplicates_are_skipped(cm):
    lessons = _newest_first(
        [
            lesson("Parser lives in src/parse.py.", date="2026-11-02"),
            lesson("parser   LIVES in src/parse.py.", date="2026-11-01"),
            lesson("CLI entry is cli/main.py.", date="2026-11-03"),
        ]
    )
    recalled = ["cli entry is cli/main.py.", "Parser lives in src/parse.py."]
    chosen = [item["body"] for item in cm.select_lessons(lessons, recalled)]
    assert chosen == ["CLI entry is cli/main.py.", "Parser lives in src/parse.py."]


def test_lesson_documents_parse_headers_title_and_statement(cm):
    text = (
        "Lesson-Type: pitfall\nState-Key: pitfall:Edit:x:py\n"
        "# Session learning (session claude_1)\n\n"
        "Edit fails → use: a script. (seen in 2 sessions)\n"
    )
    assert cm.parse_lesson_text(text) == {
        "lesson_type": "pitfall",
        "state_key": "pitfall:Edit:x:py",
        "session_id": "claude_1",
        "body": "Edit fails → use: a script. (seen in 2 sessions)",
    }
    assert cm.is_lesson(text) and not cm.is_lesson("just a document")


# -- Delivery -------------------------------------------------------------------------


def test_the_block_is_given_once_per_session_and_again_after_compaction(cm, monkeypatch):
    calls = []
    monkeypatch.setattr(cm, "build_block", lambda q, cwd: calls.append(q) or "BLOCK")
    assert cm.deliver(SESSION_KEY, "first", "/x") == "BLOCK"
    assert cm.deliver(SESSION_KEY, "second", "/x") == ""
    cm.reset_delivery(SESSION_KEY)
    assert cm.deliver(SESSION_KEY, "third", "/x") == "BLOCK"
    assert calls == ["first", "third"]


def test_a_failed_lookup_is_retried_on_the_next_prompt(cm, monkeypatch):
    def boom(q, cwd):
        raise TimeoutError("slow server")

    monkeypatch.setattr(cm, "build_block", boom)
    assert cm.deliver(SESSION_KEY, "first", "/x") == ""
    monkeypatch.setattr(cm, "build_block", lambda q, cwd: "BLOCK")
    assert cm.deliver(SESSION_KEY, "second", "/x") == "BLOCK"


def test_switching_lessons_off_stops_the_block_and_the_warm_up(cm, monkeypatch):
    monkeypatch.setattr(cm, "build_block", lambda q, cwd: "BLOCK")
    monkeypatch.setattr(cm, "list_lessons", lambda *a, **k: pytest.fail("listed while off"))
    monkeypatch.setenv("COGNEE_CODING_LESSONS", "off")
    assert cm.deliver(SESSION_KEY, "first", "/x") == ""
    assert cm.warm_lessons("/x") == 0
    # Nothing was marked while off: the block comes once lessons are back on.
    monkeypatch.delenv("COGNEE_CODING_LESSONS")
    assert cm.deliver(SESSION_KEY, "second", "/x") == "BLOCK"


def test_each_coding_area_has_its_own_off_switch(suite, isolated_modules, monkeypatch):
    require_coding(suite)
    config = isolated_modules(suite, "config")
    for area in config.CODING_AREAS:
        monkeypatch.delenv("COGNEE_CODING_" + area.upper(), raising=False)
    # Coding memory asked for: unset means on, except for the reads area. It can refuse a
    # tool call, so it stays off until it is asked for itself (SDK-2227).
    monkeypatch.setenv("COGNEE_CODING_MEMORY", "true")
    # Only the Claude Code plugin has that area's gate; the other hosts keep "unset is on".
    opt_in = list(getattr(config, "OPT_IN_CODING_AREAS", ()))
    assert opt_in == (["reads"] if suite.name == "claude-code" else [])
    assert [a for a in config.CODING_AREAS if not config.coding_area_enabled(a)] == opt_in
    for value in ("true", "1", "yes", "ON"):
        monkeypatch.setenv("COGNEE_CODING_READS", value)
        assert config.coding_area_enabled("reads")
    for value in ("false", "0", "no", "OFF") + (("maybe",) if opt_in else ()):
        monkeypatch.setenv("COGNEE_CODING_READS", value)
        assert not config.coding_area_enabled("reads")
        assert config.coding_area_enabled("lessons")
    for value in ("false", "0", "no", "OFF"):
        monkeypatch.setenv("COGNEE_CODING_EDITS", value)
        assert not config.coding_area_enabled("edits")
    monkeypatch.setenv("COGNEE_CODING_EDITS", "maybe")
    assert config.coding_area_enabled("edits")
    with pytest.raises(ValueError):
        config.coding_area_enabled("writes")


@pytest.mark.parametrize(
    "env, on",
    [
        ({}, ["lessons"]),
        ({"COGNEE_CODING_EDITS": "true"}, ["lessons", "edits"]),
        ({"COGNEE_CODING_REVIEW": "true"}, ["lessons", "edits", "review"]),
        ({"COGNEE_CODING_REVIEW": "true", "COGNEE_CODING_EDITS": "false"}, ["lessons", "review"]),
        ({"COGNEE_CODING_MEMORY": "true"}, ["lessons", "edits", "review"]),
        (
            {
                "COGNEE_CODING_MEMORY": "true",
                "COGNEE_CODING_EDITS": "false",
                "COGNEE_CODING_REVIEW": "false",
            },
            ["lessons"],
        ),
    ],
)
def test_the_default_gives_lessons_and_no_area_that_holds_up_work(
    suite, isolated_modules, monkeypatch, env, on
):
    if suite.name != "claude-code":
        pytest.skip(f"{suite.name}: coding memory is not on by default here")
    config = isolated_modules(suite, "config")
    monkeypatch.delenv("COGNEE_CODING_MEMORY", raising=False)  # the harness pins it off
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    assert config.coding_memory_enabled()
    assert [a for a in config.CODING_AREAS if config.coding_area_enabled(a)] == on


def test_build_block_lists_lessons_of_this_project_and_renders(
    cm, suite, isolated_modules, monkeypatch, repo
):
    common = isolated_modules(suite, "_plugin_common")
    rows = [
        {
            "id": "11111111-0000-0000-0000-000000000001",
            "createdAt": "2026-11-03T10:00:00Z",
            "externalMetadata": {
                "lesson_type": "state",
                "state_key": "test-baseline",
                "session_id": "claude_old",
                "session_date": "2026-11-03",
                "git_commit": git(repo, "rev-parse", "HEAD"),
                "files": ["src/app.py"],
                "project_node_sets": ["proj-A"],
            },
        },
        {
            "id": "11111111-0000-0000-0000-000000000002",
            "externalMetadata": {"lesson_type": "location", "project_node_sets": ["proj-B"]},
        },
        {"id": "11111111-0000-0000-0000-000000000003", "externalMetadata": {}},
    ]
    bodies = {
        rows[0]["id"]: "Lesson-Type: state\nState-Key: test-baseline\n"
        "# Session learning (session claude_old)\n\nAll 12 tests pass.\n",
        rows[1]["id"]: "Lesson-Type: location\n# Session learning (session x)\n\nOther repo.\n",
    }

    def request(path, payload=None, **kwargs):
        if path.startswith("/api/v1/datasets/ds-1/data"):
            return rows
        if path == "/api/v1/recall":
            return []
        raise AssertionError(path)

    monkeypatch.setattr(common, "_json_http_request", request)
    monkeypatch.setattr(common, "dataset_id_for", lambda name, *a: "ds-1")
    monkeypatch.setattr(cm, "_raw_text", lambda ds, data_id, timeout: bodies[data_id])
    monkeypatch.setattr(cm, "project_scope", lambda *a: ["proj-A"])
    (repo / "src" / "app.py").write_text("x = 3\n")
    git(repo, "commit", "-qam", "change app")

    block = cm.build_block("run the tests", str(repo))
    assert block.startswith(
        "Project memory (Cognee), learned from 1 earlier session in the agent_sessions dataset."
    )
    assert "- All 12 tests pass. (session 2026-11-03, commit " in block
    assert "src/app.py changed since)" in block
    assert "Other repo" not in block
    # The newest commit is listed by hash, date and files; subjects are never shown.
    newest = git(repo, "rev-parse", "--short", "HEAD")
    assert "Recent commits (newest first):" in block
    assert f"{newest} (" in block.split("Recent commits (newest first):", 1)[1]
    assert "change app" not in block
    assert len(block) < 2300


def test_no_lessons_means_no_block(cm, suite, isolated_modules, monkeypatch, repo):
    common = isolated_modules(suite, "_plugin_common")
    monkeypatch.setattr(common, "_json_http_request", lambda *a, **k: [])
    monkeypatch.setattr(common, "dataset_id_for", lambda name, *a: "ds-1")
    assert cm.build_block("anything", str(repo)) == ""


@pytest.mark.parametrize(
    "error",
    [
        OSError("connection refused"),
        urllib.error.HTTPError("/api/v1/recall", 404, "Not Found", None, None),
    ],
    ids=["down", "404"],
)
def test_server_down_or_404_recall_gives_no_recalled_lessons(
    cm, suite, isolated_modules, monkeypatch, error
):
    common = isolated_modules(suite, "_plugin_common")

    def down(*a, **k):
        raise error

    monkeypatch.setattr(common, "_json_http_request", down)
    assert cm.recall_passages("q", "agent_sessions", "ds-1", 10**12) == []


# -- Git tags ---------------------------------------------------------------------------


def test_tags_name_changed_and_deleted_files_case_insensitively(cm, repo):
    commit = git(repo, "rev-parse", "HEAD")
    (repo / "README.md").write_text("changed\n")
    (repo / "src" / "old.py").unlink()
    git(repo, "commit", "-qam", "edit readme, drop old")
    lesson = {
        "git_commit": commit,
        "session_date": "2026-11-03",
        "files": ["readme.md", "old.py", "app.py", "never.py"],
    }
    tag = cm.lesson_tag(lesson, str(repo))
    short = git(repo, "rev-parse", "--short", commit)
    assert (
        tag
        == f"(session 2026-11-03, commit {short}; readme.md changed since; old.py no longer exists)"
    )


def test_unknown_commit_and_no_commit_get_no_tag(cm, repo):
    assert (
        cm.lesson_tag({"git_commit": "deadbeefdeadbeef", "files": ["README.md"]}, str(repo)) == ""
    )
    assert cm.lesson_tag({"git_commit": "", "files": ["README.md"]}, str(repo)) == ""


def test_more_than_two_paths_of_a_kind_are_counted(cm, repo):
    for name in ("a.py", "b.py", "c.py"):
        (repo / name).write_text("1\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "base")
    commit = git(repo, "rev-parse", "HEAD")
    for name in ("a.py", "b.py", "c.py"):
        (repo / name).write_text("2\n")
    tag = cm.lesson_tag({"git_commit": commit, "files": ["a.py", "b.py", "c.py"]}, str(repo))
    assert tag.endswith("a.py, b.py +1 more changed since)")


def test_recent_commits_line_format(cm, repo):
    (repo / "src" / "app.py").write_text("x = 1\ny = 2\n")
    git(repo, "commit", "-qam", "grow")
    lines = cm.recent_commits(str(repo))
    assert len(lines) == 2
    assert lines[0].endswith("src/app.py (+1/−0 lines)")
    assert "(+3/−0 lines)" in lines[1] and "+1 more" in lines[1]


def test_outside_git_there_are_no_tags_and_no_commits(cm, tmp_path):
    plain = tmp_path / "plain"
    plain.mkdir()
    assert cm.git_root(str(plain)) == ""
    assert cm.recent_commits(str(plain)) == []
    block = cm.render_block(
        "ds", 2, [lesson("A fact.", commit="abc1234")], str(plain), in_git=False
    )
    assert (
        "- A fact." in block
        and "Recent commits" not in block
        and "commit" not in block.split("Lessons:")[1]
    )


@pytest.mark.parametrize(
    "env, default",
    [
        ({}, True),
        ({"COGNEE_CODING_MEMORY": "maybe"}, True),
        ({"COGNEE_CODING_MEMORY": "true"}, False),
        ({"COGNEE_CODING_MEMORY": "false"}, False),
        ({"COGNEE_CODING_EDITS": "true"}, False),
        ({"COGNEE_CODING_REVIEW": "true"}, False),
        ({"COGNEE_CODING_LESSONS": "true"}, True),
        ({"COGNEE_BASE_URL": "https://example.invalid"}, False),
    ],
)
def test_coding_memory_is_default_only_when_unset_in_local_mode(
    suite, isolated_modules, monkeypatch, env, default
):
    require_coding(suite)
    if suite.name != "claude-code":
        pytest.skip(f"{suite.name}: coding memory is never on by default here")
    isolated_modules(suite, "config")
    env_file = importlib.import_module("_env_file")
    monkeypatch.delenv("COGNEE_CODING_MEMORY", raising=False)
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    assert env_file.coding_memory_is_default() is default


_SERVER_VARS = ("DISTILLATION_MODE", "AUTO_FEEDBACK", "ACCEPT_LOCAL_FILE_PATH")


@pytest.mark.parametrize("cloud_in_env_file", [False, True])
def test_the_server_env_follows_the_default(
    suite, isolated_modules, temp_home, monkeypatch, cloud_in_env_file
):
    """Local mode starts the server in coding mode, without access to local files; a
    cloud URL kept only in ~/.cognee/.env turns all of it off, in every reader."""
    require_coding(suite)
    if cloud_in_env_file:
        (temp_home / ".cognee").mkdir(parents=True, exist_ok=True)
        (temp_home / ".cognee" / ".env").write_text(
            "COGNEE_BASE_URL=https://example.invalid\n", encoding="utf-8"
        )
    # Each load isolates the environment again: the last one loads ~/.cognee/.env.
    light = isolated_modules(suite, "_edit_area") if suite.name == "claude-code" else None
    config = isolated_modules(suite, "config")
    common = importlib.import_module("_plugin_common")
    monkeypatch.delenv("COGNEE_CODING_MEMORY", raising=False)  # the harness pins it off
    for name in _SERVER_VARS:
        monkeypatch.delenv(name, raising=False)
    common.apply_cognee_env()
    server = dict(os.environ)
    common.coding_server_env(server)
    # Codex never turns coding memory on by default: its server starts in normal mode.
    coding = not cloud_in_env_file and suite.name == "claude-code"
    assert config.coding_memory_enabled() is coding
    if light is not None:
        assert light.is_coding_memory_on() is coding
    if coding:
        assert {name: server.get(name) for name in _SERVER_VARS} == {
            "DISTILLATION_MODE": "coding",
            "AUTO_FEEDBACK": "false",
            "ACCEPT_LOCAL_FILE_PATH": None,
        }
    else:
        assert server.get("DISTILLATION_MODE") is None
        assert server.get("ACCEPT_LOCAL_FILE_PATH") is None
        assert server.get("AUTO_FEEDBACK") == "true"


@pytest.mark.parametrize(
    "env, accepted",
    [
        ({"COGNEE_CODING_MEMORY": "true"}, "true"),
        ({"COGNEE_CODING_EDITS": "true"}, "true"),
        ({"COGNEE_CODING_REVIEW": "true"}, "true"),
        ({"COGNEE_CODING_MEMORY": "true", "ACCEPT_LOCAL_FILE_PATH": "false"}, "false"),
        ({"COGNEE_CODING_MEMORY": "false", "COGNEE_CODING_EDITS": "true"}, None),
        ({}, None),
    ],
)
def test_the_server_reads_local_files_only_when_coding_memory_was_asked_for(
    suite, isolated_modules, monkeypatch, env, accepted
):
    if suite.name != "claude-code":
        pytest.skip(f"{suite.name}: coding memory is not on by default here")
    common = isolated_modules(suite, "_plugin_common")
    for name in ("COGNEE_CODING_MEMORY", *_SERVER_VARS):
        monkeypatch.delenv(name, raising=False)
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    common.apply_cognee_env()
    assert os.environ.get("ACCEPT_LOCAL_FILE_PATH") == accepted


@pytest.mark.parametrize("setting, said", [("true", True), (None, False)])
def test_unchecked_lessons_are_reported_only_when_coding_memory_was_asked_for(
    suite, isolated_modules, monkeypatch, setting, said
):
    if suite.name != "claude-code":
        pytest.skip("Claude Code only")
    lessons = isolated_modules(suite, "_coding_lessons")
    monkeypatch.delenv("COGNEE_CODING_MEMORY", raising=False)
    if setting:
        monkeypatch.setenv("COGNEE_CODING_MEMORY", setting)
    line = lessons._unchecked_notice({"checkout": "/repo"}, {"stamps_checked": False})
    assert ("lessons are not checked against your code" in line) is said


@pytest.mark.parametrize("recorded", [1, 0], ids=["from-the-second-prompt", "from-the-first"])
def test_a_session_that_gets_coding_memory_midway_does_not_send_earlier_requests(
    cm, tmp_path, monkeypatch, recorded
):
    """The other mode sent them while they ran. Coding memory's prompt hook recorded only
    the later prompt; when it recorded the first one, everything is still to be sent."""
    if cm.agent() == "codex":
        pytest.skip("the function is shared; the transcript here is Claude Code's")
    units = [
        {"id": f"u{n}", "request": f"question {n}", "answer": f"answer {n}", "answer_id": f"a{n}"}
        | {"request_time": f"2026-12-01T10:0{n}:00Z", "answer_time": f"2026-12-01T10:0{n}:30Z"}
        for n in range(3)
    ]
    calls = [{"id": f"t{n}", "time": f"2026-12-01T10:0{n}:10Z"} for n in range(3)]
    data = {"turns": [{"prompt_time": f"2026-12-01T10:0{recorded}:00.400Z"}]}
    assert cm._skip_requests_sent_before(data, {"units": units, "calls": calls}) == recorded
    assert data.get("qa_sent_ids", []) == ["u0"][:recorded]
    assert data.get("sent_ids", []) == ["t0"][:recorded]


def test_requests_are_only_skipped_at_the_first_capture_of_a_session(cm):
    units = [{"id": f"u{n}", "request_time": f"2026-12-01T10:0{n}:00Z"} for n in range(2)]
    turns = [{"prompt_time": "2026-12-01T10:01:00Z"}]
    assert cm._skip_requests_sent_before({"turns": turns, "sent_ids": []}, {"units": units}) == 0
    # No prompt was recorded: nothing says what was sent, so nothing is left out.
    assert cm._skip_requests_sent_before({}, {"units": units}) == 0


@pytest.mark.parametrize("prompted", [True, False], ids=["prompted", "closed-at-once"])
def test_the_first_capture_after_the_change_sends_only_new_requests(
    cm, tmp_path, monkeypatch, prompted
):
    """The session was open or resumed across the update. Closed without another prompt, it
    has no request of coding memory, and the end of the session sends nothing again."""
    if cm.agent() == "codex":
        pytest.skip("the transcript here is Claude Code's")
    sent: list = []
    monkeypatch.setenv("COGNEE_SESSION_KEY", SESSION_KEY)
    monkeypatch.setattr(cm, "server_supported", lambda: True)
    monkeypatch.setattr(cm, "_session", lambda: ("session", "dataset"))
    monkeypatch.setattr(cm, "_deliver", lambda dataset, session, entries: sent.extend(entries))
    monkeypatch.setattr(cm, "_drain", lambda *args: None)
    monkeypatch.setattr(cm, "_maybe_cooldown_improve", lambda *args: None)
    monkeypatch.setattr(cm, "now_iso", lambda: "2026-12-01T10:02:00+00:00")

    def record(kind, name, second, content):
        stamp = f"2026-12-01T10:0{name}:0{second}Z"
        return {"type": kind, "uuid": f"{kind}{name}{second}", "timestamp": stamp} | {
            "message": {"role": kind, "content": content}
        }

    records = []
    for n in (1, 2):
        call = {"type": "tool_use", "id": f"t{n}", "name": "Bash", "input": {"command": f"ls {n}"}}
        done = {"type": "tool_result", "tool_use_id": f"t{n}", "content": "ok"}
        records += [
            record("user", n, 0, f"question {n}"),
            record("assistant", n, 1, [call]),
            record("user", n, 2, [done]),
            record("assistant", n, 3, [{"type": "text", "text": f"answer {n}"}]),
        ]
    transcript = tmp_path / "session.jsonl"
    transcript.write_text("\n".join(map(json.dumps, records)) + "\n", encoding="utf-8")
    if prompted:
        cm.begin_turn(SESSION_KEY, "question 2", str(tmp_path))
    payload = {"transcript_path": str(transcript), "cwd": str(tmp_path)}

    summary = cm.capture(payload, final=not prompted)

    assert summary["sent_before"] == (1 if prompted else 2)
    questions = [entry["question"] for entry in sent if entry["type"] == "qa"]
    assert questions == (["question 2"] if prompted else [])
    assert len([entry for entry in sent if entry["type"] == "trace"]) == (1 if prompted else 0)
    # What was left out stays left out when the session is captured again.
    sent.clear()
    cm.capture(payload)
    assert sent == []


# -- The mode per call (cognee #7400) -------------------------------------------------


def _install_cognee(common, *, per_call: bool) -> None:
    folder = "Lib/site-packages" if os.name == "nt" else "lib/python3.12/site-packages"
    shared = common._VENV_DIR / folder / "cognee" / "shared"
    shared.mkdir(parents=True, exist_ok=True)
    if per_call:
        (shared / "distillation.py").write_text("", "utf-8")


@pytest.mark.parametrize(
    "per_call, setting, user, expected",
    [
        (True, "true", {}, (None, "true")),  # every call names its mode
        (False, "true", {}, ("coding", "false")),
        (False, "false", {}, (None, "true")),
        (True, "true", {"DISTILLATION_MODE": "coding"}, ("coding", "true")),
        (False, "true", {"AUTO_FEEDBACK": "true"}, ("coding", "true")),
    ],
)
def test_a_started_server_gets_a_mode_only_when_it_cannot_take_one_per_call(
    suite, isolated_modules, monkeypatch, per_call, setting, user, expected
):
    require_coding(suite)
    common = isolated_modules(suite, "_plugin_common")
    monkeypatch.setenv("COGNEE_CODING_MEMORY", setting)
    _install_cognee(common, per_call=per_call)
    server = dict(user)
    common.coding_server_env(server)
    assert (server.get("DISTILLATION_MODE"), server.get("AUTO_FEEDBACK")) == expected


def test_every_tool_call_names_the_mode(cm):
    assert cm.trace_entry({"name": "Bash", "input": {}})["distillation_mode"] == "coding"


@pytest.mark.parametrize("setting", ["true", "false"])
def test_an_improve_names_the_mode_of_a_coding_session(
    suite, isolated_modules, monkeypatch, setting
):
    require_coding(suite)
    common = isolated_modules(suite, "_plugin_common")
    monkeypatch.setenv("COGNEE_CODING_MEMORY", setting)
    sent = []
    monkeypatch.setattr(
        common, "_json_http_request", lambda path, body=None, **kw: sent.append((path, body)) or {}
    )
    common.improve_session_via_http("dataset", "session")
    [body] = [body for path, body in sent if path == "/api/v1/improve"]
    assert body.get("distillation_mode") == ("coding" if setting == "true" else None)


@pytest.mark.parametrize("field", ["distillationMode", "distillation_mode", None])
def test_whether_a_server_takes_the_mode_is_read_from_its_schema(cm, monkeypatch, field):
    properties = {field: {}} if field else {"checkout": {}}
    spec = {"components": {"schemas": {"ImprovePayloadDTO": {"properties": properties}}}}
    monkeypatch.setattr(cm, "_json_http_request_json", lambda path: spec)
    assert cm.takes_mode_per_call() is bool(field)
    monkeypatch.setattr(cm, "_json_http_request_json", lambda path: {}[path])
    assert cm.takes_mode_per_call() is False
