"""Importing a project's hand-written memory files as coding lessons.

``_memory_files`` finds the files (``CLAUDE.md``, ``AGENTS.md``, ...), redacts
them and posts them once to ``POST /api/v1/datasets/memory-files``;
``cognee-import-memory.py`` is the command and the detached automatic import of
SessionStart. The server is a fake opener. Its answers are what cognee 67c25407b
returned for a small ``shop`` repository, run in-process over the SDK's own test
fakes (``fixtures/memory_files_import.json``: ``first`` import, ``second``
import after an edit, ``unstamped`` without a code dataset).

Claude Code only.
"""

from __future__ import annotations

import copy
import importlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from utils.code_analysis import FakeServer, index_by_path, make_repo

FIXTURE = Path(__file__).resolve().parents[2] / "fixtures" / "memory_files_import.json"
RECORDED = json.loads(FIXTURE.read_text(encoding="utf-8"))
ENDPOINT = "/api/v1/datasets/memory-files"
SCOPE = ["repo:shop"]


@pytest.fixture
def env(suite, hook_module, monkeypatch, tmp_path):
    if suite.name != "claude-code":
        pytest.skip("the memory-file import ships with the Claude Code plugin")
    script = hook_module(suite, "cognee-import-memory.py")
    mf, ca = script._memory_files, script._code_analysis
    monkeypatch.setenv("COGNEE_CODING_MEMORY", "true")
    monkeypatch.delenv("COGNEE_MEMORY_FILES")
    server = FakeServer()
    answer = SimpleNamespace(raw=copy.deepcopy(RECORDED["second"]), order=[])

    def post(body):
        answer.order.append("import")
        return 200, answer.raw

    server.on("POST", ENDPOINT, post)
    monkeypatch.setattr(ca, "_HTTPS_OPENER", SimpleNamespace(open=server))
    monkeypatch.setattr(ca, "runtime", lambda: server.rt)
    cm = importlib.import_module("_coding_memory")
    # No session: the scope is the repository's own, here by an explicit setting.
    monkeypatch.setenv("COGNEE_PROJECT_NODE_SET", SCOPE[0])
    pm = importlib.import_module("_project_memory")
    # A session's pinned node set, as SessionStart leaves it.
    monkeypatch.setattr(
        pm, "route", lambda dataset, session_id: {"node_set": ["pinned:" + session_id]}
    )
    review = importlib.import_module("_code_review")
    monkeypatch.setattr(
        review, "_refresh_graph", lambda *a, **k: answer.order.append("refresh") or ""
    )
    repo = make_repo(tmp_path / "shop")
    write(repo, "CLAUDE.md", "# Shop\n\n- Use uv, never pip.\n")
    monkeypatch.chdir(repo)
    return SimpleNamespace(
        script=script,
        mf=mf,
        ca=ca,
        cm=cm,
        server=server,
        answer=answer,
        repo=repo,
        root=os.path.realpath(str(repo)),
        rt=server.rt,
    )


def write(repo: Path, rel: str, text: str = "- A rule.\n") -> Path:
    path = repo / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def found(env, **kwargs) -> list:
    return [entry["path"] for entry in env.mf.discover(env.root, **kwargs)["files"]]


def posts(env) -> list:
    return env.server.bodies(ENDPOINT)


def record(env) -> dict:
    return env.mf.load_record(env.mf.target(env.root, env.rt))


# -- Discovery -----------------------------------------------------------------------


def test_every_kind_of_memory_file_is_found_at_the_root_and_scoped_ones_below(env):
    wanted = [
        ".claude/memory/d.md",
        ".cursor/rules/style.mdc",
        ".cursorrules",
        ".github/copilot-instructions.md",
        "AGENTS.md",
        "CLAUDE.local.md",
        "CLAUDE.md",
        "GEMINI.md",
        "MEMORY.md",
        "docs/MEMORY.md",
        "docs/memory/c.md",
        "memory/a.md",
        "memory/deep/b.md",
        # An instruction file in a subdirectory governs that directory.
        "shop/pricing/.cursor/rules/money.mdc",
        "shop/pricing/AGENTS.md",
        "shop/pricing/CLAUDE.md",
    ]
    others = [
        "README.md",
        "docs/notes.md",
        "memory/notes.txt",
        ".cursor/rules/readme.md",
        ".cursor/other.mdc",
        ".github/pull_request_template.md",
        # The memory directories and MEMORY.md have their place at the root only.
        "shop/MEMORY.md",
        "shop/memory/e.md",
        "shop/docs/MEMORY.md",
    ]
    for rel in wanted + others:
        write(env.repo, rel)

    result = env.mf.discover(env.root)

    assert [entry["path"] for entry in result["files"]] == sorted(wanted)
    assert result["skipped"] == [] and result["user_memory"] is None
    assert all(entry["source"] == "repo" for entry in result["files"])


