"""SessionStart tells the user, once, that a repository can be indexed.

Indexing the repository a session opened in is the user's decision, on a local
server and on Cognee Cloud alike. The line is for the user only: no hook may have
Claude ask the question, so nothing about it reaches Claude's context. These tests pin
what the line says and when it is shown; what ``index_offer`` decides is pinned in
``integration/test_code_autoindex.py``.
"""

from __future__ import annotations

import os
import subprocess

import pytest

STARTUP = {"source": "startup"}
CLOUD = "https://tenant.cognee.example"
LOCAL = "http://localhost:8011"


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


@pytest.fixture
def start(suite, hook_module, monkeypatch):
    if not suite.asks_before_code_index:
        pytest.skip("this host indexes a new repository without asking")
    module = hook_module(suite, "session-start.py")
    events: list = []
    monkeypatch.setattr(module, "hook_log", lambda e, d=None: events.append((e, d)))
    for name in (
        "COGNEE_CODE_AUTOINDEX",
        "COGNEE_CODE_SERVER_SHARES_FILES",
        "COGNEE_BASE_URL",
        "COGNEE_LOCAL_API_URL",
        # Set by Claude Code itself; a test run from `claude -p` must not skip the offer.
        "CLAUDE_CODE_ENTRYPOINT",
    ):
        monkeypatch.delenv(name, raising=False)
    module.events = events
    return module


def _shown(output: dict) -> str:
    return output.get("systemMessage", "")


def _open(start, cwd, output=None, **payload):
    return start._apply_code_index_notice(output or {}, {**STARTUP, "cwd": str(cwd), **payload})


def test_the_user_is_told_and_claude_is_not(start, repo):
    out = _open(start, repo)
    assert _shown(out) == (
        "Cognee · this repository has no code index · 1 source file, less than a minute to "
        "index · the server would read the folder in place (/cognee-memory:cognee-code indexes it)"
    )
    assert out["hookSpecificOutput"]["systemMessage"] == _shown(out)
    assert "additionalContext" not in out["hookSpecificOutput"]
    assert start.events == [
        ("code_index_offered", {"repo_root": str(repo), "server": "local", "source_files": 1})
    ]


def test_the_line_joins_what_is_shown_and_leaves_claudes_context(start, repo):
    before = {
        "systemMessage": "FIRST",
        "hookSpecificOutput": {
            "hookEventName": "SessionStart",
            "systemMessage": "FIRST",
            "additionalContext": "DIGEST",
        },
    }
    out = _open(start, repo, before)
    assert _shown(out).startswith("FIRST\n\nCognee · this repository has no code index")
    assert out["hookSpecificOutput"]["additionalContext"] == "DIGEST"


def test_a_cloud_session_says_what_would_be_cloned(start, repo, monkeypatch):
    monkeypatch.setenv("COGNEE_BASE_URL", CLOUD)
    text = _shown(_open(start, repo))
    assert "tenant.cognee.example would clone https://github.com/acme/proj" in text
    assert "in place" not in text


def test_shown_once_per_repository_and_server(start, repo, monkeypatch):
    assert _shown(_open(start, repo))
    assert _open(start, repo) == {}
    monkeypatch.setenv("COGNEE_BASE_URL", CLOUD)
    assert "would clone" in _shown(_open(start, repo)), "another server has its own index"


@pytest.mark.parametrize(("base_url", "local"), [(LOCAL, True), (CLOUD, False)])
def test_each_failed_index_is_told_once(start, repo, monkeypatch, base_url, local):
    """The line about a repository was shown already; an index that failed since is news."""
    import _code_graph

    monkeypatch.setenv("COGNEE_BASE_URL", base_url)
    assert "has no code index" in _shown(_open(start, repo))
    kind = "path" if local else "url"
    server = _code_graph.server_identity(base_url)
    for _ in range(2):
        _code_graph._record_index_failure(str(repo), server, kind, "the server's run errored")
        out = _open(start, repo)
        text = _shown(out)
        assert text.startswith("Cognee · the last code index of this repository failed")
        clone = "the server must be able to clone https://github.com/acme/proj without credentials"
        assert (clone in text) is not local
        assert "additionalContext" not in out["hookSpecificOutput"]
        assert _open(start, repo) == {}, "the same failure is told once"


