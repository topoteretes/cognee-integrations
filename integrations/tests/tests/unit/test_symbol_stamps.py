"""Symbol stamps: the symbols a turn's edits changed, and lessons marked by them.

At the end of a turn the edit calls' line ranges go through the server's
``locate`` CODE operation and the returned symbols ride in the turn's context;
in the lessons block one ``locate`` call compares the stamps of the lessons
shown with the code graph. The server is a fake opener answering the contract
of cognee 029d36a78. ``_symbol_stamps`` ships with Claude Code only; Codex has
the same ``_coding_memory`` and no stamps.
"""

from __future__ import annotations

import json
import os
import time
from types import SimpleNamespace

import pytest
from utils.code_analysis import RECALL, FakeServer, code_rows, index_by_path
from utils.coding_memory import SESSION_KEY as KEY
from utils.coding_memory import git, lesson, said, tool, user, write_records

LINE_TOTAL = {
    "repo": "repo",
    "file": "src/app.py",
    "name": "src/app.line_total",
    "kind": "function",
    "body_hash": "aaaa1111",
}
HELPER = {**LINE_TOTAL, "name": "src/app.Store.helper", "kind": "method", "body_hash": "bbbb2222"}


def located(*symbols, missing=()) -> tuple:
    found = [{**s, "line": 1, "end_line": 2} for s in symbols]
    return 200, code_rows(
        {"operation": "locate", "symbols": found, "unmatched": [], "missing": list(missing)}
    )


@pytest.fixture
def env(cm, repo, monkeypatch):
    """Coding memory with the stamps module bound to a fake server, and the
    test repository indexed by path with a current fingerprint."""
    stamps = cm._stamps()
    assert stamps is not None
    server = FakeServer()
    monkeypatch.setattr(stamps._code_analysis, "_HTTPS_OPENER", SimpleNamespace(open=server))
    monkeypatch.setattr(stamps, "_runtime", lambda: server.rt)
    logged: list = []
    monkeypatch.setattr(
        stamps, "hook_log", lambda event, detail=None: logged.append((event, detail))
    )
    reindexed: list = []

    def do_index_repo(service_url, api_key, spec, dataset, **kwargs):
        reindexed.append(kwargs)
        return {"ok": True, "repository": spec}

    monkeypatch.setattr(stamps._code_graph, "do_index_repo", do_index_repo)
    (repo / "src" / "app.py").write_text(
        "def line_total(price, qty):\n    return price * qty\n\n\nclass Store:\n"
        "    def helper(self):\n        return 1\n"
    )
    git(repo, "commit", "-qam", "app")
    state = index_by_path(stamps._code_graph, repo)
    return SimpleNamespace(
        cm=cm,
        stamps=stamps,
        server=server,
        repo=repo,
        root=state["repo_root"],
        logged=logged,
        reindexed=reindexed,
    )


def edit(path, new: str, name="Edit", **extra) -> dict:
    return {"name": name, "input": {"file_path": str(path), "new_string": new, **extra}}


# -- Line ranges from the edit calls' own inputs -------------------------------------


def test_an_edit_is_located_where_its_new_text_sits_now(env):
    app = env.repo / "src" / "app.py"
    calls = [
        edit(app, "    def helper(self):\n        return 1\n"),
        edit(app, "return price * qty"),
        {"name": "Write", "input": {"file_path": str(env.repo / "src" / "old.py"), "content": "y"}},
        {
            "name": "MultiEdit",
            "input": {"file_path": "README.md", "edits": [{"new_string": "hello"}]},
        },
    ]
    real = os.path.realpath
    assert env.stamps.edit_locations(calls, env.root) == [
        {"file": real(app), "start": 6, "end": 7},
        {"file": real(app), "start": 2, "end": 2},
        {"file": real(env.repo / "src" / "old.py"), "start": 1, "end": 1},
        {"file": real(env.repo / "README.md"), "start": 1, "end": 1},
    ]


