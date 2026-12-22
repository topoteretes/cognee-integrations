"""Whether the code index is on, as a lasting state in the status line (SDK-2022)."""

from __future__ import annotations

import json
import subprocess
import time

import pytest
from utils.hooklog import hook_events
from utils.suites import state_dir

LOCAL = "http://localhost:8011"
CLOUD = "https://tenant.cognee.example"
SESSION = "session-index-1"
REFRESH = "/api/v1/enola/refresh"


@pytest.fixture
def claude(suite):
    if suite.name != "claude-code":
        pytest.skip(f"{suite.name}: the code index state is a Claude Code status line feature")
    return suite


@pytest.fixture
def cg(claude, isolated_modules, monkeypatch):
    for name in ("COGNEE_CODE_AUTOINDEX", "COGNEE_CODE_SERVER_SHARES_FILES"):
        monkeypatch.delenv(name, raising=False)
    return isolated_modules(claude, "_code_graph")


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / "proj"
    root.mkdir()

    def git(*args):
        subprocess.run(["git", *args], cwd=root, check=True, capture_output=True)

    git("init", "-q")
    git("config", "user.email", "test@example.com")
    git("config", "user.name", "Test")
    git("config", "commit.gpgsign", "false")
    (root / "app.py").write_text("def start():\n    return 1\n", encoding="utf-8")
    git("add", ".")
    git("commit", "-q", "-m", "init")
    git("remote", "add", "origin", "git@github.com:acme/proj.git")
    return root.resolve()


def _indexed(cg, repo, server=LOCAL, **pending):
    state = {
        "repo_root": str(repo),
        "spec": str(repo),
        "spec_kind": "path",
        "server": cg.server_identity(server),
    }
    if pending:
        state["pending"] = {"dataset_id": "ds-1", **pending}
    cg.save_repo_state(state)


def test_a_checkout_reads_not_indexed_then_building_then_on(cg, repo):
    base = cg.build_code_index_note(str(repo), service_url=LOCAL)
    assert base == {"root": str(repo), "server": LOCAL, "status": "not_indexed"}
    assert cg.read_code_index_status(base) == "not_indexed"

    _indexed(cg, repo, first=True, since=time.time())
    assert cg.read_code_index_status(base) == "indexing"
    _indexed(cg, repo)
    assert cg.read_code_index_status(base) == "on"
    _indexed(cg, repo, first=False, since=time.time())
    assert cg.read_code_index_status(base) == "refreshing"


def test_a_run_nobody_heard_back_from_stops_reading_as_running(cg, repo):
    base = cg.build_code_index_note(str(repo), service_url=LOCAL)
    long_ago = time.time() - 2 * cg._PENDING_SHOWN_SECONDS
    _indexed(cg, repo, first=True, since=long_ago)
    assert cg.read_code_index_status(base) == "not_indexed", "a first run is not claimed as built"
    _indexed(cg, repo, first=False, since=long_ago)
    assert cg.read_code_index_status(base) == "on", "a refresh leaves the earlier graph"


def test_an_index_on_another_server_does_not_count(cg, repo):
    base = cg.build_code_index_note(str(repo), service_url=LOCAL)
    _indexed(cg, repo, server="http://localhost:9999")
    assert cg.read_code_index_status(base) == "not_indexed"


def test_off_when_nothing_indexes_the_checkout_here(cg, repo, monkeypatch):
    monkeypatch.setenv("COGNEE_CODE_AUTOINDEX", "off")
    assert cg.build_code_index_note(str(repo), service_url=LOCAL)["status"] == "off"
    monkeypatch.delenv("COGNEE_CODE_AUTOINDEX")
    # A server that does not read this disk clones the remote; with none, nothing to send.
    assert cg.build_code_index_note(str(repo), service_url=CLOUD)["status"] == "not_indexed"
    subprocess.run(["git", "remote", "remove", "origin"], cwd=repo, check=True)
    assert cg.build_code_index_note(str(repo), service_url=CLOUD)["status"] == "off"


def test_off_for_a_repository_the_user_said_never_to_index(cg, repo):
    # "Not indexed" reads as something left to do. The user already said no, on this
    # kind of server only: a hosted server is another question.
    noted_before = cg.build_code_index_note(str(repo), service_url=LOCAL)
    assert cg.read_code_index_status(noted_before) == "not_indexed"
    cg.record_declined(str(repo), True)
    assert cg.build_code_index_note(str(repo), service_url=LOCAL)["status"] == "off"
    assert cg.build_code_index_note(str(repo), service_url=CLOUD)["status"] == "not_indexed"
    # The answer counts in the session that asked, whose note was written before it.
    assert cg.read_code_index_status(noted_before) == "off"


def test_nothing_outside_a_repository(cg, tmp_path):
    assert cg.build_code_index_note(str(tmp_path), service_url=LOCAL) == {}
    assert cg.read_code_index_status({}) == ""


