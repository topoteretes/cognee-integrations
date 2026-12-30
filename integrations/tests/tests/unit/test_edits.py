"""The edits of a turn and their verdicts (SDK-2026a), Claude Code only.

Each test drives the real hook script, ``edit-track.py``, before and after an edit as
Claude Code runs it, against a fake server that gives enola's recorded answers.
"""

from __future__ import annotations

import hashlib
import importlib
import json
import os
import sys
import time
from pathlib import Path

import pytest
from utils.coding_memory import git
from utils.hooklog import hook_events
from utils.mock_cognee import HASHES_OF_INDEX, NO_HASHES_FIELD
from utils.suites import state_dir

SESSION, PROMPT, AGENT = "session-edits-1", "prompt-0001", "ad83236d7eb2244bf"
CODING = {"COGNEE_CODING_MEMORY": "true", "COGNEE_HOOK_SERVER_WAIT": "20"}
CALL, REFRESH = "/api/v1/enola/call", "/api/v1/enola/refresh"
FIXTURE = Path(__file__).resolve().parents[2] / "fixtures" / "enola_edit_answers.json"
SMALL = "Cognee · small edit to queue.py: nothing outside it uses _send"
#: The line enola puts first after a commit since its last build (SDK-2155).
STALE = "\u26a0\ufe0f Snapshot may be stale: app (commit moved). Run generate_snapshot.\n\n"
INFO, DEBUG = 'logger.info("sending', 'logger.debug("sending'
#: app/queue.py of the repository enola's answers were recorded over.
QUEUE = '''"""A small upload queue."""

from app.log import get_logger

logger = get_logger(__name__)
MAX_BATCH = 50


class UploadQueue:
    """Holds items until they are sent."""

    def __init__(self):
        self.items = []

    def add(self, item):
        self.items.append(item)

    def drain(self):
        sent = send_batch(self.items)
        self.items = []
        return sent


def send_batch(items):
    """Send the items in batches of MAX_BATCH and return how many were sent."""
    if not items:
        return 0
    sent = 0
    for start in range(0, len(items), MAX_BATCH):
        sent += _send(items[start : start + MAX_BATCH])
    return sent


def _send(batch):
    logger.info("sending %d", len(batch))
    return len(batch)


def run():
    return UploadQueue().drain()


def _backoff(attempt):
    return min(2**attempt, 60)
'''


@pytest.fixture(scope="module")
def recorded():
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


@pytest.fixture
def claude(suite):
    if suite.name != "claude-code":
        pytest.skip(f"{suite.name}: the edits area is a Claude Code feature")
    return suite


def _hash(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


class Session:
    """One Claude Code session in an indexed checkout: edits go through the hooks."""

    def __init__(self, suite, run_hook, root, server, recorded):
        self.suite, self.run_hook, self.root, self.server = suite, run_hook, root, server
        self.recorded, self.env, self.calls = recorded, dict(CODING), 0
        self.queue, self.cwd = root / "app" / "queue.py", root

    def serve(self, case: str, side: str = "old", indexed_at=None, **answers) -> None:
        """Give enola's recorded answers for one recorded edit, and for every symbol's
        users; ``indexed_at`` is the build time of the index they come from."""
        served = {
            "impact_analysis:" + key[len("impact:") :]: value
            for key, value in self.recorded.items()
            if key.startswith("impact:")
        }
        served["locate:" + side] = self.recorded[f"locate:{side}:{case}"]
        self.server.set_enola_answers({**served, **answers}, indexed_at=indexed_at)

    def index(self, *paths: Path) -> None:
        """The code index holds these files as they are on disk now."""
        held = {path.relative_to(self.root).as_posix(): _hash(path) for path in paths}
        self.server.set_enola_index(held)

    def _hook(self, event, tool, tool_input, prompt, script="edit-track.py", **more) -> dict:
        payload = {
            "hook_event_name": event,
            "session_id": SESSION,
            "prompt_id": prompt,
            "cwd": str(self.cwd),
            "tool_name": tool,
            "tool_input": tool_input,
            "tool_use_id": f"toolu_{self.calls:04d}",
            **more,
        }
        result = self.run_hook(
            self.suite, script, stdin=payload, env=self.env, service_url=self.server.url
        )
        assert result.returncode == 0, result.stderr
        return json.loads(result.stdout) if result.stdout.strip() else {}

    def try_edit(self, path: Path, old: str, new: str, tool="Edit", prompt=PROMPT, **more):
        """One edit as Claude Code runs it; ``(before, after)``: what the hook before
        the tool answered, and the hook after it when the tool ran (else None)."""
        self.calls += 1
        tool_input = {"file_path": str(path), "old_string": old, "new_string": new}
        if tool == "Write":
            tool_input = {"file_path": str(path), "content": new}
        before = self._hook("PreToolUse", tool, tool_input, prompt, **more)
        if (before.get("hookSpecificOutput") or {}).get("permissionDecision") == "deny":
            return before, None  # Claude Code does not run a refused tool
        text = path.read_text(encoding="utf-8") if path.exists() else ""
        path.parent.mkdir(parents=True, exist_ok=True)
        # As bytes, so "\n" on every system (and ``newline=`` needs Python 3.10).
        path.write_bytes((text.replace(old, new) if old else new).encode("utf-8"))
        return before, self._hook("PostToolUse", tool, tool_input, prompt, **more)

    def edit(self, path: Path, old: str, new: str, tool="Edit", prompt=PROMPT, **more) -> dict:
        """One edit that is expected to go through: the hook before, the change, the hook after."""
        self.calls += 1
        tool_input = {"file_path": str(path), "old_string": old, "new_string": new}
        before = self._hook("PreToolUse", tool, tool_input, prompt, **more)
        assert before == {}, "this edit was expected to go through"
        text = path.read_text(encoding="utf-8") if path.exists() else ""
        path.parent.mkdir(parents=True, exist_ok=True)
        # As bytes, so "\n" on every system: the diffs the tests expect have no "\r".
        path.write_bytes((text.replace(old, new) if old else new).encode("utf-8"))
        return self._hook("PostToolUse", tool, tool_input, prompt, **more)

    def bash(self, command: str, change=None, indexed=(), **more) -> dict:
        """A Bash command as Claude Code runs it, between the two hooks that are there
        for every command. ``change`` is what the command does to the checkout;
        ``indexed`` are files the code index holds as the command leaves them."""
        self.calls += 1
        # The command's own id: an edit made while it runs has another.
        more = {"tool_use_id": f"toolu_{self.calls:04d}", **more}
        tool_input = {"command": command}
        before = self._hook("PreToolUse", "Bash", tool_input, PROMPT, "read-gate.py", **more)
        assert "permissionDecision" not in json.dumps(before)
        if change:
            change()
        if indexed:
            self.index(*indexed)
        response = {"stdout": "", "stderr": "", "interrupted": False}
        return self._hook(
            "PostToolUse",
            "Bash",
            tool_input,
            PROMPT,
            "context-record.py",
            tool_response=response,
            **more,
        )

    def replace(self, path: Path, old: str, new: str) -> None:
        text = path.read_text(encoding="utf-8").replace(old, new)
        path.write_bytes(text.encode("utf-8"))

    def edits(self, home, prompt=PROMPT) -> list:
        path = state_dir(self.suite, home) / "sessions" / SESSION / "edits.json"
        if not path.exists():
            return []
        return json.loads(path.read_text(encoding="utf-8"))["turns"][prompt]["edits"]

    def asked(self) -> list:
        calls = [call["json"] for call in self.server.calls if call["path"] == CALL]
        return [(call["tool"], call["arguments"].get("target", "")) for call in calls]


@pytest.fixture
def session(claude, isolated_modules, run_hook, repo, mock_server, recorded):
    root = repo.resolve()
    (root / "app").mkdir()
    (root / "app" / "queue.py").write_bytes(QUEUE.encode("utf-8"))
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "queue")
    graph = isolated_modules(claude, "_code_graph")
    graph.save_repo_state(
        {
            "repo_root": str(root),
            "spec": str(root),
            "spec_kind": "path",
            "server": graph.server_identity(mock_server.url),
        }
    )
    hooks = Session(claude, run_hook, root, mock_server, recorded)
    hooks.index(hooks.queue)
    return hooks


def _classified(suite, home) -> list:
    return [detail for event, detail in hook_events(suite, home) if event == "classified"]


def test_an_edit_nothing_outside_its_file_uses_shows_the_small_edit_line_once(
    session, claude, temp_home, recorded
):
    session.serve("one_symbol")
    assert session.edit(session.queue, INFO, DEBUG) == {"systemMessage": SMALL}
    [edit] = session.edits(temp_home)
    assert (edit["verdict"], edit["users"], edit["reason"]) == ("trivial", [], "")
    assert (edit["path"], edit["tool"], edit["lines"]) == (str(session.queue), "Edit", 2)
    assert edit["after_hash"] == _hash(session.queue) != edit["before_hash"]
    # enola was asked about the real change, on the side its index holds, and then
    # for a new index, so that later questions see the edit.
    locate = next(c["json"] for c in session.server.calls if c["json"].get("tool") == "locate")
    assert locate["arguments"] == {"diff": recorded["diff:one_symbol"], "side": "old"}
    assert session.asked() == [("locate", ""), ("impact_analysis", "app/queue._send")]
    assert session.server.calls[-1]["path"] == REFRESH
    [logged] = _classified(claude, temp_home)
    assert (logged["path"], logged["verdict"], logged["symbols"]) == ("app/queue.py", "trivial", 1)
    assert DEBUG not in json.dumps(logged), "the content of an edit is never logged"
    # A second small edit to the file in the turn is recorded, and shows no second line.
    session.index(session.queue)
    assert session.edit(session.queue, DEBUG, INFO) == {}
    assert [each["verdict"] for each in session.edits(temp_home)] == ["trivial", "trivial"]
    # The next turn shows it again.
    session.index(session.queue)
    assert session.edit(session.queue, INFO, DEBUG, prompt="prompt-0002") == {
        "systemMessage": SMALL
    }


def test_an_answer_enola_could_not_be_read_for_is_logged_by_its_first_line(
    session, claude, temp_home
):
    # enola's stale line is matched by its words (SDK-2155). Under a notice worded
    # otherwise the answer is unreadable, and the log says what stood in the way: the
    # notice's first line, masked and then cut, so a secret across the cut stays hidden.
    notice = "ℹ️ A new notice from enola, about " + "sk-ant-api03-" + "a" * 60
    located = session.recorded["locate:old:one_symbol"]["text"]
    session.serve(
        "one_symbol", **{"locate:old": {"is_error": False, "text": notice + "\n\n" + located}}
    )
    session.edit(session.queue, INFO, DEBUG)
    [edit] = session.edits(temp_home)
    assert (edit["verdict"], edit["reason"]) == ("unknown", "enola_unparseable")
    [logged] = _classified(claude, temp_home)
    start = logged["answer_start"]
    assert start.startswith("ℹ️ A new notice from enola, about ") and len(start) <= 80
    assert "sk-ant" not in start and "aaaaaaaaaaaaaaaa" not in start, start
    assert DEBUG not in json.dumps(logged), "the content of an edit is never logged"


def test_with_the_stop_off_an_edit_to_code_other_files_use_is_only_recorded(
    session, claude, temp_home
):
    session.serve("two_symbols")
    session.env["COGNEE_CODING_EDIT_STOP"] = "false"
    output = session.edit(session.queue, "    if not items:\n", "    if items is None:\n")
    assert output == {}, "nothing is shown, and nothing is stopped"
    [edit] = session.edits(temp_home)
    assert edit["verdict"] == "nontrivial"
    assert edit["users"] == ["app/cli.py", "app/worker.py", "tests/test_queue.py"]
    assert _classified(claude, temp_home)[0]["users"] == 3


def test_a_subagents_edit_counts_and_a_reviewers_write_does_not(session, temp_home):
    session.serve("one_symbol")
    general = {"agent_id": AGENT, "agent_type": "general-purpose"}
    session.edit(session.queue, INFO, DEBUG, **general)
    reviewer = {
        "agent_id": "ab11111111111111a",
        "agent_type": "cognee-memory:cognee-review-behaviour",
    }
    session.edit(session.queue, DEBUG, INFO, **reviewer)
    # A check script is not an edit of the turn, whoever writes it.
    session.edit(session.root / ".cognee" / "adhoc" / "check.py", "", "print(1)\n", tool="Write")
    [edit] = session.edits(temp_home)
    assert (edit["agent_id"], edit["verdict"]) == (AGENT, "trivial")


def test_a_file_that_is_not_code_is_trivial_and_enola_is_not_asked(session, claude, temp_home):
    session.server.set_enola_answers({})
    assert session.edit(session.root / "README.md", "hello", "hello there") == {}
    [edit] = session.edits(temp_home)
    assert (edit["verdict"], edit["reason"]) == ("trivial", "not_code")
    assert session.server.calls == []


def test_code_in_a_language_enola_does_not_read_is_unknown_and_not_asked_about(
    session, claude, temp_home
):
    session.server.set_enola_answers({})
    script = session.root / "deploy.sh"
    assert session.edit(script, "", "deploy() {\n  echo ok\n}\n", tool="Write") == {}
    [edit] = session.edits(temp_home)
    # Not trivial: nobody checked whether something uses it.
    assert (edit["verdict"], edit["reason"]) == ("unknown", "not_indexed")
    assert session.server.calls == []
    edits = importlib.import_module("_edits")
    assert not edits.ENOLA_READ_EXTENSIONS & edits.ENOLA_UNREAD_EXTENSIONS
    assert {".py", ".ts", ".tsx", ".go", ".rs", ".java", ".vue"} <= edits.ENOLA_READ_EXTENSIONS
    assert not {".md", ".json", ".yaml", ".toml"} & (
        edits.ENOLA_READ_EXTENSIONS | edits.ENOLA_UNREAD_EXTENSIONS
    )


def test_an_edit_the_index_is_behind_for_is_unknown_until_the_index_has_it(
    session, claude, temp_home, monkeypatch
):
    session.serve("one_symbol")
    session.edit(session.queue, INFO, DEBUG)
    # A second edit a moment later: the index still holds the file from before the
    # first one, so the lines of this change cannot be placed. Unknown, never a guess.
    asked = len(session.asked())
    assert session.edit(session.queue, "return len(batch)", "return len(batch) or 0") == {}
    second = session.edits(temp_home)[1]
    assert (second["verdict"], second["reason"]) == ("unknown", "index_behind")
    assert len(session.asked()) == asked, "enola is not asked about lines it would misplace"
    assert REFRESH in [call["path"] for call in session.server.calls[-2:]]
    # At the end of the turn the index has caught up, and the review settles it
    # from the file's whole diff, on the new side.
    session.index(session.queue)
    session.serve("one_symbol", side="new")
    edits = importlib.import_module("_edits")
    monkeypatch.setenv("COGNEE_BASE_URL", session.server.url)
    monkeypatch.setenv("COGNEE_HOOK_SERVER_WAIT", "20")
    edits.classify_from_diff(SESSION, PROMPT, str(session.root), [str(session.queue)])
    assert [each["verdict"] for each in session.edits(temp_home)] == ["trivial", "trivial"]
    locate = [c["json"] for c in session.server.calls if c["json"].get("tool") == "locate"][-1]
    assert locate["arguments"]["side"] == "new"
    assert locate["arguments"]["diff"].startswith("diff --git a/app/queue.py b/app/queue.py")
    assert _classified(claude, temp_home)[-1]["tool"] == "diff"