def test_edits_that_leave_no_range(env, tmp_path):
    app = env.repo / "src" / "app.py"
    outside = tmp_path / "elsewhere.py"
    outside.write_text("z = 1\n")
    calls = [
        edit(app, ""),  # a deletion
        edit(app, "text a later edit replaced"),
        {**edit(app, "return price * qty"), "is_error": True},
        edit(outside, "z = 1"),
        edit(env.repo / "gone.py", "x"),
        {"name": "Bash", "input": {"command": "sed -i s/a/b/ src/app.py"}},
        {"name": "Read", "input": {"file_path": str(app)}},
    ]
    assert env.stamps.edit_locations(calls, env.root) == []


def test_replace_all_covers_every_occurrence(env):
    path = env.repo / "src" / "old.py"
    path.write_text("a = 1\nb = 2\na = 1\n")
    assert [
        (r["start"], r["end"])
        for r in env.stamps.edit_locations([edit(path, "a = 1", replace_all=True)], env.root)
    ] == [(1, 1), (3, 3)]


def hunk(old_start, old_lines, new_start, new_lines, *markers) -> dict:
    return {
        "oldStart": old_start,
        "oldLines": old_lines,
        "newStart": new_start,
        "newLines": new_lines,
        "lines": list(markers),
    }


def test_a_recorded_patch_places_an_edit_whose_new_text_occurs_earlier(env):
    """The new text also sits at line 2, inside line_total; the patch says the
    edit replaced line 8, inside discount."""
    path = env.repo / "src" / "pricing.py"
    path.write_text(
        "def line_total(price, qty):\n    return price * qty\n\n\n"
        "def discount(price, pct):\n    if pct <= 0:\n        return price\n"
        "    return price * qty\n"
    )
    call = {
        **edit(path, "    return price * qty\n", old_string="    return price * (1 - pct)\n"),
        "patch": [hunk(5, 4, 5, 4, " ", " ", " ", "-", "+")],
    }
    real = os.path.realpath(path)
    assert env.stamps.edit_locations([call], env.root) == [{"file": real, "start": 8, "end": 8}]
    # Without a patch the duplicated text is not guessed at.
    del call["patch"]
    assert env.stamps.edit_locations([call], env.root) == []
    assert env.logged == [("symbol_stamps_skipped", {"reason": "ambiguous_new_string"})]


def test_a_later_edit_moves_an_earlier_range(env):
    path = env.repo / "src" / "old.py"
    path.write_text("a = 0\nb = 0\nc = 0\nd = 9\n")
    first = {**edit(path, "d = 9"), "patch": [hunk(4, 1, 4, 1, "-", "+")]}
    # Two lines inserted at the top push d = 9 from line 4 to line 6.
    second = {**edit(path, "x = 1\ny = 2\na = 0"), "patch": [hunk(1, 1, 1, 3, "+", "+", " ")]}
    real = os.path.realpath(path)
    assert env.stamps.edit_locations([first, second], env.root) == [
        {"file": real, "start": 1, "end": 2},
        {"file": real, "start": 6, "end": 6},
    ]


def test_a_write_over_an_existing_file_covers_only_its_hunks(env):
    path = env.repo / "src" / "old.py"
    path.write_text("a = 1\nb = 3\nc = 1\n")
    real = os.path.realpath(path)
    rewrite = {
        "name": "Write",
        "input": {"file_path": str(path), "content": "a = 1\nb = 3\nc = 1\n"},
        "patch": [hunk(1, 3, 1, 3, " ", "-", "+", " ")],
        "patch_kind": "update",
    }
    assert env.stamps.edit_locations([rewrite], env.root) == [{"file": real, "start": 2, "end": 2}]
    created = {**rewrite, "patch": [], "patch_kind": "create"}
    assert env.stamps.edit_locations([created], env.root) == [{"file": real, "start": 1, "end": 3}]