def test_a_file_git_ignores_is_not_found_and_can_be_named(env):
    write(env.repo, ".gitignore", "CLAUDE.local.md\nmemory/private.md\n")
    write(env.repo, "CLAUDE.local.md", "- Mine.\n")
    write(env.repo, "memory/private.md")
    write(env.repo, "memory/shared.md")

    assert found(env) == ["CLAUDE.md", "memory/shared.md"]
    # Naming a file is the request to send it: its name and git's ignore rules do not count.
    write(env.repo, "docs/conventions.md")
    named = env.mf.named(env.root, env.root, ["CLAUDE.local.md", "docs/conventions.md"])
    assert [entry["path"] for entry in named["files"]] == ["CLAUDE.local.md", "docs/conventions.md"]


def test_a_tracked_file_deleted_from_the_working_tree_is_not_found(env):
    subprocess.run(["git", "add", "CLAUDE.md"], cwd=env.repo, check=True)
    (env.repo / "CLAUDE.md").unlink()
    write(env.repo, "AGENTS.md")

    assert found(env) == ["AGENTS.md"]


def test_sensitive_paths_are_left_out_with_the_reason(env, monkeypatch):
    monkeypatch.setenv("COGNEE_CAPTURE_DENY_PATHS", "GEMINI.md")
    for rel in ("memory/secrets.md", "memory/credentials.md", "GEMINI.md", "memory/ok.md"):
        write(env.repo, rel)

    result = env.mf.discover(env.root)

    assert [entry["path"] for entry in result["files"]] == ["CLAUDE.md", "memory/ok.md"]
    assert [(entry["path"], entry["reason"]) for entry in result["skipped"]] == [
        ("GEMINI.md", "sensitive path (the capture deny list)"),
        ("memory/credentials.md", "sensitive path (the capture deny list)"),
        ("memory/secrets.md", "sensitive path (the capture deny list)"),
    ]
    with pytest.raises(env.mf.ImportProblem, match="sensitive path"):
        env.mf.named(env.root, env.root, ["memory/secrets.md"])


def test_a_symlink_out_of_the_repository_is_not_followed(env, tmp_path):
    outside = tmp_path / "outside"
    write(outside, "notes.md", "- Somebody else's notes.\n")
    write(outside, "memory/a.md")
    os.symlink(outside / "notes.md", env.repo / "AGENTS.md")
    os.symlink(outside / "memory", env.repo / "memory")
    write(env.repo, "docs/real.md", "- Inside.\n")
    os.symlink(env.repo / "docs" / "real.md", env.repo / "GEMINI.md")

    result = env.mf.discover(env.root)

    # A link to a file of the repository is read; one that leaves it is not, and a
    # linked directory is one entry to git, never walked.
    assert [entry["path"] for entry in result["files"]] == ["CLAUDE.md", "GEMINI.md"]
    assert [(entry["path"], entry["reason"]) for entry in result["skipped"]] == [
        ("AGENTS.md", "a symlink out of the repository")
    ]
    assert "Somebody else" not in json.dumps(env.mf.read(result))
    with pytest.raises(env.mf.ImportProblem, match="not inside the repository"):
        env.mf.named(env.root, env.root, [str(outside / "notes.md")])


def _user_memory(env, temp_home: Path) -> tuple:
    slug = re.sub(r"[^A-Za-z0-9]", "-", env.root)
    directory = temp_home / ".claude" / "projects" / slug / "memory"
    write(directory, "MEMORY.md", "- I prefer small commits.\n")
    write(directory, "feedback_tests.md", "- Run the unit tests first.\n")
    write(directory, "notes.txt", "not markdown\n")
    return slug, directory


def test_the_users_own_auto_memory_is_read_only_on_request(env, temp_home):
    slug, directory = _user_memory(env, temp_home)
    # Claude Code names the project directory after the path, every character
    # that is not a letter or a digit as "-".
    assert slug.startswith("-") and "/" not in slug and "_" not in slug and "." not in slug

    assert found(env) == ["CLAUDE.md"]
    result = env.mf.discover(env.root, include_user_memory=True)

    prefix = "~/.claude/projects/%s/memory/" % slug
    assert [(entry["path"], entry["source"]) for entry in result["files"]] == [
        ("CLAUDE.md", "repo"),
        (prefix + "MEMORY.md", "user"),
        (prefix + "feedback_tests.md", "user"),
    ]
    assert result["user_memory"] == {"directory": str(directory), "found": True}


