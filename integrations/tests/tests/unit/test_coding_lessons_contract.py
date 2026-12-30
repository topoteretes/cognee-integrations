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
        lambda cwd: {"key": "shop", "name": "shop", "checkout": "/repo/shop"},
    )
    monkeypatch.setattr(_plugin_common, "service_url_is_local", lambda: local)
    assert cl.project_of("/repo/shop")["checkout"] == checkout


OTHER_DATASET = "22222222-2222-4222-8222-222222222222"
THIRD_DATASET = "44444444-4444-4444-8444-444444444444"
KEY = "github.com/acme/shop"


@pytest.fixture
def learning(cl, sent, monkeypatch, temp_home, tmp_path):
    """A coding session in project ``shop`` whose recall is auto unless a test pins it."""
    import _plugin_common
    import _project_identity

    monkeypatch.setattr(_plugin_common, "auto_recall_active", lambda *a: True)
    monkeypatch.setattr(cl, "_session_folder", lambda: str(tmp_path))
    monkeypatch.setattr(
        _project_identity,
        "identify_project_and_checkout",
        lambda cwd: {"key": KEY, "name": "shop", "checkout": "/repo/shop"},
    )
    return cl


def test_a_later_session_knows_the_other_datasets_its_project_learned_in(learning, sent):
    learning.note_learning_dataset(OTHER_DATASET)
    learning.note_learning_dataset(DATASET)
    assert learning._other_datasets(KEY, DATASET) == [OTHER_DATASET]
    assert learning._other_datasets(KEY, OTHER_DATASET) == [DATASET]
    assert learning._other_datasets("github.com/acme/another", DATASET) == []
    # From this machine's record: no request, not even to list the datasets.
    assert sent == []


def test_a_project_that_learned_in_one_dataset_has_no_other(learning):
    learning.note_learning_dataset(DATASET)
    assert learning._other_datasets(KEY, DATASET) == []


def test_while_recall_is_restricted_no_other_dataset_is_read(learning, monkeypatch):
    import _plugin_common

    learning.note_learning_dataset(OTHER_DATASET)
    monkeypatch.setattr(_plugin_common, "auto_recall_active", lambda *a: False)
    assert learning._other_datasets(KEY, DATASET) == []


def test_the_last_datasets_learned_in_are_kept_newest_first(learning, monkeypatch):
    import uuid

    ids = [str(uuid.UUID(int=number)) for number in range(1, learning.CROSS_DATASETS + 3)]
    now = learning.time.time()
    for number, dataset_id in enumerate(ids):
        monkeypatch.setattr(learning.time, "time", lambda number=number: now + number)
        learning.note_learning_dataset(dataset_id)
    assert learning._other_datasets(KEY, DATASET) == ids[::-1][: learning.CROSS_DATASETS]


def test_a_dataset_named_by_name_is_recorded_by_its_id(learning, monkeypatch):
    import _coding_memory

    monkeypatch.setattr(_coding_memory, "resolve_dataset_id", lambda name, deadline: OTHER_DATASET)
    learning.note_learning_dataset("lab")
    assert learning._other_datasets(KEY, DATASET) == [OTHER_DATASET]


def test_the_datasets_of_another_server_are_not_this_servers(learning, monkeypatch):
    learning.note_learning_dataset(OTHER_DATASET)
    monkeypatch.setattr(learning, "_server", lambda: "https://another.example")
    assert learning._other_datasets(KEY, DATASET) == []
    learning.note_learning_dataset(THIRD_DATASET)
    assert learning._other_datasets(KEY, DATASET) == [THIRD_DATASET]


def test_a_run_outside_a_coding_session_records_nothing(learning, monkeypatch):
    monkeypatch.setattr(learning, "_session_folder", lambda: "")
    learning.note_learning_dataset(OTHER_DATASET)
    assert learning._other_datasets(KEY, DATASET) == []


@pytest.mark.parametrize(
    ("setting", "answer", "recorded"),
    [("true", {"status": "started"}, True), ("true", {}, False), ("false", {"ok": 1}, False)],
)
def test_an_improve_that_reached_the_server_records_its_dataset(
    learning, sent, monkeypatch, setting, answer, recorded
):
    """Every learning run of a local or self-hosted server goes through this submit:
    a turn's signal, the automatic one, the end of the session, a sync and a switch."""
    import _plugin_common

    monkeypatch.setenv("COGNEE_CODING_MEMORY", setting)
    monkeypatch.setattr(_plugin_common, "dataset_id_for", lambda name, *a: OTHER_DATASET)
    sent.replies["/api/v1/improve"] = answer
    _plugin_common.improve_session_via_http("lab", "session")
    assert learning._other_datasets(KEY, DATASET) == ([OTHER_DATASET] if recorded else [])


@pytest.mark.parametrize("coding", [True, False])
def test_the_cloud_workers_improve_records_its_dataset(learning, sent, monkeypatch, coding):
    # Imported, not isolated again: the worker must send through the recorded request.
    import _cloud_worker as worker
    import _plugin_common

    assert _plugin_common._json_http_request.__name__ == "request"
    monkeypatch.setattr(_plugin_common, "dataset_id_for", lambda name, *a: OTHER_DATASET)
    sent.replies["/api/v1/improve"] = {"status": "completed"}
    item = {"host_key": "host-1", "dataset": "lab", "session_id": "session", "coding": coding}
    assert worker.submit_improve(item) == {"status": "completed"}
    assert learning._other_datasets(KEY, DATASET) == ([OTHER_DATASET] if coding else [])


def test_the_project_names_its_key_and_the_other_datasets(learning, monkeypatch):
    import _coding_memory

    monkeypatch.setattr(_coding_memory, "_session", lambda: ("claude_s1", "agent_sessions"))
    monkeypatch.setattr(_coding_memory, "resolve_dataset_id", lambda name, deadline: DATASET)
    monkeypatch.setattr(_coding_memory, "project_read_scopes", lambda *a: [SCOPE])
    monkeypatch.setattr(_coding_memory, "git_branch", lambda cwd: "main")
    learning.note_learning_dataset(OTHER_DATASET)
    project = learning.project_of("/repo/shop")
    assert (project["key"], project["other_dataset_ids"]) == (KEY, [OTHER_DATASET])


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
