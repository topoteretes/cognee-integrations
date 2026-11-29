"""One read of a project's lessons and worklist (``_coding_read.py``, Claude Code).

A server that advertises ``coding_memory_v1`` returns a project's lessons, open
worklist and a ``revision`` from ``POST /api/v1/datasets/coding-memory``. These
tests pin how many requests each use makes: session start makes one for lessons
and worklist, a later process sends ``if_revision`` and reuses the kept answer,
a file read makes none, another project or dataset is asked for on its own, a
server without the capability is read through the dataset listing, and a failed
read shows nothing and logs once.

The server is faked at ``_plugin_common._json_http_request``.
"""

from __future__ import annotations

import sys
import time
import types

import pytest
from utils.recall import SESSION_KEY

ENDPOINT = "/api/v1/datasets/coding-memory"
DATASET_IDS = {"agent_sessions": "ds-1", "other_dataset": "ds-2"}


def served(n: int, **metadata) -> dict:
    """A lesson as the server returns it."""
    return {
        "data_id": f"id-{n}",
        "created_at": f"2026-11-{n:02d}T10:00:00+00:00",
        "updated_at": f"2026-11-{n:02d}T10:00:00+00:00",
        "metadata": {
            "lesson_type": "state",
            "state_key": f"footprint:{n}",
            "session_id": f"claude_{n}",
            "session_date": f"2026-11-{n:02d}",
            "git_commit": "",
            "git_branch": "main",
            "files": [],
            "project_node_sets": [],
            **metadata,
        },
        "statement": f"Pricing rule {n}: totals are rounded.",
    }


class Server:
    """``_json_http_request`` of a server with (or without) the read."""

    def __init__(self):
        self.capabilities = ["coding_memory_v1"]
        self.lessons = [served(9), served(8)]
        self.worklist = [  # oldest first, as the server orders it
            {
                "id": "a1",
                "text": "Merge the branch",
                "session_id": "s1",
                "updated_at": "2026-11-27",
            },
            {"id": "b1", "text": "Add a  test", "session_id": "s2", "updated_at": "2026-11-28"},
        ]
        self.revision = "rev-1"
        self.down = False
        self.requests: list = []

    def reads(self) -> list:
        return [body for path, body in self.requests if path == ENDPOINT]

    def __call__(self, path, body=None, **kwargs):
        self.requests.append((path, body))
        if self.down:
            raise OSError("refused")
        if path == "/health":
            return {"status": "ready", "capabilities": list(self.capabilities)}
        if path == ENDPOINT:
            if body.get("if_revision") == self.revision:
                return {"revision": self.revision, "unchanged": True}
            return {
                "dataset_id": body.get("dataset_id") or DATASET_IDS[body["dataset_name"]],
                "project_node_sets": body["project_node_sets"],
                "revision": self.revision,
                "unchanged": False,
                "lessons": [dict(item) for item in self.lessons],
                "lessons_total": len(self.lessons),
                "lessons_omitted": 0,
                "worklist": [dict(item) for item in self.worklist],
            }
        if path.startswith("/api/v1/datasets/ds-1/data"):
            return []
        raise AssertionError(path)


@pytest.fixture
def env(suite, isolated_modules, monkeypatch, repo):
    """The lessons modules in coding mode against a fake server; ``new_process``
    forgets what the hook process asked, as the next hook starts without it."""
    if suite.name != "claude-code":
        pytest.skip("the one-request read ships with Claude Code")
    monkeypatch.setenv("COGNEE_CODING_MEMORY", "true")
    cl = isolated_modules(suite, "_coding_lessons")
    import _worklist

    common = sys.modules["_plugin_common"]
    cm, cr = cl._coding_memory, cl._coding_read
    monkeypatch.setenv("COGNEE_SESSION_KEY", SESSION_KEY)
    server = Server()
    logged: list = []
    for module in (cl, cr, _worklist, cm):
        monkeypatch.setattr(module, "hook_log", lambda *a: logged.append(a))
    scope = types.SimpleNamespace(dataset="agent_sessions", project=[])
    monkeypatch.setattr(common, "_json_http_request", server)
    monkeypatch.setattr(common, "dataset_id_for", lambda name, *a: DATASET_IDS[name])
    monkeypatch.setattr(cm, "_session", lambda: ("claude_s1", scope.dataset))
    monkeypatch.setattr(cm, "server_supported", lambda: True)
    monkeypatch.setattr(cm, "project_scope", lambda *a: list(scope.project))
    monkeypatch.setattr(cm, "_stamps", lambda: None)
    monkeypatch.setattr(cm, "recall_passages", lambda *a: [])
    return types.SimpleNamespace(
        cl=cl,
        cm=cm,
        cr=cr,
        server=server,
        logged=logged,
        scope=scope,
        repo=repo,
        new_process=cr._asked.clear,
    )