def test_a_linked_worktree_reads_the_memory_of_its_main_tree(env, tmp_path):
    subprocess.run(
        ["git", "worktree", "add", "-q", str(tmp_path / "linked")],
        cwd=env.repo,
        check=True,
        capture_output=True,
    )
    linked = os.path.realpath(str(tmp_path / "linked"))

    assert env.mf.user_memory_directory(linked) == env.mf.user_memory_directory(env.root)


def test_no_auto_memory_directory_is_said_not_guessed(env, capsys):
    assert env.script.main(["--dry-run", "--include-user-memory"]) == 0

    out = capsys.readouterr().out
    assert "Your Claude Code auto-memory: none at " in out
    assert "would send 1 file" in out


# -- Redaction -------------------------------------------------------------------------

SECRETS = (
    "# Shop\n\n"
    "- The staging key is sk-proj-abcdefghijklmnopqrstuvwx, ask before using it.\n"
    "- Reports read postgres://shop:hunter2@db.internal/shop directly.\n"
    "- <private>Our first customer is ACME.</private> Keep invoices for ten years.\n"
)


def test_contents_are_redacted_before_they_are_sent_and_counted(env, capsys):
    write(env.repo, "CLAUDE.md", SECRETS)

    assert env.script.main([]) == 0

    (body,) = posts(env)
    (sent,) = body["files"]
    assert sent["path"] == "CLAUDE.md"
    assert "sk-proj" not in sent["content"] and "hunter2" not in sent["content"]
    assert "ACME" not in sent["content"]
    assert "[redacted:vendor-key]" in sent["content"]
    assert "[redacted:connection]" in sent["content"]
    assert "- [private] Keep invoices for ten years." in sent["content"]
    assert "Redacted before sending: 2 secrets, 1 private span." in capsys.readouterr().out
    # The hash that is kept is the hash of what was sent.
    (kept,) = record(env)["files"].values()
    assert kept == env.mf._sendable("CLAUDE.md", "repo", SECRETS)["sha256"]


def test_a_file_that_is_not_text_is_left_out(env):
    (env.repo / "AGENTS.md").write_bytes(b"\xff\xfe\x00bad")

    local = env.mf.read(env.mf.discover(env.root))

    assert [entry["path"] for entry in local["files"]] == ["CLAUDE.md"]
    assert local["skipped"] == [{"path": "AGENTS.md", "source": "repo", "reason": "not UTF-8 text"}]


# -- The request -------------------------------------------------------------------------


def test_an_indexed_checkout_is_imported_with_its_code_dataset_after_a_refresh(env):
    state = index_by_path(env.ca._code_graph, env.repo)
    write(env.repo, "shop/pricing/AGENTS.md", "- Never round early.\n")

    outcome = env.mf.run(env.root, env.rt)

    assert outcome["ok"] and outcome["plan"]["requests"] == 1
    # The anchors are read from the graph: the working tree is loaded first.
    assert env.answer.order == ["refresh", "import"]
    assert [(method, path) for method, path, _ in env.server.calls] == [("POST", ENDPOINT)]
    assert posts(env) == [
        {
            "dataset": "agent_sessions",
            "files": [
                {"path": "CLAUDE.md", "content": "# Shop\n\n- Use uv, never pip.\n"},
                {"path": "shop/pricing/AGENTS.md", "content": "- Never round early.\n"},
            ],
            "projectNodeSets": SCOPE,
            "codeDataset": state["dataset"],
            # This checkout's repository, by the name the server gives it.
            "repo": "shop",
            "useLlm": True,
        }
    ]


def launch(env, host_key: str, cwd, *, dataset="agent_sessions", **more) -> dict:
    """A launch record as SessionStart writes it, and the runtime that found it."""
    common = sys.modules["_plugin_common"]
    path = common._session_map_path(host_key)
    path.parent.mkdir(parents=True, exist_ok=True)
    record = {
        "host_key": host_key,
        "session_id": "claude_" + host_key,
        "dataset": dataset,
        "cwd": str(cwd),
        **more,
    }
    path.write_text(json.dumps(record), encoding="utf-8")
    return {**env.rt, "host_key": host_key}


def test_without_a_session_the_scope_and_dataset_are_the_repositorys_own(env, monkeypatch):
    monkeypatch.setenv("COGNEE_PROJECT_NODE_SET", "auto")
    pm = importlib.import_module("_project_memory")

    where = env.mf.target(env.root, env.rt)

    # What a new session started in this repository is pinned to.
    assert where["project_node_sets"] == [pm.project_tag(env.root, "auto")]
    assert where["project_node_sets"][0].startswith("project-shop-")
    assert (where["dataset"], where["dataset_id"], where["session"]) == ("agent_sessions", "", "")
    monkeypatch.setenv("COGNEE_PLUGIN_DATASET", "team")
    monkeypatch.setenv("COGNEE_PROJECT_NODE_SET", "off")
    where = env.mf.target(env.root, env.rt)
    assert (where["dataset"], where["project_node_sets"]) == ("team", [])


