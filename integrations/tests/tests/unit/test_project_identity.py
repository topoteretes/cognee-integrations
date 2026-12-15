"""A project is named by its git remote, a checkout by its path (SDK-2022)."""

from __future__ import annotations

import subprocess

import pytest
from utils.suites import CLAUDE, CODEX

REMOTE = "git@github.com:Acme/App.git"
KEY = "github.com/acme/app"


@pytest.fixture
def pi(suite, isolated_modules, monkeypatch):
    if suite.name not in ("claude-code", "codex"):
        pytest.skip(f"{suite.name}: coding memory ships for Claude Code and Codex")
    monkeypatch.delenv("COGNEE_PROJECT_REMOTE", raising=False)
    return isolated_modules(suite, "_project_identity")


def git(cwd, *args):
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True)


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / "app"
    root.mkdir()
    git(root, "init", "-q")
    git(root, "config", "user.email", "test@example.com")
    git(root, "config", "user.name", "Test")
    git(root, "config", "commit.gpgsign", "false")
    (root / "app.py").write_text("x = 1\n", encoding="utf-8")
    git(root, "add", ".")
    git(root, "commit", "-q", "-m", "init")
    git(root, "remote", "add", "origin", REMOTE)
    return root.resolve()


@pytest.mark.parametrize(
    "url",
    [
        REMOTE,
        "https://github.com/acme/app",
        "https://github.com/acme/app.git/",
        "https://user:secret-token@GitHub.com/acme/app.git",
        "ssh://git@github.com:22/acme/app.git",
    ],
)
def test_every_spelling_of_a_remote_names_one_project(pi, url):
    assert pi.project_key_from_remote_url(url) == KEY
    assert "secret" not in pi.project_key_from_remote_url(url)


@pytest.mark.parametrize(
    "url", ["", "/srv/git/app.git", "../app", "file:///srv/git/app.git", "C:\\work\\app"]
)
def test_a_remote_on_this_disk_names_no_project(pi, url):
    assert pi.project_key_from_remote_url(url) == ""


def test_an_ipv6_host_keeps_its_colons(pi):
    assert pi.project_key_from_remote_url("ssh://git@[::1]:2222/acme/app.git") == "[::1]/acme/app"
    assert (
        pi.project_key_from_remote_url("https://[2001:db8::1]/acme/app.git")
        == "[2001:db8::1]/acme/app"
    )


@pytest.mark.parametrize(
    ("remotes", "named"),
    [
        (["origin", "upstream"], "origin"),
        (["upstream"], "upstream"),  # the only remote, whatever its name
        (["fork", "upstream"], ""),  # two and no origin: neither is the project's
        ([], ""),
    ],
)
def test_the_project_and_the_code_index_choose_the_same_remote(
    suite, pi, repo, isolated_modules, remotes, named
):
    git(repo, "remote", "remove", "origin")
    for name in remotes:
        git(repo, "remote", "add", name, f"https://github.com/acme/{name}.git")
    found = pi.identify_project_and_checkout(str(repo))
    assert found["source"] == ("remote:" + named if named else "path")
    assert found["key"] == (f"github.com/acme/{named}" if named else str(repo))
    # The code index names the remote a server would clone by the same rule.
    cg = isolated_modules(suite, "_code_graph")
    if hasattr(cg, "_remote_name"):  # Claude Code: Codex does not send a clone URL
        assert cg._remote_name(str(repo)) == named


def test_worktrees_and_clones_are_one_project_and_separate_checkouts(pi, repo, tmp_path):
    main = pi.identify_project_and_checkout(str(repo))
    assert (main["key"], main["name"], main["source"]) == (KEY, "app", "remote:origin")
    assert main["read_tags"] == [main["tag"], pi.path_tag(str(repo))]

    worktree = tmp_path / "app-feature"
    git(repo, "worktree", "add", "-q", "-b", "feature", str(worktree))
    clone = tmp_path / "elsewhere" / "app"
    git(tmp_path, "clone", "-q", str(repo), str(clone))
    git(clone, "remote", "set-url", "origin", "https://github.com/acme/app.git")

    for other in (worktree, clone):
        found = pi.identify_project_and_checkout(str(other))
        assert found["tag"] == main["tag"], "one set of lessons"
        assert found["checkout"] == str(other.resolve()) != main["checkout"]
        # Each checkout still reads what it stored by its path before.
        assert found["read_tags"] == [main["tag"], pi.path_tag(str(other))]