def deadline() -> float:
    return time.monotonic() + 5.0


def events(env, name: str) -> list:
    return [entry for entry in env.logged if entry[0] == name]


def test_one_request_serves_the_lessons_and_the_worklist_at_session_start(env):
    listed = env.cl.at_session_start(SESSION_KEY, str(env.repo))

    assert env.server.requests == [
        ("/health", None),
        (ENDPOINT, {"dataset_id": "ds-1", "project_node_sets": []}),
    ]
    context = listed["context"].splitlines()
    assert context[1:3] == [  # newest first, the server's order
        "- Pricing rule 9: totals are rounded.",
        "- Pricing rule 8: totals are rounded.",
    ]
    assert listed["shown"] == 2 and listed["open_items"] == 2
    # The server lists open items oldest first; the session shows the newest first.
    assert "- Add a test (open since the session of 2026-11-28)" in context
    assert context.index("- Add a test (open since the session of 2026-11-28)") < context.index(
        "- Merge the branch (open since the session of 2026-11-27)"
    )
    assert events(env, "coding_read") == [
        ("coding_read", {"unchanged": False, "lessons": 2, "open": 2})
    ]


def test_the_lessons_keep_the_shape_the_listing_gave(env):
    env.server.lessons = [
        served(
            9,
            lesson_type="pitfall",
            git_commit="1a2b3c4",
            files=["src/app.py", ""],
            symbols=[{"name": "src/app.total", "file": "src/app.py"}, "junk"],
        )
    ]
    dataset_id, lessons = env.cm.list_lessons("agent_sessions", [], deadline())
    assert dataset_id == "ds-1"
    assert lessons == [
        {
            "data_id": "id-9",
            "lesson_type": "pitfall",
            "state_key": "footprint:9",
            "session_id": "claude_9",
            "session_date": "2026-11-09",
            "git_commit": "1a2b3c4",
            "files": ["src/app.py"],
            "symbols": [{"name": "src/app.total", "file": "src/app.py"}],
            "created_at": "2026-11-09T10:00:00+00:00",
            "body": "Pricing rule 9: totals are rounded.",
        }
    ]


def test_a_later_process_sends_the_revision_and_reuses_the_kept_answer(env):
    env.cl.at_session_start(SESSION_KEY, str(env.repo))
    env.new_process()
    # The server would now answer differently, but says nothing changed.
    env.server.lessons = []
    items = env.cl.for_prompt(SESSION_KEY, "pricing totals", str(env.repo), deadline())

    assert env.server.reads()[-1] == {
        "dataset_id": "ds-1",
        "project_node_sets": [],
        "if_revision": "rev-1",
    }
    assert len(env.server.reads()) == 2
    assert events(env, "coding_read")[-1][1]["unchanged"] is True
    # ``recall_passages`` is faked empty, so no lesson is relevant: the read is what is pinned.
    assert items == []
    assert [
        item["data_id"] for item in env.cr.read("agent_sessions", [], deadline())["lessons"]
    ] == [
        "id-9",
        "id-8",
    ]

    # A changed project is downloaded again and replaces the kept answer.
    env.new_process()
    env.server.revision, env.server.lessons = "rev-2", [served(10)]
    _, lessons = env.cm.list_lessons("agent_sessions", [], deadline())
    assert [item["data_id"] for item in lessons] == ["id-10"]
    assert env.server.reads()[-1]["if_revision"] == "rev-1"


def test_a_prompt_makes_one_request_for_its_block_and_its_list(env):
    env.cm.build_block("pricing", str(env.repo))
    env.cl.for_prompt(SESSION_KEY, "pricing totals", str(env.repo), deadline())
    assert len(env.server.reads()) == 1