def test_a_session_of_another_directory_lends_neither_scope_nor_dataset(env, tmp_path):
    other = make_repo(tmp_path / "elsewhere")
    rt = launch(env, "other-launch", other, dataset="research", dataset_id="id-research")

    outcome = env.mf.run(env.root, rt)

    (body,) = posts(env)
    assert body["dataset"] == "agent_sessions" and "datasetId" not in body
    assert body["projectNodeSets"] == SCOPE
    assert outcome["plan"]["session"] == ""
    # Nor a session in a directory that is no repository, or a record without one.
    assert env.mf.target(env.root, launch(env, "loose", tmp_path))["project_node_sets"] == SCOPE
    assert env.mf.target(env.root, launch(env, "old", ""))["project_node_sets"] == SCOPE


def test_a_session_inside_the_repository_lends_its_pinned_scope_and_dataset(env):
    write(env.repo, "shop/pricing/AGENTS.md")
    rt = launch(env, "here", env.repo / "shop" / "pricing", dataset="research")

    outcome = env.mf.run(env.root, rt)

    (body,) = posts(env)
    assert (body["dataset"], body["projectNodeSets"]) == ("research", ["pinned:claude_here"])
    assert outcome["plan"]["session"] == "claude_here"


def test_the_dataset_is_named_by_id_when_the_launch_has_one(env):
    rt = launch(env, "here", env.repo, dataset_id="id-1")

    env.mf.run(env.root, rt, use_llm=False)

    (body,) = posts(env)
    assert "dataset" not in body and body["datasetId"] == "id-1"
    assert body["useLlm"] is False


def test_an_unindexed_checkout_is_imported_unstamped_and_says_how_to_get_stamps(env, capsys):
    env.answer.raw = copy.deepcopy(RECORDED["unstamped"])

    assert env.script.main(["--no-llm"]) == 0

    (body,) = posts(env)
    assert "codeDataset" not in body and "repo" not in body
    assert env.answer.order == ["import"]
    out = capsys.readouterr().out
    assert "project scope repo:shop, not stamped." in out
    assert (
        "Not stamped: this checkout is not indexed by path, so the lessons are stored without "
        "stamps. Index it (cognee-index-repo.sh %s) and run cognee-import-memory.sh again"
        % env.root
    ) in out
    assert "Possibly out of date (0)\n- not checked: without a code graph" in out
    assert "Model step: off (--no-llm)" in out
    # No anchor lines without a code graph.
    assert "->" not in out and "not anchored" not in out


def test_a_checkout_inside_an_indexed_parent_is_not_stamped_against_it(env, tmp_path):
    index_by_path(env.ca._code_graph, tmp_path)

    env.mf.run(env.root, env.rt)

    assert "codeDataset" not in posts(env)[0]


def test_a_dry_run_lists_the_files_and_sends_nothing(env, capsys):
    index_by_path(env.ca._code_graph, env.repo)
    write(env.repo, "memory/secrets.md")
    write(env.repo, "docs/MEMORY.md", "- Orders live in shop/orders.\n- Use uv.\n")

    assert env.script.main(["--dry-run"]) == 0

    assert env.server.calls == [] and env.answer.order == []
    assert record(env) == {}
    assert capsys.readouterr().out == (
        "Cognee memory import (dry run, nothing was sent) for shop: would send 2 files, "
        "69 bytes, in 1 request to http://127.0.0.1:1.\n"
        "Into: dataset agent_sessions, project scope repo:shop, stamped against the code "
        "dataset codebase-proj-1234abcd (repository shop). Model step: on.\n"
        "\n"
        "Files\n"
        "- CLAUDE.md: 29 bytes, 3 lines\n"
        "- docs/MEMORY.md: 40 bytes, 2 lines\n"
        "\n"
        "Redacted before sending: 0 secrets, 0 private spans.\n"
        "\n"
        "Not sent (1)\n"
        "- memory/secrets.md: sensitive path (the capture deny list)\n"
        "\n"
        "Statements are counted by the server, which splits the files: a dry run lists "
        "files and sizes only.\n"
    )


def test_named_files_are_the_whole_import_and_leave_the_record_alone(env, capsys):
    write(env.repo, "AGENTS.md")
    write(env.repo, "docs/conventions.md", "- Name the ticket.\n")

    assert env.script.main(["docs/conventions.md"]) == 0

    assert [entry["path"] for entry in posts(env)[0]["files"]] == ["docs/conventions.md"]
    assert record(env) == {}
    assert env.script.main(["--include-user-memory", "CLAUDE.md"]) == 1
    assert env.script.main(["nope.md"]) == 2
    assert "no such file: nope.md" in capsys.readouterr().out
    assert len(posts(env)) == 1