def test_a_failure_on_another_server_is_not_this_ones(start, repo, monkeypatch):
    import _code_graph

    other = _code_graph.server_identity("https://other.cognee.example")
    _code_graph._record_index_failure(str(repo), other, "url", "the server's run errored")
    monkeypatch.setenv("COGNEE_BASE_URL", CLOUD)
    assert "has no code index" in _shown(_open(start, repo))


@pytest.mark.parametrize(
    ("local_api_url", "base_url", "clones"),
    [(CLOUD, LOCAL, False), (LOCAL, CLOUD, True), ("", CLOUD, True), (LOCAL, "", False)],
)
def test_the_line_is_about_the_server_recall_uses(
    start, repo, monkeypatch, local_api_url, base_url, clones
):
    monkeypatch.setenv("COGNEE_LOCAL_API_URL", local_api_url)
    monkeypatch.setenv("COGNEE_BASE_URL", base_url)
    assert ("would clone" in _shown(_open(start, repo))) is clones


@pytest.mark.parametrize(
    "entrypoint",
    [
        "sdk-cli",  # claude -p
        "sdk-ts",
        "sdk-py",
        "claude-code-github-action",
        "mcp",
        "remote_trigger",
        "remote_cowork_trigger",
    ],
)
def test_a_run_nobody_reads_shows_nothing(start, repo, monkeypatch, entrypoint):
    monkeypatch.setenv("CLAUDE_CODE_ENTRYPOINT", entrypoint)
    assert _open(start, repo, {"a": 1}) == {"a": 1}
    assert start.events == [
        ("code_index_offer_skipped", {"reason": "headless", "entrypoint": entrypoint})
    ]


@pytest.mark.parametrize("entrypoint", ["", "cli", "claude-desktop", "claude-vscode", "new-ui"])
def test_an_interactive_or_unknown_run_shows_it(start, repo, monkeypatch, entrypoint):
    monkeypatch.setenv("CLAUDE_CODE_ENTRYPOINT", entrypoint)
    assert _shown(_open(start, repo))


@pytest.mark.parametrize(
    ("source_files", "cost"),
    [
        (">10000", " · more than 10000 source files, more than 16 minutes to index · "),
        (1240, " · 1240 source files, about 2 minutes to index · "),
        (None, "no code index · the server would read"),
    ],
)
def test_the_line_says_what_indexing_costs(start, repo, source_files, cost):
    offer = {"repo_root": str(repo), "server": "local", "source_files": source_files}
    assert cost in start._code_index_notice(offer, LOCAL)


@pytest.mark.parametrize("source", ["resume", "compact"])
def test_not_shown_in_the_middle_of_a_conversation(start, repo, source):
    assert _open(start, repo, source=source) == {}
    assert start.events == []


def test_not_shown_after_a_never(start, repo):
    import _code_graph

    _code_graph.decline_repo(str(repo), is_local_server=True)
    assert _open(start, repo) == {}


@pytest.mark.parametrize("mode", ["off", "always"])
def test_not_shown_when_the_setting_already_answers(start, repo, monkeypatch, mode):
    monkeypatch.setenv("COGNEE_CODE_AUTOINDEX", mode)
    assert _open(start, repo) == {}


def test_not_shown_outside_a_repository(start, tmp_path):
    assert _open(start, tmp_path, {"a": 1}) == {"a": 1}


def test_a_failure_costs_the_line_not_the_startup(start, repo, monkeypatch):
    import _code_graph

    monkeypatch.setattr(_code_graph, "_git_output_or_none", lambda args, cwd, timeout: None)
    assert _open(start, repo, {"a": 1}) == {"a": 1}
    assert start.events == [("code_index_offer_failed", {"error": "git did not answer in time"})]


def test_the_session_snapshots_its_code_graph_settings(start, monkeypatch):
    monkeypatch.setenv("COGNEE_CODE_AUTOINDEX", "off")
    monkeypatch.setenv("COGNEE_CODING_MEMORY", "true")
    assert start._code_graph_settings() == {
        "COGNEE_CODE_AUTOINDEX": "off",
        "COGNEE_CODE_SERVER_SHARES_FILES": "",
        "COGNEE_CODING_MEMORY": "true",
    }