def test_a_file_read_makes_no_request(env):
    env.server.lessons = [served(9, files=["src/app.py"]), served(8, files=["src/old.py"])]
    env.cl.at_session_start(SESSION_KEY, str(env.repo))
    asked = len(env.server.requests)

    env.new_process()
    found = env.cl.for_file(
        SESSION_KEY, str(env.repo), str(env.repo / "src" / "old.py"), deadline()
    )

    assert len(env.server.requests) == asked
    # The file rule is applied here, on the kept lessons.
    assert len(found["lines"]) == 1 and "Pricing rule 8" in found["lines"][0]


def test_a_file_read_before_the_session_read_anything_makes_the_one_request(env, monkeypatch):
    # Another session of the project left an answer; this session has not refreshed it.
    env.server.lessons = [served(9, files=["src/app.py"])]
    env.cr.read("agent_sessions", [], deadline())
    env.new_process()
    monkeypatch.setenv("COGNEE_SESSION_KEY", "another-session")

    found = env.cl.for_file(
        "another-session", str(env.repo), str(env.repo / "src" / "app.py"), deadline()
    )
    assert len(found["lines"]) == 1
    assert env.server.reads()[-1].get("if_revision") == "rev-1" and len(env.server.reads()) == 2

    env.new_process()
    env.cl.for_file("another-session", str(env.repo), str(env.repo / "README.md"), deadline())
    assert len(env.server.reads()) == 2


def test_another_project_or_dataset_does_not_reuse_the_kept_answer(env):
    env.cl.at_session_start(SESSION_KEY, str(env.repo))

    for dataset, project in (("agent_sessions", ["project-other"]), ("other_dataset", [])):
        env.new_process()
        env.scope.dataset, env.scope.project = dataset, project
        before = len(env.server.reads())
        # A file read in a scope this session has not read asks the server, and
        # asks for the whole answer: no revision of another scope is sent.
        env.cl.for_file(SESSION_KEY, str(env.repo), str(env.repo / "src" / "app.py"), deadline())
        assert env.server.reads()[before:] == [
            {"dataset_id": DATASET_IDS[dataset], "project_node_sets": project}
        ]
        assert env.cr.stored("agent_sessions", []) is not None


def test_a_server_without_the_capability_is_read_through_the_listing(env):
    env.server.capabilities = ["coding_distillation_v1"]
    assert env.cl.at_session_start(SESSION_KEY, str(env.repo)) == {}
    paths = [path for path, _ in env.server.requests]
    assert paths[0] == "/health" and ENDPOINT not in paths
    # Once for the lessons, once for the worklist, as before.
    assert paths[1:] == ["/api/v1/datasets/ds-1/data?limit=1000&offset=0"] * 2
    # The verdict is kept: the next process does not ask /health again.
    env.new_process()
    env.cl.at_session_start(SESSION_KEY, str(env.repo))
    assert [path for path, _ in env.server.requests].count("/health") == 1


def test_a_failed_read_shows_nothing_and_logs_once(env):
    env.cl.at_session_start(SESSION_KEY, str(env.repo))  # the capability is known
    env.new_process()
    env.logged.clear()
    env.server.down = True
    asked = len(env.server.requests)

    assert env.cl.at_session_start("s2", str(env.repo)) == {}

    # One request for lessons and worklist, no listing in its place, one line.
    assert env.server.requests[asked:] == [
        (ENDPOINT, {"dataset_id": "ds-1", "project_node_sets": [], "if_revision": "rev-1"})
    ]
    assert env.logged == [("coding_read_failed", {"step": "read", "error": "refused"})]
    assert env.cl.for_prompt("s2", "pricing totals", str(env.repo), deadline()) == []
    assert len(env.logged) == 1


def test_a_server_that_does_not_answer_health_is_neither_kind(env):
    env.server.down = True
    assert env.cl.at_session_start(SESSION_KEY, str(env.repo)) == {}
    assert env.server.requests == [("/health", None)]
    assert env.logged == [("coding_read_failed", {"step": "capability", "error": "refused"})]
    # Nothing was cached: the next process asks again.
    env.new_process()
    env.server.down = False
    assert env.cl.at_session_start(SESSION_KEY, str(env.repo))["shown"] == 2