STATUS = "/api/v1/enola/refresh/status"


def _index_waits(suite, home) -> list:
    return [detail for event, detail in hook_events(suite, home) if event == "index_waited"]


def _build_under_way(session, held: str, ends_after=None) -> None:
    """The index holds ``held`` of queue.py, and the build the edit before asked for is
    under way; it ends after ``ends_after`` status requests with the file as it is now."""
    session.server.set_enola_index({"app/queue.py": held}, refreshing=True)
    if ends_after is not None:
        session.server.end_enola_build_after(ends_after, {"app/queue.py": _hash(session.queue)})


def test_an_edit_right_after_the_sessions_own_edit_waits_for_the_build_that_one_asked_for(
    session, claude, temp_home
):
    # Seen in a real session: the edit subagent's second edit to a file, 300 ms after
    # its first, was unknown (index_behind), although other files used the function.
    editor = {"agent_id": AGENT, "agent_type": "cognee-memory:cognee-edit"}
    session.serve("one_symbol")
    before = _hash(session.queue)
    session.try_edit(session.queue, INFO, DEBUG, **editor)
    # The index still holds the file from before the first edit, and builds.
    _build_under_way(session, before, ends_after=2)
    session.try_edit(session.queue, "return len(batch)", "return len(batch) or 0", **editor)
    second = session.edits(temp_home)[1]
    assert (second["verdict"], second["reason"]) == ("trivial", "")
    [waited] = _index_waits(claude, temp_home)
    assert (waited["path"], waited["side"]) == ("app/queue.py", "old")
    # Asked on the old side, of the index that holds the file as this edit found it.
    locate = [c["json"] for c in session.server.calls if c["json"].get("tool") == "locate"][-1]
    assert locate["arguments"]["side"] == "old"


def test_a_second_edit_to_shared_code_is_stopped_once_the_build_has_the_first(session, temp_home):
    session.serve("one_symbol")
    before = _hash(session.queue)
    assert session.try_edit(session.queue, INFO, DEBUG) == ({}, {"systemMessage": SMALL})
    _build_under_way(session, before, ends_after=1)
    session.serve("two_symbols")
    shared = ("    if not items:\n", "    if items is None or not items:\n")
    refused, after = session.try_edit(session.queue, *shared)
    assert "used in 3 other files" in _denied(refused) and after is None


def test_a_build_that_does_not_end_in_time_leaves_the_edit_unknown_and_is_not_waited_for_again(
    session, claude, temp_home
):
    editor = {"agent_id": AGENT, "agent_type": "cognee-memory:cognee-edit"}
    session.serve("one_symbol")
    before = _hash(session.queue)
    session.try_edit(session.queue, INFO, DEBUG, **editor)
    _build_under_way(session, before)
    asked = len(session.asked())
    started = time.monotonic()
    session.try_edit(session.queue, "return len(batch)", "return len(batch) or 0", **editor)
    assert time.monotonic() - started < 10, "the wait is short, whatever the server's limit"
    second = session.edits(temp_home)[1]
    assert (second["verdict"], second["reason"]) == ("unknown", "index_behind")
    assert len(session.asked()) == asked, "never a guess: enola is not asked"
    [waited] = _index_waits(claude, temp_home)
    assert waited["side"] == "" and waited["waited_ms"] >= 1000
    # The builds of this checkout are slower than the wait: the next edit does not pay it.
    statuses = [call["path"] for call in session.server.calls].count(STATUS)
    session.try_edit(session.queue, DEBUG, INFO, **editor)
    # (Its hooks ask what the index holds for the edit, and for the structure comparison.)
    assert [call["path"] for call in session.server.calls].count(STATUS) < statuses + 5
    assert len(_index_waits(claude, temp_home)) == 1


def test_a_file_the_index_has_no_content_of_is_not_waited_for(session, claude, temp_home):
    # A test file, among others: no build adds it, so no wait would change the answer.
    session.server.set_enola_index({}, refreshing=True)
    session.try_edit(session.queue, INFO, DEBUG, agent_id=AGENT, agent_type="general-purpose")
    [edit] = session.edits(temp_home)
    assert (edit["verdict"], edit["reason"]) == ("unknown", "index_behind")
    assert _index_waits(claude, temp_home) == []


def test_a_file_an_edit_creates_is_trivial_and_enola_is_not_asked(session, claude, temp_home):
    # Seen in a real session: each of ten new modules stayed "index_behind" until the
    # end of its turn. No file can use code that was not there before the edit.
    retry = session.root / "app" / "retry.py"
    session.serve("new_file", side="new")
    assert session.edit(retry, "", "def retry():\n    return 1\n", tool="Write") == {}
    [edit] = session.edits(temp_home)
    assert (edit["before_hash"], edit["verdict"], edit["reason"], edit["users"]) == (
        None,
        "trivial",
        "new_file",
        [],
    )
    assert session.asked() == [], "its symbols have no users to ask about"
    # The end of the turn leaves that verdict as it is: it settles unknown edits only.
    session.index(session.queue, retry)
    edits = importlib.import_module("_edits")
    edits.classify_from_diff(SESSION, PROMPT, str(session.root), [str(retry)], seconds=0)
    assert [each["reason"] for each in session.edits(temp_home)] == ["new_file"]


def test_a_file_removed_and_written_again_is_not_a_new_one(session, temp_home):
    # The index still holds the removed file: other files may use what it had.
    session.server.set_enola_answers({})
    session.queue.unlink()
    session.edit(session.queue, "", "def send_batch(items):\n    return 0\n", tool="Write")
    [edit] = session.edits(temp_home)
    assert (edit["before_hash"], edit["verdict"], edit["reason"]) == (
        None,
        "unknown",
        "index_behind",
    )


def test_a_server_that_cannot_say_what_it_holds_gives_a_new_file_no_verdict(session, temp_home):
    session.server.set_enola_index({}, last_error="load failed")
    session.edit(session.root / "app" / "retry.py", "", "def retry():\n    return 1\n", "Write")
    [edit] = session.edits(temp_home)
    assert (edit["verdict"], edit["reason"]) == ("unknown", "enola_unavailable")


def test_a_server_that_cannot_answer_leaves_the_edit_unknown_with_the_reason(
    session, claude, temp_home
):
    session.server.set_enola_index(None)  # a server from before the route
    assert session.edit(session.queue, INFO, DEBUG) == {}
    [edit] = session.edits(temp_home)
    assert (edit["verdict"], edit["reason"]) == ("unknown", "enola_unavailable")
    assert _classified(claude, temp_home)[0]["reason"] == "enola_unavailable"


@pytest.mark.parametrize(
    "env", [{"COGNEE_CODING_MEMORY": "false"}, {"COGNEE_CODING_EDITS": "false"}]
)
def test_the_area_is_off_without_coding_memory_or_with_its_switch(session, claude, temp_home, env):
    session.env.update(env)
    session.serve("one_symbol")
    assert session.edit(session.queue, INFO, DEBUG) == {}
    assert session.edits(temp_home) == [] and session.server.calls == []
    assert _classified(claude, temp_home) == []


def test_an_edit_outside_an_indexed_checkout_is_not_recorded(session, claude, temp_home, tmp_path):
    session.serve("one_symbol")
    session.cwd = tmp_path  # a folder the server has no index of
    other = tmp_path / "elsewhere.py"
    other.write_text("x = 1\n", encoding="utf-8")
    assert session.edit(other, "x = 1", "x = 2") == {}
    # And a file outside the checkout, edited from inside it.
    session.cwd = session.root
    assert session.edit(other, "x = 2", "x = 3") == {}
    assert session.edits(temp_home) == [] and session.server.calls == []


def test_the_hook_does_nothing_inside_the_servers_own_claude_process(session, temp_home):
    # As read-gate.py: a hook that asked the server there would wait on itself.
    session.serve("one_symbol")
    session.env["COGNEE_OBSERVER_CHILD"] = "1"
    assert session.edit(session.queue, INFO, DEBUG) == {}
    assert session.edits(temp_home) == [] and session.server.calls == []
    hook = importlib.import_module("edit-track")
    assert hook.OBSERVER_CHILD_ENV == importlib.import_module("_plugin_common").OBSERVER_CHILD_ENV


@pytest.mark.parametrize("url", ["", "https://tenant.example.com"], ids=["local", "cloud"])
@pytest.mark.parametrize("where", ["environment", "file"])
@pytest.mark.parametrize("memory", ["", "true", "1", "ON", " yes ", "false", "0", "maybe"])
@pytest.mark.parametrize("area", [None, "", "false", "0", "OFF", " no ", "true", "maybe"])
def test_the_light_check_of_the_area_agrees_with_the_plugins_settings(
    claude, isolated_modules, monkeypatch, temp_home, url, where, memory, area
):
    # The hooks decide before they load the plugin: a session without coding memory
    # pays for the start of the process and the settings file only. The settings count
    # the same in ~/.cognee/.env as in the environment (the README says either).
    settings = {"COGNEE_CODING_MEMORY": memory}
    if area is not None:
        settings["COGNEE_CODING_EDITS"] = area
    if where == "file":
        _write_settings_file(temp_home, settings)
    light = isolated_modules(claude, "_edit_area")  # clears COGNEE_* from the environment
    for name in ("COGNEE_CODING_MEMORY", "COGNEE_CODING_EDITS"):
        # The harness pins coding memory off, and an export wins over the file. This
        # also takes back what the file sets.
        monkeypatch.delenv(name, raising=False)
    if url:
        monkeypatch.setenv("COGNEE_BASE_URL", url)
    if where == "environment":
        for name, value in settings.items():
            monkeypatch.setenv(name, value)
    # Asked first, as in the hooks: the plugin's modules read the file when they load.
    memory_on, area_on = light.is_coding_memory_on(), light.is_area_on()
    assert "_plugin_common" not in sys.modules and "config" not in sys.modules
    # As the hooks that load the plugin see the settings (doctor, session start).
    config = importlib.import_module("config")
    assert memory_on == config.coding_memory_enabled()
    value = memory.strip().lower()
    # Without an on or off value, coding memory is on in local mode only.
    default = not url and value not in ("0", "false", "no", "off")
    assert memory_on == (value in ("1", "true", "yes", "on") or default)
    assert area_on == (config.coding_memory_enabled() and config.coding_area_enabled("edits"))
    assert (light.is_coding_memory_on(), light.is_area_on()) == (memory_on, area_on)


def _write_settings_file(home: Path, settings: dict) -> None:
    folder = home / ".cognee"
    folder.mkdir(parents=True, exist_ok=True)
    lines = ['export {}="{}"'.format(name, value) for name, value in settings.items()]
    (folder / ".env").write_text("\n".join(lines) + "\n", encoding="utf-8")


@pytest.mark.parametrize("exported, in_file", [("false", "true"), ("true", "false")])
def test_an_exported_setting_of_the_area_wins_over_the_settings_file(
    claude, isolated_modules, monkeypatch, temp_home, exported, in_file
):
    _write_settings_file(temp_home, {"COGNEE_CODING_MEMORY": in_file})
    isolated_modules(claude, "_env_file")  # clears COGNEE_* from the environment
    monkeypatch.setenv("COGNEE_CODING_MEMORY", exported)
    light = importlib.import_module("_edit_area")
    assert light.is_area_on() == (exported == "true")
    assert importlib.import_module("config").coding_memory_enabled() == (exported == "true")


def test_coding_memory_set_in_the_settings_file_alone_switches_the_area(session, temp_home):
    # With the setting only in ~/.cognee/.env the lessons and the review ran, and
    # edit-track.py returned at once: no edit was stopped or recorded.
    session.serve("one_symbol")
    session.env["COGNEE_CODING_MEMORY"] = None  # nothing exported
    _write_settings_file(temp_home, {"COGNEE_CODING_MEMORY": "false"})
    assert session.edit(session.queue, INFO, DEBUG) == {}
    assert session.edits(temp_home) == []
    _write_settings_file(temp_home, {"COGNEE_CODING_MEMORY": "true"})
    session.edit(session.queue, DEBUG, INFO)
    [edit] = session.edits(temp_home)
    assert (edit["path"], edit["tool"]) == (str(session.queue), "Edit")
    # The area's own switch counts from the file as well.
    _write_settings_file(
        temp_home, {"COGNEE_CODING_MEMORY": "true", "COGNEE_CODING_EDITS": "false"}
    )
    assert session.edit(session.queue, INFO, DEBUG) == {}
    assert len(session.edits(temp_home)) == 1


def test_the_edit_stop_switched_off_in_the_settings_file_alone_stops_nothing(session, temp_home):
    old, new = "    if not items:\n", "    if items is None:\n"
    session.serve("two_symbols")
    session.env["COGNEE_CODING_MEMORY"] = None  # nothing exported
    _write_settings_file(
        temp_home, {"COGNEE_CODING_MEMORY": "true", "COGNEE_CODING_EDIT_STOP": "false"}
    )
    assert session.edit(session.queue, old, new) == {}, "nothing is shown, and nothing is stopped"
    [edit] = session.edits(temp_home)
    assert edit["verdict"] == "nontrivial"
    assert edit["users"] == ["app/cli.py", "app/worker.py", "tests/test_queue.py"]


# -- Files a Bash command changed --------------------------------------------------------------

SED = "sed -i s/info/debug/ app/queue.py"


def test_a_file_a_command_changed_is_an_edit_of_the_turn(session, claude, temp_home, recorded):
    # Seen in a real session: 83 of 112 edits were made by commands, and 61 of them
    # stayed "index_behind", since only an index that already held the file as the
    # command left it was asked. The index holds the file from before the command, as
    # the last commit has it: the command's change is placed there.
    session.serve("one_symbol")
    output = session.bash(SED, lambda: session.replace(session.queue, INFO, DEBUG))
    assert output == {"systemMessage": SMALL}, "a trivial change asks Claude for nothing"
    [edit] = session.edits(temp_home)
    assert (edit["path"], edit["tool"]) == (str(session.queue), "Bash")
    assert (edit["verdict"], edit["reason"]) == ("trivial", "")
    assert (edit["before_hash"], edit["after_hash"]) == (None, _hash(session.queue))
    locate = next(c["json"] for c in session.server.calls if c["json"].get("tool") == "locate")
    assert locate["arguments"] == {"diff": recorded["diff:one_symbol"], "side": "old"}
    assert session.server.calls[-1]["path"] == REFRESH
    assert _classified(claude, temp_home)[0]["tool"] == "Bash"


