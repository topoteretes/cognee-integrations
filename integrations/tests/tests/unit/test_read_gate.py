"""Refusing a read that adds nothing to the context (SDK-2025), Claude Code only.

Each test drives the real hook scripts: ``context-record.py`` after a read, as Claude
Code runs it, then ``file-context.py`` (for ``Read``) or ``read-gate.py`` (for ``Bash``)
before the next one.
"""

from __future__ import annotations

import hashlib
import importlib
import io
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest
from utils.hooklog import hook_events
from utils.suites import state_dir

SESSION, PROMPT, AGENT = "session-reads-1", "prompt-1", "ad83236d7eb2244bf"
CODING = {"COGNEE_CODING_MEMORY": "true"}
# Memory on a search runs only with the graph lane, as memory before a Read does.
MEMORY = {"COGNEE_FILE_CONTEXT_SCOPES": "code,graph"}
LINE = "Cognee · skipped a repeated read of queue.py (unchanged since you read it)"


@pytest.fixture
def claude(suite):
    if suite.name != "claude-code":
        pytest.skip(f"{suite.name}: the reads area is a Claude Code feature")
    return suite


def _with_reads_on(load, monkeypatch):
    """``load``, with the reads area turned on after it: loading a module scrubs the
    environment, and the area is off until its switch turns it on (SDK-2227)."""

    def loaded(*args, **kwargs):
        module = load(*args, **kwargs)
        monkeypatch.setenv("COGNEE_CODING_READS", "true")
        return module

    return loaded


@pytest.fixture
def isolated_modules(isolated_modules, monkeypatch):
    return _with_reads_on(isolated_modules, monkeypatch)


@pytest.fixture
def hook_module(hook_module, monkeypatch):
    return _with_reads_on(hook_module, monkeypatch)


@pytest.mark.parametrize("name", ["_read_answers", "_read_memory"])
def test_the_modules_the_gate_loads_do_not_load_the_gate(claude, isolated_modules, name):
    isolated_modules(claude, name)
    assert "_read_gate" not in sys.modules


@pytest.fixture
def repo(tmp_path):
    """A folder with a 6 KB ``queue.py`` of 400 lines and a small ``notes.py``."""
    root = tmp_path.resolve()
    (root / "queue.py").write_text("line of code\n" * 400 + "x" * 944, encoding="utf-8")
    (root / "notes.py").write_text("small\n" * 20, encoding="utf-8")
    return root


class Session:
    """One Claude Code session: tool calls go through the hooks in order."""

    def __init__(self, suite, run_hook, repo, env):
        # The reads area is off until its switch turns it on (SDK-2227).
        env = {"COGNEE_CODING_READS": "true", **env}
        self.suite, self.run_hook, self.repo, self.env = suite, run_hook, repo, env
        self.service_url = None  # the server the hooks reach, when a test has one

    def _hook(self, script: str, event: str, tool: str, tool_input: dict, agent: str, **more):
        payload = {
            "hook_event_name": event,
            "session_id": SESSION,
            "prompt_id": PROMPT,
            "cwd": str(self.repo),
            "tool_name": tool,
            "tool_input": tool_input,
            **more,
        }
        if agent:
            payload["agent_id"] = agent
        result = self.run_hook(
            self.suite, script, stdin=payload, env=self.env, service_url=self.service_url
        )
        assert result.returncode == 0, result.stderr
        return json.loads(result.stdout) if result.stdout.strip() else {}

    def read(self, name: str, first: int = 0, count: int = 0, agent: str = "") -> dict:
        """A ``Read``: the hook before it and, when it is not refused, the one after."""
        path = self.repo / name
        tool_input = {"file_path": str(path)}
        if first:
            tool_input.update(offset=first, limit=count)
        output = self._hook("file-context.py", "PreToolUse", "Read", tool_input, agent)
        if not _refused(output):
            total = len(path.read_text(encoding="utf-8").splitlines())
            lines = {"startLine": first or 1, "numLines": count or total, "totalLines": total}
            response = {"type": "text", "file": lines}
            self._hook(
                "context-record.py",
                "PostToolUse",
                "Read",
                tool_input,
                agent,
                tool_response=response,
            )
        return output

    def bash(self, command: str, agent: str = "") -> dict:
        return self._hook("read-gate.py", "PreToolUse", "Bash", {"command": command}, agent)


def _refused(output: dict) -> bool:
    return (output.get("hookSpecificOutput") or {}).get("permissionDecision") == "deny"


def _gate_events(suite, home, name: str) -> list[dict]:
    return [detail for event, detail in hook_events(suite, home) if event == name]


@pytest.fixture
def session(claude, run_hook, repo, closed_port_url):
    # A limit a loaded machine can keep: the tests of a late answer set their own.
    hooks = Session(claude, run_hook, repo, {**CODING, **MEMORY, "COGNEE_HOOK_SERVER_WAIT": "20"})
    # Without a server of its own a test's hooks would reach the default local one,
    # which on a developer's machine can be a real Cognee server.
    hooks.service_url = closed_port_url
    return hooks


def test_a_second_full_read_of_an_unchanged_file_is_refused_once(session, claude, temp_home, repo):
    assert not _refused(session.read("queue.py"))

    refusal = session.read("queue.py")
    assert _refused(refusal)
    reason = refusal["hookSpecificOutput"]["permissionDecisionReason"]
    assert str(repo / "queue.py") in reason and "the whole file" in reason
    assert "repeat this read and it goes through" in reason
    assert refusal["systemMessage"] == LINE
    [logged] = _gate_events(claude, temp_home, "refused")
    assert logged["rule"] == "repeat" and logged["tool"] == "Read"

    # The same read sent again goes through, and so does every later one.
    for _ in range(3):
        assert session.read("queue.py") == {}
    assert len(_gate_events(claude, temp_home, "refused")) == 1

    # After an edit the content is new: it goes through, and is then known again.
    (repo / "queue.py").write_text("edited line\n" * 600, encoding="utf-8")
    assert session.read("queue.py") == {}
    assert _refused(session.read("queue.py"))


@pytest.mark.parametrize("source", ["compact", "clear"])
def test_a_read_after_a_compaction_or_a_clear_goes_through_again(
    session, claude, temp_home, source
):
    assert not _refused(session.read("queue.py"))
    assert _refused(session.read("queue.py"))
    session._hook("context-record.py", "SessionStart", "", {}, "", source=source)
    assert session.read("queue.py") == {}
    assert _refused(session.read("queue.py"))
    assert len(_gate_events(claude, temp_home, "refused")) == 2


@pytest.mark.skipif(os.name == "nt", reason="needs the right to create symbolic links")
def test_a_read_through_a_symbolic_link_is_a_read_of_the_file(session, repo):
    (repo / "link.py").symlink_to(repo / "queue.py")
    assert not _refused(session.read("queue.py"))
    refusal = session.read("link.py")
    assert _refused(refusal)
    assert str(repo / "queue.py") in refusal["hookSpecificOutput"]["permissionDecisionReason"]


def test_a_subagent_has_its_own_reads(session, claude, temp_home):
    session.read("queue.py")
    # The subagent has not read the file: its full read is not a repeated read.
    assert session.read("queue.py", agent=AGENT) == {}

    # Its own repetition is refused. The user does not see a line sent from inside a
    # subagent, so the line waits, and the next Stop of the main conversation shows it:
    # a later turn's, since a subagent in the background outlives its own.
    refusal = session.read("queue.py", agent=AGENT)
    assert _refused(refusal) and "systemMessage" not in refusal
    [waiting] = [d for e, d in hook_events(claude, temp_home) if e == "line"]
    assert waiting["decision"] == "waiting" and waiting["line"] == LINE
    stop = {"hook_event_name": "Stop", "session_id": SESSION, "prompt_id": "prompt-2"}
    shown = session.run_hook(claude, "turn-summary.py", stdin=stop, env=CODING)
    assert json.loads(shown.stdout) == {"systemMessage": LINE}

    # The main conversation still gets its own refusal, once.
    assert _refused(session.read("queue.py"))


def test_a_whole_read_and_a_range_are_each_refused_once_whole_read_first(
    session, claude, temp_home
):
    assert session.read("queue.py") == {}
    assert _refused(session.read("queue.py", 20, 60))
    assert _refused(session.read("queue.py"))
    assert session.read("queue.py") == {}
    assert [e["rule"] for e in _gate_events(claude, temp_home, "refused")] == ["repeat", "repeat"]


