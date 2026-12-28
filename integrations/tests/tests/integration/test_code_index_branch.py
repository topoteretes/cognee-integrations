"""Indexing a branch the user names, instead of the remote's default (SDK-1711).

The branch travels in ``codegraph_config``. Two ways to go wrong are silent, and
pinned here: a server that does not know the field ignores it and would index the
default branch, and a refresh that forgets the branch would replace its graph with
the default branch's.
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import shutil
import subprocess
import urllib.error

import pytest

REMEMBER = "/api/v1/remember"
OPENAPI = "/openapi.json"
URL = "https://github.com/acme/proj"


def _schema(*fields):
    """``/openapi.json`` as a real server writes it: the form behind a ``$ref``."""
    ref = "#/components/schemas/Body_remember_api_v1_remember_post"
    form = {"multipart/form-data": {"schema": {"$ref": ref}}}
    return {
        "paths": {REMEMBER: {"post": {"requestBody": {"content": form}}}},
        "components": {
            "schemas": {ref.rsplit("/", 1)[-1]: {"properties": {field: {} for field in fields}}}
        },
    }


@pytest.fixture
def cg(suite, isolated_modules):
    if not suite.asks_before_code_index:
        pytest.skip("this host's copy has no branch option")
    return isolated_modules(suite, "_code_graph")


@pytest.fixture
def server(mock_server):
    mock_server.force_response("GET", OPENAPI, 200, _schema("raw_data", "codegraph_config"))
    return mock_server


def _git(repo, *args):
    subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)


def _commit(repo, text):
    (repo / "app.py").write_text(text, encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "edit")


def _pushed(repo, branch):
    """What a push of HEAD to ``branch`` leaves behind locally."""
    _git(repo, "update-ref", f"refs/remotes/origin/{branch}", "HEAD")


@pytest.fixture
def checkout(tmp_path):
    repo = tmp_path / "proj"
    repo.mkdir()
    _git(repo, "init", "-q")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "Test")
    _git(repo, "config", "commit.gpgsign", "false")
    _git(repo, "remote", "add", "origin", "git@github.com:acme/proj.git")
    _commit(repo, "x = 1\n")
    _pushed(repo, "main")
    _pushed(repo, "dev")
    return repo


def _index(cg, server, spec, **kwargs):
    kwargs.setdefault("is_local_server", False)
    return cg.index_repo(server.url, "", str(spec), **kwargs)


def _refresh(cg, server, repo):
    server.calls.clear()
    return cg.reingest_if_changed(str(repo), server.url, "", is_local_server=False)


def _sent(server):
    form = server.assert_called("POST", REMEMBER)["form"]
    return form["raw_data"], json.loads(form.get("codegraph_config") or "{}")


def test_the_branch_is_sent_with_the_url(cg, server):
    result = _index(cg, server, URL, branch="feature/x")
    assert _sent(server) == (URL, {"branch": "feature/x"})
    assert result["ok"] is True and result["branch"] == "feature/x"


def test_without_a_branch_nothing_changes(cg, server):
    """The same form as before, and no extra request."""
    result = _index(cg, server, URL)
    assert "codegraph_config" not in server.assert_called("POST", REMEMBER)["form"]
    assert "branch" not in result and "branch" not in cg.load_repo_states()[0]
    server.assert_not_called("GET", OPENAPI)


@pytest.mark.parametrize(
    ("status", "schema", "said"),
    [
        (200, _schema("raw_data"), "needs cognee 1.6.18 or later"),
        (200, {"paths": {}}, "could not check"),
        (404, {"detail": "no"}, "could not check"),
    ],
    ids=["field-unknown", "route-not-described", "no-schema"],
)
def test_a_server_that_might_ignore_the_branch_is_sent_nothing(
    cg, mock_server, status, schema, said
):
    """An unknown form field is dropped without a word: the default branch would
    be indexed and reported as the one asked for."""
    mock_server.force_response("GET", OPENAPI, status, schema)
    result = _index(cg, mock_server, URL, branch="dev")
    assert said in result["error"]
    mock_server.assert_not_called("POST", REMEMBER)
    assert cg.load_repo_states() == []


def test_a_server_that_knows_the_field_but_not_the_key_is_explained(cg, server):
    """cognee 1.6.13 to 1.6.17."""
    detail = "Unknown codegraph_config keys: branch. Supported: batch_size, index_vectors."
    server.force_response("POST", REMEMBER, 400, {"detail": detail})
    result = _index(cg, server, URL, branch="dev")
    assert "needs cognee 1.6.18 or later" in result["error"]
    assert cg.load_repo_states() == []


def test_an_unreachable_server_is_the_sentinel(cg):
    result = cg.index_repo("http://127.0.0.1:1", "", URL, branch="dev", is_local_server=False)
    assert result == cg.UNREACHABLE


@pytest.mark.parametrize(
    "name", ["-x", "HEAD", "@", "a b", "a..b", "a//b", "/a", "a/", "a.", "a.lock", ".a", "a:b"]
)
def test_an_invalid_name_is_refused_before_any_request(cg, server, name):
    assert "invalid branch name" in _index(cg, server, URL, branch=name)["error"]
    assert server.calls == []


def test_a_folder_read_in_place_takes_no_branch(cg, server, checkout):
    result = _index(cg, server, checkout, branch="dev", is_local_server=True)
    assert "check the branch out" in result["error"]
    assert server.calls == [] and cg.load_repo_states() == []


def test_a_checkouts_graph_follows_the_named_branch(cg, server, checkout):
    result = _index(cg, server, checkout, branch="dev")
    assert "note" not in result
    assert _sent(server) == (URL, {"branch": "dev"})

    # A push to the default branch is no news for this graph; one to dev is.
    _commit(checkout, "x = 2\n")
    _pushed(checkout, "main")
    assert _refresh(cg, server, checkout)["changed"] is False
    server.assert_not_called("POST", REMEMBER)

    _pushed(checkout, "dev")
    outcome = _refresh(cg, server, checkout)
    assert outcome["submitted"] is True and outcome["dataset"] == result["dataset"]
    assert _sent(server) == (URL, {"branch": "dev"})


def test_indexing_again_keeps_the_branch_until_another_is_named(cg, server, checkout):
    first = _index(cg, server, checkout, branch="dev")
    server.calls.clear()
    again = _index(cg, server, checkout)
    assert _sent(server) == (URL, {"branch": "dev"})
    assert again["dataset"] == first["dataset"]

    server.calls.clear()
    moved = _index(cg, server, checkout, branch="main")
    assert _sent(server) == (URL, {"branch": "main"})
    assert moved["dataset"] != first["dataset"]
    # Searches from the checkout read the branch it was last indexed at.
    states = cg.load_repo_states()
    assert [(s["branch"], s["dataset"]) for s in states] == [("main", moved["dataset"])]


@pytest.fixture
def run_ends(cg, monkeypatch):
    """What the server says when asked how a run ended."""
    answer = {"is": "completed"}
    monkeypatch.setattr(cg, "poll_code_graph_status", lambda *a, **k: answer["is"])
    return lambda how: answer.update({"is": how})


def _session_start(cg, server, repo):
    return cg.autoindex_on_session_start(str(repo), server.url, "", is_local_server=False)


def _searched(cg, server, repo):
    lane = cg.auto_code_lane("who calls process_payment?", str(repo), server.url, False)
    return lane.get("dataset")


def test_a_switch_that_fails_later_goes_back_to_the_earlier_graph(cg, server, checkout, run_ends):
    """A mistyped branch, without --wait: the server only finds out afterwards."""
    main = _index(cg, server, checkout, wait_seconds=1)
    (before,) = cg.load_repo_states()
    _index(cg, server, checkout, branch="devv")
    # Nothing has built that graph: searches stay on the one that is there.
    assert _searched(cg, server, checkout) == main["dataset"]

    run_ends("errored")
    outcome = _session_start(cg, server, checkout)
    assert outcome["index_failed"] is True and outcome["restored"] == main["dataset"]
    assert cg.load_repo_states() == [before]
    assert _searched(cg, server, checkout) == main["dataset"]


def test_a_switch_that_succeeds_drops_the_earlier_graph(cg, server, checkout, run_ends):
    _index(cg, server, checkout, wait_seconds=1)
    dev = _index(cg, server, checkout, branch="dev")
    _session_start(cg, server, checkout)
    (state,) = cg.load_repo_states()
    assert state["dataset"] == dev["dataset"] and "pending" not in state
    assert _searched(cg, server, checkout) == dev["dataset"]


def test_two_switches_in_a_row_fall_back_to_the_last_graph_that_was_built(
    cg, server, checkout, run_ends
):
    main = _index(cg, server, checkout, wait_seconds=1)
    _index(cg, server, checkout, branch="devv")
    _index(cg, server, checkout, branch="devvv")
    assert _searched(cg, server, checkout) == main["dataset"]
    run_ends("errored")
    assert _session_start(cg, server, checkout)["restored"] == main["dataset"]


def test_a_push_during_the_switch_keeps_the_earlier_graph(cg, server, checkout, run_ends):
    main = _index(cg, server, checkout, wait_seconds=1)
    _index(cg, server, checkout, branch="dev")
    _commit(checkout, "x = 2\n")
    _pushed(checkout, "dev")
    assert _refresh(cg, server, checkout)["submitted"] is True
    assert _searched(cg, server, checkout) == main["dataset"]
    run_ends("errored")
    assert _session_start(cg, server, checkout)["restored"] == main["dataset"]


def test_going_back_before_the_switch_ended_is_a_refresh(cg, server, checkout, run_ends):
    main = _index(cg, server, checkout, branch="main", wait_seconds=1)
    _index(cg, server, checkout, branch="dev")
    _index(cg, server, checkout, branch="main")
    (state,) = cg.load_repo_states()
    assert state["dataset"] == main["dataset"]
    assert state["pending"]["first"] is False and "previous" not in state["pending"]


def test_a_first_index_that_fails_has_nothing_to_go_back_to(cg, server, checkout, run_ends):
    _index(cg, server, checkout, branch="devv")
    run_ends("errored")
    assert "restored" not in _session_start(cg, server, checkout)
    assert cg.load_repo_states() == []


def test_the_status_line_stays_on_when_a_switch_never_reports(
    cg, server, checkout, run_ends, monkeypatch
):
    monkeypatch.setattr(cg, "service_is_local", lambda url: False)  # the mock is on localhost
    _index(cg, server, checkout, wait_seconds=1)
    _index(cg, server, checkout, branch="dev")
    since = cg.load_repo_states()[0]["pending"]["since"]
    base = {"root": str(checkout.resolve()), "server": server.url, "status": "not_indexed"}
    assert cg.read_code_index_status(base, now=since + 1) == "indexing"
    assert cg.read_code_index_status(base, now=since + 3600) == "on"


def test_a_failed_branch_leaves_the_earlier_graph_in_use(cg, server, checkout, monkeypatch):
    kept = _index(cg, server, checkout)
    monkeypatch.setattr(cg, "poll_code_graph_status", lambda *a, **k: "errored")
    result = _index(cg, server, checkout, branch="dev", wait_seconds=1)
    assert result["wait_outcome"] == "errored"
    (state,) = cg.load_repo_states()
    assert state["dataset"] == kept["dataset"] and "branch" not in state


def test_a_branch_never_fetched_is_said_and_not_refreshed(cg, server, checkout):
    result = _index(cg, server, checkout, branch="elsewhere")
    assert "has no copy of the branch elsewhere: it was never fetched" in result["note"]
    # This checkout got its remote by hand, so it fetches every branch.
    assert "run `git fetch origin` in the checkout" in result["note"]
    assert _refresh(cg, server, checkout) == {
        "skipped": "branch_not_fetched",
        "repo_root": str(checkout.resolve()),
        "branch": "elsewhere",
    }
    server.assert_not_called("POST", REMEMBER)

    _pushed(checkout, "elsewhere")  # fetched
    assert _refresh(cg, server, checkout)["submitted"] is True


def test_a_single_branch_clone_is_told_how_to_fetch_the_branch(cg, server, checkout):
    """``git fetch origin dev`` alone writes no ref there, so it would not help."""
    _git(checkout, "config", "remote.origin.fetch", "+refs/heads/main:refs/remotes/origin/main")
    note = _index(cg, server, checkout, branch="elsewhere")["note"]
    assert "`git remote set-branches --add origin elsewhere && git fetch origin`" in note


def test_a_branch_deleted_after_it_was_indexed_is_explained(cg, server, checkout):
    _index(cg, server, checkout, branch="dev")
    _git(checkout, "update-ref", "-d", "refs/remotes/origin/dev")  # merged and pruned
    note = _index(cg, server, checkout)["note"]
    assert "(the branch this checkout was last indexed at)" in note
    assert "no longer exists there" in note and "--branch <name>" in note


def _stored(cg):
    return {p.name: json.loads(p.read_text("utf-8")) for p in cg._STATE_DIR.glob("*.json")}


def test_an_older_plugin_does_not_refresh_a_branch(cg, server, checkout):
    """Up to 1.8.17 the plugin refreshes the kinds "path" and "url", and would send a
    named branch's graph the default branch. It shares these files while a session
    from before the upgrade is open."""
    _index(cg, server, checkout, branch="dev")
    (stored,) = _stored(cg).values()
    assert stored["spec_kind"] not in ("path", "url")
    assert cg.load_repo_states()[0]["spec_kind"] == "url"

    _index(cg, server, URL)  # no branch: as it always was
    assert "url" in {state["spec_kind"] for state in _stored(cg).values()}


def test_a_copy_written_by_an_older_plugin_is_dropped(cg, server, checkout):
    """Confirming a run, it saves the unknown kind under the name of a path's graph."""
    _index(cg, server, checkout, branch="dev")
    ((name, stored),) = _stored(cg).items()
    copy = cg._STATE_DIR / name.replace(".remote.json", ".json")
    copy.write_text(json.dumps(stored), encoding="utf-8")
    _index(cg, server, checkout, branch="main")
    assert [state["branch"] for state in _stored(cg).values()] == ["main"]