def test_a_later_command_is_asked_about_from_the_text_kept_before_it(session, temp_home):
    session.serve("one_symbol")
    session.bash(SED, lambda: session.replace(session.queue, INFO, DEBUG))
    # A second command before any build: the index still holds the file as the last
    # commit has it, not as the first command left it. Its lines cannot be placed.
    asked = len(session.asked())
    assert (
        session.bash("sed -i 2 app/queue.py", lambda: session.replace(session.queue, *OTHER)) == {}
    )
    assert session.edits(temp_home)[-1]["reason"] == "index_behind"
    assert len(session.asked()) == asked, "enola is not asked about lines it would misplace"
    # The index has caught up. The third command changed a file git already listed as
    # changed: the diff is made from its text kept before the command, and holds this
    # command's change only, not all that differs from the last commit.
    session.index(session.queue)
    end = ("    return len(batch)\n", "    return len(batch) or 0\n")
    session.bash("sed -i 3 app/queue.py", lambda: session.replace(session.queue, *end))
    assert [e["verdict"] for e in session.edits(temp_home)] == ["trivial", "unknown", "trivial"]
    locate = [c["json"] for c in session.server.calls if c["json"].get("tool") == "locate"][-1]
    changed = [
        line for line in locate["arguments"]["diff"].splitlines()[2:] if line.startswith(("+", "-"))
    ]
    assert changed == ["-" + end[0].rstrip("\n"), "+" + end[1].rstrip("\n")]
    assert locate["arguments"]["side"] == "old"


@pytest.mark.parametrize(
    "answer_hashes, verdict",
    [
        (HASHES_OF_INDEX, ("trivial", "")),
        ({"app/queue.py": "0" * 64}, ("unknown", "index_behind")),
        (NO_HASHES_FIELD, ("unknown", "index_behind")),
    ],
    ids=["same-content", "other-content", "older-server"],
)
def test_a_commands_change_while_a_new_index_is_built_goes_by_the_content_of_the_answers(
    session, temp_home, answer_hashes, verdict
):
    # While a build runs, enola may already answer from the index that has the change:
    # an answer is taken only when it says that its index holds the text from before.
    session.serve("one_symbol")
    session.server.set_enola_index({"app/queue.py": _hash(session.queue)}, refreshing=True)
    session.server.set_enola_answer_hashes(answer_hashes)
    session.bash(SED, lambda: session.replace(session.queue, INFO, DEBUG))
    [edit] = session.edits(temp_home)
    assert (edit["verdict"], edit["reason"]) == verdict
    calls = [call["json"] for call in session.server.calls if call["path"] == CALL]
    assert calls and all(call["files"] == ["app/queue.py"] for call in calls)


def test_a_command_is_not_asked_about_a_file_whose_text_before_it_is_not_what_the_index_holds(
    session, temp_home
):
    # Changed outside the hooks, by the user's editor: nothing kept that text.
    session.serve("one_symbol")
    session.replace(session.queue, *OTHER)
    session.index(session.queue)
    git(session.root, "stash", "-q")  # as the last commit has it: git lists nothing
    assert session.bash(SED, lambda: session.replace(session.queue, INFO, DEBUG)) == {}
    [edit] = session.edits(temp_home)
    assert (edit["verdict"], edit["reason"]) == ("unknown", "index_behind")
    assert session.asked() == []


def test_a_command_is_classified_when_the_index_already_has_its_change(session, temp_home):
    session.serve("one_symbol", side="new")
    change = lambda: session.replace(session.queue, INFO, DEBUG)  # noqa: E731
    assert session.bash(SED, change, indexed=[session.queue]) == {"systemMessage": SMALL}
    [edit] = session.edits(temp_home)
    assert (edit["verdict"], edit["reason"]) == ("trivial", "")
    locate = next(c["json"] for c in session.server.calls if c["json"].get("tool") == "locate")
    assert locate["arguments"]["side"] == "new"
    assert locate["arguments"]["diff"].startswith("diff --git a/app/queue.py b/app/queue.py")


def test_only_what_the_command_itself_changed_is_recorded(session, temp_home):
    session.server.set_enola_answers({})
    readme, notes = session.root / "README.md", session.root / "notes.txt"
    script, gone = session.root / "run.sh", session.root / "src" / "old.py"
    # Changed before the command, and left alone by it: not this command's edit.
    session.replace(readme, "hello", "hello there")
    (session.root / ".cognee" / "adhoc").mkdir(parents=True)

    def change():
        notes.write_text("a new file\n", encoding="utf-8")
        script.write_text("echo ok\n", encoding="utf-8")
        gone.unlink()
        (session.root / ".cognee" / "adhoc" / "check.py").write_text("print(1)\n")

    assert session.bash("make build", change) == {}
    found = {Path(edit["path"]).name: edit for edit in session.edits(temp_home)}
    assert {name: (e["verdict"], e["reason"]) for name, e in found.items()} == {
        "notes.txt": ("trivial", "not_code"),
        "run.sh": ("unknown", "not_indexed"),
        "old.py": ("unknown", "deleted"),  # who used it cannot be asked any more
    }
    assert found["old.py"]["after_hash"] is None
    # A second command changes the file that was already changed: now it counts.
    session.bash("make docs", lambda: session.replace(readme, "there", "again"))
    assert Path(session.edits(temp_home)[-1]["path"]).name == "README.md"
    # A commit makes every file clean: nothing changed, so nothing is recorded.
    count = len(session.edits(temp_home))
    session.bash("git commit -qam more", lambda: git(session.root, "commit", "-qam", "more"))
    assert len(session.edits(temp_home)) == count


@pytest.mark.skipif(os.name == "nt", reason="Windows gives the creation time instead")
def test_a_module_a_command_moves_is_waited_for_not_taken_for_left_out(
    session, temp_home, monkeypatch
):
    # git mv keeps the module's old modification time, earlier than the last build.
    # That build has not seen the new path: the index is behind on it, and the turn's
    # end waits for it and classifies it, as before (SDK-2155).
    session.server.set_enola_answers({})
    month_ago = time.time() - 30 * 86400
    os.utime(session.queue, (month_ago, month_ago))
    held = {"app/queue.py": _hash(session.queue)}
    session.server.set_enola_index(held, indexed_at=time.time() - 60)
    billing = session.root / "app" / "billing.py"
    move = lambda: git(session.root, "mv", "app/queue.py", "app/billing.py")  # noqa: E731
    session.bash("git mv app/queue.py app/billing.py", move)
    assert billing.stat().st_mtime < time.time() - 86400, "the move kept the old time"
    [moved] = session.edits(temp_home)
    # Its path is new and its code is not: other files may use it.
    assert (Path(moved["path"]).name, moved["reason"]) == ("billing.py", "index_behind")
    # An edit to it right after: the hook before it kept when the file came to be at
    # its path, which is later than the last build. Behind, not left out.
    session.edit(billing, INFO, DEBUG)
    edit = session.edits(temp_home)[-1]
    assert (edit["verdict"], edit["reason"]) == ("unknown", "index_behind")
    # At the end of the turn the same build, with no hash for the new path: still behind.
    edits = importlib.import_module("_edits")
    monkeypatch.setenv("COGNEE_BASE_URL", session.server.url)
    edits.classify_from_diff(SESSION, PROMPT, str(session.root), [str(billing)], seconds=5)
    edit = session.edits(temp_home)[-1]
    assert (edit["verdict"], edit["reason"]) == ("unknown", "index_behind")


@pytest.mark.parametrize("command", ["git mv", "mv"])
def test_a_moved_module_another_file_uses_is_reviewed(session, temp_home, monkeypatch, command):
    session.server.set_enola_answers({})
    billing = session.root / "app" / "billing.py"

    def move():
        if command == "mv":
            session.queue.rename(billing)
        else:
            git(session.root, "mv", "app/queue.py", "app/billing.py")

    session.bash(f"{command} app/queue.py app/billing.py", move)
    # At the end of the turn the index has the module at its new path, with its users.
    session.serve("one_symbol", side="new")
    session.index(billing)
    edits, review = importlib.import_module("_edits"), importlib.import_module("_review")
    monkeypatch.setenv("COGNEE_BASE_URL", session.server.url)
    edits.classify_from_diff(SESSION, PROMPT, str(session.root), [str(billing)], seconds=5)
    found = session.edits(temp_home)
    assert found[-1]["verdict"] == "nontrivial"
    assert review.why_review(found) == ["shared"]


def test_a_file_a_command_creates_is_new_unless_a_code_file_is_gone(session, temp_home):
    session.server.set_enola_answers({})
    (session.root / "NOTES.md").write_text("notes\n", encoding="utf-8")
    git(session.root, "add", "-A")
    git(session.root, "commit", "-q", "-m", "notes")
    # A document that is gone cannot be the new module.
    (session.root / "NOTES.md").unlink()
    one, two = session.root / "app" / "one.py", session.root / "app" / "two.py"
    session.bash("make one", lambda: one.write_bytes(b"ONE = 1\n"))
    assert session.edits(temp_home)[-1]["reason"] == "new_file"
    # A module an earlier command removed can.
    session.queue.unlink()
    session.bash("make two", lambda: two.write_bytes(b"TWO = 2\n"))
    assert session.edits(temp_home)[-1]["reason"] == "index_behind"


def test_a_command_that_only_reads_or_a_reviewers_command_is_not_compared(
    session, claude, temp_home
):
    pending = state_dir(claude, temp_home) / "sessions" / SESSION / "edits-pending"
    change = lambda: session.replace(session.queue, INFO, DEBUG)  # noqa: E731
    # git is not started for a read: nothing is kept before it.
    session.bash("cat app/queue.py", change)
    session.bash("grep -rn send_batch .", change)
    reviewer = {
        "agent_id": "ab11111111111111a",
        "agent_type": "cognee-memory:cognee-review-behaviour",
    }
    session.bash("pytest -q", change, **reviewer)
    assert session.edits(temp_home) == []
    assert not pending.exists() or list(pending.iterdir()) == []
    # With the area off the two hooks do their own work and nothing of this.
    session.env["COGNEE_CODING_EDITS"] = "false"
    session.bash(SED, lambda: session.replace(session.queue, DEBUG, INFO))
    assert session.edits(temp_home) == []


def test_the_indexed_checkout_is_looked_up_once_per_folder_and_remembered(
    session, claude, temp_home, isolated_modules
):
    # Looking it up loads the plugin's largest modules: too much before every command.
    session.server.set_enola_answers({})
    session.bash("make build", lambda: (session.root / "a.txt").write_text("a\n"))
    known = state_dir(claude, temp_home) / "sessions" / SESSION / "edits-checkout.json"
    assert json.loads(known.read_text(encoding="utf-8"))[str(session.root)][0] == str(session.root)
    # The index of the checkout goes away: the session still has the answer for a while.
    graph = isolated_modules(claude, "_code_graph")
    for state in graph.load_repo_states():
        graph.save_repo_state({**state, "spec_kind": "url"})
    session.bash("make more", lambda: (session.root / "b.txt").write_text("b\n"))
    assert [Path(e["path"]).name for e in session.edits(temp_home)] == ["a.txt", "b.txt"]


# -- After the review of the pull request ------------------------------------------------------

STATUS = "/api/v1/enola/refresh/status"


def test_an_unknown_first_edit_does_not_spend_the_files_line(session, temp_home):
    session.serve("one_symbol")
    session.server.set_enola_index({"app/queue.py": "0" * 64})  # behind: unknown, no line
    assert session.edit(session.queue, "return len(batch)", "return len(batch) or 0") == {}
    session.index(session.queue)
    assert session.edit(session.queue, INFO, DEBUG) == {"systemMessage": SMALL}
    assert [each["verdict"] for each in session.edits(temp_home)] == ["unknown", "trivial"]


def test_an_edit_whose_before_was_not_kept_is_recorded_as_unknown(session, claude, temp_home):
    # The hook before the tool failed, or its note was too old: no record would read
    # as "no edit", which says less than unknown.
    session.serve("one_symbol")
    session.replace(session.queue, INFO, DEBUG)
    tool_input = {"file_path": str(session.queue), "old_string": INFO, "new_string": DEBUG}
    assert session._hook("PostToolUse", "Edit", tool_input, PROMPT) == {}
    [edit] = session.edits(temp_home)
    assert (edit["verdict"], edit["reason"], edit["before_hash"]) == ("unknown", "not_kept", None)
    assert session.asked() == []


def test_a_command_that_changes_many_files_asks_the_server_once(session, temp_home, monkeypatch):
    session.server.set_enola_answers({})
    files = [session.root / "app" / f"m{n}.py" for n in range(4)]

    def change():
        for path in files:
            path.write_text("def f():\n    return 1\n", encoding="utf-8")

    session.bash("ruff format .", change)
    paths = [call["path"] for call in session.server.calls]
    assert (paths.count(STATUS), paths.count(REFRESH)) == (1, 1)
    asked = next(call["json"] for call in session.server.calls if call["path"] == STATUS)
    assert asked["files"] == [f"app/m{n}.py" for n in range(4)]
    edits = session.edits(temp_home)
    assert [(Path(e["path"]).name, e["reason"]) for e in edits] == [
        (f"m{n}.py", "new_file") for n in range(4)
    ]


def test_more_code_files_than_are_asked_about_are_recorded_without_a_question(
    session, claude, temp_home
):
    session.server.set_enola_answers({})
    limit = importlib.import_module("_command_edits").MAX_FILES_ASKED

    def change():
        for n in range(limit + 1):
            (session.root / "app" / f"g{n:03d}.py").write_text("x = 1\n", encoding="utf-8")

    session.bash("python codemod.py", change)
    edits = session.edits(temp_home)
    assert len(edits) == limit + 1
    assert {(e["verdict"], e["reason"]) for e in edits} == {("unknown", "too_many_files")}
    assert STATUS not in [call["path"] for call in session.server.calls]


def test_an_edit_made_while_a_command_ran_is_not_the_commands(session, temp_home):
    # A subagent edits with its own hooks while the main conversation's test run goes on.
    session.serve("one_symbol")

    def change():
        session.edit(session.queue, INFO, DEBUG, agent_id=AGENT, agent_type="general-purpose")
        (session.root / "report.txt").write_text("done\n", encoding="utf-8")

    session.bash("pytest -q", change)
    edits = session.edits(temp_home)
    assert [(Path(e["path"]).name, e["tool"], e["agent_id"]) for e in edits] == [
        ("queue.py", "Edit", AGENT),
        ("report.txt", "Bash", ""),
    ]