def test_session_start_notes_the_checkout_and_the_status_line_reads_it(
    claude, cg, repo, hook_module, isolated_modules, monkeypatch, temp_home
):
    start = hook_module(claude, "session-start.py")
    monkeypatch.delenv("COGNEE_BASE_URL", raising=False)
    monkeypatch.delenv("COGNEE_LOCAL_API_URL", raising=False)
    start._record_code_index({"session_id": SESSION, "cwd": str(repo)})
    note = state_dir(claude, temp_home) / "sessions" / SESSION / "code-index.json"
    assert json.loads(note.read_text(encoding="utf-8"))["status"] == "not_indexed"

    sl = isolated_modules(claude, "cognee_statusline_render")
    assert sl._code_index(SESSION) == "not indexed"
    _indexed(cg, repo)
    assert sl._code_index(SESSION) == "code index on"
    assert "code index on" in sl._plain(sl._tetris_line(SESSION))
    assert sl._snapshot(SESSION, enabled=True)["code_index"] == "code index on"
    assert sl._code_index("another-session") == "", "no note, no claim"


def _index_and_watch(cg, repo, monkeypatch, outcome: str) -> tuple:
    """Index against a stand-in server; return what the line read during the wait."""
    base = cg.build_code_index_note(str(repo), service_url=LOCAL)
    seen = []
    monkeypatch.setattr(
        cg, "do_index_repo", lambda *a, **k: {"dataset_id": "ds-9", "status": "submitted"}
    )

    def poll(*args, **kwargs):
        seen.append(cg.read_code_index_status(base))
        return outcome

    monkeypatch.setattr(cg, "poll_code_graph_status", poll)
    cg.index_repo(LOCAL, "key", str(repo), wait_seconds=60)
    return base, seen


def test_the_line_shows_the_run_while_the_index_command_waits(cg, repo, monkeypatch):
    base, seen = _index_and_watch(cg, repo, monkeypatch, "completed")
    assert seen == ["indexing"]
    assert cg.read_code_index_status(base) == "on"


def test_a_run_that_errors_while_waited_on_leaves_what_was_there(cg, repo, monkeypatch):
    base, seen = _index_and_watch(cg, repo, monkeypatch, "errored")
    assert seen == ["indexing"] and cg.read_code_index_status(base) == "not_indexed"

    _indexed(cg, repo)
    base, seen = _index_and_watch(cg, repo, monkeypatch, "errored")
    assert seen == ["refreshing"]
    assert cg.read_code_index_status(base) == "on", "the earlier graph is still the one served"


def test_the_confirm_command_settles_a_run_the_server_finished(cg, repo, monkeypatch, capsys):
    base = cg.build_code_index_note(str(repo), service_url=LOCAL)
    _indexed(cg, repo, first=True, since=time.time())
    monkeypatch.setenv("COGNEE_API_KEY", "key-from-env")
    asked = []
    monkeypatch.setattr(
        cg, "poll_code_graph_status", lambda url, key, *a, **k: asked.append(key) or "completed"
    )
    cg.main([LOCAL, "", "confirm", str(repo)])
    assert json.loads(capsys.readouterr().out) == {"confirmed": True}
    assert asked == ["key-from-env"], "the key comes from the environment, not argv"
    assert cg.read_code_index_status(base) == "on"


def test_in_coding_memory_a_checkout_without_an_index_has_no_word(
    claude, cg, repo, hook_module, isolated_modules, monkeypatch, temp_home
):
    # Nothing offers to index a repository there and no hook reads the index, so
    # "not indexed" would name a state the user cannot change in that mode.
    start = hook_module(claude, "session-start.py")
    monkeypatch.delenv("COGNEE_BASE_URL", raising=False)
    monkeypatch.delenv("COGNEE_LOCAL_API_URL", raising=False)
    start._record_code_index({"session_id": SESSION, "cwd": str(repo)}, coding=True)
    sl = isolated_modules(claude, "cognee_statusline_render")
    assert sl._code_index(SESSION) == ""
    cg.decline_repo(str(repo), service_url=LOCAL)
    assert sl._code_index(SESSION) == "", "nor is it 'off' after a never"

    # A checkout that has an index, or a run in progress, keeps its word.
    _indexed(cg, repo, first=True, since=time.time())
    assert sl._code_index(SESSION) == "indexing repository"
    _indexed(cg, repo)
    assert sl._code_index(SESSION) == "code index on"