def test_the_transcript_keeps_each_edit_s_recorded_patch(env, tmp_path):
    app = str(env.repo / "src" / "app.py")
    records = [
        user("ua", "Fix it", "2026-11-05T10:00:00.000Z"),
        *tool("t1", "c1", "Edit", {"file_path": app}, "ok", "2026-11-05T10:00:10.000Z"),
        said("aa", "Fixed.", "2026-11-05T10:01:00.000Z"),
    ]
    records[2]["toolUseResult"] = {
        "type": "update",
        "structuredPatch": [
            {"oldStart": 2, "oldLines": 1, "newStart": 2, "newLines": 1, "lines": ["-a", "+b"]}
        ],
    }
    parsed = env.cm.parse_claude(str(write_records(tmp_path / "p.jsonl", records)))
    (call,) = parsed["calls"]
    assert call["patch"] == [hunk(2, 1, 2, 1, "-", "+")]
    assert call["patch_kind"] == "update"


# -- Stamping a turn -----------------------------------------------------------------


def test_stamps_are_the_located_symbols_cut_to_the_five_keys(env):
    env.server.on("POST", RECALL, located(LINE_TOTAL, {**HELPER, "body_hash": None}))
    out = env.stamps.stamp_turns(
        {"u1": [edit(env.repo / "src" / "app.py", "return price * qty")], "u2": []}, env.root
    )
    assert out == {"u1": [LINE_TOTAL, {**HELPER, "body_hash": None}]}
    body = env.server.bodies(RECALL)[0]
    assert body["code_query"] == {
        "operation": "locate",
        "locations": [
            {"file": os.path.realpath(env.repo / "src" / "app.py"), "start": 2, "end": 2}
        ],
    }
    assert body["datasets"] == ["codebase-proj-1234abcd"] and body["scope"] == ["code"]
    # The tree matches the indexed fingerprint: no re-index.
    assert env.reindexed == []


def test_a_malformed_symbol_is_left_out_not_sent(env):
    env.server.on(
        "POST", RECALL, located(LINE_TOTAL, {**HELPER, "kind": ""}, {**HELPER, "body_hash": 7})
    )
    out = env.stamps.stamp_turns(
        {"u": [edit(env.repo / "src" / "app.py", "price * qty")]}, env.root
    )
    assert out == {"u": [LINE_TOTAL]}


def test_a_changed_tree_is_reindexed_in_the_background_before_locate(env):
    (env.repo / "src" / "app.py").write_text("def line_total(price, qty):\n    return 0\n")
    env.server.on("POST", RECALL, located(LINE_TOTAL))
    out = env.stamps.stamp_turns({"u": [edit(env.repo / "src" / "app.py", "return 0")]}, env.root)
    assert out == {"u": [LINE_TOTAL]}
    assert len(env.reindexed) == 1 and env.reindexed[0]["run_in_background"] is True
    # The fingerprint advanced: the next turn does not index again.
    env.stamps.stamp_turns({"u": [edit(env.repo / "src" / "app.py", "return 0")]}, env.root)
    assert len(env.reindexed) == 1


def status_reply(*states):
    """A /api/v1/datasets/status answer per call: ``states`` in turn, then the last."""
    seen = []

    def answer(_body):
        seen.append(1)
        state = states[min(len(seen), len(states)) - 1]
        return 200, {"ds-1": {"code_graph_pipeline": state}}

    return answer


def test_a_run_still_loading_is_waited_for_then_stamped(env, monkeypatch):
    """A background run is polled until it loads; no second submit and no backoff."""
    monkeypatch.setattr(
        env.stamps._code_graph,
        "do_index_repo",
        lambda *a, **k: env.reindexed.append(k) or {"ok": True, "dataset_id": "ds-1"},
    )
    monkeypatch.setattr(env.stamps._code_graph.time, "sleep", lambda s: None)
    env.server.on(
        "GET",
        "/api/v1/datasets/status",
        status_reply("DATASET_PROCESSING_STARTED", "DATASET_PROCESSING_COMPLETED"),
    )
    env.server.on("POST", RECALL, located(LINE_TOTAL))
    (env.repo / "src" / "app.py").write_text("def line_total(price, qty):\n    return 0\n")
    out = env.stamps.stamp_turns(
        {"u": [edit(env.repo / "src" / "app.py", "return 0")]}, env.root, opener=env.server
    )
    assert out == {"u": [LINE_TOTAL]}
    assert len(env.reindexed) == 1
    assert env.stamps._code_graph.graph_state(env.root, env.server.url) == "current"
    state = env.stamps._code_graph.find_indexed_repo(env.root)
    assert not state.get("error_count")