def test_a_whole_read_and_a_range_are_each_refused_once_range_first(session):
    assert session.read("queue.py", 1, 200) == {}
    assert _refused(session.read("queue.py", 20, 60))
    assert session.read("queue.py") == {}
    assert _refused(session.read("queue.py"))
    assert session.read("queue.py") == {}


def test_a_repeated_range_of_fewer_than_50_lines_goes_through(session):
    assert session.read("queue.py", 1, 200) == {}
    assert session.read("queue.py", 20, 3) == {}
    assert session.read("queue.py", 20, 49) == {}
    assert _refused(session.read("queue.py", 20, 50))


def test_a_range_inside_the_lines_already_read_is_refused_once(session):
    session.read("queue.py", 1, 200)
    assert _refused(session.read("queue.py", 20, 60))
    assert session.read("queue.py", 20, 60) == {}
    # Lines the context has not seen, and a full read of a file read in part.
    assert session.read("queue.py", 190, 30) == {}
    assert session.read("queue.py") == {}


def test_a_print_during_the_decision_does_not_reach_the_hooks_output(
    claude, hook_module, monkeypatch, capsys
):
    gate_hook = hook_module(claude, "read-gate.py")
    import _read_gate

    monkeypatch.setattr(_read_gate, "choose_read_response", lambda payload: print("noise"))
    monkeypatch.setattr(
        sys,
        "stdin",
        io.StringIO(json.dumps({"tool_name": "Bash", "tool_input": {"command": "ls"}})),
    )
    gate_hook.main()
    captured = capsys.readouterr()
    assert captured.out == "" and "noise" in captured.err


def test_the_keys_of_the_record_are_built_in_one_place(claude, isolated_modules):
    keys = isolated_modules(claude, "_read_decision")
    assert keys.search_key("x") == "search:x"
    assert keys.map_key("/a/b.py") == "map:/a/b.py"
    assert keys.OVERVIEW_KEY == "overview"
    assert (
        keys.repeat_key("/a/b.py", {"size": 5, "mtime_ns": 7}, "whole")
        == "repeat:/a/b.py:5:7:whole"
    )
    assert (
        keys.memory_key("send_batch") == "memory:" + hashlib.sha256(b"send_batch").hexdigest()[:16]
    )


def test_a_cat_is_not_recorded(session):
    assert session.bash("cat queue.py") == {}
    assert session.bash("cat queue.py") == {}
    assert session.read("queue.py") == {}
    assert _refused(session.bash("cat ./queue.py"))
    assert session.bash("cat ./queue.py") == {}


def test_a_repeated_bash_read_is_refused_by_the_bash_hook(session):
    session.read("queue.py")
    assert _refused(session.bash("cat queue.py"))
    assert _refused(session.bash("sed -n '10,80p' queue.py"))
    assert session.bash("sed -n '390,460p' queue.py") == {}


def test_what_is_never_refused(session, claude, temp_home):
    # A small file read whole again, a command that is not one read, another tool.
    session.read("notes.py")
    assert session.read("notes.py") == {}
    session.read("queue.py")
    for command in ("pytest -q", "cat queue.py && ls", "cat queue.py | wc -l", "tail -5 queue.py"):
        assert session.bash(command) == {}
    assert _gate_events(claude, temp_home, "refused") == []


def test_the_area_runs_without_coding_memory_once_its_switch_turns_it_on(
    claude, run_hook, repo, temp_home, closed_port_url
):
    plain = Session(claude, run_hook, repo, {"COGNEE_CODING_READS": "true"})
    plain.service_url = closed_port_url
    plain.read("queue.py")
    assert _refused(plain.bash("cat queue.py"))

    off = Session(claude, run_hook, repo, {"COGNEE_CODING_READS": "false"})
    off.service_url = closed_port_url
    (repo / "queue.py").write_text("other line\n" * 600, encoding="utf-8")
    off.read("queue.py")
    assert off.read("queue.py") == {} and off.bash("cat queue.py") == {}


def test_the_area_is_off_until_it_is_asked_for(claude, run_hook, repo, temp_home, closed_port_url):
    """Unset, no call of Claude's is refused or answered in its place (SDK-2227)."""
    unset = Session(claude, run_hook, repo, {"COGNEE_CODING_READS": ""})
    unset.service_url = closed_port_url
    unset.read("queue.py")
    assert unset.read("queue.py") == {} and unset.bash("cat queue.py") == {}
    assert unset.bash("rg send_batch") == {}
    assert _gate_events(claude, temp_home, "refused") == []


def test_the_hook_does_nothing_inside_the_observers_claude(
    session, claude, isolated_modules, hook_module
):
    # The local server can run a Claude of its own for its LLM calls. A hook that asked
    # that server something from inside it would wait on itself, so every hook that
    # reaches the server leaves at once there.
    session.read("queue.py")
    usual = session.env
    session.env = {**usual, "COGNEE_OBSERVER_CHILD": "1"}
    assert session.bash("cat queue.py") == {}
    session.env = usual
    assert _refused(session.bash("cat queue.py"))
    # The name is spelled out in the hook, which does not load the common module.
    common = isolated_modules(claude, "_plugin_common")
    gate_hook = hook_module(claude, "read-gate.py")
    assert gate_hook.OBSERVER_CHILD_ENV == common.OBSERVER_CHILD_ENV


def test_a_failure_lets_the_read_through(claude, run_hook, repo, temp_home):
    payload = {
        "hook_event_name": "PreToolUse",
        "session_id": "..",  # cannot name a record
        "cwd": str(repo),
        "tool_name": "Bash",
        "tool_input": {"command": "cat queue.py"},
    }
    on = {**CODING, "COGNEE_CODING_READS": "true"}
    result = run_hook(claude, "read-gate.py", stdin=payload, env=on)
    assert result.returncode == 0 and result.stdout.strip() == ""
    assert len(_gate_events(claude, temp_home, "failed")) == 1
    for broken in ("not json", "[]"):
        result = run_hook(claude, "read-gate.py", stdin=broken, env=CODING)
        assert result.returncode == 0 and result.stdout.strip() == ""


# --- memory on a search, git log or git blame ---------------------------------------


def _turn_on_memory(monkeypatch) -> None:
    """The graph lane for a decision that a test runs in its own process.

    Call it after loading the plugin's modules: loading clears every ``COGNEE_`` variable.
    """
    for name, value in MEMORY.items():
        monkeypatch.setenv(name, value)


def _recall_item(question: str, *passages: str, earlier: str = "") -> list:
    """One recall item as cognee 1.6.0 and later send it: the server's whole prompt.

    The question template around the retrieved context, after the session's earlier
    questions and answers when the request named a session.
    """
    context = "## Relevant passages\n" + "\n---\n".join(passages) if passages else ""
    return [
        {
            "source": "graph",
            "text": f"{earlier}The question is: `{question}`\n\nContext:\n`{context}`",
        }
    ]


PASSAGES = (
    "send_batch retries three times.\nSee the incident of March.",
    "The queue drains send_batch before shutdown.",
)
HITS = _recall_item("send_batch", *PASSAGES)
HEADER = '## Cognee · memory about "send_batch"'


def _recalls(mock_server) -> int:
    return sum(call["path"] == "/api/v1/recall" for call in mock_server.calls)


def _search(session, command: str, service_url: str, agent: str = "", **env) -> dict:
    payload = {
        "hook_event_name": "PreToolUse",
        "session_id": SESSION,
        "prompt_id": PROMPT,
        "cwd": str(session.repo),
        "tool_name": "Bash",
        "tool_input": {"command": command},
    }
    if agent:
        payload["agent_id"] = agent
    result = session.run_hook(
        session.suite,
        "read-gate.py",
        stdin=payload,
        service_url=service_url,
        env={**session.env, **env},
    )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout) if result.stdout.strip() else {}


