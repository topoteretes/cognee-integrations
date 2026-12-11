"""What the lessons code sends to the server (SDK-2027): paths, bodies, the
capability check, and the learning runner. Claude Code only.

``test_coding_lessons.py`` replaces the functions that talk to the server; these
tests keep them and record the requests instead.
"""

from __future__ import annotations

import json
import sys

import pytest

DATASET = "11111111-1111-4111-8111-111111111111"
SCOPE = ["project-shop-0123456789abcdef"]
LESSON = "33333333-3333-4333-8333-333333333333"


@pytest.fixture
def claude(suite):
    if suite.name != "claude-code":
        pytest.skip(f"{suite.name}: lessons are a Claude Code feature")
    return suite


class _Sent(list):
    """``(path, body, method)`` of every request; ``replies`` answers by path."""

    def __init__(self):
        super().__init__()
        self.replies: dict = {}


@pytest.fixture
def sent(cl, monkeypatch):
    import _plugin_common

    log = _Sent()
    replies = log.replies

    def request(path, payload=None, method="POST", **kwargs):
        log.append((path, payload, method))
        return replies.get(path, {})

    monkeypatch.setattr(_plugin_common, "_json_http_request", request)
    return log


@pytest.fixture
def cl(claude, isolated_modules, monkeypatch):
    monkeypatch.setenv("COGNEE_CODING_MEMORY", "true")
    return isolated_modules(claude, "_coding_lessons")


def _project(checkout: str) -> dict:
    return {
        "dataset_id": DATASET,
        "scopes": [SCOPE],
        "name": "shop",
        "root": "/repo/shop",
        "checkout": checkout,
        "branch": "main",
    }


def test_a_lessons_request_sends_its_path_and_body(cl, sent):
    cl.fetch(_project("/repo/shop"), query="retry a job", limit=3, file="")
    assert sent == [
        (
            f"/api/v1/datasets/{DATASET}/lessons",
            {
                "projectNodeSets": SCOPE,
                "query": "retry a job",
                "limit": 3,
                "checkout": "/repo/shop",
            },
            "POST",
        )
    ]


def test_a_remote_server_is_not_sent_the_checkout(cl, sent):
    cl.fetch(_project(""), file="src/queue.py")
    assert sent[0][1] == {"projectNodeSets": SCOPE, "file": "src/queue.py"}


@pytest.mark.parametrize(("local", "checkout"), [(True, "/repo/shop"), (False, "")])
def test_the_project_carries_the_checkout_only_for_a_local_server(cl, monkeypatch, local, checkout):
    import _coding_memory
    import _plugin_common
    import _project_identity

    monkeypatch.setattr(_coding_memory, "_session", lambda: ("claude_s1", "agent_sessions"))
    monkeypatch.setattr(_coding_memory, "resolve_dataset_id", lambda name, deadline: DATASET)
    monkeypatch.setattr(_coding_memory, "project_read_scopes", lambda *a: [SCOPE])
    monkeypatch.setattr(_coding_memory, "git_branch", lambda cwd: "main")
    monkeypatch.setattr(
        _project_identity,
        "identify_project_and_checkout",
        lambda cwd: {"name": "shop", "checkout": "/repo/shop"},
    )
    monkeypatch.setattr(_plugin_common, "service_url_is_local", lambda: local)
    assert cl.project_of("/repo/shop")["checkout"] == checkout


def test_a_use_is_sent_to_its_dataset(cl, sent):
    assert cl._send_uses({LESSON: DATASET}) is True
    assert sent == [(f"/api/v1/datasets/{DATASET}/lessons/use", {"lessonIds": [LESSON]}, "POST")]


@pytest.mark.parametrize(("capabilities", "expected"), [(["coding_lessons_v1"], True), ([], False)])
def test_the_health_capability_decides_support_and_the_verdict_is_cached(
    cl, sent, capabilities, expected
):
    sent.replies["/health"] = {"capabilities": capabilities}
    assert cl.supported(refresh=True) is expected
    assert cl.supported() is expected  # from the cache
    assert [path for path, _body, _method in sent] == ["/health"]


def test_a_server_that_cannot_be_asked_is_unknown(cl, monkeypatch):
    import _plugin_common

    def down(*args, **kwargs):
        raise OSError("connection refused")

    monkeypatch.setattr(_plugin_common, "_json_http_request", down)
    assert cl.supported(refresh=True) is None


def test_the_runner_deletes_its_payload_file_and_improves_once(
    claude, hook_module, monkeypatch, tmp_path
):
    runner = hook_module(claude, "learning-run.py")
    payload = tmp_path / "learn-1.json"
    payload.write_text(json.dumps({"session_id": "s1", "cwd": str(tmp_path)}))
    runs: list = []
    monkeypatch.setattr(runner, "run", lambda data: runs.append(data))
    monkeypatch.setattr(sys, "argv", ["learning-run.py", "--run", str(payload)])
    runner.main()
    assert runs == [{"session_id": "s1", "cwd": str(tmp_path)}]
    assert not payload.exists()


def test_a_local_run_improves_the_session_once(
    claude, hook_module, isolated_modules, monkeypatch, tmp_path
):
    runner = hook_module(claude, "learning-run.py")
    _coding_memory = isolated_modules(claude, "_coding_memory")
    import _plugin_common

    monkeypatch.setattr(runner, "get_session_key", lambda: "key")
    monkeypatch.setattr(_coding_memory, "capture", lambda payload: {})
    monkeypatch.setattr(_coding_memory, "_session", lambda: ("claude_s1", "agent_sessions"))
    monkeypatch.setattr(_coding_memory, "_cloud_spool", lambda: False)
    improves: list = []
    monkeypatch.setattr(
        _plugin_common,
        "run_session_improve_detailed",
        lambda dataset, session, trigger: (
            improves.append((dataset, session, trigger)) or {"ok": True}
        ),
    )
    runner.run({"session_id": "s1", "cwd": str(tmp_path)})
    assert improves == [("agent_sessions", "claude_s1", "signal")]