def test_a_prompt_has_a_running_run_checked_at_most_every_half_minute(
    claude, cg, repo, hook_module, monkeypatch
):
    lookup = hook_module(claude, "session-context-lookup.py")
    start = hook_module(claude, "session-start.py")
    monkeypatch.delenv("COGNEE_BASE_URL", raising=False)
    monkeypatch.delenv("COGNEE_LOCAL_API_URL", raising=False)
    start._record_code_index({"session_id": SESSION, "cwd": str(repo)})
    started = []
    monkeypatch.setattr(subprocess, "Popen", lambda argv, **kwargs: started.append(argv))
    prompt = {"session_id": SESSION, "prompt": "hello"}

    lookup._spawn_index_confirm_if_due(prompt)
    assert started == [], "nothing is running: nothing to ask"

    _indexed(cg, repo, first=True, since=time.time())
    lookup._spawn_index_confirm_if_due(prompt)
    lookup._spawn_index_confirm_if_due(prompt)  # within the half minute: not asked again
    [argv] = started
    assert argv[2:] == [LOCAL, "", "confirm", str(repo)], "the key stays off the command line"

    # A run the status line stopped showing is not asked about any more: a server
    # that has no record of it would otherwise be asked on every later prompt.
    lookup._CODE_INDEX_CONFIRM_SECONDS = 0
    _indexed(cg, repo, first=True, since=time.time() - 2 * cg._PENDING_SHOWN_SECONDS)
    lookup._spawn_index_confirm_if_due(prompt)
    assert len(started) == 1


@pytest.fixture
def start(claude, hook_module, mock_server, monkeypatch):
    start = hook_module(claude, "session-start.py")
    monkeypatch.setenv("COGNEE_BASE_URL", mock_server.url)
    # The index is asked for at start for the reads area, off until asked for (SDK-2227).
    monkeypatch.setenv("COGNEE_CODING_READS", "true")
    return start


@pytest.mark.parametrize(
    "is_checkout, autoindex, expected",
    [(False, "ask", 0), (True, "ask", 1), (True, "off", 0)],
)
def test_session_start_asks_the_server_to_load_only_a_git_checkout(
    start, suite, temp_home, mock_server, monkeypatch, tmp_path, is_checkout, autoindex, expected
):
    if is_checkout:
        subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    monkeypatch.setenv("COGNEE_CODE_AUTOINDEX", autoindex)
    mock_server.force_response("POST", REFRESH, 200, {"available": True})
    assert start._request_enola_refresh_at_start({}, {"cwd": str(tmp_path)}) == {}
    assert sum(call["path"] == REFRESH for call in mock_server.calls) == expected
    assert not any(event == "unavailable" for event, _ in hook_events(suite, temp_home))


@pytest.mark.parametrize(
    "reads, memory, edits, expected",
    [
        (None, None, None, 0),  # local mode: lessons only, which need no code index
        (None, None, "true", 1),
        (None, "false", None, 0),
        ("true", "false", None, 1),
        (None, "true", None, 1),
        (None, "true", "false", 0),
    ],
)
def test_the_index_is_asked_for_when_the_reads_or_the_edits_area_needs_it(
    start, mock_server, monkeypatch, tmp_path, reads, memory, edits, expected
):
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    for area, value in (("READS", reads), ("MEMORY", memory), ("EDITS", edits)):
        if value is None:
            monkeypatch.delenv("COGNEE_CODING_" + area, raising=False)
        else:
            monkeypatch.setenv("COGNEE_CODING_" + area, value)
    mock_server.force_response("POST", REFRESH, 200, {"available": True})
    start._request_enola_refresh_at_start({}, {"cwd": str(tmp_path)})
    assert sum(call["path"] == REFRESH for call in mock_server.calls) == expected


_REFUSAL = (
    "This server does not accept local file paths. Set ACCEPT_LOCAL_FILE_PATH=true "
    "in the environment of the server to allow them."
)
_NOTICE = (
    "Cognee · code index answers are off: this Cognee server does not accept local file paths "
    "(set ACCEPT_LOCAL_FILE_PATH=true in the server's environment and restart it; "
    "see the plugin README)"
)


@pytest.mark.parametrize(
    "source,status,reason,shown",
    [
        ("startup", 200, _REFUSAL, True),
        ("resume", 200, _REFUSAL, False),
        ("clear", 200, _REFUSAL, False),
        ("compact", 200, _REFUSAL, False),
        ("startup", 200, "/x is not a folder.", False),
        ("startup", 404, "", False),
    ],
)
def test_session_start_says_when_the_server_does_not_accept_local_paths(
    start, mock_server, tmp_path, source, status, reason, shown
):
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    mock_server.force_response("POST", REFRESH, status, {"available": False, "reason": reason})
    payload = {"source": source, "cwd": str(tmp_path)}
    output = start._request_enola_refresh_at_start({}, payload)
    mock_server.assert_called("POST", REFRESH, checkout=str(tmp_path.resolve()))
    if shown:
        assert output["systemMessage"] == _NOTICE
        assert output["hookSpecificOutput"]["systemMessage"] == _NOTICE
        assert start._request_enola_refresh_at_start({}, payload) == {}
        assert sum(call["path"] == REFRESH for call in mock_server.calls) == 1
    else:
        assert output == {}