def test_outside_a_git_repository_nothing_is_sent(env, tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)

    assert env.script.main([]) == 2

    assert "is not inside a git repository" in capsys.readouterr().out
    assert env.server.calls == []


def test_a_file_deleted_since_the_last_import_is_sent_empty(env, capsys):
    write(env.repo, "AGENTS.md")
    assert env.script.main([]) == 0
    (env.repo / "AGENTS.md").unlink()
    # Still there, but no longer discovered: its lessons are left alone.
    write(env.repo, ".gitignore", "CLAUDE.md\n")
    capsys.readouterr()

    assert env.script.main([]) == 0

    # The server removes lessons only of files in the request.
    assert posts(env)[1]["files"] == [{"path": "AGENTS.md", "content": ""}]
    assert "sent empty so their lessons are removed (1): AGENTS.md." in capsys.readouterr().out
    assert record(env)["files"] == {}


def test_one_import_of_a_project_at_a_time(env, capsys):
    where = env.mf.target(env.root, env.rt)
    with env.mf._locked(where) as acquired:
        assert acquired
        assert env.script.main([]) == 2

    assert "an import of this project's memory files is running" in capsys.readouterr().out
    assert env.server.calls == []


# -- The report --------------------------------------------------------------------------

SECOND_REPORT = """\
Cognee memory import for shop: 3 files, 12 statements, in 1 request.
Into: dataset agent_sessions, project scope repo:shop, stamped against the code dataset \
codebase-proj-1234abcd (repository shop).

Files
- CLAUDE.md: found 8, stored 3, replaced 0, relocated 2, unchanged 2, duplicates 0, \
removed 2, dropped 3
- shop/pricing/AGENTS.md: found 2, stored 0, replaced 0, relocated 0, unchanged 1, \
duplicates 1, removed 0, dropped 0
- docs/MEMORY.md: found 2, stored 0, replaced 0, relocated 0, unchanged 2, duplicates 0, \
removed 0, dropped 0

Stored or replaced (3)
- [constraint] `RefundService.cancel()` never raises. (CLAUDE.md:9)
    -> shop/orders/refunds.RefundService.cancel (symbol, shop/orders/refunds.py): \
explicit_symbol "RefundService.cancel()", stamped
- [pitfall] Never call `cancel()` twice. (CLAUDE.md:10)
    not anchored to code
    AMBIGUOUS: cancel() names 2 symbols, none chosen: \
shop/orders/refunds.RefundService.cancel, shop/orders/service.OrderService.cancel
- [convention] Commit messages use the imperative mood and name the ticket. (CLAUDE.md:16)
    not anchored to code
Not listed: 2 relocated (only the place in the file changed), 5 unchanged; --json lists \
every lesson.

Possibly out of date (3)
The files name code the code graph does not hold (every lesson, new or not):
- shop/pricing/legacy.py (path): no such file in the code graph
    CLAUDE.md:11: Refunds go through `OrderService.refund_order`, see `shop/pricing/legacy.py`.
- OrderService.refund_order (symbol): the code graph holds its owner but not this name
    CLAUDE.md:11: Refunds go through `OrderService.refund_order`, see `shop/pricing/legacy.py`.
- legacy_bulk_discount (symbol): named as code of the repository, not in the code graph
    CLAUDE.md:12: Bulk orders call `legacy_bulk_discount` before `apply_discount`.

Removed (2): statements that are in their file no more
- `cancel()` returns the id it was given. (was CLAUDE.md:9)
- Commit messages use the imperative mood. (was CLAUDE.md:15)

Dropped (3): blocks that became no lesson
- CLAUDE.md:3 (an @path import line): @AGENTS.md
- CLAUDE.md:17 (the model judged it no lesson): See the links below.
- CLAUDE.md:18 (links only): [docs](https://example.com/docs)

Redacted before sending: 0 secrets, 0 private spans.

Totals: files 3, found 12, stored 3, replaced 0, relocated 2, unchanged 5, duplicates 1, \
removed 2, dropped 3; 10 lessons, 7 with a stamp, 7 stamps; 3 unresolved references.
Model step: ran (1 call).
"""


def _three_files(env) -> None:
    index_by_path(env.ca._code_graph, env.repo)
    write(env.repo, "shop/pricing/AGENTS.md")
    write(env.repo, "docs/MEMORY.md")


def test_the_report_of_a_re_import_can_be_audited(env, capsys):
    _three_files(env)

    assert env.script.main([]) == 0

    assert capsys.readouterr().out == SECOND_REPORT