def test_a_run_not_loaded_within_the_budget_stays_pending_without_a_backoff(env, monkeypatch):
    monkeypatch.setattr(
        env.stamps._code_graph,
        "do_index_repo",
        lambda *a, **k: env.reindexed.append(k) or {"ok": True, "dataset_id": "ds-1"},
    )
    monkeypatch.setattr(env.stamps._code_graph.time, "sleep", lambda s: None)
    env.server.on("GET", "/api/v1/datasets/status", status_reply("DATASET_PROCESSING_STARTED"))
    (env.repo / "src" / "app.py").write_text("def line_total(price, qty):\n    return 0\n")
    calls = {"u": [edit(env.repo / "src" / "app.py", "return 0")]}
    assert env.stamps.stamp_turns(calls, env.root, budget=2.0, opener=env.server) == {}
    graph = env.stamps._code_graph
    assert graph.graph_state(env.root, env.server.url) == "pending"
    assert not graph.find_indexed_repo(env.root).get("error_count")
    # The next turn waits for the same run; it is not submitted again.
    env.server.on("GET", "/api/v1/datasets/status", status_reply("DATASET_PROCESSING_COMPLETED"))
    env.server.on("POST", RECALL, located(LINE_TOTAL))
    assert env.stamps.stamp_turns(calls, env.root, opener=env.server) == {"u": [LINE_TOTAL]}
    assert len(env.reindexed) == 1


def test_a_timed_out_submit_is_no_failure(env, monkeypatch):
    """A timeout waiting for the server's answer starts no retry backoff."""
    graph = env.stamps._code_graph
    monkeypatch.setattr(
        graph,
        "do_index_repo",
        lambda *a, **k: {"error": "index submitted; timed out", "status": 0, "transient": True},
    )
    (env.repo / "src" / "app.py").write_text("x = 9\n")
    outcome = graph.reingest_if_changed(env.root, env.server.url, "key")
    assert outcome.get("transient") is True
    assert not graph.find_indexed_repo(env.root).get("error_count")


def test_a_graph_that_cannot_be_refreshed_gives_no_stamps(env, monkeypatch):
    (env.repo / "src" / "app.py").write_text("x = 3\n")
    monkeypatch.setattr(
        env.stamps._code_graph,
        "do_index_repo",
        lambda *a, **k: {"error": "HTTP 403", "status": 403},
    )
    assert (
        env.stamps.stamp_turns({"u": [edit(env.repo / "src" / "app.py", "x = 3")]}, env.root) == {}
    )
    assert env.server.calls == []
    assert env.logged == [("symbol_stamps_skipped", {"reason": "graph_not_current"})]


def test_a_turn_without_edits_asks_the_server_nothing(env):
    calls = [{"name": "Read", "input": {"file_path": str(env.repo / "src" / "app.py")}}]
    assert env.stamps.stamp_turns({"u": calls}, env.root) == {}
    assert env.server.calls == [] and env.logged == []


def test_a_repository_that_is_not_indexed_gives_no_stamps(env):
    for path in env.stamps._code_graph._STATE_DIR.glob("*.json"):
        path.unlink()
    assert env.stamps.stamp_turns({"u": [edit(env.repo / "src" / "app.py", "qty")]}, env.root) == {}
    assert env.server.calls == []
    assert [event for event, _ in env.logged] == ["symbol_stamps_skipped"]


def test_a_server_without_locate_is_asked_once_an_hour(env):
    env.server.on(
        "POST", RECALL, (422, {"detail": "Unsupported CODE operation", "code": "unknown_operation"})
    )
    groups = {"u": [edit(env.repo / "src" / "app.py", "price * qty")]}
    assert env.stamps.stamp_turns(groups, env.root) == {}
    assert env.stamps.stamp_turns(groups, env.root) == {}
    assert len(env.server.calls) == 1
    assert [detail["reason"] for _, detail in env.logged] == [
        "unknown_operation",
        "no_graph_or_operation",
    ]