def test_a_search_goes_through_with_what_memory_holds_about_its_text(
    session, claude, mock_server, temp_home
):
    mock_server.set_recall_results(HITS)
    output = _search(
        session, "grep -rn send_batch .", mock_server.url, COGNEE_SESSION_ID="cognee-s1"
    )
    assert not _refused(output)
    assert output["systemMessage"] == 'Cognee · added 2 notes from memory about "send_batch"'
    assert output["hookSpecificOutput"]["additionalContext"] == (
        f"{HEADER}\n"
        "- [document] send_batch retries three times. See the incident of March.\n"
        "- [document] The queue drains send_batch before shutdown."
    )
    asked = mock_server.assert_called("POST", "/api/v1/recall", query="send_batch")
    assert asked["json"]["scope"] == ["graph"]
    assert asked["json"]["session_id"] == "cognee-s1"

    # The same text again, however it is searched: nothing more is added or asked.
    calls = _recalls(mock_server)
    assert _search(session, "rg send_batch src", mock_server.url) == {}
    assert _recalls(mock_server) == calls
    # A subagent has not been given it yet.
    assert HEADER in str(_search(session, "rg send_batch", mock_server.url, agent=AGENT))
    [first, *_] = _gate_events(claude, temp_home, "passed")
    assert first["reason"] == "memory" and first["memory_hits"] == 2


@pytest.fixture
def project_memory_search(claude, isolated_modules, monkeypatch, tmp_path, repo):
    gate = isolated_modules(claude, "_read_gate")
    project = importlib.import_module("_project_memory")
    common = importlib.import_module("_plugin_common")
    monkeypatch.setattr(common, "resolved_http_endpoint_auth", lambda: ("https://tenant", "key"))
    monkeypatch.setattr(common, "_PLUGIN_DIR", tmp_path)
    monkeypatch.setenv("COGNEE_BASE_URL", "https://tenant")
    monkeypatch.setenv("COGNEE_PROJECT_NODE_SET", "project-fixed")
    _turn_on_memory(monkeypatch)
    monkeypatch.setattr(common, "read_connection_state", lambda: {})
    monkeypatch.setattr(
        common,
        "load_resolved",
        lambda *args, **kwargs: {
            "dataset": "primary",
            "session_id": "cognee-s1",
            "dataset_ids": [],
        },
    )
    recalls = []

    def request(path, payload=None, **kwargs):
        if path == "/openapi.json":
            return {
                "components": {
                    "schemas": {
                        name: {"properties": {"node_set": {}}} for name in ("QAEntry", "TraceEntry")
                    }
                }
            }
        assert path == "/api/v1/recall"
        recalls.append(payload)
        return list(HITS)

    project.begin("primary", "cognee-s1", str(repo))
    monkeypatch.setattr(common, "_json_http_request", request)

    def search():
        return gate.choose_read_response(
            {
                "session_id": SESSION,
                "prompt_id": PROMPT,
                "cwd": str(repo),
                "tool_name": "Bash",
                "tool_input": {"command": "rg send_batch"},
            }
        )

    return project, common, recalls, search


def test_a_search_asks_memory_only_about_its_project(project_memory_search):
    project, _, recalls, search = project_memory_search
    project.prepare("primary", "cognee-s1")
    assert HEADER in search().context
    [asked] = recalls
    assert asked["session_id"] == "cognee-s1"
    assert asked["node_name"] == ["project-fixed", "global", "user_context"]
    assert asked["node_name_filter_operator"] == "OR"


def test_a_companion_routed_search_asks_twice(project_memory_search):
    project, common, recalls, search = project_memory_search
    common._write_json_file(
        project._path("primary", "cognee-s1"),
        {
            "pending": False,
            "identity": project._identity(),
            "primary": "primary",
            "write": "primary-agent_sessions",
            "node_set": ["project-fixed"],
            "read_node_sets": [["project-fixed"]],
            "companion": True,
        },
    )
    assert HEADER in search().context
    companion, primary = recalls
    assert companion["session_id"] == "cognee-s1"
    assert companion["datasets"] == ["primary-agent_sessions"]
    assert "session_id" not in primary
    assert primary["datasets"] == ["primary"]


def test_git_log_and_blame_ask_memory_about_the_file(session, mock_server):
    mock_server.set_recall_results(_recall_item("queue.py", "queue.py was split in March."))
    output = _search(session, "git log --oneline -5 -- queue.py", mock_server.url)
    assert output["systemMessage"] == 'Cognee · added 1 note from memory about "queue.py"'
    assert (
        '## Cognee · memory about "queue.py"' in output["hookSpecificOutput"]["additionalContext"]
    )
    mock_server.assert_called("POST", "/api/v1/recall", query="queue.py")
    # The same file through git blame is the same question.
    assert _search(session, "git blame queue.py", mock_server.url) == {}
    # Nothing to ask about: a log of no file, a text too short to recall by.
    calls = _recalls(mock_server)
    assert _search(session, "git log -5", mock_server.url) == {}
    assert _search(session, "rg ab", mock_server.url) == {}
    assert _recalls(mock_server) == calls


def test_git_log_of_a_nested_file_keeps_notes_that_name_the_file(session, mock_server):
    mock_server.set_recall_results(_recall_item("app/queue.py", "queue.py was split in March."))
    output = _search(session, "git log -- app/queue.py", mock_server.url)
    assert "queue.py was split in March." in output["hookSpecificOutput"]["additionalContext"]
    mock_server.assert_called("POST", "/api/v1/recall", query="app/queue.py")


def test_a_pattern_that_is_not_plain_text_is_not_sent_to_memory(session, mock_server):
    for command in ('rg "TODO|FIXME"', 'rg "password=hunter2"'):
        assert _search(session, command, mock_server.url) == {}
    assert _recalls(mock_server) == 0


def test_a_passage_that_does_not_mention_the_search_adds_nothing(session, mock_server):
    mock_server.set_recall_results(
        _recall_item("send_batch", "The queue is drained before shutdown.")
    )
    assert _search(session, "rg send_batch", mock_server.url) == {}
    assert _recalls(mock_server) == 1
    assert _search(session, "rg send_batch", mock_server.url) == {}
    assert _recalls(mock_server) == 1


@pytest.mark.parametrize(
    "found",
    [
        [],
        # The server's prompt is never empty, also when it found nothing: no passage, no note.
        _recall_item("send_batch"),
        _recall_item(
            "send_batch", earlier="Previous conversation:\nQ: fix the uploader\nA: done\n\n"
        ),
    ],
)
def test_a_search_with_nothing_in_memory_goes_through_silently(session, mock_server, found):
    mock_server.set_recall_results(found)
    assert _search(session, "rg send_batch", mock_server.url) == {}
    calls = _recalls(mock_server)
    assert _search(session, "rg send_batch", mock_server.url) == {}, "asked once"
    assert _recalls(mock_server) == calls


def test_a_late_answer_pauses_the_memory_for_a_minute(
    claude, isolated_modules, monkeypatch, repo, temp_home
):
    # The server has 2 s (COGNEE_HOOK_SERVER_WAIT). A late answer is dropped: the
    # search goes through with nothing added, and the session's first late answer
    # is one line for the user.
    gate = isolated_modules(claude, "_read_gate")
    _turn_on_memory(monkeypatch)
    common = importlib.import_module("_plugin_common")
    # A limit with room for the hook's own work on a slow machine: it counts from the
    # start of the decision, and only the first answer below is later than it.
    monkeypatch.setenv("COGNEE_HOOK_SERVER_WAIT", "0.5")
    # A server that does not read this disk: the code index is not asked, so the
    # whole limit is the recall's. (A local URL would be asked for real.)
    monkeypatch.setenv("COGNEE_BASE_URL", "https://cloud.example")
    calls = []
    answers = iter([1.5, 0.0])

    def recall(query, **kwargs):
        calls.append(query)
        time.sleep(next(answers))
        return HITS

    monkeypatch.setattr(common, "recall_via_http", recall)
    payload = {
        "session_id": SESSION,
        "prompt_id": PROMPT,
        "cwd": str(repo),
        "tool_name": "Bash",
        "tool_input": {"command": "rg send_batch"},
    }
    late = gate.choose_read_response(payload)
    assert late == gate.ContextAddition(
        line="Cognee · Cognee memory did not answer in 0.5 s; this search went through unchanged"
    )
    assert gate.build_hook_output(late) == {"systemMessage": late.line}
    assert (
        gate.choose_read_response({**payload, "tool_input": {"command": "rg other_name"}}) is None
    )
    assert calls == ["send_batch"]
    old = time.time() - 61
    for marker in (temp_home / ".cognee-plugin" / "claude-code" / "markers").iterdir():
        os.utime(marker, (old, old))
    given = gate.choose_read_response(payload)
    assert calls == ["send_batch", "send_batch"]
    assert [e["reason"] for e in _gate_events(claude, temp_home, "passed")] == [
        "late",
        "late",
        "memory",
    ]
    assert len(_gate_events(claude, temp_home, "late")) == 1
    assert given.context.startswith(HEADER)
    assert given.line == 'Cognee · added 2 notes from memory about "send_batch"'


