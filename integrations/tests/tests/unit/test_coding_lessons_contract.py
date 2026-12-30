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
OTHER_DATASET = "22222222-2222-4222-8222-222222222222"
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


def _a_session_in_shop(monkeypatch, dataset: str = "agent_sessions") -> None:
    import _coding_memory
    import _project_identity

    monkeypatch.setenv("COGNEE_SESSION_KEY", "session-lessons-1")
    monkeypatch.setattr(_coding_memory, "_session", lambda: ("claude_s1", dataset))
    monkeypatch.setattr(_coding_memory, "project_read_scopes", lambda *a: [SCOPE])
    monkeypatch.setattr(_coding_memory, "git_branch", lambda cwd: "main")
    monkeypatch.setattr(
        _project_identity,
        "identify_project_and_checkout",
        lambda cwd: {"name": "shop", "checkout": "/repo/shop"},
    )


def _paths(sent) -> list:
    return [path for path, _body, _method in sent]


def test_a_session_asks_for_the_id_of_its_dataset_once(cl, sent, monkeypatch):
    """Without shared memory the launch record has no id, and every prompt and
    every first read listed the datasets before it asked for lessons."""
    _a_session_in_shop(monkeypatch)
    sent.replies["/api/v1/datasets"] = [{"id": DATASET, "name": "agent_sessions"}]

    assert cl.project_of("/repo/shop")["dataset_id"] == DATASET
    assert cl.project_of("/repo/shop")["dataset_id"] == DATASET

    assert _paths(sent) == ["/api/v1/datasets"]


def test_a_switch_to_another_dataset_asks_for_its_id(cl, sent, monkeypatch):
    _a_session_in_shop(monkeypatch)
    sent.replies["/api/v1/datasets"] = [
        {"id": DATASET, "name": "agent_sessions"},
        {"id": OTHER_DATASET, "name": "lab"},
    ]
    assert cl.project_of("/repo/shop")["dataset_id"] == DATASET

    _a_session_in_shop(monkeypatch, "lab")

    assert cl.project_of("/repo/shop")["dataset_id"] == OTHER_DATASET
    assert cl.project_of("/repo/shop")["dataset_id"] == OTHER_DATASET
    assert _paths(sent) == ["/api/v1/datasets"] * 2


def test_an_id_the_server_refuses_is_asked_for_again(cl, sent, monkeypatch):
    """403 is the server's answer for a dataset that is gone or that this key may
    not read: the id the session keeps is then not used again."""
    import urllib.error

    import _plugin_common

    _a_session_in_shop(monkeypatch)
    sent.replies["/api/v1/datasets"] = [{"id": DATASET, "name": "agent_sessions"}]
    project = cl.project_of("/repo/shop")
    answer = _plugin_common._json_http_request

    def refuse(path, payload=None, method="POST", **kwargs):
        if path.endswith("/lessons"):
            raise urllib.error.HTTPError(path, 403, "Forbidden", None, None)
        return answer(path, payload, method, **kwargs)

    monkeypatch.setattr(_plugin_common, "_json_http_request", refuse)
    with pytest.raises(urllib.error.HTTPError):
        cl.fetch(project, limit=3)
    cl.project_of("/repo/shop")

    assert _paths(sent) == ["/api/v1/datasets"] * 2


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


@pytest.fixture
def learning_run(claude, hook_module, isolated_modules, monkeypatch, tmp_path):
    """The runner of a local session, with the drain and the improve recorded as
    ``steps``; ``drains`` are the answers the drain gives, in order (then ``(0, 0)``)."""
    runner = hook_module(claude, "learning-run.py")
    _coding_memory = isolated_modules(claude, "_coding_memory")
    import _plugin_common

    monkeypatch.setattr(runner, "get_session_key", lambda: "key")
    monkeypatch.setattr(runner, "_DRAIN_POLL_SECONDS", 0.01)
    monkeypatch.setattr(_coding_memory, "capture", lambda payload: {})
    monkeypatch.setattr(_coding_memory, "_session", lambda: ("claude_s1", "agent_sessions"))
    monkeypatch.setattr(_coding_memory, "_cloud_spool", lambda: False)
    monkeypatch.setattr(_plugin_common, "_DRAIN_LOCK", tmp_path / "drain.lock")
    runner.steps, runner.drains, runner.lock = [], [], _plugin_common._DRAIN_LOCK

    def drain(dataset, session, budget_seconds=None):
        runner.steps.append(("drain", runner.lock.exists()))
        return runner.drains.pop(0) if runner.drains else (0, 0)

    def improve(dataset, session, trigger):
        runner.steps.append(("improve", runner.lock.exists()))
        return {"ok": True}

    monkeypatch.setattr(_plugin_common, "drain_warmup_entries", drain)
    monkeypatch.setattr(_plugin_common, "run_session_improve_detailed", improve)
    runner.go = lambda: runner.run({"session_id": "s1", "cwd": str(tmp_path)})
    return runner