def test_a_slow_locate_is_cut_at_its_deadline(env):
    def slow(body):
        time.sleep(1.0)
        return located(LINE_TOTAL)

    env.server.on("POST", RECALL, slow)
    started = time.monotonic()
    out = env.stamps.turn_symbols([edit(env.repo / "src" / "app.py", "price * qty")], env.root, 0.1)
    assert out == [] and time.monotonic() - started < 0.8
    assert env.logged == [("symbol_stamps_skipped", {"reason": "timeout", "locations": 1})]


def test_the_stamp_budget_stops_before_the_next_turn(env):
    env.server.on("POST", RECALL, located(LINE_TOTAL))
    groups = {key: [edit(env.repo / "src" / "app.py", "price * qty")] for key in ("a", "b")}
    assert env.stamps.stamp_turns(groups, env.root, budget=0.0) == {}
    assert env.logged[-1] == ("symbol_stamps_skipped", {"reason": "deadline", "turns": 2})


# -- The turn's context ----------------------------------------------------------------


@pytest.fixture
def transcript(env, tmp_path, monkeypatch):
    """Two requests; the first edited src/app.py, the second only read it."""
    monkeypatch.setattr(env.cm, "now_iso", lambda: "2026-11-05T10:00:01+00:00")
    env.cm.begin_turn(KEY, "Fix the total", str(env.repo))
    app = str(env.repo / "src" / "app.py")
    records = [
        user("ua", "Fix the total", "2026-11-05T10:00:00.000Z"),
        *tool(
            "t1",
            "c1",
            "Edit",
            {"file_path": app, "new_string": "return price * qty"},
            "ok",
            "2026-11-05T10:00:10.000Z",
        ),
        said("aa", "Fixed.", "2026-11-05T10:01:00.000Z"),
        user("ub", "Now explain it", "2026-11-05T10:05:00.000Z"),
        *tool("t2", "c2", "Read", {"file_path": app}, "text", "2026-11-05T10:05:10.000Z"),
        said("ab", "It multiplies.", "2026-11-05T10:06:00.000Z"),
    ]
    path = write_records(tmp_path / "s.jsonl", records)
    return {
        "transcript_path": str(path),
        "cwd": str(env.repo),
        "last_assistant_message": "It multiplies.",
    }


def contexts(sent) -> list:
    return [json.loads(e["context"]) for e in sent if e["type"] == "qa"]


def test_the_turn_that_edited_carries_its_symbols(env, sent, transcript):
    env.server.on("POST", RECALL, located(LINE_TOTAL))
    env.cm.capture(transcript)
    first, second = contexts(sent)
    assert first["symbols"] == [LINE_TOTAL]
    assert "symbols" not in second
    assert len(env.server.bodies(RECALL)) == 1


def test_any_failure_sends_the_turn_without_stamps(env, sent, transcript):
    env.server.on("POST", RECALL, (500, {"detail": "boom"}))
    summary = env.cm.capture(transcript)
    assert summary["qa"] == 2
    assert all("symbols" not in context for context in contexts(sent))
    assert [(event, detail["reason"]) for event, detail in env.logged] == [
        ("symbol_stamps_skipped", "http_500")
    ]


def test_the_final_capture_at_session_end_stamps_nothing(env, sent, transcript):
    """SessionEnd only queues: no server call, and the request goes out unstamped."""
    env.server.on("POST", RECALL, located(LINE_TOTAL))
    env.cm.capture(transcript, final=True)
    assert env.server.calls == []
    assert all("symbols" not in context for context in contexts(sent))


def test_a_request_already_sent_is_not_stamped_again(env, sent, transcript):
    env.server.on("POST", RECALL, located(LINE_TOTAL))
    env.cm.capture(transcript)
    env.server.calls.clear()
    env.cm.capture(transcript)
    assert env.server.calls == []


def test_a_plugin_without_the_stamps_module_sends_turns_as_before(
    env, sent, transcript, monkeypatch
):
    monkeypatch.setattr(env.cm, "_stamps", lambda: None)
    env.cm.capture(transcript)
    assert all("symbols" not in context for context in contexts(sent))
    assert env.server.calls == []


