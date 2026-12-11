"""Refusing a read that adds nothing to the context (SDK-2025), Claude Code only.

Each test drives the real hook scripts: ``context-record.py`` after a read, as Claude
Code runs it, then ``file-context.py`` (for ``Read``) or ``read-gate.py`` (for ``Bash``)
before the next one.
"""

from __future__ import annotations

import json
import os

import pytest
from utils.hooklog import hook_events

SESSION, PROMPT, AGENT = "session-reads-1", "prompt-1", "ad83236d7eb2244bf"
CODING = {"COGNEE_CODING_MEMORY": "true"}
LINE = "Cognee · skipped a repeated read of queue.py (unchanged since you read it)"


@pytest.fixture
def claude(suite):
    if suite.name != "claude-code":
        pytest.skip(f"{suite.name}: the reads area is a Claude Code feature")
    return suite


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
        self.suite, self.run_hook, self.repo, self.env = suite, run_hook, repo, env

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
        result = self.run_hook(self.suite, script, stdin=payload, env=self.env)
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

    def bash(self, command: str, stdout: str = "", agent: str = "") -> dict:
        """A Bash command that returned ``stdout``."""
        tool_input = {"command": command}
        output = self._hook("read-gate.py", "PreToolUse", "Bash", tool_input, agent)
        if not _refused(output):
            response = {"stdout": stdout, "stderr": "", "interrupted": False}
            self._hook(
                "context-record.py",
                "PostToolUse",
                "Bash",
                tool_input,
                agent,
                tool_response=response,
            )
        return output


def _refused(output: dict) -> bool:
    return (output.get("hookSpecificOutput") or {}).get("permissionDecision") == "deny"


def _gate_events(suite, home, name: str) -> list[dict]:
    return [detail for event, detail in hook_events(suite, home) if event == name]


@pytest.fixture
def session(claude, run_hook, repo):
    return Session(claude, run_hook, repo, CODING)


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


def test_a_range_inside_the_lines_already_read_is_refused_once(session):
    session.read("queue.py", 1, 200)
    assert _refused(session.read("queue.py", 20, 30))
    assert session.read("queue.py", 20, 30) == {}
    # Lines the context has not seen, and a full read of a file read in part.
    assert session.read("queue.py", 190, 30) == {}
    assert session.read("queue.py") == {}


def test_a_cat_and_a_read_are_reads_of_the_same_file(session):
    whole = "line of code\n" * 400 + "x" * 944
    assert session.bash("cat queue.py", whole) == {}
    refusal = session.read("queue.py")
    assert _refused(refusal) and refusal["systemMessage"] == LINE
    assert session.bash("cat ./queue.py", whole) == {}, "refused once for this content"


def test_a_repeated_bash_read_is_refused_by_the_bash_hook(session):
    session.read("queue.py")
    assert _refused(session.bash("cat queue.py"))
    session.read("notes.py", 1, 10)
    assert _refused(session.bash("sed -n '2,8p' notes.py"))
    assert session.bash("sed -n '8,14p' notes.py", "small\n" * 7) == {}


def test_what_is_never_refused(session, claude, temp_home):
    # A small file read whole again, a command that is not one read, another tool.
    session.read("notes.py")
    assert session.read("notes.py") == {}
    session.read("queue.py")
    for command in ("pytest -q", "cat queue.py && ls", "cat queue.py | wc -l", "tail -5 queue.py"):
        assert session.bash(command) == {}
    assert _gate_events(claude, temp_home, "refused") == []


def test_the_area_runs_without_coding_memory_and_its_switch_turns_it_off(
    claude, run_hook, repo, temp_home
):
    plain = Session(claude, run_hook, repo, {})
    plain.read("queue.py")
    assert _refused(plain.bash("cat queue.py"))

    off = Session(claude, run_hook, repo, {"COGNEE_CODING_READS": "false"})
    (repo / "queue.py").write_text("other line\n" * 600, encoding="utf-8")
    off.read("queue.py")
    assert off.read("queue.py") == {} and off.bash("cat queue.py") == {}


def test_a_failure_lets_the_read_through(claude, run_hook, repo, temp_home):
    payload = {
        "hook_event_name": "PreToolUse",
        "session_id": "..",  # cannot name a record
        "cwd": str(repo),
        "tool_name": "Bash",
        "tool_input": {"command": "cat queue.py"},
    }
    result = run_hook(claude, "read-gate.py", stdin=payload, env=CODING)
    assert result.returncode == 0 and result.stdout.strip() == ""
    assert len(_gate_events(claude, temp_home, "failed")) == 1
    for broken in ("not json", "[]"):
        result = run_hook(claude, "read-gate.py", stdin=broken, env=CODING)
        assert result.returncode == 0 and result.stdout.strip() == ""