def test_a_first_import_lists_every_lesson_with_how_it_was_anchored(env, capsys):
    _three_files(env)
    env.answer.raw = copy.deepcopy(RECORDED["first"])

    assert env.script.main([]) == 0

    out = capsys.readouterr().out
    assert "Stored or replaced (9)\n" in out and "Not listed:" not in out
    # Each way an anchor was found, as the server names it.
    assert (
        "- [constraint] Discount percentages are clamped between 0 and 50. (CLAUDE.md:7)\n"
        "    -> shop/pricing/discounts.clamp_discount (symbol, shop/pricing/discounts.py): "
        'searched "discount percentag clamp between 50", stamped\n'
    ) in out
    assert (
        "- [location] `cancel()` returns the id it was given. (CLAUDE.md:9)\n"
        "    -> shop/orders/refunds.RefundService.cancel (symbol, shop/orders/refunds.py): "
        'explicit_symbol "cancel()", stamped, AMBIGUOUS name (the model chose among several)\n'
    ) in out
    assert (
        "- [constraint] Never round before `clamp_discount` runs. (shop/pricing/AGENTS.md:3)\n"
        "    -> shop/pricing/discounts.clamp_discount (symbol, shop/pricing/discounts.py): "
        'explicit_symbol "clamp_discount", stamped\n'
        '    -> shop/pricing (scope, shop/pricing): scope "file_location", no stamp\n'
    ) in out
    assert (
        "    -> shop/orders/service.py (file, shop/orders/service.py): "
        'explicit_path "shop/orders/service.py", no stamp\n'
    ) in out
    # One statement in two files is one lesson with both places.
    assert "- [convention] Use uv, never pip. (docs/MEMORY.md:9, shop/pricing/AGENTS.md:4)\n" in out
    # A lesson says on its own line that it names code that is gone.
    assert ("    possibly out of date: shop/pricing/legacy.py, OrderService.refund_order\n") in out
    assert "Possibly out of date (3)\n" in out


def test_no_unresolved_reference_is_said_in_so_many_words(env, capsys):
    _three_files(env)
    for lesson in env.answer.raw["lessons"]:
        lesson["unresolved"] = []

    assert env.script.main([]) == 0

    assert (
        "Possibly out of date (0)\n"
        "- none: every code reference the files name is in the code graph\n"
    ) in capsys.readouterr().out


def test_a_graph_that_could_not_be_refreshed_is_said(env, monkeypatch, capsys):
    _three_files(env)
    monkeypatch.setattr(
        importlib.import_module("_code_review"), "_refresh_graph", lambda *a, **k: "unreachable"
    )

    assert env.script.main([]) == 0

    assert (
        "Code graph refresh: unreachable; anchors were read from the graph as last indexed.\n"
    ) in capsys.readouterr().out


def test_json_carries_the_plan_and_every_lesson(env, capsys):
    _three_files(env)

    assert env.script.main(["--json"]) == 0

    data = json.loads(capsys.readouterr().out)
    assert data["result"] == RECORDED["second"]
    assert sum(lesson["status"] == "unchanged" for lesson in data["result"]["lessons"]) == 5
    plan = data["plan"]
    assert (plan["dataset"], plan["project_node_sets"], plan["repo"]) == (
        "agent_sessions",
        SCOPE,
        "shop",
    )
    assert plan["requests"] == 1
    assert [entry["path"] for entry in plan["files"]] == [
        "CLAUDE.md",
        "docs/MEMORY.md",
        "shop/pricing/AGENTS.md",
    ]
    assert all("content" not in entry and len(entry["sha256"]) == 64 for entry in plan["files"])


# -- Servers that cannot or will not ---------------------------------------------------------


@pytest.mark.parametrize(
    "answer", [(404, {"detail": "Not Found"}), (405, {"detail": "Method Not Allowed"})]
)
def test_an_older_server_is_told_once_and_remembered(env, capsys, answer):
    env.server.on("POST", ENDPOINT, answer)

    assert env.script.main([]) == 2
    assert env.script.main([]) == 2

    out = capsys.readouterr().out.splitlines()
    assert (
        out[0]
        == out[1]
        == (
            "Cognee memory import needs a newer Cognee server: this one has no POST "
            "/api/v1/datasets/memory-files route. Connected to http://127.0.0.1:1."
        )
    )
    # The route's own answer told; the files are not sent to that server again.
    assert len(posts(env)) == 1
    assert env.ca._cached_capability(env.rt["service_url"], env.mf.CAPABILITY) is False
    assert record(env) == {}