def test_a_search_whose_limit_is_used_up_does_not_ask_memory_or_pause_it(
    claude, isolated_modules, monkeypatch, repo, temp_home
):
    # The code index used the whole limit before memory's turn. Memory was never asked,
    # so it is not slow: no pause, no late line, and the search goes through.
    gate = isolated_modules(claude, "_read_gate")
    _turn_on_memory(monkeypatch)
    common = importlib.import_module("_plugin_common")
    server_wait = importlib.import_module("_server_wait")
    monkeypatch.setenv("COGNEE_BASE_URL", "https://cloud.example")
    monkeypatch.setattr(server_wait, "start_deadline", lambda: time.monotonic() - 1)
    calls = []
    monkeypatch.setattr(common, "recall_via_http", lambda query, **kwargs: calls.append(query))
    payload = {
        "session_id": SESSION,
        "prompt_id": PROMPT,
        "cwd": str(repo),
        "tool_name": "Bash",
        "tool_input": {"command": "rg send_batch"},
    }
    assert gate.choose_read_response(payload) is None
    assert calls == []
    assert not server_wait.is_marker_recent("memory", 60)
    assert _gate_events(claude, temp_home, "late") == []
    assert [e["reason"] for e in _gate_events(claude, temp_home, "skipped")] == ["no_time_left"]


def test_a_server_that_cannot_be_reached_costs_the_search_nothing(
    session, claude, closed_port_url, mock_server, temp_home
):
    # The search goes through, Claude gets no error text, and the hook exits cleanly.
    # Where a refused connection is slow (Windows), the user sees the late line.
    output = _search(session, "rg send_batch", closed_port_url)
    assert "hookSpecificOutput" not in output
    assert set(output) <= {"systemMessage"}
    assert _gate_events(claude, temp_home, "failed") == []
    [passed] = _gate_events(claude, temp_home, "passed")
    assert passed["reason"] == "recall_failed"
    # Nothing was marked as given: once the server answers, the search gets its memory.
    mock_server.set_recall_results(HITS)
    assert HEADER in str(_search(session, "rg send_batch", mock_server.url))


@pytest.mark.parametrize("state, open_breaker", [({"state": "unreachable"}, False), ({}, True)])
def test_a_known_down_server_costs_the_search_nothing(
    project_memory_search, monkeypatch, claude, temp_home, state, open_breaker
):
    _, common, recalls, search = project_memory_search
    client = importlib.import_module("_cognee_client")
    monkeypatch.setattr(client, "breaker_open", lambda: (open_breaker, 1))
    monkeypatch.setattr(common, "read_connection_state", lambda: state)
    assert search() is None
    assert recalls == []
    [passed] = _gate_events(claude, temp_home, "passed")
    assert passed["reason"] == "server_down"


def test_a_recall_that_answers_with_an_error_is_logged_as_passed_and_paused(
    session, claude, mock_server, temp_home
):
    mock_server.force_response("POST", "/api/v1/recall", 500, {})
    assert _search(session, "rg send_batch", mock_server.url) == {}
    [passed] = _gate_events(claude, temp_home, "passed")
    assert passed["reason"] == "recall_failed" and "500" in passed["error"]
    assert _gate_events(claude, temp_home, "failed") == []
    assert _recalls(mock_server) == 1
    assert _search(session, "rg other_text", mock_server.url) == {}
    assert _recalls(mock_server) == 1

    old = time.time() - 61
    for path in (state_dir(claude, temp_home) / "markers").iterdir():
        os.utime(path, (old, old))
    mock_server.clear_forced()
    mock_server.set_recall_results(HITS)
    assert HEADER in str(_search(session, "rg send_batch", mock_server.url))
    assert _recalls(mock_server) == 2


def test_a_recall_that_answers_404_means_no_memory_yet(session, claude, mock_server, temp_home):
    mock_server.force_response("POST", "/api/v1/recall", 404, {})
    assert _search(session, "rg send_batch", mock_server.url) == {}
    [passed] = _gate_events(claude, temp_home, "passed")
    assert passed["reason"] == "memory" and passed["memory_hits"] == 0
    assert _recalls(mock_server) == 1
    assert _search(session, "rg send_batch", mock_server.url) == {}
    assert _recalls(mock_server) == 1


def test_a_project_state_that_is_not_ready_is_logged_as_passed(
    project_memory_search, monkeypatch, claude, temp_home
):
    _, common, _, search = project_memory_search

    def recall(query, **kwargs):
        raise RuntimeError("Project memory provisioning is pending")

    monkeypatch.setattr(common, "recall_via_http", recall)
    assert search() is None
    [passed] = _gate_events(claude, temp_home, "passed")
    assert passed["reason"] == "recall_failed"
    assert passed["error"] == "Project memory provisioning is pending"
    assert _gate_events(claude, temp_home, "failed") == []


def test_a_hook_that_loses_the_claim_adds_and_refuses_nothing(
    claude, isolated_modules, monkeypatch, repo, temp_home
):
    gate = isolated_modules(claude, "_read_gate")
    _turn_on_memory(monkeypatch)
    record = importlib.import_module("_context_record")
    memory = importlib.import_module("_read_memory")
    server_wait = importlib.import_module("_server_wait")
    read_intent = importlib.import_module("_read_intent")
    path = str(repo / "queue.py")
    read = {
        "session_id": SESSION,
        "prompt_id": PROMPT,
        "cwd": str(repo),
        "tool_name": "Read",
        "tool_input": {"file_path": path},
    }

    record.record_lines_read(
        SESSION, record.MAIN, path, 1, 401, stamp=record.read_file_stamp(path), whole=True
    )
    monkeypatch.setattr(record, "mark_target_answered", lambda *args: False)
    assert gate.choose_read_response(read) is None
    assert any(
        event["reason"] == "handled_before" for event in _gate_events(claude, temp_home, "passed")
    )

    search = {**read, "tool_name": "Bash", "tool_input": {"command": "rg send_batch"}}
    intent = read_intent.classify_read_intent("Bash", search["tool_input"], str(repo))
    call = gate._build_read_call(search)
    monkeypatch.setattr(
        memory,
        "_recall_memory_within_limit",
        lambda query, call: (server_wait.Answer(value=HITS), ""),
    )
    assert memory.build_memory_addition(intent, call) is None

    monkeypatch.setattr(record, "mark_target_answered", lambda *args: True)
    assert memory.build_memory_addition(intent, call).context.startswith(HEADER)


def test_only_the_passages_of_the_servers_prompt_are_memory(claude, isolated_modules):
    # What the earlier conversation and the question template say is not memory.
    memory = isolated_modules(claude, "_read_memory")
    earlier = "Previous conversation:\nQ: fix the uploader\nA: I changed queue.py\n\n"
    item = _recall_item("send_batch", *PASSAGES, earlier=earlier)
    assert memory.format_memory_notes("send_batch", item) == [
        "- [document] send_batch retries three times. See the incident of March.",
        "- [document] The queue drains send_batch before shutdown.",
    ]
    # A passage of this session's own transcript is in Claude's context already.
    own = "Session ID: claude_s1\n\nQ: what does send_batch do?\nA: it sends."
    item = _recall_item("send_batch", own, PASSAGES[1])
    assert memory.format_memory_notes("send_batch", item, "claude_s1") == [
        "- [document] The queue drains send_batch before shutdown."
    ]


def test_a_long_passage_is_cut_with_a_mark_and_raw_transcripts_come_last(claude, isolated_modules):
    memory = isolated_modules(claude, "_read_memory")
    raw = "Session ID: claude_s2\n\nQ: What does send_batch do?\nA: It drains the queue."
    lesson = "# Session learning — 2026-03-10 (session claude_s3)\n\nReuse send_batch for retries."
    first_paragraph = "send_batch retries on errors. " + ("Each retry has a limit. " * 12).strip()
    last_paragraph = "Details about retrying. " * 9 + "End."
    item = _recall_item("send_batch", raw, lesson, f"{first_paragraph}\n\n{last_paragraph}")
    learning, document, transcript = memory.format_memory_notes("send_batch", item)
    assert learning.startswith("- [Claude Code session learning, 2026-03-10]")
    assert document == f"- [document] {first_paragraph} …[+{len(last_paragraph) + 2} chars]"
    assert transcript.startswith("- [Claude Code session] Session ID: claude_s2 ")