def test_a_command_that_puts_a_file_back_changed_it(session, temp_home):
    session.server.set_enola_answers({})
    session.replace(session.queue, INFO, DEBUG)  # changed before the command
    restore = lambda: git(session.root, "checkout", "--", "app/queue.py")  # noqa: E731
    session.bash("git checkout -- app/queue.py", restore)
    [edit] = session.edits(temp_home)
    assert (Path(edit["path"]).name, edit["verdict"], edit["reason"]) == (
        "queue.py",
        "unknown",
        "restored",
    )


def test_the_verdicts_at_the_end_of_a_turn_share_one_time_limit(
    session, claude, temp_home, monkeypatch
):
    session.serve("one_symbol", side="new")
    other = session.root / "app" / "other.py"
    other.write_text("def g():\n    return 1\n", encoding="utf-8")
    git(session.root, "add", "-A")
    git(session.root, "commit", "-q", "-m", "other")
    session.server.set_enola_index({"app/queue.py": "0" * 64})
    session.bash(SED, lambda: session.replace(session.queue, INFO, DEBUG))
    session.bash("sed -i s/1/2/ app/other.py", lambda: session.replace(other, "1", "2"))
    edits = importlib.import_module("_edits")
    monkeypatch.setenv("COGNEE_BASE_URL", session.server.url)
    paths = [str(session.queue), str(other)]
    # No time at all: nothing is asked, both stay unknown, and the log says so.
    del session.server.calls[:]
    edits.classify_from_diff(SESSION, PROMPT, str(session.root), paths, seconds=0)
    assert session.server.calls == []
    assert [each["reason"] for each in session.edits(temp_home)] == ["index_behind"] * 2
    stopped = [detail for event, detail in hook_events(claude, temp_home) if event == "stopped"]
    assert [(each["classified"], each["left"]) for each in stopped] == [(0, 2)]
    # With time, as the review calls it: both get a verdict.
    session.index(session.queue, other)
    edits.classify_from_diff(SESSION, PROMPT, str(session.root), paths)
    assert "unknown" not in [each["verdict"] for each in session.edits(temp_home)]


def test_a_file_the_index_leaves_out_is_not_indexed_rather_than_behind(
    session, claude, temp_home, monkeypatch
):
    # enola leaves test files out of its index. Seen with a real server: each such
    # edit stayed "index_behind", and the review waited for a build that never came.
    test_file = session.root / "tests" / "test_queue.py"
    session.serve("one_symbol", side="new")
    session.server.set_enola_index({}, indexed_at=time.time() - 60)
    test_file.parent.mkdir()
    test_file.write_text("def test_send():\n    assert False\n", encoding="utf-8")
    session.edit(test_file, "assert False", "assert True")
    session.edit(session.queue, INFO, DEBUG)
    # At the edit the last build is older than the file: the index may be behind.
    assert [each["reason"] for each in session.edits(temp_home)][0] == "index_behind"
    edits = importlib.import_module("_edits")
    monkeypatch.setenv("COGNEE_BASE_URL", session.server.url)
    monkeypatch.setenv("COGNEE_HOOK_SERVER_WAIT", "20")
    paths = [str(test_file), str(session.queue)]
    # A build that started after the edits, and is over, has no code of the test file.
    # A second later: on Windows st_ctime is the file's creation time, and time.time()
    # ticks every 15.6 ms there, so "now" can equal the moment the file was written.
    later = time.time() + 1
    session.server.set_enola_index({"app/queue.py": _hash(session.queue)}, indexed_at=later)
    edits.classify_from_diff(SESSION, PROMPT, str(session.root), paths)
    found = {Path(e["path"]).name: (e["verdict"], e["reason"]) for e in session.edits(temp_home)}
    assert found == {"test_queue.py": ("unknown", "not_indexed"), "queue.py": ("trivial", "")}
    logged = [(e["path"], e["reason"], e["tool"]) for e in _classified(claude, temp_home)]
    assert ("tests/test_queue.py", "not_indexed", "diff") in logged
    asked = [call["json"] for call in session.server.calls if call["path"] == CALL]
    diffs = [each["arguments"].get("diff", "") for each in asked]
    assert diffs and not [diff for diff in diffs if "test_queue.py" in diff], "never asked about"


def test_a_file_the_caller_knows_is_left_out_is_not_asked_about_while_a_build_runs(
    session, temp_home, monkeypatch
):
    test_file = session.root / "tests" / "test_queue.py"
    session.server.set_enola_index({}, indexed_at=time.time() - 60)
    test_file.parent.mkdir()
    test_file.write_text("def test_send():\n    assert False\n", encoding="utf-8")
    session.edit(test_file, "assert False", "assert True")
    edits = importlib.import_module("_edits")
    monkeypatch.setenv("COGNEE_BASE_URL", session.server.url)
    # A build runs: the index cannot tell a file it leaves out from one it is behind on.
    session.server.set_enola_index({}, refreshing=True, indexed_at=time.time())
    edits.classify_from_diff(SESSION, PROMPT, str(session.root), [str(test_file)], seconds=0)
    assert [e["reason"] for e in session.edits(temp_home)] == ["index_behind"]
    # The caller saw it left out before that build was asked for (relative paths work too).
    known = ["tests/test_queue.py"]
    edits.classify_from_diff(SESSION, PROMPT, str(session.root), known, left_out=known)
    assert [e["reason"] for e in session.edits(temp_home)] == ["not_indexed"]


@pytest.mark.skipif(os.name == "nt", reason="Windows gives the creation time instead")
def test_a_file_the_last_build_saw_and_left_out_is_not_indexed_at_the_edit(
    session, claude, temp_home
):
    # Seen in a real session: every edit to a test file stayed "index_behind" until the
    # end of its turn, with a finished build that had seen the file and taken no code of it.
    test_file = session.root / "tests" / "test_queue.py"
    test_file.parent.mkdir()
    test_file.write_text("def test_send():\n    assert False\n", encoding="utf-8")
    session.server.set_enola_answers({})
    held = {"app/queue.py": _hash(session.queue)}
    session.server.set_enola_index(held, indexed_at=time.time() + 1)
    session.edit(test_file, "assert False", "assert True")
    # A command, too, for a file git already listed as new before it ran.
    session.bash(
        "sed -i s/True/1/ tests/test_queue.py", lambda: session.replace(test_file, "True", "1")
    )
    found = [(e["tool"], e["verdict"], e["reason"]) for e in session.edits(temp_home)]
    assert found == [("Edit", "unknown", "not_indexed"), ("Bash", "unknown", "not_indexed")]
    assert session.asked() == []
    # While a build runs or is asked for, as after every edit to code, the index cannot
    # tell: behind, and the end of the turn settles it.
    session.server.set_enola_index(held, indexed_at=time.time() + 1, refreshing=True)
    session.edit(test_file, "assert 1", "assert 2")
    assert session.edits(temp_home)[-1]["reason"] == "index_behind"


# -- After the second review -------------------------------------------------------------------


@pytest.fixture
def subfolder(session, claude, isolated_modules):
    """The same session with only ``app/`` indexed, not the whole repository."""
    graph = isolated_modules(claude, "_code_graph")
    for state in graph.load_repo_states():
        graph.save_repo_state({**state, "spec_kind": "url"})  # the whole checkout: no more
    scope = session.root / "app"
    graph.save_repo_state(
        {
            "repo_root": str(scope),
            "spec": str(scope),
            "spec_kind": "path",
            "server": graph.server_identity(session.server.url),
        }
    )
    session.cwd = scope
    return session


def test_an_indexed_subfolder_records_its_own_files_under_their_real_paths(
    subfolder, temp_home, recorded
):
    session = subfolder
    session.serve("one_symbol")
    readme, new = session.root / "README.md", session.root / "app" / "new.py"

    def change():
        new.write_text("def f():\n    return 1\n", encoding="utf-8")
        session.replace(readme, "hello", "hello there")  # outside the indexed folder

    session.bash("make build", change)
    [edit] = session.edits(temp_home)
    assert (edit["path"], edit["reason"]) == (str(new), "new_file")
    # enola is asked about the git checkout, with paths from its root: the same index
    # the reads area and cognee-enola ask.
    asked = next(c["json"] for c in session.server.calls if c["path"] == STATUS)
    assert asked == {"checkout": str(session.root), "files": ["app/new.py"]}
    # An edit tool, too: the file under the folder counts, the one outside does not.
    assert session.edit(readme, "there", "again") == {}
    assert session.edit(session.queue, INFO, DEBUG) == {"systemMessage": SMALL}
    assert [Path(e["path"]).name for e in session.edits(temp_home)] == ["new.py", "queue.py"]
    locate = next(c["json"] for c in session.server.calls if c["json"].get("tool") == "locate")
    assert locate["checkout"] == str(session.root)
    assert locate["arguments"]["diff"] == recorded["diff:one_symbol"]


def test_an_edit_whose_text_could_not_be_kept_is_recorded_as_unknown(session, temp_home):
    session.server.set_enola_answers({})
    big = session.root / "app" / "big.py"
    big.write_text("x = 1\n" * 200_000, encoding="utf-8")  # above 1 MB: not kept
    binary = session.root / "app" / "data.py"
    binary.write_bytes(b"\xff\xfe not text")
    assert session.edit(big, "x = 1\n", "x = 2\n") == {}
    binary_input = {"file_path": str(binary)}
    session.calls += 1
    session._hook("PreToolUse", "Write", binary_input, PROMPT)
    binary.write_bytes(b"\xff\xfe other")
    session._hook("PostToolUse", "Write", binary_input, PROMPT)
    found = {Path(e["path"]).name: (e["verdict"], e["reason"]) for e in session.edits(temp_home)}
    assert found == {"big.py": ("unknown", "no_diff"), "data.py": ("unknown", "no_diff")}


def test_an_edit_is_recorded_before_the_new_index_is_asked_for(session, temp_home):
    # The request for a new index is the last thing the hook does: a server that
    # fails it, or takes all the time the hook has left, does not cost the record.
    session.serve("one_symbol")
    session.server.force_response("POST", REFRESH, 500, {"detail": "boom"})
    assert session.edit(session.queue, INFO, DEBUG) == {"systemMessage": SMALL}
    assert [each["verdict"] for each in session.edits(temp_home)] == ["trivial"]
    paths = [call["path"] for call in session.server.calls]
    assert paths[-1] == REFRESH and paths.count(REFRESH) == 1


def test_the_second_small_edit_of_a_turn_is_counted_and_not_shown(
    session, claude, run_hook, temp_home
):
    # "small edit" is a routine line: a turn shows the first, and counts the others in
    # its summary. Two edits of one file are one small edit.
    session.serve("one_symbol")
    other = session.root / "app" / "other.py"
    other.write_text("def g():\n    return 2\n", encoding="utf-8")
    assert session.edit(session.queue, INFO, DEBUG) == {"systemMessage": SMALL}
    session.index(session.queue, other)
    assert session.edit(session.queue, DEBUG, INFO) == {}
    session.serve(
        "one_symbol",
        **{"impact_analysis:app/queue._send": session.recorded["impact:app/queue._backoff"]},
    )
    assert session.edit(other, "return 2", "return 3") == {}
    lines = [d for event, d in hook_events(claude, temp_home) if event == "line"]
    assert [(d["kind"], d["decision"]) for d in lines] == [
        ("small_edit", "shown"),
        ("small_edit", "repeated"),
    ]


def test_a_folder_without_an_index_is_asked_about_again_after_seconds(
    claude, isolated_modules, tmp_path
):
    checkout = isolated_modules(claude, "_edit_checkout")
    import time as clock

    path, now = tmp_path / "edits-checkout.json", clock.time()
    remembered = {
        "/indexed": ["/indexed", "/indexed", now - 200],
        "/indexed-long-ago": ["/indexed", "/indexed", now - 400],
        "/none": ["", "", now - 5],
        "/none-a-while-ago": ["", "", now - 11],
    }
    path.write_text(json.dumps(remembered), encoding="utf-8")
    read = checkout._read_remembered_checkout
    assert read(path, "/indexed") == (True, checkout.TrackedCheckout("/indexed", "/indexed"))
    assert read(path, "/indexed-long-ago") == (False, None)
    # "Not indexed" is believed for seconds only: a folder indexed during a session
    # has its edits recorded at once.
    assert read(path, "/none") == (True, None)
    assert read(path, "/none-a-while-ago") == (False, None)
    assert read(path, "/never-asked") == (False, None)
    assert checkout.is_under("/work/app", "/work/app/a.py")
    assert not checkout.is_under("/work/app", "/work/app-old/a.py")


def test_git_is_asked_without_optional_locks_and_only_below_the_folder(
    claude, isolated_modules, monkeypatch, tmp_path
):
    # It runs around every command: it must not hold the lock of git's index while
    # the command's own `git add` or `git commit` wants it.
    commands = isolated_modules(claude, "_command_edits")
    index_age, asked = importlib.import_module("_index_age"), []

    def run_git(folder, seconds, *args):
        asked.append((folder, args))
        return " M app/a.py\0R  app/new.py\0app/old.py\0?? app/.cognee/adhoc/x.py\0"

    monkeypatch.setattr(index_age, "run_git_or_raise", run_git)
    root = str(tmp_path)
    tracked = importlib.import_module("_edit_checkout").TrackedCheckout(root + "/app", root)
    files = commands._list_changed_files_with_stamps(tracked)
    [(folder, args)] = asked
    assert folder == root and args[:2] == ("--no-optional-locks", "status")
    assert args[-2:] == ("--", "app")
    # A rename lists its new path; the check-script folder is never a change.
    # In the form of this system, as an edit tool names a path: "\" on Windows.
    assert sorted(files) == [os.path.join(root, "app", "a.py"), os.path.join(root, "app", "new.py")]


# -- The lines a change added and removed, for the review of a large change (SDK-2161) ---------

SCRIPT = "deploy() {\n  echo ok\n}\n"
#: 120 lines, put in place of SCRIPT's middle line: 121 lines added and removed.
STEPS = "".join(f"  echo step {n}\n" for n in range(120))


def _why_review(edits: list) -> list:
    return importlib.import_module("_review").why_review(edits)


def test_an_edit_to_code_enola_does_not_read_counts_its_lines(session, temp_home):
    # No diff is made for enola here: the lines come from the text kept before the edit,
    # and a change of more than 100 is reviewed although nobody can say who uses it.
    session.server.set_enola_answers({})
    script = session.root / "deploy.sh"
    script.write_bytes(SCRIPT.encode("utf-8"))
    session.edit(script, "  echo ok\n", STEPS)
    [edit] = session.edits(temp_home)
    assert (edit["reason"], edit["lines"], edit["lines_from"]) == ("not_indexed", 121, "edit")
    assert _why_review(session.edits(temp_home)) == ["large"]