# --- memory on a search, git log or git blame ---------------------------------------

HITS = [
    {"content": "send_batch retries three times.\nSee the incident of March."},
    {"text": "The queue is drained before shutdown."},
]
HEADER = '## Cognee · memory about "send_batch"'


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
        session.suite, "read-gate.py", stdin=payload, service_url=service_url, env={**CODING, **env}
    )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout) if result.stdout.strip() else {}


def test_a_search_goes_through_with_what_memory_holds_about_its_text(
    session, claude, mock_server, temp_home
):
    mock_server.set_recall_results(HITS)
    output = _search(session, "grep -rn send_batch .", mock_server.url)
    assert not _refused(output)
    assert output["systemMessage"] == 'Cognee · added 2 notes from memory about "send_batch"'
    assert output["hookSpecificOutput"]["additionalContext"] == (
        f"{HEADER}\n"
        "- send_batch retries three times. See the incident of March.\n"
        "- The queue is drained before shutdown."
    )
    asked = mock_server.assert_called("POST", "/api/v1/recall", query="send_batch")
    assert asked["json"]["scope"] == ["graph"]

    # The same text again, however it is searched: nothing more is added or asked.
    calls = len(mock_server.calls)
    assert _search(session, "rg send_batch src", mock_server.url) == {}
    assert len(mock_server.calls) == calls
    # A subagent has not been given it yet.
    assert HEADER in str(_search(session, "rg send_batch", mock_server.url, agent=AGENT))
    [first, *_] = _gate_events(claude, temp_home, "passed")
    assert first["reason"] == "memory" and first["memory_hits"] == 2


def test_git_log_and_blame_ask_memory_about_the_file(session, mock_server):
    mock_server.set_recall_results(HITS)
    output = _search(session, "git log --oneline -5 -- queue.py", mock_server.url)
    assert (
        '## Cognee · memory about "queue.py"' in output["hookSpecificOutput"]["additionalContext"]
    )
    mock_server.assert_called("POST", "/api/v1/recall", query="queue.py")
    # The same file through git blame is the same question.
    assert _search(session, "git blame queue.py", mock_server.url) == {}
    # Nothing to ask about: a log of no file, a text too short to recall by.
    calls = len(mock_server.calls)
    assert _search(session, "git log -5", mock_server.url) == {}
    assert _search(session, "rg ab", mock_server.url) == {}
    assert len(mock_server.calls) == calls


def test_a_search_with_nothing_in_memory_goes_through_silently(session, mock_server):
    mock_server.set_recall_results([])
    assert _search(session, "rg send_batch", mock_server.url) == {}
    calls = len(mock_server.calls)
    assert _search(session, "rg send_batch", mock_server.url) == {}, "asked once"
    assert len(mock_server.calls) == calls


def test_a_late_answer_adds_nothing_and_is_asked_again_next_time(
    claude, isolated_modules, monkeypatch, repo, temp_home
):
    # The server has 2 s (COGNEE_HOOK_SERVER_WAIT). A late answer is dropped: the
    # search goes through with nothing added, and the session's first late answer
    # is one line for the user.
    import importlib
    import time

    gate = isolated_modules(claude, "_read_gate")
    common = importlib.import_module("_plugin_common")
    monkeypatch.setenv("COGNEE_HOOK_SERVER_WAIT", "0.05")
    answers = iter([0.5, 0.0])

    def recall(query, **kwargs):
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
    late = gate.decide_read(payload)
    assert late == gate.Addition(
        line="Cognee · Cognee memory did not answer in 0.05 s; this search went through unchanged"
    )
    assert gate.build_hook_output(late) == {"systemMessage": late.line}
    # Nothing was marked as given, so the next search asks again and gets its memory.
    given = gate.decide_read(payload)
    assert given.context.startswith(HEADER)
    assert given.line == 'Cognee · added 2 notes from memory about "send_batch"'


def test_a_server_that_cannot_be_reached_costs_the_search_nothing(
    session, claude, closed_port_url, mock_server, temp_home
):
    # The search goes through, Claude gets no error text, and the hook exits cleanly.
    assert _search(session, "rg send_batch", closed_port_url) == {}
    assert len(_gate_events(claude, temp_home, "failed")) == 1
    # Nothing was marked as given: once the server answers, the search gets its memory.
    mock_server.set_recall_results(HITS)
    assert HEADER in str(_search(session, "rg send_batch", mock_server.url))


def test_the_switch_also_turns_the_memory_off(session, mock_server):
    mock_server.set_recall_results(HITS)
    off = _search(session, "rg send_batch", mock_server.url, COGNEE_CODING_READS="false")
    assert off == {} and mock_server.calls == []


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
