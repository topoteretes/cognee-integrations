"""The edits of a turn and their verdicts (SDK-2026a), Claude Code only.

Each test drives the real hook script, ``edit-track.py``, before and after an edit as
Claude Code runs it, against a fake server that gives enola's recorded answers.
"""

from __future__ import annotations

import hashlib
import importlib
import json
from pathlib import Path

import pytest
from utils.coding_memory import git
from utils.hooklog import hook_events
from utils.suites import state_dir

SESSION, PROMPT, AGENT = "session-edits-1", "prompt-0001", "ad83236d7eb2244bf"
CODING = {"COGNEE_CODING_MEMORY": "true", "COGNEE_HOOK_SERVER_WAIT": "20"}
CALL, REFRESH = "/api/v1/enola/call", "/api/v1/enola/refresh"
FIXTURE = Path(__file__).resolve().parents[2] / "fixtures" / "enola_edit_answers.json"
SMALL = "Cognee · small edit to queue.py: nothing outside it uses _send"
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

    def serve(self, case: str, side: str = "old", **answers) -> None:
        """Give enola's recorded answers for one recorded edit, and for every symbol's users."""
        served = {
            "impact_analysis:" + key[len("impact:") :]: value
            for key, value in self.recorded.items()
            if key.startswith("impact:")
        }
        served["locate:" + side] = self.recorded[f"locate:{side}:{case}"]
        self.server.set_enola_answers({**served, **answers})

    def index(self, *paths: Path) -> None:
        """The code index holds these files as they are on disk now."""
        held = {path.relative_to(self.root).as_posix(): _hash(path) for path in paths}
        self.server.set_enola_index(held)

    def _hook(self, event: str, tool: str, tool_input: dict, prompt: str, **more) -> dict:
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
            self.suite, "edit-track.py", stdin=payload, env=self.env, service_url=self.server.url
        )
        assert result.returncode == 0, result.stderr
        return json.loads(result.stdout) if result.stdout.strip() else {}

    def edit(self, path: Path, old: str, new: str, tool="Edit", prompt=PROMPT, **more) -> dict:
        """One edit as Claude Code runs it: the hook before, the change, the hook after."""
        self.calls += 1
        tool_input = {"file_path": str(path), "old_string": old, "new_string": new}
        before = self._hook("PreToolUse", tool, tool_input, prompt, **more)
        assert before == {}, "an edit is never refused or changed here"
        text = path.read_text(encoding="utf-8") if path.exists() else ""
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text.replace(old, new) if old else new, encoding="utf-8")
        return self._hook("PostToolUse", tool, tool_input, prompt, **more)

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
    (root / "app" / "queue.py").write_text(QUEUE, encoding="utf-8")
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


def test_an_edit_to_code_other_files_use_is_recorded_with_them_and_goes_ahead(
    session, claude, temp_home
):
    session.serve("two_symbols")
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
    assert not edits.CODE_EXTENSIONS & edits.UNREAD_CODE_EXTENSIONS
    assert {".py", ".ts", ".tsx", ".go", ".rs", ".java", ".vue"} <= edits.CODE_EXTENSIONS
    assert not {".md", ".json", ".yaml", ".toml"} & (
        edits.CODE_EXTENSIONS | edits.UNREAD_CODE_EXTENSIONS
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
    assert session.server.calls[-1]["path"] == REFRESH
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


def test_a_new_file_is_placed_only_once_the_index_has_it(session, temp_home, recorded):
    retry = session.root / "app" / "retry.py"
    content = "".join(line[1:] for line in recorded["diff:new_file"].splitlines(True)[3:])
    session.serve("new_file", side="new")
    session.edit(retry, "", content, tool="Write")
    [edit] = session.edits(temp_home)
    assert (edit["before_hash"], edit["verdict"], edit["reason"]) == (
        None,
        "unknown",
        "index_behind",
    )
    assert session.asked() == []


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


@pytest.mark.parametrize("memory", ["", "true", "1", "ON", " yes ", "false", "0", "maybe"])
@pytest.mark.parametrize("area", [None, "", "false", "0", "OFF", " no ", "true", "maybe"])
def test_the_script_and_the_module_agree_on_when_the_area_is_on(
    claude, isolated_modules, monkeypatch, memory, area
):
    # The script decides from the environment alone, before it loads the plugin:
    # a session without coding memory pays for the start of the process only.
    edits = isolated_modules(claude, "_edits")
    hook = importlib.import_module("edit-track")
    monkeypatch.setenv("COGNEE_CODING_MEMORY", memory)
    monkeypatch.delenv("COGNEE_CODING_EDITS", raising=False)
    if area is not None:
        monkeypatch.setenv("COGNEE_CODING_EDITS", area)
    assert hook.is_area_on() == edits.is_area_on()
    memory_on = memory.strip().lower() in ("true", "1", "on", "yes")
    switched_off = (area or "").strip().lower() in ("false", "0", "off", "no")
    assert hook.is_area_on() == (memory_on and not switched_off)