def test_the_lines_of_a_file_an_edit_creates_never_make_the_change_large(session, temp_home):
    session.server.set_enola_answers({})
    session.edit(session.root / "deploy.sh", "", STEPS, tool="Write")
    [edit] = session.edits(temp_home)
    assert (edit["lines"], edit["lines_from"]) == (120, "new_file")
    assert _why_review(session.edits(temp_home)) == []


def test_a_command_counts_only_the_change_it_made(session, temp_home):
    session.server.set_enola_answers({})
    script, setup = session.root / "deploy.sh", session.root / "setup.sh"
    script.write_bytes(SCRIPT.encode("utf-8"))
    git(session.root, "add", "deploy.sh")
    git(session.root, "commit", "-qm", "deploy")
    session.edit(script, "  echo ok\n", STEPS)
    assert _why_review(session.edits(temp_home)) == ["large"]

    def change():
        session.replace(script, "step 0\n", "first\n")
        setup.write_bytes(STEPS.encode("utf-8"))

    # deploy.sh was changed already: its text from before the command gives the
    # command's own change, 2 lines, added to the edit's 121. setup.sh is new.
    session.bash("sed -i s/step 0/first/ deploy.sh && ./make-setup", change)
    found = {Path(e["path"]).name: e for e in session.edits(temp_home) if e["tool"] == "Bash"}
    assert {name: (e["lines"], e["lines_from"]) for name, e in found.items()} == {
        "deploy.sh": (2, "command"),
        "setup.sh": (0, "new_file"),
    }
    assert _why_review(session.edits(temp_home)) == ["large"]
    # Put back as the last commit has it: nothing left of the large change.
    restore = lambda: git(session.root, "checkout", "--", "deploy.sh")  # noqa: E731
    session.bash("git checkout -- deploy.sh", restore)
    assert (session.edits(temp_home)[-1]["lines"], session.edits(temp_home)[-1]["lines_from"]) == (
        0,
        "last_commit",
    )
    assert _why_review(session.edits(temp_home)) == []


def test_a_command_counts_its_change_to_a_file_as_the_last_commit_has_it(session, temp_home):
    session.server.set_enola_answers({})
    script = session.root / "deploy.sh"
    script.write_bytes(SCRIPT.encode("utf-8"))
    git(session.root, "add", "deploy.sh")
    git(session.root, "commit", "-qm", "deploy")
    session.bash("./make-steps", lambda: session.replace(script, "  echo ok\n", STEPS))
    [edit] = session.edits(temp_home)
    assert (edit["lines"], edit["lines_from"]) == (121, "command")
    assert _why_review(session.edits(temp_home)) == ["large"]


def test_a_command_in_a_later_turn_does_not_count_the_change_reviewed_before(session, temp_home):
    # Review of PR #760: the file against the last commit held the earlier turn's 121
    # lines, so every later turn in which a command touched the file was large again.
    session.server.set_enola_answers({})
    script, later = session.root / "deploy.sh", "prompt-0002"
    script.write_bytes(SCRIPT.encode("utf-8"))
    git(session.root, "add", "deploy.sh")
    git(session.root, "commit", "-qm", "deploy")
    session.edit(script, "  echo ok\n", STEPS)
    assert _why_review(session.edits(temp_home)) == ["large"]

    session.edit(script, "  echo step 5\n", "  echo five\n", prompt=later)
    sed = lambda: session.replace(script, "step 0\n", "first\n")  # noqa: E731
    session.bash("sed -i s/step 0/first/ deploy.sh", sed, prompt_id=later)
    turn = session.edits(temp_home, prompt=later)
    assert [(e["tool"], e["lines"], e["lines_from"]) for e in turn] == [
        ("Edit", 2, "edit"),
        ("Bash", 2, "command"),
    ]
    assert _why_review(turn) == []


def test_a_command_does_not_count_the_users_own_change(session, temp_home):
    # 121 lines the user changed and did not commit: a one-line sed is not large.
    session.server.set_enola_answers({})
    script = session.root / "deploy.sh"
    script.write_bytes(SCRIPT.encode("utf-8"))
    git(session.root, "add", "deploy.sh")
    git(session.root, "commit", "-qm", "deploy")
    session.replace(script, "  echo ok\n", STEPS)
    session.bash(
        "sed -i s/step 0/first/ deploy.sh", lambda: session.replace(script, "step 0\n", "first\n")
    )
    [edit] = session.edits(temp_home)
    assert (edit["lines"], edit["lines_from"]) == (2, "command")
    assert _why_review(session.edits(temp_home)) == []


def test_a_file_a_command_creates_and_stages_is_new(session, temp_home):
    session.server.set_enola_answers({})
    setup = session.root / "setup.sh"

    def create():
        setup.write_bytes(STEPS.encode("utf-8"))
        git(session.root, "add", "setup.sh")

    session.bash("./make-setup && git add setup.sh", create)
    sed = lambda: session.replace(setup, "step 0\n", "first\n")  # noqa: E731
    session.bash("sed -i s/step 0/first/ setup.sh", sed)
    assert [(e["lines"], e["lines_from"]) for e in session.edits(temp_home)] == [
        (0, "new_file"),
        (2, "command"),
    ]
    assert _why_review(session.edits(temp_home)) == []


def test_the_edits_to_a_file_created_in_the_turn_never_make_the_change_large(session, temp_home):
    # Review of PR #760: only the Write that created the file was left out, so a file
    # written in one Write was not large and the same file built by Edits was.
    session.server.set_enola_answers({})
    script = session.root / "deploy.sh"
    session.edit(script, "", SCRIPT, tool="Write")
    for part in range(3):
        steps = "".join(f"  echo step {part} {n}\n" for n in range(40))
        session.edit(script, "  echo ok\n", steps + "  echo ok\n")
    counted = [(e["lines"], e["lines_from"]) for e in session.edits(temp_home)]
    assert counted == [(3, "new_file"), (40, "edit"), (40, "edit"), (40, "edit")]
    assert _why_review(session.edits(temp_home)) == []


def test_a_command_that_changes_a_file_and_commits_it_counts_its_change(session, temp_home):
    # Review of PR #760: a file a command changed and committed, as `ruff format . &&
    # git commit -am ...` does, was taken for one put back as the last commit has it:
    # it counted 0 in the place of the turn's 121 lines, and nothing was reviewed.
    session.server.set_enola_answers({})
    script = session.root / "deploy.sh"
    script.write_bytes(SCRIPT.encode("utf-8"))
    git(session.root, "add", "deploy.sh")
    git(session.root, "commit", "-qm", "deploy")
    session.edit(script, "  echo ok\n", STEPS)

    def change_and_commit():
        session.replace(script, "step 0\n", "first\n")
        git(session.root, "commit", "-qam", "steps")

    session.bash("sed -i s/step 0/first/ deploy.sh && git commit -am steps", change_and_commit)
    [bash] = [e for e in session.edits(temp_home) if e["tool"] == "Bash"]
    assert (bash["lines"], bash["lines_from"]) == (2, "command")
    assert _why_review(session.edits(temp_home)) == ["large"]


def test_a_code_file_a_command_removes_counts_its_lines(session, temp_home):
    # Review of PR #760: what a removed file had counts as removed, so `rm` of a code
    # file of more than 100 lines starts the review of the whole change.
    session.server.set_enola_answers({})
    script = session.root / "deploy.sh"
    script.write_bytes(SCRIPT.replace("  echo ok\n", STEPS).encode("utf-8"))
    git(session.root, "add", "deploy.sh")
    git(session.root, "commit", "-qm", "deploy")
    session.bash("rm deploy.sh", script.unlink)
    [bash] = session.edits(temp_home)
    assert (bash["after_hash"], bash["lines"], bash["lines_from"]) == (None, 122, "command")
    assert _why_review(session.edits(temp_home)) == ["large"]


def test_a_slow_server_leaves_a_command_the_time_to_count_its_lines(
    session, temp_home, monkeypatch
):
    # Review of PR #760: the count shared the server's time, so after a late answer a
    # file changed before the command was not counted, and a large change by a command
    # could pass without the review. Each count is logged, a missing one too.
    session.server.set_enola_answers({})
    script = session.root / "deploy.sh"
    script.write_bytes(SCRIPT.encode("utf-8"))
    git(session.root, "add", "deploy.sh")
    git(session.root, "commit", "-qm", "deploy")
    session.edit(script, "  echo ok\n", STEPS)
    for name, value in {**CODING, "COGNEE_HOOK_SERVER_WAIT": "0.5"}.items():
        monkeypatch.setenv(name, value)
    commands = importlib.import_module("_command_edits")

    def late(root, files, deadline):
        time.sleep(0.6)  # past all the time the server has
        return None

    monkeypatch.setattr(commands, "_ask_what_index_holds", late)
    payload = {
        "session_id": SESSION,
        "prompt_id": PROMPT,
        "cwd": str(session.cwd),
        "tool_name": "Bash",
        "tool_input": {"command": "sed -i s/step 0/first/ deploy.sh"},
        "tool_use_id": "toolu_late",
    }
    commands.save_changed_files_before_command({**payload, "hook_event_name": "PreToolUse"})
    session.replace(script, "step 0\n", "first\n")
    commands.track_command_changes({**payload, "hook_event_name": "PostToolUse"})
    [bash] = [e for e in session.edits(temp_home) if e["tool"] == "Bash"]
    assert (bash["lines"], bash["lines_from"]) == (2, "command")
    logged = [
        (e["tool"], e["lines"], e["lines_from"]) for e in _classified(session.suite, temp_home)
    ]
    assert logged == [("Edit", 121, "edit"), ("Bash", 2, "command")]


def test_a_command_is_not_asked_about_once_the_servers_time_is_over(
    session, temp_home, monkeypatch
):
    # A formatter changes many files at once. A question sent with no time left is a
    # late answer, which stops every question about the checkout for a minute.
    session.serve("one_symbol")
    for name, value in {**CODING, "COGNEE_HOOK_SERVER_WAIT": "0.5"}.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv("COGNEE_BASE_URL", session.server.url)
    commands = importlib.import_module("_command_edits")
    held = {"hashes": {str(session.queue): _hash(session.queue)}, "refreshing": False}

    def late(root, files, deadline):
        time.sleep(0.6)  # past all the time the server has
        return held

    monkeypatch.setattr(commands, "_ask_what_index_holds", late)
    payload = {
        "session_id": SESSION,
        "prompt_id": PROMPT,
        "cwd": str(session.cwd),
        "tool_name": "Bash",
        "tool_input": {"command": SED},
        "tool_use_id": "toolu_late",
    }
    commands.save_changed_files_before_command({**payload, "hook_event_name": "PreToolUse"})
    session.replace(session.queue, INFO, DEBUG)
    tracked = commands.track_command_changes({**payload, "hook_event_name": "PostToolUse"})
    assert tracked == ("", ())
    [edit] = session.edits(temp_home)
    assert (edit["verdict"], edit["reason"]) == ("unknown", "index_behind")
    assert session.asked() == []


def test_the_lines_of_a_large_file_are_counted_in_a_bounded_time(claude, isolated_modules):
    # Review of PR #760: difflib took 8.5 s for 20,000 lines with every other one
    # changed, longer than the hook has. Past 2,000 lines, lines are counted without
    # their order.
    edits = isolated_modules(claude, "_edits")
    before = "".join(f"line {n}\n" for n in range(20000))
    after = "".join(f"line {n}\n" if n % 2 else f"changed {n}\n" for n in range(20000))
    started = time.monotonic()
    assert edits.count_lines_between(before, after) == 20000
    assert time.monotonic() - started < 1
    # Up to the limit a block that moved counts, from the diff; past it, it does not.
    small = [f"line {n}\n" for n in range(100)]
    assert edits.count_lines_between("".join(small), "".join(small[50:] + small[:50])) == 100
    large = [f"line {n}\n" for n in range(3000)]
    assert edits.count_lines_between("".join(large), "".join(large[50:] + large[:50])) == 0


def test_what_the_hooks_keep_before_a_call_that_never_ends_does_not_stay(
    claude, isolated_modules, hook_module
):
    # Review of PR #760: what is kept before a command holds the text of changed code
    # files, and stayed an hour after a refused command, or for good after the last.
    edits = isolated_modules(claude, "_edits")
    command = edits.build_kept_path(SESSION, "bash-toolu_1")
    edit = edits.build_kept_path(SESSION, "toolu_2")
    command.parent.mkdir(parents=True, exist_ok=True)
    twenty_minutes_ago = time.time() - 20 * 60
    for path in (command, edit):
        path.write_bytes("{}".encode("utf-8"))
        os.utime(path, (twenty_minutes_ago, twenty_minutes_ago))
    edits.delete_stale_kept_files(command.parent)
    assert (command.exists(), edit.exists()) == (False, True)
    # The end of the session removes the rest.
    sync = hook_module(claude, "sync-session-to-graph.py")
    sync._remove_kept_edit_files(
        json.dumps({"hook_event_name": "SessionEnd", "session_id": SESSION})
    )
    assert not edit.exists()


def test_the_text_kept_before_a_command_is_bounded(claude, isolated_modules, monkeypatch, tmp_path):
    commands = isolated_modules(claude, "_command_edits")
    old, new, notes = tmp_path / "old.py", tmp_path / "new.py", tmp_path / "notes.md"
    for path in (old, new, notes):
        path.write_bytes(("x = 1\n" * 10).encode("utf-8"))
    files = {
        str(old): [60, 1],
        str(new): [60, 2],
        str(notes): [60, 3],
        str(tmp_path / "gone.py"): None,
    }
    # Code only, the files changed last first, within the limit for all of them.
    monkeypatch.setattr(commands, "_MAX_TEXT_KEPT_BYTES", 100)
    assert commands._keep_texts_of_changed_code(files) == {str(new): "x = 1\n" * 10}
    # A file changed before the command whose text was not kept is not counted.
    changed = commands.ChangedFile(str(old), "hash", False)
    assert commands._count_lines_of_changed_file(changed, None, time.monotonic() + 5) == (
        0,
        "not_counted",
    )
    assert commands._count_lines_of_changed_file(changed, "x = 2\n", time.monotonic() + 5) == (
        11,
        "command",
    )


def test_the_lines_git_counts_are_read_per_file(claude, isolated_modules):
    commands = isolated_modules(claude, "_command_edits")
    listed = "3\t1\tapp/a.py\x00-\t-\tapp/logo.png\x00120\t0\tapp/a b.py\x00"
    assert commands._read_numstat(listed) == {"app/a.py": 4, "app/logo.png": 0, "app/a b.py": 120}


# -- Stopping an edit to shared code (SDK-2026b) -----------------------------------------------