@pytest.mark.parametrize("wait", [0, 1], ids=["found-out-later", "while-waiting"])
def test_always_retries_the_branch_that_was_asked_for(
    cg, server, checkout, run_ends, monkeypatch, wait
):
    monkeypatch.setenv("COGNEE_CODE_AUTOINDEX", "always")
    run_ends("errored")
    _index(cg, server, checkout, branch="dev", wait_seconds=wait)
    if not wait:
        assert _session_start(cg, server, checkout)["index_failed"] is True
    assert _session_start(cg, server, checkout)["skipped"] == "index_failed"  # backs off

    monkeypatch.setattr(cg, "_retry_suppressed", lambda *a: False)
    server.calls.clear()
    assert _session_start(cg, server, checkout)["indexed"] is True
    assert _sent(server) == (URL, {"branch": "dev"})


def test_each_branch_has_its_own_dataset(cg):
    names = [cg.default_code_dataset(URL, branch) for branch in ("", "dev", "a/b", "a-b")]
    assert len(set(names)) == 4
    assert names[1].startswith("codebase-proj-dev-")
    # cognee refuses spaces and dots in a dataset name.
    odd = cg.default_code_dataset(URL, "Release/1.6.x-é" + "y" * 200)
    assert set(odd) <= set("abcdefghijklmnopqrstuvwxyz0123456789-_") and len(odd) < 80