def test_the_switch_also_turns_the_memory_off(session, mock_server):
    mock_server.set_recall_results(HITS)
    off = _search(session, "rg send_batch", mock_server.url, COGNEE_CODING_READS="false")
    assert off == {} and mock_server.calls == []


@pytest.mark.parametrize("lanes", ["", "code"])
def test_memory_is_asked_only_with_the_graph_lane(session, mock_server, lanes):
    # Each question costs a round trip to the server, so a search asks memory only when
    # the user has turned on the lane that also asks memory before a Read.
    mock_server.set_recall_results(HITS)
    for command in ("rg send_batch", "git log -- queue.py", "git blame queue.py"):
        assert _search(session, command, mock_server.url, COGNEE_FILE_CONTEXT_SCOPES=lanes) == {}
    assert _recalls(mock_server) == 0


@pytest.mark.skipif(os.name == "nt", reason="the stand-in interpreter is a shell script")
def test_a_search_is_looked_up_where_the_plugin_has_its_own_python(session, mock_server, temp_home):
    # In local mode the plugin has a Python of its own, and a hook that loads the
    # plugin's common module starts again under it. This hook has read its input by
    # then, and a second start would find none: it must look memory up as it is.
    started = temp_home / "started-again"
    python = temp_home / ".cognee-plugin" / "venv" / "bin" / "python"
    python.parent.mkdir(parents=True)
    python.write_text(f"#!/bin/sh\ntouch '{started}'\n", encoding="utf-8")
    python.chmod(0o755)
    mock_server.set_recall_results(HITS)
    output = _search(session, "rg send_batch", mock_server.url, COGNEE_PLUGIN_IN_VENV="")
    assert HEADER in str(output) and not started.exists()


# --- answers from the code index, in place of the call ------------------------------

SEARCH_LINE = (
    "Cognee · answered grep send_batch from the code index: "
    "defined in queue.py:24, used in 5 places in 4 files"
)


def _receipt(built_at: float) -> dict:
    """enola's receipt for an index built at ``built_at``: what dates its answers."""
    stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(built_at))
    return {"is_error": False, "text": f"# Snapshot receipt\n\n- **Generated:** {stamp} (40ms)\n"}


@pytest.fixture
def indexed(repo, mock_server):
    """A local server whose enola answers as recorded, from an index newer than the checkout."""
    recorded = json.loads(
        (Path(__file__).resolve().parents[2] / "fixtures" / "enola_answers.json").read_text(
            encoding="utf-8"
        )
    )
    answers = {key: value for key, value in recorded.items() if isinstance(value, dict)}
    answers["locate"] = answers.pop("locate:referencers_of_send_batch")
    answers["snapshot_receipt"] = _receipt(time.time() + 2)  # built after the files below
    # The large file of the recorded repository, at the path the test's checkout has it.
    answers["explore:uploader.py"] = answers["explore:app/uploader.py"]
    mock_server.set_enola_answers(answers)
    (repo / "uploader.py").write_bytes(b"x = 1\n" * 8000)  # 48 KB
    # The file enola names as a use of send_batch: a file is told from a symbol by being there.
    (repo / "tests").mkdir()
    (repo / "tests" / "test_queue.py").write_text("", encoding="utf-8")
    for args in (["init", "-q"], ["add", "-A"], ["commit", "-q", "-m", "first"]):
        if args[0] == "add":
            (repo / ".git" / "info" / "exclude").write_text("/home/\n", encoding="utf-8")
        git = ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args]
        subprocess.run(git, cwd=repo, check=True, capture_output=True)
    return mock_server


def test_a_search_for_a_name_the_index_knows_is_answered_once(session, indexed, claude, temp_home):
    refusal = _search(session, "grep -rn send_batch .", indexed.url)
    assert _refused(refusal) and refusal["systemMessage"] == SEARCH_LINE
    answer = refusal["hookSpecificOutput"]["permissionDecisionReason"]
    assert "`send_batch` is defined in app/queue.py:24 (function)." in answer
    assert "It is used in 5 places, in 4 files." in answer
    for use in ("- app/cli.py:9 app/cli.main", "- app/worker.py:13 app/worker.flush"):
        assert use in answer
    assert "- tests/test_queue.py\n" in answer, "a file that uses it has no line of its own"
    assert "repeat the search and it goes through" in answer
    [logged] = _gate_events(claude, temp_home, "refused")
    assert logged["rule"] == "search" and logged["target"] == "send_batch"
    assert "chain" not in logged, "a single command is not a chain"

    # The same search sent again goes through, however it is spelled, with nothing added.
    recalls = _recalls(indexed)
    for again in ("grep -rn send_batch .", "rg send_batch"):
        assert _search(session, again, indexed.url) == {}
    assert _recalls(indexed) == recalls


def test_an_answer_from_the_index_never_carries_the_credit_instruction(session, indexed):
    # The shared environment turns the credit line off (``_credit``); it is on here.
    # A refusal's reason is shown to the user under the row, so the instruction, which
    # is only for Claude, stays out of it.
    refusal = _search(session, "grep -rn send_batch .", indexed.url, COGNEE_CREDIT_LINE="on")
    answer = refusal["hookSpecificOutput"]["permissionDecisionReason"]
    assert "`send_batch` is defined in app/queue.py:24 (function)." in answer
    assert "Crediting Cognee" not in answer
    assert "additionalContext" not in refusal["hookSpecificOutput"]


def test_a_search_goes_through_when_locate_fails_and_is_answered_when_it_works(session, indexed):
    answers = dict(indexed._enola_answers)
    error = {"is_error": True, "text": "enola: the snapshot is loading"}
    indexed.set_enola_answers({**answers, "locate": error})
    output = _search(session, "grep -rn send_batch .", indexed.url)
    assert not _refused(output) and "(place not known)" not in str(output)

    indexed.set_enola_answers(answers)
    refusal = _search(session, "rg send_batch", indexed.url)
    assert _refused(refusal) and refusal["systemMessage"] == SEARCH_LINE.replace("grep", "rg")


def test_a_search_is_answered_under_enolas_stale_snapshot_line(session, indexed):
    # After a commit since enola's last build its answers start with this line. Before
    # SDK-2155 the answer could not be read then, and every search went through.
    stale = "\u26a0\ufe0f Snapshot may be stale: app (commit moved). Run generate_snapshot.\n\n"
    answers = dict(indexed._enola_answers)
    answers["locate"] = {**answers["locate"], "text": stale + answers["locate"]["text"]}
    indexed.set_enola_answers(answers)
    refusal = _search(session, "grep -rn send_batch .", indexed.url)
    assert _refused(refusal) and refusal["systemMessage"] == SEARCH_LINE
    answer = refusal["hookSpecificOutput"]["permissionDecisionReason"]
    assert "`send_batch` is defined in app/queue.py:24 (function)." in answer


def test_a_name_the_index_does_not_settle_is_searched_as_text(session, indexed):
    # Defined in two places, not known at all, or narrowed to a folder:
    # a text search is the better tool, and it gets what memory holds.
    searches = {
        "rg run": "run",
        "rg no_such_name_anywhere": "no_such_name_anywhere",
        "rg send_batch app": "send_batch",
    }
    for command, text in searches.items():
        indexed.set_recall_results(_recall_item(text, f"A note about {text}."))
        output = _search(session, command, indexed.url)
        assert not _refused(output), command
        assert "memory about" in output["hookSpecificOutput"]["additionalContext"]
    calls = _recalls(indexed)
    assert not _refused(_search(session, "rg 'send_batch\\('", indexed.url))
    assert _recalls(indexed) == calls


def test_the_first_listing_of_the_checkout_gets_the_overview_once(session, indexed, repo):
    (repo / "pyproject.toml").write_text(
        '[project]\nname = "demo"\n\n[project.scripts]\ndemo = "app.cli:main"\n', encoding="utf-8"
    )
    refusal = _search(session, "ls -R", indexed.url)
    assert _refused(refusal)
    assert refusal["systemMessage"] == (
        "Cognee · sent the repository overview instead of ls -R: 1 entry point, 1 module"
    )
    overview = refusal["hookSpecificOutput"]["permissionDecisionReason"]
    assert "Modules (1):\n- app" in overview
    assert "Entry points the project declares: demo = app.cli:main" in overview
    assert "app/cli.main" not in overview, "no list of symbols: the issue asks for modules"
    # A second listing in the same context goes through, and so does one of a folder.
    assert _search(session, "ls -R", indexed.url) == {}
    assert _search(session, "find . -type f", indexed.url) == {}
    # A subagent has its own context: its first listing gets the overview too.
    assert _refused(_search(session, "tree", indexed.url, agent=AGENT))


