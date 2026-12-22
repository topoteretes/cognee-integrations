"""Indexing a branch the user names, instead of the remote's default (SDK-1711).

The branch travels in ``codegraph_config``. Two ways to go wrong are silent, and
pinned here: a server that does not know the field ignores it and would index the
default branch, and a refresh that forgets the branch would replace its graph with
the default branch's.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess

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
        (200, _schema("raw_data"), "newer than cognee 1.6.17"),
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
    assert "newer than cognee 1.6.17" in result["error"]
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


def test_another_branch_counts_as_a_first_index(cg, server, checkout, monkeypatch):
    """Nothing has built that graph yet: a run that errors must not leave the
    checkout recorded as indexed at a branch that has no graph."""
    monkeypatch.setattr(cg, "poll_code_graph_status", lambda *a, **k: "completed")
    _index(cg, server, checkout, wait_seconds=1)
    _index(cg, server, checkout, branch="dev")
    assert cg.load_repo_states()[0]["pending"]["first"] is True


def test_a_failed_branch_leaves_the_earlier_graph_in_use(cg, server, checkout, monkeypatch):
    kept = _index(cg, server, checkout)
    monkeypatch.setattr(cg, "poll_code_graph_status", lambda *a, **k: "errored")
    result = _index(cg, server, checkout, branch="dev", wait_seconds=1)
    assert result["wait_outcome"] == "errored"
    (state,) = cg.load_repo_states()
    assert state["dataset"] == kept["dataset"] and "branch" not in state


def test_a_branch_never_fetched_is_said_and_not_refreshed(cg, server, checkout):
    result = _index(cg, server, checkout, branch="elsewhere")
    assert "never fetched the branch elsewhere from origin" in result["note"]
    assert _refresh(cg, server, checkout) == {
        "skipped": "branch_not_fetched",
        "repo_root": str(checkout.resolve()),
        "branch": "elsewhere",
    }
    server.assert_not_called("POST", REMEMBER)

    _pushed(checkout, "elsewhere")  # fetched
    assert _refresh(cg, server, checkout)["submitted"] is True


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