def _command(cg, *args):
    if os.name == "nt" or not shutil.which("bash"):
        pytest.skip("needs bash")
    script = cg.Path(cg.__file__).resolve().parent / "cognee-index-repo.sh"
    return subprocess.run(["bash", str(script), *args], capture_output=True, text=True, timeout=60)


def test_the_command_passes_the_branch_on(cg, server):
    proc = _command(cg, URL, "--server", server.url, "--branch", "dev")
    assert json.loads(proc.stdout)["branch"] == "dev", proc.stderr
    assert _sent(server) == (URL, {"branch": "dev"})


def test_the_command_refuses_a_missing_name(cg, server):
    """``--branch`` with nothing after it must not index the default branch."""
    proc = _command(cg, URL, "--server", server.url, "--branch")
    assert proc.returncode == 1 and "needs a branch name" in proc.stderr
    assert server.calls == []


# -- First lessons (cognee #7400) ------------------------------------------------------------


def _form(server) -> dict:
    return server.assert_called("POST", REMEMBER)["form"]


def test_coding_memory_asks_for_first_lessons_under_the_projects_tag(cg, server):
    server.force_response("POST", REMEMBER, 200, {"status": "running", "dataset_id": "d-1"})
    result = cg.do_index_repo(server.url, "", "/repo", "codebase-x", coding_scope=["project:x"])
    assert result["ok"] is True
    assert json.loads(_form(server)["codegraph_config"]) == {"extract_first_lessons": True}
    assert _form(server)["node_set"] == "project:x"


def test_a_server_that_does_not_know_first_lessons_still_indexes(cg, monkeypatch):
    """cognee 1.6.13 to 1.6.18 answers 400 to the key: the same request goes without it."""
    sent = []

    def opener(request, timeout=0):
        sent.append(request.data.decode())
        if "extract_first_lessons" in sent[-1]:
            detail = "Unknown codegraph_config keys: extract_first_lessons. Supported: branch."
            body = io.BytesIO(json.dumps({"detail": detail}).encode())
            raise urllib.error.HTTPError(request.full_url, 400, "bad", {}, body)
        return contextlib.closing(io.BytesIO(b'{"status": "running"}'))

    result = cg.do_index_repo("http://x", "", "/repo", "d", coding_scope=["t"], opener=opener)
    assert result["ok"] is True and len(sent) == 2
    assert "extract_first_lessons" not in sent[1] and "/repo" in sent[1]