SHARED = ("    if not items:\n", "    if items is None or not items:\n")
STOPPED = (
    "Cognee · send_batch is used in 3 other files: stopped once, to hand the change to a subagent"
)


def _denied(output: dict) -> str:
    specific = output.get("hookSpecificOutput") or {}
    return (
        specific.get("permissionDecisionReason", "")
        if specific.get("permissionDecision") == "deny"
        else ""
    )


def _holds(claude, home) -> list:
    return [
        (e, d.get("outcome", "")) for e, d in hook_events(claude, home) if e in ("held", "released")
    ]


def test_an_edit_to_code_other_files_use_is_stopped_once_and_handed_over(
    session, claude, temp_home
):
    # Without the review of the whole change (SDK-2028): with it on, the check of a
    # change Claude made itself is left to that review (test_edit_check.py).
    session.env["COGNEE_CODING_REVIEW"] = "false"
    session.serve("two_symbols")
    before, after = session.try_edit(session.queue, *SHARED)
    reason = _denied(before)
    assert after is None and SHARED[1] not in session.queue.read_text(), "the edit was not made"
    assert "used in 3 other files: app/cli.py, app/worker.py, tests/test_queue.py" in reason
    # Handing the change over is the way; making it oneself is the exception, said last.
    assert "goes to the `cognee-edit` subagent" in reason
    assert reason.splitlines()[-1].startswith("Make the change yourself only when")
    assert "the same edit sent again goes through" in reason
    assert before["systemMessage"] == STOPPED
    assert session.edits(temp_home) == [], "an edit that did not happen is not an edit of the turn"
    refused = [d for e, d in hook_events(claude, temp_home) if e == "refused"]
    assert [(d["path"], d["users"]) for d in refused] == [("app/queue.py", 3)]
    # The same edit again: Claude makes the change itself. It goes through, and is logged.
    before, after = session.try_edit(session.queue, *SHARED)
    assert before == {}
    [edit] = session.edits(temp_home)
    assert (edit["verdict"], len(edit["users"])) == ("nontrivial", 3)
    assert _holds(claude, temp_home)[:2] == [("held", ""), ("released", "repeated")]
    # Claude made a change to shared code itself: it is asked to have it checked, and
    # told which of the files that use the code nobody has opened. Once per file.
    request = after["hookSpecificOutput"]["additionalContext"]
    assert after["hookSpecificOutput"]["hookEventName"] == "PostToolUse"
    assert (
        "`cognee-check` subagent" in request
        and "the change you just made to app/queue.py" in request
    )
    assert (
        "nobody has opened in this session" not in request
    )  # none of them exists in this checkout
    # Every later edit to that file in the turn goes through, and is not asked about again.
    session.index(session.queue)
    assert session.try_edit(session.queue, INFO, DEBUG) == ({}, {})
    session.index(session.queue)
    assert _denied(session.try_edit(session.queue, DEBUG, INFO, prompt="prompt-0002")[0])


@pytest.mark.parametrize("asked", [False, True])
def test_with_nothing_set_an_edit_to_shared_code_goes_through(session, temp_home, asked):
    # The lessons-only default of local mode never refuses an edit; asking for the edits
    # area alone is enough to have it.
    session.env["COGNEE_CODING_MEMORY"] = ""
    if asked:
        session.env["COGNEE_CODING_EDITS"] = "true"
    session.serve("two_symbols")
    before, _after = session.try_edit(session.queue, *SHARED)
    assert bool(_denied(before)) is asked
    assert (SHARED[1] in session.queue.read_text()) is not asked
    if not asked:
        assert before == {} and session.edits(temp_home) == []


def test_a_change_to_many_symbols_one_of_which_other_files_use_is_stopped_too(session):
    # Twelve symbols: past the earlier limit of eight, such a change was never asked
    # about (SDK-2161). Now it is, and stopped as any change to shared code is.
    names = ["app/queue.send_batch", *(f"app/queue.f{n}" for n in range(11))]
    located = json.loads(session.recorded["locate:old:two_symbols"]["text"])
    symbol = located["diff"]["files"][0]["symbols"][0]
    located["diff"]["files"][0]["symbols"] = [{**symbol, "name": name} for name in names]
    unused = {
        f"impact_analysis:{name}": {
            "is_error": False,
            "text": f"# Impact: {name}\n\nNo dependents found.\n",
        }
        for name in names[1:]
    }
    answers = {"locate:old": {"is_error": False, "text": json.dumps(located)}, **unused}
    session.serve("two_symbols", **answers)

    before, after = session.try_edit(session.queue, *SHARED)

    assert after is None and before["systemMessage"] == STOPPED
    assert "used in 3 other files" in _denied(before)


def test_the_edit_subagents_change_is_the_handover_and_is_never_stopped(session, claude, temp_home):
    session.serve("two_symbols")
    assert _denied(session.try_edit(session.queue, *SHARED)[0])
    agent = {"agent_id": AGENT, "agent_type": "cognee-memory:cognee-edit"}
    assert session.try_edit(session.queue, *SHARED, **agent) == ({}, {})
    [edit] = session.edits(temp_home)
    assert (edit["agent_id"], edit["verdict"]) == (AGENT, "nontrivial")
    assert _holds(claude, temp_home) == [("held", ""), ("released", "handed")]
    # The check subagent tests: a write of its own outside .cognee/adhoc/ is refused.
    checker = {"agent_id": "ab33333333333333c", "agent_type": "cognee-memory:cognee-check"}
    refused = _denied(session.try_edit(session.queue, DEBUG, INFO, **checker)[0])
    assert refused.startswith("Cognee · you check this change, you do not make it")
    script = session.root / ".cognee" / "adhoc" / "probe.py"
    assert session.try_edit(script, "", "print(1)\n", tool="Write", **checker)[0] == {}


def test_the_edit_subagent_in_the_background_edits_for_the_turn_that_started_it(
    session, claude, temp_home
):
    """The hooks of a subagent in the background carry the prompt current when they run.
    In a real session that was the prompt of a task notification, which never had a
    Stop: the edit subagent's edit was recorded there, and no review covered it
    (SDK-2158). Its edits, and the files its commands change, belong to the turn that
    started it, whose stop they settle as handed."""
    session.serve("two_symbols")
    assert _denied(session.try_edit(session.queue, *SHARED)[0])
    agent = {"subagent_type": "cognee-memory:cognee-edit", "prompt": "skip empty batches"}
    launched = {"status": "async_launched", "isAsync": True, "agentId": AGENT}
    session._hook("PostToolUse", "Agent", agent, PROMPT, "edit-handover.py", tool_response=launched)
    editor = {"agent_id": AGENT, "agent_type": "cognee-memory:cognee-edit"}

    assert session.try_edit(session.queue, *SHARED, prompt="prompt-0002", **editor) == ({}, {})
    session.bash(
        SED, lambda: session.replace(session.queue, INFO, DEBUG), prompt_id="prompt-0003", **editor
    )

    record = importlib.import_module("_edit_record")
    assert [(edit["tool"], edit["agent_id"]) for edit in session.edits(temp_home)] == [
        ("Edit", AGENT),
        ("Bash", AGENT),
    ]
    assert record.read_turn_edits(SESSION, "prompt-0002") == {}
    assert record.read_turn_edits(SESSION, "prompt-0003") == {}
    assert _holds(claude, temp_home) == [("held", ""), ("released", "handed")]
    # Another subagent's edits stay under the prompt their hook carries.
    other = {"agent_id": "ab44444444444444d", "agent_type": "general-purpose"}
    session.index(session.queue)
    session.try_edit(session.queue, DEBUG, INFO, prompt="prompt-0004", **other)
    assert [edit["agent_id"] for edit in session.edits(temp_home, "prompt-0004")] == [
        "ab44444444444444d"
    ]


def test_a_small_edit_is_asked_about_once_before_it_and_goes_through(session, temp_home):
    session.serve("one_symbol")
    before, after = session.try_edit(session.queue, INFO, DEBUG)
    assert (before, after) == ({}, {"systemMessage": SMALL})
    # The hook after the edit used the verdict of the hook before it: enola was asked once.
    assert session.asked() == [("locate", ""), ("impact_analysis", "app/queue._send")]
    assert [each["verdict"] for each in session.edits(temp_home)] == ["trivial"]


@pytest.mark.parametrize("case", ["index_behind", "enola_gone", "old_text_not_there", "new_file"])
def test_only_a_verdict_stops_an_edit(session, temp_home, case):
    # Whenever the plugin cannot tell before the edit, the edit goes through as before.
    session.serve("two_symbols")
    path, old, new, tool = session.queue, *SHARED, "Edit"
    if case == "index_behind":
        session.server.set_enola_index({"app/queue.py": "0" * 64})
    elif case == "enola_gone":
        session.server.set_enola_answers(None)
    elif case == "old_text_not_there":
        old = "this text is not in the file"
    else:
        path, old, tool = session.root / "app" / "fresh.py", "", "Write"
    before, _after = session.try_edit(path, old, new, tool=tool)
    assert before == {}


def test_the_text_after_an_edit_is_predicted_only_when_the_tool_would_make_it(
    claude, isolated_modules
):
    predict = isolated_modules(claude, "_edit_stop").predict_text_after_edit
    text = "a = 1\nb = 1\n"
    assert predict("Edit", {"old_string": "a = 1", "new_string": "a = 2"}, text) == "a = 2\nb = 1\n"
    assert predict("Write", {"content": "c = 3\n"}, text) == "c = 3\n"
    both = {"old_string": " = 1", "new_string": " = 0"}
    assert predict("Edit", both, text) is None, "two places and no replace_all: the tool refuses"
    assert predict("Edit", {**both, "replace_all": True}, text) == "a = 0\nb = 0\n"
    edits = [
        {"old_string": "a = 1", "new_string": "a = 2"},
        {"old_string": "b = 1", "new_string": "b = 3"},
    ]
    assert predict("MultiEdit", {"edits": edits}, text) == "a = 2\nb = 3\n"
    for unknown in (
        ("Edit", {"old_string": "z", "new_string": "y"}),
        ("Edit", {"old_string": "", "new_string": "y"}),
        ("MultiEdit", {"edits": []}),
        ("NotebookEdit", {"new_source": "x"}),
        ("Write", {}),
    ):
        assert predict(*unknown, text) is None, unknown


def test_what_python_writes_by_itself_is_not_a_change_of_the_turn(session, temp_home):
    # A test run leaves bytecode for every module it imported. Seen in a real session,
    # in a repository that did not ignore it: seven edits of the turn, all noise.
    session.server.set_enola_answers({})

    def change():
        cache = session.root / "app" / "__pycache__"
        cache.mkdir()
        (cache / "queue.cpython-314.pyc").write_bytes(b"\x00")
        (session.root / "app" / "stray.pyc").write_bytes(b"\x00")
        (session.root / "report.txt").write_text("done\n", encoding="utf-8")

    session.bash("python3 check.py", change)
    assert [Path(e["path"]).name for e in session.edits(temp_home)] == ["report.txt"]


# -- What an edit did to the structure of the code (SDK-2026b) ---------------------------------

CYCLE = "Cognee · the edit to queue.py added a dependency cycle: app → tools → app (sent to Claude)"


def test_enolas_comparison_of_two_indexes_is_read_strictly(claude, isolated_modules, recorded):
    structure = isolated_modules(claude, "_edit_structure")
    assert structure.parse_regressions(recorded["diff_snapshot:none"]["text"]) == []
    [cycle] = structure.parse_regressions(recorded["diff_snapshot:cycle"]["text"])
    assert cycle.title == "Cyclic dependency detected (2 modules)"
    assert cycle.description.startswith("The following modules form a dependency cycle: app -> ")
    for other in ("", "No pinned baseline found.", "# Architecture diff\n\nnothing else"):
        assert structure.parse_regressions(other) is None
    # A count that does not match what follows is not believed.
    short = recorded["diff_snapshot:cycle"]["text"].replace("introduced (1)", "introduced (2)")
    assert structure.parse_regressions(short) is None
    # Two indexes that do not differ in structure: enola leaves the count out.
    assert structure.parse_regressions(recorded["diff_snapshot:unchanged"]["text"]) == []


def test_a_cycle_an_edit_added_is_given_to_claude_once_the_index_has_the_edit(
    session, claude, temp_home, recorded
):
    readme = session.root / "README.md"
    session.serve("one_symbol", diff_snapshot=recorded["diff_snapshot:cycle"])
    assert session.edit(session.queue, INFO, DEBUG) == {"systemMessage": SMALL}
    # The index still holds the file from before the edit: nothing to compare yet.
    assert session.edit(readme, "hello", "hello there") == {}
    assert "diff_snapshot" not in [tool for tool, _target in session.asked()]
    # The index has caught up. The next hook asks what the new index added.
    session.index(session.queue)
    output = session.edit(readme, "there", "again")
    assert output["systemMessage"] == CYCLE
    context = output["hookSpecificOutput"]["additionalContext"]
    assert (
        context.splitlines()[0]
        == "## Cognee · this change added a problem to the structure of the code"
    )
    assert "Cyclic dependency detected (2 modules): The following modules form a" in context
    assert context.splitlines()[-1] == "Fix it, or say in your answer why it stays."
    asked = [c["json"] for c in session.server.calls if c["json"].get("tool") == "diff_snapshot"]
    assert [call["arguments"] for call in asked] == [
        {"baseline": "previous", "output_mode": "compact"}
    ]
    found = [d for event, d in hook_events(claude, temp_home) if event == "finding"]
    assert [(d["files"], d["found"]) for d in found] == [(1, 1)]
    # Said once: the same finding in a later comparison is not reported again.
    session.edit(session.queue, DEBUG, INFO, prompt="prompt-0002")
    session.index(session.queue)
    assert session.edit(readme, "again", "once more", prompt="prompt-0002") == {}


def test_a_cycle_is_found_under_enolas_stale_snapshot_line(session, recorded):
    # Before SDK-2155 the comparison could not be read with that line first, and the
    # structure check said nothing in a checkout with a commit since enola's build.
    cycle = recorded["diff_snapshot:cycle"]
    session.serve("one_symbol", diff_snapshot={**cycle, "text": STALE + cycle["text"]})
    assert session.edit(session.queue, INFO, DEBUG) == {"systemMessage": SMALL}
    session.index(session.queue)
    readme = session.root / "README.md"
    assert session.edit(readme, "hello", "hello there")["systemMessage"] == CYCLE


