"""cognee-enola: the code index from a command line, for Cognee's subagents (SDK-2026a)."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import time

import pytest
from utils.suites import state_dir

SESSION, PROMPT = "session-cli-1", "prompt-0001"
CALL, REFRESH, STATUS = (
    "/api/v1/enola/call",
    "/api/v1/enola/refresh",
    "/api/v1/enola/refresh/status",
)
TEXT = "# Symbol: send_batch\n\n## app/queue.send_batch\n"
EXPLORE = '{"focus": "send_batch"}'
OLDER = "cognee-enola: the code index may not include this session's latest edits"
#: The warning the plugin's HTTP module writes where it loads no certificates, as on
#: the Windows runner without certifi: not cognee-enola's own output.
NO_CERTS = "[cognee-search] SSL: no system cert bundle loaded"


@pytest.fixture
def claude(suite):
    if suite.name != "claude-code":
        pytest.skip(f"{suite.name}: cognee-enola is a Claude Code feature")
    return suite


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / "proj"
    (root / "app").mkdir(parents=True)
    subprocess.run(["git", "init", "-q"], cwd=root, check=True)
    (root / "app" / "queue.py").write_text("def send_batch(items):\n    return 0\n")
    return root.resolve()


@pytest.fixture
def cli(claude, run_hook, repo, mock_server):
    mock_server.set_enola_answers({"explore:send_batch": {"is_error": False, "text": TEXT}})

    def run(*args, **env):
        result = run_hook(
            claude, "cognee-enola.py", *args, cwd=repo, service_url=mock_server.url, env=env
        )
        lines = result.stderr.splitlines(keepends=True)
        result.stderr = "".join(line for line in lines if not line.startswith(NO_CERTS))
        return result

    return run


def _paths(mock_server) -> list:
    return [call["path"] for call in mock_server.calls]


def test_a_question_is_asked_for_the_checkout_and_its_answer_printed(cli, repo, mock_server):
    result = cli("explore", EXPLORE)
    assert (result.returncode, result.stdout) == (0, TEXT + "\n"), result.stderr
    sent = mock_server.assert_called("POST", CALL)["json"]
    assert sent == {"checkout": str(repo), "tool": "explore", "arguments": {"focus": "send_batch"}}
    # Run by hand, with no session behind it: no wait for an index, no question about one.
    assert _paths(mock_server) == [CALL]


def test_enolas_own_no_and_a_server_that_cannot_be_asked_have_their_exit_codes(cli, mock_server):
    unknown = cli("explore", '{"focus": "nope"}')
    assert unknown.returncode == 1 and "No facts matching" in unknown.stdout
    mock_server.set_enola_answers(None)  # a server from before these routes
    gone = cli("explore", EXPLORE)
    assert gone.returncode == 3 and gone.stdout == ""
    assert gone.stderr.startswith("cognee-enola: the code index cannot be asked: ")
    for wrong in ((), ("--help",), ("explore", "{not json"), ("explore", "[1]"), ("a", "{}", "b")):
        usage = cli(*wrong)
        assert usage.returncode == 2 and "cognee-enola <tool>" in usage.stderr, wrong


def _session_edited(claude, run_hook, repo, home, mock_server, changed="app/queue.py") -> None:
    """A session edited ``changed`` (app/queue.py), and now runs cognee-enola through Bash."""
    record = {"order": [PROMPT], "turns": {PROMPT: {"changed_files": [str(repo / changed)]}}}
    folder = state_dir(claude, home) / "sessions" / SESSION
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "edits.json").write_text(json.dumps(record), encoding="utf-8")
    payload = {
        "hook_event_name": "PreToolUse",
        "session_id": SESSION,
        "prompt_id": PROMPT,
        "cwd": str(repo),
        "tool_name": "Bash",
        "tool_input": {"command": f"cognee-enola explore '{EXPLORE}'"},
        "tool_use_id": "toolu_0001",
    }
    env = {"COGNEE_CODING_MEMORY": "true"}
    before = run_hook(
        claude, "read-gate.py", stdin=payload, env=env, cwd=repo, service_url=mock_server.url
    )
    assert before.returncode == 0, before.stderr


def test_after_an_edit_the_command_waits_for_the_index_and_says_when_it_did_not_come(
    cli, claude, run_hook, repo, temp_home, mock_server
):
    queue = repo / "app" / "queue.py"
    # The index holds the file from before the session's edit, and stays there.
    mock_server.set_enola_index({"app/queue.py": "0" * 64})
    _session_edited(claude, run_hook, repo, temp_home, mock_server)
    started = time.monotonic()
    result = cli("explore", EXPLORE, COGNEE_ENOLA_INDEX_WAIT="0.6")
    assert 0.6 <= time.monotonic() - started < 10
    # The answer on stdout is what enola gave, which may be JSON: the warning is apart.
    assert (result.returncode, result.stdout, result.stderr) == (0, TEXT + "\n", OLDER + "\n")
    asked = _paths(mock_server)
    assert asked.count(REFRESH) >= 1 and asked.count(STATUS) >= 2 and asked[-1] == CALL
    # The index has the file as it is: asked at once, and nothing is added to the answer.
    mock_server.set_enola_index({"app/queue.py": hashlib.sha256(queue.read_bytes()).hexdigest()})
    _session_edited(claude, run_hook, repo, temp_home, mock_server)
    del mock_server.calls[:]
    current = cli("explore", EXPLORE)
    assert current.stdout == TEXT + "\n" and _paths(mock_server) == [STATUS, CALL]


def test_a_server_that_cannot_say_what_its_index_holds_is_not_waited_for(
    cli, claude, run_hook, repo, temp_home, mock_server
):
    # The enola routes without the one that says what the index holds: answer, and say so.
    _session_edited(claude, run_hook, repo, temp_home, mock_server)
    started = time.monotonic()
    result = cli("explore", EXPLORE)
    assert time.monotonic() - started < 10, "not the 20 s the index is waited for"
    assert (result.returncode, result.stdout, result.stderr) == (0, TEXT + "\n", OLDER + "\n")


def test_only_the_files_of_the_turn_that_runs_it_are_waited_for(
    cli, claude, run_hook, repo, temp_home, mock_server
):
    # An earlier turn changed a file the index never caught up with, and a folder
    # beside the checkout whose name starts alike holds another: neither is this turn's.
    mock_server.set_enola_index({})
    _session_edited(claude, run_hook, repo, temp_home, mock_server)
    path = state_dir(claude, temp_home) / "sessions" / SESSION / "edits.json"
    record = json.loads(path.read_text(encoding="utf-8"))
    record["turns"]["prompt-0000"] = record["turns"].pop(PROMPT)
    record["turns"][PROMPT] = {"changed_files": [str(repo) + "-old/app/queue.py"]}
    path.write_text(json.dumps(record), encoding="utf-8")
    del mock_server.calls[:]
    result = cli("explore", EXPLORE)
    assert (result.stdout, result.stderr) == (TEXT + "\n", "")
    assert _paths(mock_server) == [CALL]


def test_a_file_the_index_leaves_out_is_not_waited_for(
    cli, claude, run_hook, repo, temp_home, mock_server
):
    # enola leaves test files out of its index (SDK-2155): the command waited its
    # 20 s for one, then said the index might not have the session's edits.
    test_file = repo / "tests" / "test_queue.py"
    test_file.parent.mkdir()
    test_file.write_text("def test_send():\n    assert True\n", encoding="utf-8")
    then = time.time() - 60
    os.utime(test_file, (then, then))
    # The last build started after that change, is over, and has no code of the file.
    # A second later: on Windows st_ctime is the file's creation time, and time.time()
    # ticks every 15.6 ms there, so "now" can equal the moment the file was written.
    mock_server.set_enola_index({}, indexed_at=time.time() + 1)
    _session_edited(claude, run_hook, repo, temp_home, mock_server, changed="tests/test_queue.py")
    # enola's own line about its snapshot says nothing of this session's edits.
    stale = "\u26a0\ufe0f Snapshot may be stale: proj (commit moved). Run generate_snapshot.\n\n"
    mock_server.set_enola_answers({"explore:send_batch": {"is_error": False, "text": stale + TEXT}})
    del mock_server.calls[:]
    started = time.monotonic()
    result = cli("explore", EXPLORE, COGNEE_ENOLA_INDEX_WAIT="10")
    assert time.monotonic() - started < 5
    assert (result.returncode, result.stdout, result.stderr) == (0, TEXT + "\n", "")
    assert _paths(mock_server) == [STATUS, CALL]