@pytest.mark.parametrize(
    ("given", "outcome"),
    [
        ({"COGNEE_CODE_AUTOINDEX": "ask"}, "awaiting_consent"),
        # What removing the setting gives: the session read it as unset.
        ({"COGNEE_CODE_AUTOINDEX": "", "COGNEE_CODE_SERVER_SHARES_FILES": ""}, "awaiting_consent"),
        # Coding memory leaves the code graph alone.
        ({"COGNEE_CODE_AUTOINDEX": "always", "COGNEE_CODING_MEMORY": "true"}, {}),
        ({"COGNEE_CODE_AUTOINDEX": "no"}, "autoindex_off"),
        ({"COGNEE_CODE_AUTOINDEX": "a value from a later build"}, "awaiting_consent"),
        ({}, "indexed"),  # names nothing: the environment decides
        (None, "indexed"),
    ],
)
def test_the_startup_pass_decides_by_the_sessions_settings(
    start, repo, mock_server, monkeypatch, given, outcome
):
    """The long-lived cloud worker runs this pass for every session; its own
    environment holds what the settings were when it started (here "always").
    The settings the session's SessionStart read decide instead, parsed as the
    hooks parse them, and the worker's environment is left as it was."""
    monkeypatch.setenv("COGNEE_CODE_AUTOINDEX", "always")
    result = start._startup_code_graph_pass(str(repo), mock_server.url, "", given)
    assert (result.get("skipped") or ("indexed" if result.get("indexed") else result)) == outcome
    assert os.environ["COGNEE_CODE_AUTOINDEX"] == "always"


@pytest.mark.skipif(os.name == "nt", reason="reaches the mock server through the 127.1 shorthand")
def test_a_session_that_does_not_share_files_is_cloned_by_the_worker(
    start, repo, mock_server, monkeypatch
):
    """The worker started while the server was declared as sharing the files;
    the session reads the setting as unset, so the server clones."""
    monkeypatch.setenv("COGNEE_CODE_SERVER_SHARES_FILES", "true")
    elsewhere = mock_server.url.replace("127.0.0.1", "127.1")
    given = {"COGNEE_CODE_AUTOINDEX": "always", "COGNEE_CODE_SERVER_SHARES_FILES": ""}
    result = start._startup_code_graph_pass(str(repo), elsewhere, "", given)
    assert result["indexed"] is True
    raw = mock_server.assert_called("POST", "/api/v1/remember")["form"]["raw_data"]
    assert raw == "https://github.com/acme/proj"
    assert os.environ["COGNEE_CODE_SERVER_SHARES_FILES"] == "true"


@pytest.mark.skipif(os.name == "nt", reason="reaches the mock server through the 127.1 shorthand")
def test_a_session_that_shares_files_is_read_in_place_by_the_worker(
    start, repo, mock_server, monkeypatch
):
    """The session declared its server as one that reads this disk; the
    worker's environment does not say so. The pass sends the path."""
    elsewhere = mock_server.url.replace("127.0.0.1", "127.1")
    given = {"COGNEE_CODE_AUTOINDEX": "always", "COGNEE_CODE_SERVER_SHARES_FILES": "true"}
    result = start._startup_code_graph_pass(str(repo), elsewhere, "", given)
    assert result["indexed"] is True
    assert mock_server.assert_called("POST", "/api/v1/remember")["form"]["raw_data"] == str(repo)
    assert "COGNEE_CODE_SERVER_SHARES_FILES" not in os.environ


@pytest.mark.parametrize(
    ("source_files", "duration"),
    [
        (1, "less than a minute"),
        (200, "less than a minute"),
        (500, "about a minute"),
        (700, "about a minute"),
        (1240, "about 2 minutes"),
        (6000, "about 10 minutes"),
        (">10000", "more than 16 minutes"),  # 16.7 at the cap: a floor, not rounded up
        (None, ""),
    ],
)
def test_a_rough_duration_from_the_size(suite, isolated_modules, source_files, duration):
    if not suite.asks_before_code_index:
        pytest.skip("this host indexes a new repository without asking")
    cg = isolated_modules(suite, "_code_graph")
    assert cg.rough_index_duration(source_files) == duration