# -- The lessons block -----------------------------------------------------------------


def stamped(body, *symbols, commit, files=("src/app.py",)) -> dict:
    return {**lesson(body, commit=commit, files=files), "symbols": list(symbols)}


def loaded(env) -> None:
    """The graph holds the working tree (as the Stop hook or the session-start
    warm-up leaves it): the prompt compares stamps only then."""
    index_by_path(env.stamps._code_graph, env.repo)


def test_a_lesson_is_marked_by_its_stamped_symbols(env):
    commit = git(env.repo, "rev-parse", "HEAD")
    (env.repo / "src" / "app.py").write_text("changed = True\n")
    git(env.repo, "commit", "-qam", "change app")
    loaded(env)
    lessons = [
        stamped("line_total multiplies.", LINE_TOTAL, HELPER, commit=commit),
        stamped("No stamps on this one.", commit=commit),
    ]
    gone = {k: HELPER[k] for k in ("repo", "file", "name", "kind")}
    env.server.on("POST", RECALL, located({**LINE_TOTAL, "body_hash": "cccc3333"}, missing=[gone]))
    assert env.stamps.mark_changed(lessons, env.root) is True
    assert lessons[0]["symbol_state"] == {
        "changed": ["line_total"],
        "gone": ["Store.helper"],
        "reverted": [],
    }
    assert "symbol_state" not in lessons[1]
    short = git(env.repo, "rev-parse", "--short", commit)
    assert env.cm.lesson_line(lessons[0], env.root, True) == (
        f"- line_total multiplies. (session 2026-11-01, commit {short}; "
        "line_total changed since; Store.helper no longer exists)"
    )
    # A lesson without stamps keeps the file-level marker.
    assert env.cm.lesson_line(lessons[1], env.root, True).endswith("src/app.py changed since)")
    # One call, with the identity of every stamp and no hashes.
    (body,) = env.server.bodies(RECALL)
    assert body["code_query"] == {
        "operation": "locate",
        "symbols": [
            {k: s[k] for k in ("repo", "file", "name", "kind")} for s in (LINE_TOTAL, HELPER)
        ],
    }


def test_lessons_are_compared_only_with_a_graph_that_holds_the_working_tree(env):
    """The prompt never submits or waits for a load: a tree edited since the
    last index marks nothing, and the lessons keep their file tags."""
    commit = git(env.repo, "rev-parse", "HEAD")
    (env.repo / "src" / "app.py").write_text("def line_total(price, qty):\n    return 1\n")
    env.server.on("POST", RECALL, located({**LINE_TOTAL, "body_hash": "cccc3333"}))
    stale = [stamped("line_total multiplies.", LINE_TOTAL, commit=commit)]
    assert env.stamps.mark_changed(stale, env.root) is False
    assert "symbol_state" not in stale[0]
    assert env.reindexed == [] and env.server.bodies(RECALL) == []
    assert env.logged == [("symbol_marks_skipped", {"reason": "graph_not_current", "stamps": 1})]

    loaded(env)
    lessons = [stamped("line_total multiplies.", LINE_TOTAL, commit=commit)]
    assert env.stamps.mark_changed(lessons, env.root) is True
    assert lessons[0]["symbol_state"] == {"changed": ["line_total"], "gone": [], "reverted": []}


def test_a_pending_run_is_asked_about_once_on_the_prompt(env):
    graph = env.stamps._code_graph
    state = graph.find_indexed_repo(env.root)
    state["pending"] = {"dataset_id": "ds-1", "first": False}
    graph.save_repo_state(state)
    env.server.on("GET", "/api/v1/datasets/status", status_reply("DATASET_PROCESSING_STARTED"))
    lessons = [stamped("line_total multiplies.", LINE_TOTAL, commit="abc1234")]
    assert env.stamps.mark_changed(lessons, env.root, opener=env.server) is False
    assert len(env.server.bodies("/api/v1/datasets/status")) == 1
    env.server.on("GET", "/api/v1/datasets/status", status_reply("DATASET_PROCESSING_COMPLETED"))
    env.server.on("POST", RECALL, located(LINE_TOTAL))
    assert env.stamps.mark_changed(lessons, env.root, opener=env.server) is True
    assert graph.graph_state(env.root, env.server.url) == "current"