def test_the_first_full_read_of_a_large_file_gets_its_map(session, indexed, repo):
    session.service_url = indexed.url
    refusal = session.read("uploader.py")
    assert _refused(refusal)
    assert refusal["systemMessage"] == (
        "Cognee · sent the map of uploader.py instead of the full file "
        "(46 KB, 300 classes and functions)"
    )
    file_map = refusal["hookSpecificOutput"]["permissionDecisionReason"]
    assert "- 6 class Handler0" in file_map and "function step_0" in file_map
    assert "Read the lines you need with offset and limit" in file_map
    assert len(file_map) < 7000, "about 6 KB, in place of 48 KB"
    # A read of some lines goes through, and so does the full read sent again.
    assert session.read("uploader.py", 100, 51) == {}
    assert session.read("uploader.py") == {}
    # From then on it is a file the context has read: a repetition is refused as one.
    assert "already read" in str(session.read("uploader.py"))


def test_an_index_older_than_the_code_answers_nothing(session, indexed, repo, claude, temp_home):
    # enola answers from its earlier index while it builds a new one, and that index
    # can date from an earlier session. An answer that may describe older code is not
    # given in place of the call; a new index is asked for instead.
    session.service_url = indexed.url
    answers = dict(indexed._enola_answers)
    indexed.set_enola_answers({**answers, "snapshot_receipt": _receipt(time.time() - 3600)})
    # The last commit is newer than the index: a pull, a branch switch, a commit.
    assert _search(session, "grep -rn send_batch .", indexed.url) == {}
    assert _search(session, "ls -R", indexed.url) == {}
    assert session.read("uploader.py") == {}
    reasons = [d["reason"] for d in _gate_events(claude, temp_home, "passed")]
    assert reasons.count("stale_index") == 3
    refreshes = [c for c in indexed.calls if c["path"] == "/api/v1/enola/refresh"]
    assert len(refreshes) == 1


@pytest.mark.parametrize("name", ["package-lock.json", "CHANGELOG.md", "data.csv"])
def test_a_full_read_of_a_large_file_that_is_not_code_goes_through_unasked(
    session, indexed, repo, name
):
    # enola lists the functions and classes of code: it has none to list for these files.
    session.service_url = indexed.url
    (repo / name).write_text("a line of text\n" * 2800, encoding="utf-8")  # 42 KB
    assert session.read(name) == {}
    assert not any(c["path"].startswith("/api/v1/enola/") for c in indexed.calls)


def test_a_repeat_the_plugin_let_through_is_not_answered_with_a_map(session, indexed):
    # The index could not answer at the first full read: it is older than the file.
    session.service_url = indexed.url
    answers = dict(indexed._enola_answers)
    indexed.set_enola_answers({**answers, "snapshot_receipt": _receipt(time.time() - 3600)})
    assert session.read("uploader.py") == {}
    # The repeat is refused, and its reason promises that repeating the read goes through.
    refusal = session.read("uploader.py")
    assert _refused(refusal) and "already read" in str(refusal)
    # The server has built a new index meanwhile: the promised repeat still gets the text.
    indexed.set_enola_answers({**answers, "snapshot_receipt": _receipt(time.time() + 2)})
    assert session.read("uploader.py") == {}
    explores = [c for c in indexed.calls if (c.get("json") or {}).get("tool") == "explore"]
    assert explores == [], "the map was not even asked for"


def test_a_search_that_met_a_stale_index_is_answered_once_the_index_is_new(session, indexed):
    session.service_url = indexed.url
    answers = dict(indexed._enola_answers)
    indexed.set_enola_answers({**answers, "snapshot_receipt": _receipt(time.time() - 3600)})
    assert _search(session, "grep -rn send_batch .", indexed.url) == {}

    indexed.set_enola_answers({**answers, "snapshot_receipt": _receipt(time.time() + 2)})
    assert _refused(_search(session, "grep -rn send_batch .", indexed.url))
    assert _search(session, "grep -rn send_batch .", indexed.url) == {}


def test_a_search_in_a_folder_without_git_is_not_answered_and_not_logged_as_failed(
    session, mock_server, claude, temp_home
):
    mock_server.set_enola_answers({"snapshot_receipt": _receipt(time.time() + 2)})
    assert _search(session, "rg send_batch", mock_server.url) == {}
    assert not any(c["path"].startswith("/api/v1/enola/") for c in mock_server.calls)
    assert _gate_events(claude, temp_home, "failed") == []


def test_with_autoindex_off_the_code_index_is_not_asked(session, indexed):
    output = _search(session, "grep -rn send_batch .", indexed.url, COGNEE_CODE_AUTOINDEX="off")
    assert not _refused(output)
    assert not any(c["path"].startswith("/api/v1/enola/") for c in indexed.calls)


def test_a_receipt_without_a_time_sends_no_refresh_request(session, indexed, claude, temp_home):
    session.service_url = indexed.url
    answers = dict(indexed._enola_answers)
    answers["snapshot_receipt"] = {"is_error": False, "text": "no receipt here"}
    indexed.set_enola_answers(answers)
    assert _search(session, "grep -rn send_batch .", indexed.url) == {}
    assert any(
        d["reason"] == "index_age_unknown" for d in _gate_events(claude, temp_home, "passed")
    )
    assert not any(c["path"] == "/api/v1/enola/refresh" for c in indexed.calls)


def test_a_refresh_that_answers_slowly_ends_within_the_deadline(
    claude, isolated_modules, monkeypatch, repo, temp_home
):
    enola = isolated_modules(claude, "_enola")
    common = importlib.import_module("_plugin_common")
    monkeypatch.setenv("COGNEE_BASE_URL", "http://127.0.0.1:8011")
    calls = []

    def slow(path, payload=None, **kwargs):
        calls.append(path)
        time.sleep(0.5)
        return {"available": True}

    monkeypatch.setattr(common, "_json_http_request", slow)
    started = time.monotonic()
    assert enola.request_enola_refresh(str(repo), seconds=0.1) == enola.RefreshResult(False)
    assert time.monotonic() - started < 0.4
    started = time.monotonic()
    assert enola.request_enola_refresh(str(repo), seconds=0.1) == enola.RefreshResult(False)
    assert time.monotonic() - started < 0.05
    assert calls == ["/api/v1/enola/refresh"]


def test_a_staged_or_restored_file_makes_the_index_older(session, indexed, repo, claude, temp_home):
    session.service_url = indexed.url
    old = time.time() - 3600
    git_index = repo / ".git" / "index"
    os.utime(git_index, (old, old))
    os.utime(repo / ".git" / "logs" / "HEAD", (old, old))
    answers = dict(indexed._enola_answers)
    indexed.set_enola_answers({**answers, "snapshot_receipt": _receipt(time.time() - 5)})
    assert _refused(_search(session, "grep -rn send_batch .", indexed.url))

    def pass_reasons():
        return [d["reason"] for d in _gate_events(claude, temp_home, "passed")]

    source = repo / "queue.py"
    source.write_text("def staged(): pass\n", encoding="utf-8")
    subprocess.run(["git", "add", "queue.py"], cwd=repo, check=True)
    assert not _refused(_search(session, "grep -rn send_batch .", indexed.url, agent=AGENT))
    assert pass_reasons().count("stale_index") == 1

    os.utime(git_index, (old, old))
    source.write_text("def unstaged(): pass\n", encoding="utf-8")
    subprocess.run(["git", "restore", "queue.py"], cwd=repo, check=True)
    assert not _refused(_search(session, "grep -rn send_batch .", indexed.url, agent="b" * 17))
    assert pass_reasons().count("stale_index") == 2