def test_a_missing_dataset_is_not_an_older_server(env, capsys):
    env.server.on(
        "POST", ENDPOINT, (404, {"detail": "Dataset 'agent_sessions' not found or not writable."})
    )

    assert env.script.main([]) == 2
    assert env.script.main([]) == 2

    assert "a dataset was not found or this key may not use it (HTTP 404: Dataset" in (
        capsys.readouterr().out
    )
    assert len(posts(env)) == 2


def test_a_403_says_delete_permission_is_missing(env, capsys):
    env.server.on(
        "POST",
        ENDPOINT,
        (403, {"detail": "Dataset 'agent_sessions' is writable but not deletable for this user"}),
    )

    assert env.script.main([]) == 2

    assert capsys.readouterr().out == (
        "Cognee memory import: the import has lessons to remove or replace, which needs delete "
        "permission on the dataset agent_sessions, and this key has none (HTTP 403: Dataset "
        "'agent_sessions' is writable but not deletable for this user). Nothing was written.\n"
    )
    assert record(env) == {}


def test_a_422_relays_the_servers_reason(env, capsys):
    index_by_path(env.ca._code_graph, env.repo)
    env.server.on(
        "POST",
        ENDPOINT,
        (
            422,
            {"detail": "repo 'shop' is not a repository of this code graph", "code": "not_found"},
        ),
    )

    assert env.script.main([]) == 2

    assert capsys.readouterr().out == (
        "Cognee memory import: the server refused the request (HTTP 422): repo 'shop' is not a "
        "repository of this code graph. The code dataset codebase-proj-1234abcd must hold the "
        "code graph of the repository shop: index it again with cognee-index-repo.sh.\n"
    )
    assert env.mf.send(env.rt, {"dataset": "d", "files": []})["code"] == "not_found"


def test_an_unreachable_server_is_one_line(env, capsys):
    env.server.on("POST", ENDPOINT, ConnectionRefusedError("refused"))

    assert env.script.main([]) == 2

    assert capsys.readouterr().out.startswith("Cognee memory import: the Cognee server at ")


# -- The automatic import ----------------------------------------------------------------------


def auto(env) -> dict:
    return env.mf.auto_import(env.root, env.rt)


def test_the_automatic_import_runs_only_when_the_files_changed(env, temp_home):
    _user_memory(env, temp_home)

    first = auto(env)

    assert first["imported"] and first["totals"] == RECORDED["second"]["totals"]
    assert (first["files"], first["stamped"], first["llm_calls"]) == (1, True, 1)
    # Never the user's own auto-memory.
    assert [entry["path"] for entry in posts(env)[0]["files"]] == ["CLAUDE.md"]
    assert auto(env) == {"imported": False, "skipped": "unchanged"}
    assert len(posts(env)) == 1

    write(env.repo, "CLAUDE.md", "# Shop\n\n- Use uv, never pip or poetry.\n")
    assert auto(env)["imported"]
    write(env.repo, "AGENTS.md")
    assert auto(env)["imported"]
    assert auto(env) == {"imported": False, "skipped": "unchanged"}
    assert [len(body["files"]) for body in posts(env)] == [1, 1, 2]


def test_the_automatic_import_takes_only_its_own_sessions_scope(env, monkeypatch, tmp_path):
    common = sys.modules["_plugin_common"]
    # The session that started the import, found through the hook's session key.
    launch(env, "mine", env.repo, dataset="research")
    common.set_session_key("mine")
    monkeypatch.setattr(env.ca, "runtime", lambda: {**env.rt, "host_key": "mine"})

    assert env.script.main(["--auto", env.root]) == 0

    # A key that names a session of another directory lends nothing.
    launch(env, "theirs", make_repo(tmp_path / "elsewhere"), dataset="private")
    monkeypatch.setattr(env.ca, "runtime", lambda: {**env.rt, "host_key": "theirs"})
    assert env.script.main(["--auto", env.root]) == 0

    assert [(body["dataset"], body["projectNodeSets"]) for body in posts(env)] == [
        ("research", ["pinned:claude_mine"]),
        ("agent_sessions", SCOPE),
    ]


def test_a_checkout_indexed_since_the_last_import_is_imported_again_for_its_stamps(env):
    assert auto(env)["imported"]
    index_by_path(env.ca._code_graph, env.repo)

    assert auto(env)["imported"]

    assert ["codeDataset" in body for body in posts(env)] == [False, True]
    assert env.answer.order == ["import", "refresh", "import"]


def test_the_hashes_are_kept_only_after_the_server_accepted_the_import(env):
    env.server.on("POST", ENDPOINT, (500, {"detail": "boom"}))

    failed = auto(env)

    assert (failed["imported"], failed["failed"]) == (False, "http_500")
    assert record(env) == {}
    # Not recorded: the next session start tries again.
    assert auto(env)["failed"] == "http_500"
    assert len(posts(env)) == 2
    env.server.on("POST", ENDPOINT, (200, env.answer.raw))
    assert auto(env)["imported"]
    assert set(record(env)["files"]) == {"CLAUDE.md"}