def test_a_subfolder_belongs_to_its_checkout(pi, repo):
    (repo / "src").mkdir()
    assert pi.identify_project_and_checkout(str(repo / "src"))["checkout"] == str(repo)


def test_without_a_remote_the_tag_is_the_one_it_had(pi, repo):
    git(repo, "remote", "remove", "origin")
    found = pi.identify_project_and_checkout(str(repo))
    assert found["tag"] == pi.path_tag(str(repo)) and found["read_tags"] == [found["tag"]]
    assert (found["source"], found["name"]) == ("path", "app")


def test_the_remote_is_a_setting(pi, repo, monkeypatch):
    git(repo, "remote", "add", "upstream", "https://github.com/topoteretes/app")
    monkeypatch.setenv("COGNEE_PROJECT_REMOTE", "upstream")
    found = pi.identify_project_and_checkout(str(repo))
    assert (found["key"], found["source"]) == ("github.com/topoteretes/app", "remote:upstream")
    monkeypatch.setenv("COGNEE_PROJECT_REMOTE", "missing")
    assert pi.identify_project_and_checkout(str(repo))["source"] == "path"


def test_project_memory_writes_the_new_tag_and_reads_the_old_ones(
    suite, pi, repo, isolated_modules
):
    pm = isolated_modules(suite, "_project_memory")
    (repo / "src").mkdir()
    new = pi.identify_project_and_checkout(str(repo))["tag"]
    assert pm.project_tag(str(repo / "src"), "auto") == new
    assert pm.project_read_tags(str(repo / "src"), "auto") == [
        new,
        pi.path_tag(str(repo)),
        pi.path_tag(str(repo / "src")),  # a session opened in the subfolder, before
    ]
    assert pm.project_read_tags(str(repo), "my-tag") == ["my-tag"]
    assert pm.project_read_tags(str(repo), "off") == []


def test_a_session_start_looks_at_the_checkout_once(suite, pi, repo, isolated_modules, monkeypatch):
    pm = isolated_modules(suite, "_project_memory")
    looks = []
    identify_project_and_checkout = pm._project_identity.identify_project_and_checkout
    monkeypatch.setattr(
        pm._project_identity,
        "identify_project_and_checkout",
        lambda cwd: looks.append(cwd) or identify_project_and_checkout(cwd),
    )
    tag, reads = pm.resolve_project_tags(str(repo), "auto")
    assert looks == [str(repo)]
    assert (tag, reads) == (pm.project_tag(str(repo), "auto"), [tag, pi.path_tag(str(repo))])
    assert pm.resolve_project_tags(str(repo), "my-tag") == ("my-tag", ["my-tag"])
    assert pm.resolve_project_tags(str(repo), "off") == ("", [])


def test_a_lesson_from_before_still_belongs_to_the_project(suite, isolated_modules):
    if suite.name not in ("claude-code", "codex"):
        pytest.skip(f"{suite.name}: coding memory ships for Claude Code and Codex")
    cm = isolated_modules(suite, "_coding_memory")
    scopes = [["project-app-new"], ["project-app-old"]]
    assert cm._project_ok({"project_node_sets": ["project-app-new"]}, scopes)
    assert cm._project_ok({"project_node_sets": ["project-app-old"]}, scopes)
    assert not cm._project_ok({"project_node_sets": ["project-other"]}, scopes)
    assert cm._project_ok({}, scopes), "a lesson from before project scopes"


def test_each_worktree_keeps_its_own_code_index(suite, pi, repo, tmp_path, isolated_modules):
    if suite.name != "claude-code":
        pytest.skip("the code index state is read here for Claude Code")
    cg = isolated_modules(suite, "_code_graph")
    worktree = tmp_path / "app-feature"
    git(repo, "worktree", "add", "-q", "-b", "feature", str(worktree))
    server = "http://localhost:8011"
    cg.save_repo_state(
        {
            "repo_root": str(repo),
            "spec": str(repo),
            "spec_kind": "path",
            "server": cg.server_identity(server),
        }
    )
    assert cg.find_indexed_repo(str(repo), server)
    assert cg.find_indexed_repo(str(worktree.resolve()), server) == {}


def test_the_codex_copy_is_the_same():
    def text(suite):
        return (suite.scripts_dir / "_project_identity.py").read_text(encoding="utf-8")

    assert text(CODEX) == text(CLAUDE), "_project_identity.py copies have drifted apart"