def test_the_start_of_the_servers_latest_build_dates_the_index(session, indexed, repo):
    # enola keeps the date of its receipt when a new build finds the same content, as
    # after git add. The server's indexed_at says when its latest build started.
    session.service_url = indexed.url
    answers = dict(indexed._enola_answers)
    receipt = _receipt(time.time() - 3600)
    indexed.set_enola_answers({**answers, "snapshot_receipt": receipt})
    assert not _refused(_search(session, "grep -rn send_batch .", indexed.url))

    rebuilt = {**receipt, "indexed_at": time.time() + 2}  # after the checkout's files
    indexed.set_enola_answers({**answers, "snapshot_receipt": rebuilt})
    assert _refused(_search(session, "grep -rn send_batch .", indexed.url, agent=AGENT))


def test_the_snapshot_enola_writes_into_the_checkout_does_not_make_the_index_older(
    session, indexed, repo
):
    # The checkout does not ignore .enola/, so git lists what enola wrote there as new.
    assert not (repo / ".gitignore").exists()
    session.service_url = indexed.url
    snapshot = repo / ".enola" / "snapshot.json"
    snapshot.parent.mkdir()
    snapshot.write_text("{}\n", encoding="utf-8")
    built_at = time.time() + 2  # after the checkout's files, as in the fixture
    os.utime(snapshot, (built_at + 3, built_at + 3))
    answers = dict(indexed._enola_answers)
    indexed.set_enola_answers({**answers, "snapshot_receipt": _receipt(built_at)})
    assert _refused(_search(session, "grep -rn send_batch .", indexed.url))


def test_a_deleted_file_does_not_switch_the_index_off(session, indexed, repo, claude, temp_home):
    # git lists a file deleted and not committed as modified, and it cannot be dated:
    # the folder it was in can. A deletion older than the index changes nothing.
    session.service_url = indexed.url
    (repo / "notes.py").unlink()
    old = time.time() - 3600
    os.utime(repo, (old, old))
    assert _refused(_search(session, "grep -rn send_batch .", indexed.url))
    assert _gate_events(claude, temp_home, "passed") == []
    # A deletion after the index was built is a change like any other.
    (repo / "queue.py").unlink()
    os.utime(repo, (time.time() + 5, time.time() + 5))
    assert _search(session, "ls -R", indexed.url) == {}
    assert [d["reason"] for d in _gate_events(claude, temp_home, "passed")] == ["stale_index"]


def test_a_name_enola_does_not_settle_is_asked_about_once(session, indexed):
    # "run" is defined twice: enola's answer is a definite no, and stays one.
    def explores() -> int:
        return sum(
            call["path"] == "/api/v1/enola/call" and call["json"]["tool"] == "explore"
            for call in indexed.calls
        )

    for _ in range(3):
        assert not _refused(_search(session, "rg run", indexed.url))
    assert explores() == 1


def test_a_name_enola_answered_with_an_error_is_asked_about_again(session, indexed):
    def explores(name):
        return sum(
            call["path"] == "/api/v1/enola/call"
            and call["json"]["tool"] == "explore"
            and call["json"]["arguments"]["focus"] == name
            for call in indexed.calls
        )

    answers = dict(indexed._enola_answers)
    error = {"is_error": True, "text": "enola: the snapshot is loading"}
    indexed.set_enola_answers({**answers, "explore:send_batch": error})
    assert not _refused(_search(session, "rg send_batch", indexed.url))

    indexed.set_enola_answers(answers)
    refusal = _search(session, "rg send_batch", indexed.url)
    assert _refused(refusal) and refusal["systemMessage"] == SEARCH_LINE.replace("grep", "rg")
    assert explores("send_batch") == 2

    for _ in range(3):
        assert not _refused(_search(session, "rg no_such_name_anywhere", indexed.url))
    assert explores("no_such_name_anywhere") == 1


def test_git_shares_the_limit_of_the_decision(claude, isolated_modules, repo):
    # A slow `git ls-files` on a large checkout must not add its own seconds to the
    # time the hook has. An unreadable index age raises an error for the gate to handle.
    index_age = isolated_modules(claude, "_index_age")
    out_of_time = time.monotonic() - 1
    with pytest.raises(OSError):
        index_age.is_index_older_than_files(time.time() + 60, str(repo), "", out_of_time)


def test_checkout_lookup_shares_the_limit_of_the_decision(claude, isolated_modules, repo):
    enola = isolated_modules(claude, "_enola")
    assert enola.find_checkout(str(repo), time.monotonic() - 1) == ""


def test_a_file_written_after_the_index_was_built_stops_its_answers(session, indexed, repo):
    # Claude renamed a function a moment ago: the uses the index knows are the old ones.
    session.service_url = indexed.url
    assert _refused(_search(session, "grep -rn send_batch .", indexed.url, agent=AGENT))
    (repo / "queue.py").write_text("def send_items(items):\n    return 0\n", encoding="utf-8")
    os.utime(repo / "queue.py", (time.time() + 5, time.time() + 5))
    assert _search(session, "grep -rn send_batch .", indexed.url) == {}
    assert _search(session, "ls -R", indexed.url) == {}
    # A file nobody touched is still what the index describes.
    assert _refused(session.read("uploader.py"))


def test_when_the_index_does_not_answer_in_time_the_search_goes_through(
    claude, isolated_modules, monkeypatch, repo, temp_home
):
    # No error reaches Claude: the search runs as if the plugin were not there.
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    gate = isolated_modules(claude, "_read_gate")
    common = importlib.import_module("_plugin_common")
    # A limit with room for the hook's own git calls: a request with almost nothing left
    # is not sent, and only the code index's answer below is later than the limit.
    monkeypatch.setenv("COGNEE_HOOK_SERVER_WAIT", "0.5")
    monkeypatch.setenv("COGNEE_BASE_URL", "http://127.0.0.1:8011")

    def slow(path, payload=None, **kwargs):
        time.sleep(1.5)
        return {"available": True, "is_error": False, "text": "late"}

    monkeypatch.setattr(common, "_json_http_request", slow)
    payload = {
        "session_id": SESSION,
        "prompt_id": PROMPT,
        "cwd": str(repo),
        "tool_name": "Bash",
        "tool_input": {"command": "grep -rn send_batch ."},
    }
    late = gate.choose_read_response(payload)
    assert late == gate.ContextAddition(
        line="Cognee · the code index did not answer in 0.5 s; this search went through unchanged"
    )
    assert "hookSpecificOutput" not in gate.build_hook_output(late)
    assert _gate_events(claude, temp_home, "refused") == []


def test_a_late_locate_shows_one_line_and_the_search_goes_through(
    claude, isolated_modules, monkeypatch, repo, temp_home, indexed
):
    gate = isolated_modules(claude, "_read_gate")
    common = importlib.import_module("_plugin_common")
    monkeypatch.setenv("COGNEE_HOOK_SERVER_WAIT", "1")
    monkeypatch.setenv("COGNEE_BASE_URL", indexed.url)
    request = common._json_http_request

    def slow_locate(path, payload=None, **kwargs):
        if (payload or {}).get("tool") == "locate":
            time.sleep(2)
        return request(path, payload, **kwargs)

    monkeypatch.setattr(common, "_json_http_request", slow_locate)
    payload = {
        "session_id": SESSION,
        "prompt_id": PROMPT,
        "cwd": str(repo),
        "tool_name": "Bash",
        "tool_input": {"command": "grep -rn send_batch ."},
    }
    late = gate.choose_read_response(payload)
    assert late == gate.ContextAddition(
        line="Cognee · the code index did not answer in 1 s; this search went through unchanged"
    )
    assert _gate_events(claude, temp_home, "refused") == []
    [_] = _gate_events(claude, temp_home, "late")


def test_without_the_code_index_these_reads_go_through(session, mock_server, repo):
    # A server from before the enola routes: the search gets memory, the rest nothing.
    (repo / "uploader.py").write_bytes(b"x = 1\n" * 8000)
    mock_server.set_recall_results([])
    session.service_url = mock_server.url
    for run in (
        lambda: _search(session, "grep -rn send_batch .", mock_server.url),
        lambda: _search(session, "ls -R", mock_server.url),
        lambda: session.read("uploader.py"),
    ):
        assert run() == {}


# --- chains of commands (SDK-2134) -----------------------------------------------------


def _reason(output: dict) -> str:
    return output["hookSpecificOutput"]["permissionDecisionReason"]


def _shown_lines(suite, home) -> list[dict]:
    return [d for e, d in hook_events(suite, home) if e == "line" and d["decision"] == "shown"]