@pytest.mark.parametrize("status", [403, 422])
def test_a_refused_import_is_not_sent_again_until_a_file_changes(env, status):
    env.server.on("POST", ENDPOINT, (status, {"detail": "no"}))

    assert auto(env)["imported"] is False
    assert auto(env) == {"imported": False, "skipped": "refused_before"}
    assert len(posts(env)) == 1
    assert "files" not in record(env)

    write(env.repo, "CLAUDE.md", "- Changed.\n")
    assert "failed" in auto(env)
    assert len(posts(env)) == 2
    # The command is not held back by the refusal.
    env.server.on("POST", ENDPOINT, (200, env.answer.raw))
    assert env.script.main([]) == 0
    assert auto(env) == {"imported": False, "skipped": "unchanged"}


def test_the_automatic_import_keeps_the_model_choice_of_the_last_manual_import(env):
    env.mf.run(env.root, env.rt, use_llm=False)
    write(env.repo, "AGENTS.md")

    assert auto(env)["imported"]

    assert [body["useLlm"] for body in posts(env)] == [False, False]


def _spy_on_spawns(monkeypatch) -> list:
    """``(argv, options)`` of every process started, git's own calls left to run."""
    started: list = []
    real = subprocess.Popen

    def popen(argv, **options):
        if argv[0] == "git":
            return real(argv, **options)
        started.append((argv, options))

    monkeypatch.setattr(subprocess, "Popen", popen)
    return started


@pytest.mark.parametrize(
    "name,value",
    [
        ("COGNEE_MEMORY_FILES", "off"),
        ("COGNEE_MEMORY_FILES", "false"),
        ("COGNEE_CAPTURE", "false"),
        ("COGNEE_CODING_MEMORY", "false"),
    ],
)
def test_switched_off_nothing_is_started_or_sent_and_the_command_still_works(
    env, monkeypatch, name, value
):
    started = _spy_on_spawns(monkeypatch)
    monkeypatch.setenv(name, value)

    assert env.mf.spawn_auto(env.root) is False
    assert auto(env) == {"imported": False, "skipped": "off"}
    assert started == [] and env.server.calls == []

    assert env.script.main([]) == 0
    assert len(posts(env)) == 1


def test_session_start_spawns_the_detached_import_with_the_working_directory(env, monkeypatch):
    started = _spy_on_spawns(monkeypatch)

    assert env.mf.spawn_auto(env.root) is True

    ((argv, options),) = started
    assert argv[1:] == [
        str(Path(env.mf.__file__).with_name("cognee-import-memory.py")),
        "--auto",
        env.root,
    ]
    assert options["start_new_session"] is True
    assert options["stdout"] == options["stderr"] == subprocess.DEVNULL

    monkeypatch.setattr(subprocess, "Popen", lambda *a, **k: 1 / 0)
    assert env.mf.spawn_auto(env.root) is False


def test_the_detached_import_prints_nothing_and_logs_one_line(env, monkeypatch, capsys):
    logged: list = []
    common = sys.modules["_plugin_common"]
    monkeypatch.setattr(
        common, "hook_log", lambda event, detail=None: logged.append((event, detail))
    )

    assert env.script.main(["--auto", env.root]) == 0
    assert env.script.main(["--auto", env.root]) == 0
    env.server.on("POST", ENDPOINT, (500, {"detail": "boom"}))
    write(env.repo, "AGENTS.md")
    assert env.script.main(["--auto", env.root]) == 0

    assert capsys.readouterr().out == ""
    assert [event for event, _ in logged] == [
        "memory_files_imported",
        "memory_files_import_skipped",
        "memory_files_import_failed",
    ]
    assert logged[0][1] == {
        "files": 1,
        "stamped": True,
        "llm_calls": 1,
        "totals": RECORDED["second"]["totals"],
    }
    assert logged[1][1] == {"reason": "unchanged"}
    assert logged[2][1]["code"] == "http_500"
    # No file content in the log.
    assert "uv" not in json.dumps(logged)


def test_the_detached_import_never_raises(env, monkeypatch, capsys):
    logged: list = []
    common = sys.modules["_plugin_common"]
    monkeypatch.setattr(
        common, "hook_log", lambda event, detail=None: logged.append((event, detail))
    )
    monkeypatch.setattr(env.mf, "auto_import", lambda *a, **k: 1 / 0)

    assert env.script.main(["--auto", env.root]) == 0

    assert logged == [
        ("memory_files_import_failed", {"code": "error", "error": "division by zero"})
    ]
    assert capsys.readouterr().out == ""