def test_a_run_waits_for_the_drain_a_hook_is_running(learning_run):
    """Seen in a real session: the run started while a hook of the same turn drained
    the queue, was refused the drain lock, learned without the 54 entries the hook
    sent 8 s later and was logged as failed (``incomplete_drain``)."""
    import threading

    learning_run.lock.write_text("held by a hook")
    threading.Timer(0.3, learning_run.lock.unlink).start()
    learning_run.go()
    # Nothing was drained or learned while the hook held the lock.
    assert learning_run.steps == [("drain", False), ("improve", False)]


def test_a_run_refused_the_lock_by_a_later_hook_drains_again(learning_run):
    def lost_the_race(dataset, session, budget_seconds=None):
        # Another hook took the lock first: the whole queue is reported as remaining.
        learning_run.lock.write_text("held by a hook")
        import threading

        threading.Timer(0.2, learning_run.lock.unlink).start()
        return (0, 5)

    import _plugin_common

    rest = _plugin_common.drain_warmup_entries
    calls: list = []

    def drain(dataset, session, budget_seconds=None):
        calls.append(budget_seconds)
        return (lost_the_race if len(calls) == 1 else rest)(dataset, session, budget_seconds)

    _plugin_common.drain_warmup_entries = drain
    learning_run.go()
    assert len(calls) == 2 and all(0 < left <= 120.0 for left in calls)
    assert learning_run.steps == [("drain", False), ("improve", False)]


def test_a_queue_that_stays_for_another_reason_is_left_to_the_improve(learning_run):
    """A failed send or a backed-off session: no drain is running, so there is nothing
    to wait for. The improve drains again and reports what remains, as before."""
    learning_run.drains[:] = [(0, 5)]
    learning_run.go()
    assert learning_run.steps == [("drain", False), ("improve", False)]


def test_a_lock_nobody_holds_any_more_is_not_waited_for(learning_run):
    import os
    import time

    import _plugin_common

    learning_run.lock.write_text("left behind")
    old = time.time() - _plugin_common._DRAIN_LOCK_STALE_SECONDS - 5
    os.utime(learning_run.lock, (old, old))
    start = time.monotonic()
    learning_run.go()
    assert time.monotonic() - start < 5
    assert learning_run.steps == [("drain", True), ("improve", True)]


def test_a_run_stops_waiting_when_the_detached_drain_time_is_spent(learning_run, monkeypatch):
    monkeypatch.setenv("COGNEE_DRAIN_BUDGET_FINAL", "0.2")
    learning_run.lock.write_text("held throughout")
    learning_run.go()
    # The improve still runs, and reports what it could not drain.
    assert learning_run.steps == [("improve", True)]


@pytest.fixture
def two_queued(claude, isolated_modules, monkeypatch, tmp_path):
    """The plugin's own drain, with two entries queued for the session ``s1``."""
    isolated_modules(claude, "_plugin_common")
    import _plugin_common as common

    monkeypatch.setattr(common, "_bridge_file", lambda sid="": tmp_path / "bridge.json")
    monkeypatch.setattr(common, "_DRAIN_LOCK", tmp_path / "drain.lock")
    monkeypatch.setattr(common, "_BUFFER_LOCK", tmp_path / "buffer.lock")
    for question in ("one", "two"):
        common.append_warmup_entry("ds", "s1", {"type": "qa", "question": question, "answer": "a"})
    return common


def test_a_drain_longer_than_the_stale_limit_keeps_its_lock(two_queued, monkeypatch):
    """A detached drain has 120 s and the lock counts as nobody's after 60 s: another
    drain then took it and sent the same entries again."""
    import os
    import time

    taken_over = []

    def send(dataset, session, entry, **options):
        taken_over.append(two_queued._try_acquire_drain_lock())
        # Sending this entry took longer than the lock's limit.
        old = time.time() - two_queued._DRAIN_LOCK_STALE_SECONDS - 5
        os.utime(two_queued._DRAIN_LOCK, (old, old))
        return {}

    monkeypatch.setattr(two_queued, "remember_entry_via_http", send)
    assert two_queued.drain_warmup_entries("ds", "s1", budget_seconds=120) == (2, 0)
    assert taken_over == [False, False]


def test_a_drain_whose_lock_is_gone_still_sends_the_rest(two_queued, monkeypatch):
    sent = []

    def send(dataset, session, entry, **options):
        sent.append(entry["question"])
        two_queued._DRAIN_LOCK.unlink(missing_ok=True)
        return {}

    monkeypatch.setattr(two_queued, "remember_entry_via_http", send)
    assert two_queued.drain_warmup_entries("ds", "s1", budget_seconds=120) == (2, 0)
    assert sent == ["one", "two"]