def _pids(suite, home, name: str) -> list[int]:
    """The pid of each ``name`` event in hook.log: the lines of one call share it."""
    pids = []
    for line in (state_dir(suite, home) / "hook.log").read_text(encoding="utf-8").splitlines():
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if entry.get("event") == name:
            pids.append(entry["pid"])
    return pids


def test_a_chain_with_a_repeated_read_is_refused_once(session, claude, temp_home, repo):
    session.read("queue.py")
    command = "cat queue.py && grep -n small notes.py"
    refusal = session.bash(command)
    # One line per command, in one message: what it is, and what happened to it.
    assert _refused(refusal) and refusal["systemMessage"] == (
        "Cognee · cat queue.py · read: skipped a repeated read of queue.py "
        "(unchanged since you read it)\n"
        "Cognee · grep -n small notes.py · search: not run"
    )
    reason = _reason(refusal)
    assert reason.startswith("This command did not run: Cognee answered 1 of its 2 parts")
    assert "For `cat queue.py`:\nYou already read `{}`".format(repo / "queue.py") in reason
    assert "`grep -n small notes.py` did not run either" in reason
    assert "repeat the whole command and every part runs" in reason
    [logged] = _gate_events(claude, temp_home, "refused")
    assert logged["rule"] == "repeat" and logged["tool"] == "Bash" and logged["chain"] == 2
    # The same command sent again goes through.
    assert session.bash(command) == {}


def test_a_chain_answered_in_two_parts_shows_one_message(session, indexed, claude, temp_home, repo):
    session.service_url = indexed.url
    session.read("queue.py")
    refusal = session.bash("cat queue.py && grep -rn send_batch .")
    message = (
        "Cognee · cat queue.py · read: skipped a repeated read of queue.py "
        "(unchanged since you read it)\n"
        "Cognee · grep -rn send_batch . · search: " + SEARCH_LINE[len("Cognee · ") :]
    )
    assert _refused(refusal) and refusal["systemMessage"] == message
    reason = _reason(refusal)
    assert "Cognee answered 2 of its 2 parts" in reason
    assert "For `grep -rn send_batch .`:\n## Cognee · code index: send_batch" in reason
    assert reason.endswith("Repeat the whole command and every part runs.")
    # One refused call logs a line per answered part: ``chain`` and the pid tie them.
    refused = _gate_events(claude, temp_home, "refused")
    assert [(d["rule"], d["chain"]) for d in refused] == [("repeat", 2), ("search", 2)]
    assert len(set(_pids(claude, temp_home, "refused"))) == 1
    # The turn counts the message once, as a line of the first part's type.
    [shown] = _shown_lines(claude, temp_home)
    assert shown["line"] == message and shown["kind"] == "read_skipped"
    assert session.bash("cat queue.py && grep -rn send_batch .") == {}


def test_a_search_piped_into_a_filter_gets_the_answer_of_the_search(
    session, indexed, claude, temp_home
):
    piped = _search(session, "grep -rn send_batch . 2>/dev/null | head -20", indexed.url)
    assert _refused(piped) and piped["systemMessage"] == SEARCH_LINE
    # One part: it logs as the search alone, without ``chain``.
    [logged] = _gate_events(claude, temp_home, "refused")
    assert logged["rule"] == "search" and "chain" not in logged
    # A subagent has its own context: the search alone gets the same answer there.
    alone = _search(session, "grep -rn send_batch .", indexed.url, agent=AGENT)
    assert _reason(piped) == _reason(alone)
    assert _search(session, "grep -rn send_batch . | head -20", indexed.url) == {}


def test_a_search_piped_into_a_count_or_fields_runs_with_nothing_added(
    session, indexed, claude, temp_home
):
    # ``rg send_batch | wc -l`` asks for a count, as ``grep -c`` does alone: neither the
    # index's definitions and uses nor memory answer it.
    indexed.set_recall_results(HITS)
    for command in (
        "grep -rn send_batch . | wc -l",
        "grep -rn send_batch . | cut -d: -f1 | sort -u",
        "rg send_batch | wc -l",
        "grep -rn send_batch . | grep -c queue",
        "pytest -q && grep -rn send_batch . | wc -l",
    ):
        assert _search(session, command, indexed.url) == {}, command
    assert _gate_events(claude, temp_home, "refused") == []
    assert not any(c["path"].startswith("/api/v1/enola/") for c in indexed.calls)
    assert _recalls(indexed) == 0
    # The name was not marked answered: piped into ``head``, the search gets the answer.
    piped = _search(session, "grep -rn send_batch . | head -20", indexed.url)
    assert _refused(piped) and piped["systemMessage"] == SEARCH_LINE


def test_a_chain_with_a_first_read_of_a_large_file_gets_its_map(session, indexed):
    session.service_url = indexed.url
    command = "cat uploader.py ; sed -n 1,40p notes.py"
    refusal = session.bash(command)
    assert _refused(refusal)
    first, second = refusal["systemMessage"].split("\n")
    assert first.startswith(
        "Cognee · cat uploader.py · read: sent the map of uploader.py instead of the full file ("
    )
    assert second == "Cognee · sed -n 1,40p notes.py · read: not run"
    reason = _reason(refusal)
    assert "For `cat uploader.py`:\n## Cognee · map of uploader.py" in reason
    assert "- 6 class Handler0" in reason
    assert "`sed -n 1,40p notes.py` did not run either" in reason
    assert session.bash(command) == {}


def test_a_read_piped_into_a_filter_is_neither_refused_nor_mapped(
    session, indexed, claude, temp_home
):
    # ``wc -l`` or ``grep`` print less than the file: what the context holds, or the
    # map, is not what they print.
    session.service_url = indexed.url
    session.read("queue.py")
    for command in ("cat queue.py | wc -l", "cat uploader.py | grep -n step", "ls -R | head"):
        assert session.bash(command) == {}, command
    assert _gate_events(claude, temp_home, "refused") == []
    assert not any(c["path"].startswith("/api/v1/enola/") for c in indexed.calls)


def test_a_chain_that_runs_anything_else_goes_through(session, claude, temp_home):
    session.read("queue.py")
    for command in (
        "pytest -q && cat queue.py",
        "git log --oneline -3 && grep -rn x .",
        "grep x notes.py > out.txt",
        "cat queue.py | tee copy.py; cat queue.py",
        "cd app && cat queue.py",
        "cat queue.py\ncat queue.py",
        "cat $(echo queue.py) && cat queue.py",
        "cat `echo queue.py` && cat queue.py",
    ):
        assert not _refused(session.bash(command)), command
    assert _gate_events(claude, temp_home, "refused") == []
    # Each of them left the repeat of queue.py unused.
    assert _refused(session.bash("cat queue.py"))


def test_a_search_in_a_chain_that_runs_gets_what_memory_holds(
    session, mock_server, claude, temp_home
):
    mock_server.set_recall_results(HITS)
    output = _search(session, "pytest -q && grep -rn send_batch . | head -5", mock_server.url)
    assert not _refused(output)
    assert output["systemMessage"] == 'Cognee · added 2 notes from memory about "send_batch"'
    assert output["hookSpecificOutput"]["additionalContext"].startswith(HEADER)
    mock_server.assert_called("POST", "/api/v1/recall", query="send_batch")
    [logged] = _gate_events(claude, temp_home, "passed")
    assert logged["reason"] == "memory" and logged["chain"] == 2
    # Once per context, as for the search alone.
    calls = _recalls(mock_server)
    assert _search(session, "make && rg send_batch", mock_server.url) == {}
    assert _recalls(mock_server) == calls


def test_a_long_command_is_cut_in_the_users_line(session, repo):
    session.read("queue.py")
    pattern = "a_rather_long_name_" * 4
    refusal = session.bash(f"cat queue.py && grep -n {pattern} notes.py")
    _, second = refusal["systemMessage"].split("\n")
    command = f"grep -n {pattern} notes.py"
    assert second == "Cognee · " + command[:59] + "… · search: not run"
    assert f"`{command}` did not run either" in _reason(refusal), "Claude gets it whole"


def test_a_refused_chain_asks_memory_nothing(session, mock_server):
    mock_server.set_recall_results(HITS)
    session.service_url = mock_server.url
    session.read("queue.py")
    assert _refused(session.bash("cat queue.py && grep -rn send_batch ."))
    assert _recalls(mock_server) == 0
    # The command sent again runs, with what memory holds about its search.
    output = session.bash("cat queue.py && grep -rn send_batch .")
    assert not _refused(output) and HEADER in str(output)