def test_a_symbol_is_compared_with_its_newest_state(env):
    """Every state a symbol went through in the lesson's turns is kept; only a
    change from the newest one is reported, and a return to an earlier one is
    reported as such."""
    a, b = {**LINE_TOTAL, "body_hash": "aaaa"}, {**LINE_TOTAL, "body_hash": "bbbb"}
    commit = git(env.repo, "rev-parse", "HEAD")
    loaded(env)
    for now, expected in [
        ("bbbb", {"changed": [], "gone": [], "reverted": []}),
        ("aaaa", {"changed": [], "gone": [], "reverted": ["line_total"]}),
        ("cccc", {"changed": ["line_total"], "gone": [], "reverted": []}),
    ]:
        env.server.on("POST", RECALL, located({**LINE_TOTAL, "body_hash": now}))
        lessons = [stamped("line_total rounds to 2 decimals.", a, b, commit=commit)]
        assert env.stamps.mark_changed(lessons, env.root) is True
        assert lessons[0]["symbol_state"] == expected
        assert len(lessons[0]["symbols"]) == 2
    short = git(env.repo, "rev-parse", "--short", commit)
    assert env.cm.lesson_line(
        {**lessons[0], "symbol_state": {"changed": [], "gone": [], "reverted": ["line_total"]}},
        env.root,
        True,
    ) == (
        f"- line_total rounds to 2 decimals. (session 2026-11-01, commit {short}; "
        "line_total reverted to an earlier version)"
    )


def test_a_file_without_a_stamp_keeps_its_file_tag(env):
    """A change elsewhere in a stamped file is not reported; a file the lesson
    names without a stamp keeps the file-level check."""
    (env.repo / "config.yaml").write_text("tax: 0.2\n")
    git(env.repo, "add", "-A")
    git(env.repo, "commit", "-qm", "config")
    commit = git(env.repo, "rev-parse", "HEAD")
    (env.repo / "config.yaml").write_text("tax: 0.25\n")
    with open(env.repo / "src" / "app.py", "a") as handle:
        handle.write("\nOTHER = 1\n")
    git(env.repo, "commit", "-qam", "tax")
    files = ("src/app.py", "config.yaml")
    unchanged = {"changed": [], "gone": [], "reverted": []}
    line = env.cm.lesson_line(
        {
            **stamped("Tax lives in config.yaml.", LINE_TOTAL, commit=commit, files=files),
            "symbol_state": unchanged,
        },
        env.root,
        True,
    )
    assert line.endswith("; config.yaml changed since)")
    assert "src/app.py" not in line
    both = env.cm.lesson_line(
        {
            **stamped("Tax lives in config.yaml.", LINE_TOTAL, commit=commit, files=files),
            "symbol_state": {**unchanged, "changed": ["line_total"]},
        },
        env.root,
        True,
    )
    assert both.endswith("; line_total, config.yaml changed since)")


def test_an_unchanged_stamped_symbol_leaves_the_lesson_unmarked(env):
    commit = git(env.repo, "rev-parse", "HEAD")
    (env.repo / "src" / "app.py").write_text("# a comment elsewhere in the file\n")
    git(env.repo, "commit", "-qam", "touch app")
    loaded(env)
    lessons = [stamped("line_total multiplies.", LINE_TOTAL, commit=commit)]
    env.server.on("POST", RECALL, located(LINE_TOTAL))
    assert env.stamps.mark_changed(lessons, env.root)
    line = env.cm.lesson_line(lessons[0], env.root, True)
    assert "changed since" not in line and "no longer exists" not in line


def test_a_null_hash_on_either_side_cannot_tell(env):
    lessons = [
        {"symbols": [{**LINE_TOTAL, "body_hash": None}]},
        {"symbols": [HELPER]},
    ]
    env.server.on(
        "POST", RECALL, located({**LINE_TOTAL, "body_hash": "x"}, {**HELPER, "body_hash": None})
    )
    assert env.stamps.mark_changed(lessons, env.root)
    assert [item["symbol_state"] for item in lessons] == [
        {"changed": [], "gone": [], "reverted": []}
    ] * 2