def test_an_edit_that_adds_nothing_to_the_structure_says_nothing(session, temp_home, recorded):
    session.serve("one_symbol", diff_snapshot=recorded["diff_snapshot:none"])
    session.edit(session.queue, INFO, DEBUG)
    session.index(session.queue)
    # After a command, too: the hook after it compares before it looks at its own changes.
    assert session.bash("make docs", lambda: (session.root / "notes.txt").write_text("x\n")) == {}
    asked = [c["json"]["tool"] for c in session.server.calls if c["path"] == CALL]
    assert asked.count("diff_snapshot") == 1
    # Nothing is waited for any more: the next hook does not ask again.
    session.bash("make more", lambda: (session.root / "more.txt").write_text("x\n"))
    asked = [c["json"]["tool"] for c in session.server.calls if c["path"] == CALL]
    assert asked.count("diff_snapshot") == 1


def test_an_edit_inside_a_function_is_compared_and_is_not_a_failure(
    session, claude, temp_home, recorded
):
    # Seen in a real session: ten ``structure.failed`` that said "no answer in time",
    # each in a hook that ended within a second. enola had answered that the two
    # indexes did not differ, which has no count of regressions.
    session.serve("one_symbol", diff_snapshot=recorded["diff_snapshot:unchanged"])
    session.edit(session.queue, INFO, DEBUG)
    session.index(session.queue)
    assert session.edit(session.root / "README.md", "hello", "hello there") == {}
    asked = [c["json"]["tool"] for c in session.server.calls if c["path"] == CALL]
    assert asked.count("diff_snapshot") == 1
    assert [d for event, d in hook_events(claude, temp_home) if event == "failed"] == []
    structure = importlib.import_module("_edit_structure")
    assert structure.read_waited_files(SESSION) is None


def test_a_finding_that_is_not_the_projects_is_not_given(session, claude, temp_home, recorded):
    # enola indexes a check script as any other file, and does not know that Alembic
    # calls a migration's upgrade and downgrade by name.
    answer = recorded["diff_snapshot:not_the_projects"]
    titles = [line for line in answer["text"].splitlines() if line.startswith("### ")]
    assert [title.rsplit("/", 1)[-1] for title in titles] == [
        "check_retry.build_items",
        "8e3a_add_index.downgrade",
        "8e3a_add_index.upgrade",
        "queue.retry_later",
    ]
    session.serve("one_symbol", diff_snapshot=answer)
    session.edit(session.queue, INFO, DEBUG)
    session.index(session.queue)
    output = session.edit(session.root / "README.md", "hello", "hello there")
    context = output["hookSpecificOutput"]["additionalContext"]
    listed = [line for line in context.splitlines() if line.startswith("- ")]
    assert len(listed) == 1 and listed[0].startswith(
        "- Dead code candidate: function app/queue.retry_later: "
    )
    assert ".cognee/adhoc" not in context and "alembic" not in context
    found = [d for event, d in hook_events(claude, temp_home) if event == "finding"]
    assert [(d["files"], d["found"]) for d in found] == [(1, 1)]


def test_only_an_alembic_migration_step_is_taken_for_called_by_name(claude, isolated_modules):
    structure = isolated_modules(claude, "_edit_structure")
    dead = "Dead code candidate: function "

    def is_of_project(title: str) -> bool:
        return structure._is_of_project(structure.Regression(title, "nothing references it"))

    assert not is_of_project(dead + "cognee/alembic/versions/7d2f4a6c8e1b_add_column.upgrade")
    assert not is_of_project(dead + "versions/7d2f4a6c8e1b_add_column.downgrade")
    # Another function of a migration, another folder, another finding about a migration.
    assert is_of_project(dead + "alembic/versions/7d2f4a6c8e1b_add_column.backfill")
    assert is_of_project(dead + "app/upgrades/schema.upgrade")
    assert is_of_project(dead + "alembic/versions/helpers/rows.upgrade")
    assert is_of_project("Cyclic dependency detected (2 modules)")
    assert not is_of_project(dead + ".cognee/adhoc/check_queue.build_items")
    # The module enola makes of the folder has no slash after it.
    for modules in ("app -> .cognee/adhoc -> app", ".cognee/adhoc -> app -> .cognee/adhoc"):
        cycle = f"2 modules form a dependency cycle: {modules}. Break it."
        in_script = structure.Regression("Cyclic dependency detected (2 modules)", cycle)
        assert not structure._is_of_project(in_script)
    assert is_of_project(dead + ".cognee/adhoc-tools/check_queue.build_items")
    assert is_of_project(dead + "docs/x.cognee/adhoc/check_queue.build_items")


def test_a_command_that_changed_shared_code_is_followed_by_the_request_for_a_check(
    session, temp_home
):
    # It could not be stopped: nothing names a command's files before it runs.
    session.serve("two_symbols", side="new")
    change = lambda: session.replace(session.queue, *SHARED)  # noqa: E731
    output = session.bash("sed -i s/x/y/ app/queue.py", change, indexed=[session.queue])
    request = output["hookSpecificOutput"]["additionalContext"]
    assert "`cognee-check` subagent" in request
    assert "the change your last command made to app/queue.py" in request
    [edit] = session.edits(temp_home)
    assert (edit["tool"], edit["verdict"]) == ("Bash", "nontrivial")
    # Once per file per turn.
    assert session.bash("make docs", lambda: (session.root / "n.txt").write_text("x\n")) == {}


def test_the_request_after_a_command_names_the_symbols_and_the_files_that_use_them(
    session, claude, temp_home, recorded
):
    # Seen in a real session: none of 83 changes made by commands led to a message,
    # one that changed a function other files use among them. The index holds the
    # file as the last commit has it, as it does when a command changes a clean file.
    session.serve("two_symbols")

    def change():
        session.replace(session.queue, *SHARED)
        session.replace(session.queue, INFO, DEBUG)

    output = session.bash("python fix.py", change)
    request = output["hookSpecificOutput"]["additionalContext"].splitlines()
    assert request[:3] == [
        "## Cognee · check this change before you go on",
        "The change for this item touched code other files use: "
        "the change your last command made to app/queue.py",
        "`send_batch` in `app/queue.py` is used in 3 other files: "
        "app/cli.py, app/worker.py, tests/test_queue.py.",
    ]
    assert request[3] == "Start the `cognee-check` subagent with the Agent tool. Give it:"
    locate = next(c["json"] for c in session.server.calls if c["json"].get("tool") == "locate")
    assert locate["arguments"] == {"diff": recorded["diff:two_symbols"], "side": "old"}
    asked = [d for e, d in hook_events(claude, temp_home) if e == "check_asked"]
    assert [(d["after"], d["files"], d["symbols"], d["users"]) for d in asked] == [
        ("command", 1, 1, 3)
    ]
    # A second command changes the same shared function in the same turn: the check
    # of that file was asked for, and is not asked for twice.
    session.index(session.queue)
    again = ("    if items is None or not items:\n", "    if not items:\n")
    output = session.bash("python undo.py", lambda: session.replace(session.queue, *again))
    assert "hookSpecificOutput" not in output
    assert [e["verdict"] for e in session.edits(temp_home)] == ["nontrivial", "nontrivial"]
    assert len([e for e, _d in hook_events(claude, temp_home) if e == "check_asked"]) == 1


def test_a_commands_change_that_gets_its_verdict_at_the_end_of_the_turn_is_not_asked_about_later(
    session, temp_home, monkeypatch
):
    # A build runs, and enola answers from the new index already: the command's change
    # has no verdict, and Claude is asked for no check.
    session.serve("two_symbols", side="new")
    hashes = {"app/queue.py": _hash(session.queue)}
    session.server.set_enola_index(hashes, refreshing=True)
    session.server.set_enola_answer_hashes({"app/queue.py": "0" * 64})
    assert session.bash("python fix.py", lambda: session.replace(session.queue, *SHARED)) == {}
    assert session.edits(temp_home)[0]["reason"] == "index_behind"
    # The end of the turn settles it for the review of the whole change, which holds
    # the turn. A command Claude runs after that did not make this change.
    session.index(session.queue)
    edits = importlib.import_module("_edits")
    monkeypatch.setenv("COGNEE_BASE_URL", session.server.url)
    monkeypatch.setenv("COGNEE_HOOK_SERVER_WAIT", "20")
    edits.classify_from_diff(SESSION, PROMPT, str(session.root), [str(session.queue)])
    assert session.edits(temp_home)[0]["verdict"] == "nontrivial"
    assert session.bash("make docs", lambda: (session.root / "n.txt").write_text("x\n")) == {}


@pytest.mark.parametrize("agent", ["cognee-memory:cognee-edit", "cognee-memory:cognee-check"])
def test_a_command_of_the_edit_or_the_check_subagent_asks_for_no_check(session, temp_home, agent):
    session.serve("two_symbols")
    subagent = {"agent_id": AGENT, "agent_type": agent}
    change = lambda: session.replace(session.queue, *SHARED)  # noqa: E731
    assert session.bash("python fix.py", change, **subagent) == {}
    [edit] = session.edits(temp_home)
    assert (edit["agent_id"], edit["verdict"]) == (AGENT, "nontrivial")
    # Nor does the main conversation's next command: that change was not its own.
    assert session.bash("make docs", lambda: (session.root / "n.txt").write_text("x\n")) == {}


# -- After the review of the second half -------------------------------------------------------


def test_only_the_main_conversation_is_stopped(session, claude, temp_home):
    # A subagent cannot start another one: told to hand the change over, it could not.
    session.serve("two_symbols")
    worker = {"agent_id": AGENT, "agent_type": "general-purpose"}
    before, after = session.try_edit(session.queue, *SHARED, **worker)
    assert (before, after) == ({}, {}), "not stopped, and not asked to start a check either"
    [edit] = session.edits(temp_home)
    assert (edit["agent_id"], edit["verdict"]) == (AGENT, "nontrivial")
    assert _holds(claude, temp_home) == []


def test_a_later_edit_by_claude_does_not_turn_a_handed_change_into_a_repeated_one(
    session, claude, temp_home
):
    session.serve("two_symbols")
    assert _denied(session.try_edit(session.queue, *SHARED)[0])
    editor = {"agent_id": AGENT, "agent_type": "cognee-memory:cognee-edit"}
    session.try_edit(session.queue, *SHARED, **editor)
    # Claude fixes what the check found, in the same file: that is not a repeat, and
    # it is not asked for a second check of "the change you just made".
    session.index(session.queue)
    assert session.try_edit(session.queue, INFO, DEBUG) == ({}, {})
    assert _holds(claude, temp_home) == [("held", ""), ("released", "handed")]
    hold = importlib.import_module("_hold")
    assert list(hold.list_holds_of_turn(SESSION, PROMPT).values()) == ["handed"]


def test_the_check_after_a_repeated_edit_is_asked_for_a_path_written_another_way(
    session, temp_home
):
    # Without the review of the whole change (SDK-2028), which would take the check over.
    session.env["COGNEE_CODING_REVIEW"] = "false"
    # Claude names the file through a folder and back: the stop, the record and the
    # request must all mean the same file.
    session.serve("two_symbols")
    roundabout = session.root / "app" / ".." / "app" / "queue.py"
    assert _denied(session.try_edit(roundabout, *SHARED)[0])
    _before, after = session.try_edit(roundabout, *SHARED)
    assert (
        "the change you just made to app/queue.py"
        in (after["hookSpecificOutput"]["additionalContext"])
    )


def test_the_record_comes_first_and_a_comparison_without_an_answer_is_not_asked_again(
    session, claude, temp_home, recorded
):
    readme = session.root / "README.md"
    session.serve("one_symbol")  # enola has no answer for diff_snapshot
    session.edit(session.queue, INFO, DEBUG)
    session.index(session.queue)
    assert session.edit(readme, "hello", "hello there") == {}
    # The edit was recorded although the comparison gave nothing.
    assert [Path(e["path"]).name for e in session.edits(temp_home)] == ["queue.py", "README.md"]
    tools = [c["json"].get("tool") for c in session.server.calls if c["path"] == CALL]
    assert tools.count("diff_snapshot") == 1
    # With a slow or silent enola, later hooks would each wait for it again: not asked twice.
    session.edit(readme, "there", "again")
    tools = [c["json"].get("tool") for c in session.server.calls if c["path"] == CALL]
    assert tools.count("diff_snapshot") == 1
    failed = [d for event, d in hook_events(claude, temp_home) if event == "failed"]
    assert [d["step"] for d in failed] == ["compare"]
    # The log says what enola answered, not that it was late.
    assert failed[0]["error"].startswith("enola's error: ") and "in time" not in failed[0]["error"]
    assert failed[0]["error"].endswith(": not asked again")


def test_a_comparison_that_could_not_be_read_is_logged_by_what_it_said(
    session, claude, temp_home, recorded
):
    notice = "> A new section of enola's, with " + "sk-ant-api03-" + "a" * 60
    text = "# Architecture diff\n\n_Baseline a → current b._\n\n" + notice + "\n"
    session.serve("one_symbol", diff_snapshot={"is_error": False, "text": text})
    session.edit(session.queue, INFO, DEBUG)
    session.index(session.queue)
    assert session.edit(session.root / "README.md", "hello", "hello there") == {}
    [failed] = [d for event, d in hook_events(claude, temp_home) if event == "failed"]
    assert failed["error"].startswith("answer not read: > A new section of enola's, with ")
    assert "sk-ant" not in failed["error"] and "aaaaaaaaaaaaaaaa" not in failed["error"]


def test_a_file_is_waited_for_a_limited_time_and_among_a_limited_number(
    claude, isolated_modules, temp_home
):
    structure = isolated_modules(claude, "_edit_structure")
    many = {f"/work/app/m{n:03d}.py": "hash" for n in range(structure.MAX_WAITED_FILES + 5)}
    structure.wait_for_index_of_changed_code(SESSION, "/work", many)
    root, waited = structure.read_waited_files(SESSION)
    assert root == "/work" and len(waited) == structure.MAX_WAITED_FILES
    # A file the index never gets to hold is forgotten after a while.
    path = state_dir(claude, temp_home) / "sessions" / SESSION / "structure.json"
    state = json.loads(path.read_text(encoding="utf-8"))
    state["waiting"] = {
        p: [h, at - structure.WAIT_SECONDS - 1] for p, (h, at) in state["waiting"].items()
    }
    path.write_text(json.dumps(state), encoding="utf-8")
    assert structure.read_waited_files(SESSION) is None
    assert structure.read_waited_files("no-such-session") is None


# -- After the second review of the second half ------------------------------------------------

OTHER = ("    sent = 0\n", "    sent = 0  # none yet\n")


def test_a_repeat_is_a_stopped_edit_sent_again_and_another_edit_of_the_message_is_not_one(
    session, claude, temp_home
):
    # Claude sends two edits to the file in one message. The second arrives before
    # Claude has read the refusal of the first: it is not a decision to repeat.
    session.serve("two_symbols")
    assert _denied(session.try_edit(session.queue, *SHARED)[0])
    assert _denied(session.try_edit(session.queue, *OTHER)[0]), "stopped as well"
    assert session.edits(temp_home) == [] and _holds(claude, temp_home) == [("held", "")]
    # An edit of that message that touches nothing shared goes through, and settles nothing.
    session.serve("one_symbol")
    assert session.try_edit(session.queue, INFO, DEBUG)[0] == {}
    assert _holds(claude, temp_home) == [("held", "")]
    # Each stopped edit is counted for the turn's numbers, though the file has one hold.
    record = importlib.import_module("_edit_record")
    assert record.read_turn_edits(SESSION, PROMPT)["stops"] == [str(session.queue)] * 2
    # Claude judges both harmless and sends both again. The first one is a repeat, though
    # it is not the edit stopped last: were only that one remembered, each of the two
    # would be taken for a new edit, and both refused every time. It goes through, and
    # the stop of the file is settled, so the second goes through as well.
    session.index(session.queue)
    session.serve("two_symbols")
    assert session.try_edit(session.queue, *SHARED)[0] == {}
    assert _holds(claude, temp_home)[:2] == [("held", ""), ("released", "repeated")]
    assert session.try_edit(session.queue, *OTHER)[0] == {}
    assert record.read_turn_edits(SESSION, PROMPT)["stops"] == [str(session.queue)] * 2


def test_the_callers_the_stop_knew_are_kept_for_the_check_of_the_change(session, temp_home):
    # The stop names the files that use the code. The edit subagent then makes the
    # change while the index is behind: its edit has no verdict, and names no users.
    session.serve("two_symbols")
    assert _denied(session.try_edit(session.queue, *SHARED)[0])
    record = importlib.import_module("_edit_record")
    users = ["app/cli.py", "app/worker.py", "tests/test_queue.py"]
    assert record.list_users_known_at_stop(SESSION, PROMPT, [str(session.queue)]) == users
    check = importlib.import_module("_edit_check")
    unknown = {"path": str(session.queue), "verdict": "unknown", "users": [], "agent_id": AGENT}
    payload = {"session_id": SESSION, "prompt_id": PROMPT, "cwd": str(session.cwd)}
    asked = {}

    def keep(item, changed, unread, revisions=None):
        asked.update(changed=changed, unread=unread)
        return "request"

    check.build_check_request_text, original = keep, check.build_check_request_text
    try:
        (session.root / "app" / "cli.py").write_text("x = 1\n", encoding="utf-8")
        assert check._build_check_request(payload, SESSION, [unknown], "item") == "request"
    finally:
        check.build_check_request_text = original
    # Of the three, the one that exists in this checkout and that nobody has opened.
    assert asked == {"changed": ["app/queue.py"], "unread": ["app/cli.py"]}


EDITOR = {"agent_id": AGENT, "agent_type": "cognee-memory:cognee-edit"}


def _edit_while_a_new_index_is_built(session, temp_home, answer_hashes) -> dict:
    """The record of an edit made while the index holds the file from before it and a
    build is under way; ``answer_hashes`` is what enola's answers say of their index."""
    session.serve("one_symbol")
    session.server.set_enola_index({"app/queue.py": _hash(session.queue)}, refreshing=True)
    session.server.set_enola_answer_hashes(answer_hashes)
    session.try_edit(session.queue, INFO, DEBUG, **EDITOR)
    [edit] = session.edits(temp_home)
    return edit


def test_an_edit_is_classified_while_a_new_index_is_built_when_the_answers_say_their_content(
    session, temp_home
):
    # The index holds the file from before the edit, and a build is under way. Each
    # answer says which content of the file its index holds (cognee #7314): the
    # content the old side was asked of, so the answers are taken.
    edit = _edit_while_a_new_index_is_built(session, temp_home, HASHES_OF_INDEX)
    assert (edit["verdict"], edit["reason"]) == ("trivial", "")
    calls = [call["json"] for call in session.server.calls if call["path"] == CALL]
    assert [call["tool"] for call in calls] == ["locate", "impact_analysis"]
    assert all(call["files"] == ["app/queue.py"] for call in calls), "every question names it"


def test_an_answer_from_other_content_than_the_side_asked_about_is_not_taken(session, temp_home):
    # enola answered from the new index, which holds the file as it is after the edit,
    # a moment before the status route said so: asked about the old lines, it names
    # other symbols, with no error. The hash that comes with the answer shows it.
    before = _hash(session.queue)
    edit = _edit_while_a_new_index_is_built(session, temp_home, {"app/queue.py": "0" * 64})
    assert (edit["verdict"], edit["reason"]) == ("unknown", "index_behind")
    assert session.asked() == [("locate", "")], "nothing more is asked of that index"
    # The same when no build is under way: the status route alone is not believed.
    session.server.set_enola_index({"app/queue.py": before})
    session.try_edit(session.queue, DEBUG, INFO, **EDITOR)
    assert [each["reason"] for each in session.edits(temp_home)] == ["index_behind"] * 2


def test_an_answer_of_an_index_that_does_not_hold_the_file_is_not_taken(session, temp_home):
    edit = _edit_while_a_new_index_is_built(session, temp_home, {})
    assert (edit["verdict"], edit["reason"]) == ("unknown", "index_behind")


def test_an_answer_the_server_cannot_name_the_index_of_is_not_taken(session, temp_home):
    # ``hashes`` is null: the index changed during the question.
    edit = _edit_while_a_new_index_is_built(session, temp_home, None)
    assert (edit["verdict"], edit["reason"]) == ("unknown", "index_behind")
    assert session.asked() == [("locate", "")]


def test_an_answer_from_other_content_about_who_uses_a_symbol_is_not_taken(session, temp_home):
    # The index changed after ``locate``: the users would be those of another index.
    users = "impact_analysis:app/queue._send"
    other = {**session.recorded["impact:app/queue._send"], "hashes": {"app/queue.py": "0" * 64}}
    session.serve("one_symbol", **{users: other})
    session.server.set_enola_index({"app/queue.py": _hash(session.queue)}, refreshing=True)
    session.try_edit(session.queue, INFO, DEBUG, **EDITOR)
    [edit] = session.edits(temp_home)
    assert session.asked() == [("locate", ""), ("impact_analysis", "app/queue._send")]
    assert (edit["verdict"], edit["reason"]) == ("unknown", "index_behind")


def test_a_server_before_the_hashes_is_not_believed_about_the_old_side_while_it_builds(
    session, temp_home
):
    # A server from before cognee #7314 ignores ``files``: its answers do not say
    # their content, so while a build is under way the old side stays unknown.
    edit = _edit_while_a_new_index_is_built(session, temp_home, NO_HASHES_FIELD)
    assert (edit["verdict"], edit["reason"]) == ("unknown", "index_behind")
    assert session.asked() == [("locate", "")], "only the answer says the server is older"


def test_a_server_before_the_hashes_is_believed_when_no_index_is_built(session, temp_home):
    session.serve("one_symbol")
    session.server.set_enola_answer_hashes(NO_HASHES_FIELD)
    session.try_edit(session.queue, INFO, DEBUG, **EDITOR)
    [edit] = session.edits(temp_home)
    assert (edit["verdict"], edit["reason"]) == ("trivial", "")


def test_an_edit_is_not_classified_from_answers_of_another_index(session, temp_home):
    # The index holds the file from before the edit, and no build is under way. One
    # starts and finishes before enola answers: the side was chosen in one index and
    # the answers come from another, which the time they carry shows (cognee #7141).
    hashes = {"app/queue.py": _hash(session.queue)}
    editor = {"agent_id": AGENT, "agent_type": "cognee-memory:cognee-edit"}
    session.server.set_enola_index(hashes, indexed_at=100.0)
    session.serve("one_symbol", indexed_at=200.0)
    session.try_edit(session.queue, INFO, DEBUG, **editor)
    [edit] = session.edits(temp_home)
    assert (edit["verdict"], edit["reason"]) == ("unknown", "index_behind")
    assert session.asked(), "enola was asked: only its answers' time tells"
    # Answers from the index the server described are believed.
    session.server.set_enola_index({"app/queue.py": _hash(session.queue)}, indexed_at=200.0)
    session.serve("one_symbol", indexed_at=200.0)
    session.try_edit(session.queue, DEBUG, INFO, **editor)
    assert [each["verdict"] for each in session.edits(temp_home)] == ["unknown", "trivial"]


def test_a_verdict_that_could_not_be_made_before_the_edit_is_asked_again_after_it(
    session, temp_home, recorded
):
    # Before the edit enola could not say who uses the symbol. That is not kept: the
    # hook after the edit asks again, of an enola that may have warmed up.
    silent = {"impact_analysis:app/queue._send": {"is_error": True, "text": "?"}}
    session.serve("one_symbol", **silent)
    session.calls += 1
    tool_input = {"file_path": str(session.queue), "old_string": INFO, "new_string": DEBUG}
    assert session._hook("PreToolUse", "Edit", tool_input, PROMPT) == {}
    session.replace(session.queue, INFO, DEBUG)
    session.serve("one_symbol")
    assert session._hook("PostToolUse", "Edit", tool_input, PROMPT) == {"systemMessage": SMALL}
    assert [each["verdict"] for each in session.edits(temp_home)] == ["trivial"]


def test_the_sessions_late_line_is_shown_by_the_hook_before_an_edit(
    session, claude, isolated_modules, mock_server, monkeypatch
):
    # The index holds the file, and then enola answers the first question of the
    # session later than the limit. The one line that says so is not lost because it
    # happened before an edit. (A request with almost no time left is not sent at
    # all, so the limit has room for the first one.)
    import time as clock

    session.serve("one_symbol")
    stop = isolated_modules(claude, "_edit_stop")
    edits = importlib.import_module("_edits")
    common = importlib.import_module("_plugin_common")
    for name, value in {**CODING, "COGNEE_HOOK_SERVER_WAIT": "0.5"}.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv("COGNEE_BASE_URL", mock_server.url)
    send = common._json_http_request

    def answer_questions_late(path, payload=None, **kwargs):
        if not path.endswith("/call"):
            return send(path, payload, **kwargs)
        # Nothing is sent after the wait: the hook has given up by then, and a request
        # that reached the server later would be counted by the test that runs next.
        clock.sleep(1.5)
        return {"available": True, "is_error": False, "text": "late"}

    monkeypatch.setattr(common, "_json_http_request", answer_questions_late)
    payload = {
        "hook_event_name": "PreToolUse",
        "session_id": SESSION,
        "prompt_id": PROMPT,
        "cwd": str(session.cwd),
        "tool_name": "Edit",
        "tool_use_id": "toolu_late",
        "tool_input": {"file_path": str(session.queue), "old_string": INFO, "new_string": DEBUG},
    }
    decision = stop.decide_whether_to_stop_edit(payload, edits.save_file_before_edit(payload))
    assert decision.refusal is None, "the edit is not stopped"
    assert decision.line == (
        "Cognee · the code index did not answer in 0.5 s; this edit was not checked"
    )


def test_a_comparison_is_not_asked_and_not_forgotten_with_too_little_time_left(
    claude, isolated_modules, mock_server, monkeypatch, recorded
):
    import time as clock

    structure = isolated_modules(claude, "_edit_structure")
    monkeypatch.setenv("COGNEE_BASE_URL", mock_server.url)
    mock_server.set_enola_answers({"diff_snapshot": recorded["diff_snapshot:cycle"]})
    mock_server.set_enola_index({"app/queue.py": "hash"})
    payload = {"session_id": SESSION, "prompt_id": PROMPT}
    structure.wait_for_index_of_changed_code(SESSION, "/work", {"/work/app/queue.py": "hash"})
    waited = structure.read_waited_files(SESSION)
    # The hook's own record took its time: the comparison waits for a later hook.
    assert structure.collect_structure_finding(payload, waited, clock.monotonic() + 0.3) is None
    assert mock_server.calls == [] and structure.read_waited_files(SESSION) == waited
    finding = structure.collect_structure_finding(payload, waited, clock.monotonic() + 4)
    assert "added a dependency cycle: app → tools → app" in finding.line
    assert structure.read_waited_files(SESSION) is None


def test_a_cycle_between_modules_with_dotted_names_is_named_whole(claude, isolated_modules):
    structure = isolated_modules(claude, "_edit_structure")
    sentence = (
        "The following modules form a dependency cycle: cognee.api -> cognee.tools -> "
        "cognee.api. This can cause initialization issues."
    )
    regression = structure.Regression("Cyclic dependency detected (2 modules)", sentence)
    assert structure._describe_regression(regression) == (
        "added a dependency cycle: cognee.api → cognee.tools → cognee.api"
    )


def test_the_check_subagent_cannot_leave_its_folder_through_it(session, temp_home):
    session.serve("one_symbol")
    checker = {"agent_id": "ab33333333333333c", "agent_type": "cognee-memory:cognee-check"}
    through = session.root / ".cognee" / "adhoc" / ".." / ".." / "app" / "queue.py"
    assert _denied(session.try_edit(through, INFO, DEBUG, **checker)[0])
    # The names the hook script tells the two subagents by are the ones the code uses.
    stop = importlib.import_module("_edit_stop")
    script = importlib.import_module("edit-handover")
    assert set(script._AGENTS) == {stop.EDIT_AGENT, stop.CHECK_AGENT}


def test_a_subagents_hook_compares_and_the_main_conversation_is_told(
    claude, isolated_modules, mock_server, monkeypatch, recorded
):
    import time as clock

    structure = isolated_modules(claude, "_edit_structure")
    monkeypatch.setenv("COGNEE_BASE_URL", mock_server.url)
    mock_server.set_enola_answers({"diff_snapshot": recorded["diff_snapshot:cycle"]})
    mock_server.set_enola_index({"app/queue.py": "hash"})
    structure.wait_for_index_of_changed_code(SESSION, "/work", {"/work/app/queue.py": "hash"})
    waited = structure.read_waited_files(SESSION)
    payload = {"session_id": SESSION, "prompt_id": PROMPT}
    # The edit subagent's next hook compares: enola compares its newest index with the
    # one before, so the index of this edit must be compared before the next replaces
    # it. The subagent is not told: a finding is given once, and Claude must get it.
    editor = {**payload, "agent_id": AGENT, "agent_type": "cognee-memory:cognee-edit"}
    assert structure.collect_structure_finding(editor, waited, clock.monotonic() + 4) is None
    compared = [c["json"]["tool"] for c in mock_server.calls if c["path"].endswith("/call")]
    assert compared == ["diff_snapshot"] and structure.read_waited_files(SESSION) is None
    # The main conversation's next hook has nothing to compare, and gives what was kept.
    finding = structure.collect_structure_finding(payload, None, clock.monotonic() + 4)
    assert "added a dependency cycle: app → tools → app" in finding.line
    assert "the edit to queue.py" in finding.context
    assert len([c for c in mock_server.calls if c["path"].endswith("/call")]) == 1
    # Given once.
    assert structure.collect_structure_finding(payload, None, clock.monotonic() + 4) is None