@pytest.mark.parametrize(
    "answer,reason",
    [
        ((500, {"detail": "boom"}), "http_500"),
        ((422, {"detail": "no", "code": "unknown_operation"}), "unknown_operation"),
        (
            (200, [{"raw": {"operation": "locate", "symbols": [], "missing": []}}]),
            "nothing_matched",
        ),
        (ConnectionRefusedError("refused"), "unreachable"),
    ],
)
def test_a_failed_comparison_keeps_the_file_level_marker(env, answer, reason):
    commit = git(env.repo, "rev-parse", "HEAD")
    (env.repo / "src" / "app.py").write_text("changed = True\n")
    git(env.repo, "commit", "-qam", "change app")
    loaded(env)
    lessons = [stamped("line_total multiplies.", LINE_TOTAL, commit=commit)]
    env.server.on("POST", RECALL, answer)
    assert env.stamps.mark_changed(lessons, env.root) is False
    assert "symbol_state" not in lessons[0]
    assert env.cm.lesson_line(lessons[0], env.root, True).endswith("src/app.py changed since)")
    assert [(event, detail["reason"]) for event, detail in env.logged] == [
        ("symbol_marks_skipped", reason)
    ]


def test_lessons_without_stamps_cost_no_request(env):
    assert (
        env.stamps.mark_changed([lesson("plain"), {"symbols": [{"repo": "r"}]}], env.root) is False
    )
    assert env.server.calls == [] and env.logged == []


def test_the_block_marks_the_lessons_it_shows_with_one_call(env, monkeypatch):
    commit = git(env.repo, "rev-parse", "HEAD")
    (env.repo / "src" / "app.py").write_text("changed = True\n")
    git(env.repo, "commit", "-qam", "change app")
    loaded(env)
    lessons = [
        {
            **stamped("Run the suite first.", LINE_TOTAL, commit=commit),
            "state_key": "test-baseline",
        },
        {**stamped("Edits fail twice.", HELPER, commit=commit), "lesson_type": "pitfall"},
    ]
    monkeypatch.setattr(env.cm, "project_scope", lambda *a: [])
    monkeypatch.setattr(
        env.cm, "list_lessons", lambda *a, **k: ("ds-1", [dict(x) for x in lessons])
    )
    monkeypatch.setattr(env.cm, "recall_passages", lambda *a, **k: [])
    env.server.on("POST", RECALL, located(LINE_TOTAL, {**HELPER, "body_hash": "dddd4444"}))
    block = env.cm.build_block("q", str(env.repo))
    assert "- Run the suite first. (session 2026-11-01, commit" in block
    assert "Store.helper changed since" in block
    assert "src/app.py changed since" not in block
    assert len(env.server.bodies(RECALL)) == 1

    env.server.on("POST", RECALL, (500, {"detail": "boom"}))
    fallback = env.cm.build_block("q", str(env.repo))
    assert fallback.count("src/app.py changed since") == 2


def test_the_listing_reads_the_lessons_stamps(env, monkeypatch):
    rows = [
        {
            "id": "11111111-1111-1111-1111-111111111111",
            "externalMetadata": {
                "lesson_type": "change",
                "files": ["src/app.py"],
                "symbols": [LINE_TOTAL, "junk"],
            },
        },
        {
            "id": "22222222-2222-2222-2222-222222222222",
            "externalMetadata": {"lesson_type": "change"},
        },
    ]
    import _plugin_common

    monkeypatch.setattr(_plugin_common, "_json_http_request", lambda *a, **k: rows)
    monkeypatch.setattr(env.cm, "resolve_dataset_id", lambda *a: "ds-1")
    monkeypatch.setattr(
        env.cm, "_cached_body", lambda data_id: "# Session learning (session s)\nBody."
    )
    _, lessons = env.cm.list_lessons("agent_sessions", [], time.monotonic() + 5)
    assert [item["symbols"] for item in lessons] == [[LINE_TOTAL], []]
