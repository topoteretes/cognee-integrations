"""The prompt store hook asks the server who the user is only when it uses the answer.

``store-user-prompt.py`` called ``load_resolved()`` with its defaults before it wrote
anything: connections/me, then users/me, with 15 s and 10 s timeouts. On a busy
local server that took 6 to 25 s on every prompt, and the pending prompt was
written only afterwards. The answer has two users: a watcher being started (the
user id) and the credits of a remote server (the tenant id). Same rule as the
capture hooks (``test_store_hook_no_identity_probe``).
"""

from __future__ import annotations

import asyncio

import pytest

_PROMPT = "What did we decide about the API?"


@pytest.fixture
def store(suite, hook_module, monkeypatch):
    if suite.name != "claude-code":
        pytest.skip("Claude Code's prompt store hook")
    module = hook_module(suite, "store-user-prompt.py")
    steps: list = []

    def load_resolved(**kwargs):
        steps.append(("load_resolved", kwargs))
        return {"session_id": "sid", "dataset": "ds", "user_id": "uid", "tenant_id": "tid"}

    def popen(command, **kwargs):
        steps.append(("watcher_started", command[-1]))

    monkeypatch.delenv("COGNEE_IDLE_DISABLED", raising=False)
    monkeypatch.setattr(module, "load_resolved", load_resolved)
    monkeypatch.setattr(module, "load_config", lambda: {})
    monkeypatch.setattr(module, "cloud_enabled", lambda *args: False)
    monkeypatch.setattr(module, "coding_memory_enabled", lambda: False)
    monkeypatch.setattr(module, "resolve_runtime_mode", lambda: {"mode": "http", "base_url": ""})
    monkeypatch.setattr(module, "touch_activity", lambda: None)
    monkeypatch.setattr(module, "hook_log", lambda *a, **k: None)
    monkeypatch.setattr(module, "notify", lambda *a, **k: None)
    monkeypatch.setattr(module, "bump_save_counter", lambda *a, **k: None)
    monkeypatch.setattr(module, "server_usable", lambda *a, **k: True)
    monkeypatch.setattr(module, "drain_warmup_entries", lambda *a, **k: None)
    monkeypatch.setattr(
        module, "remember_pending_prompt", lambda *a, **k: steps.append(("pending", a[1]))
    )
    monkeypatch.setattr(
        module, "refresh_credits", lambda **kwargs: steps.append(("credits", kwargs))
    )
    monkeypatch.setattr(module.subprocess, "Popen", popen)
    monkeypatch.setattr(module, "_watcher_alive", lambda: True)
    monkeypatch.setattr(module, "service_url_is_local", lambda *a: True)
    module.steps = steps
    return module


def _identity_requests(store) -> list:
    return [step for step in store.steps if step == ("load_resolved", {})]


def test_local_server_with_a_running_watcher_is_not_asked(store):
    asyncio.run(store._store(_PROMPT, {}))
    assert store.steps == [("load_resolved", {"identity": False}), ("pending", _PROMPT)]


def test_a_started_watcher_gets_the_user_after_the_prompt_is_pending(store, monkeypatch):
    monkeypatch.setattr(store, "_watcher_alive", lambda: False)
    asyncio.run(store._store(_PROMPT, {}))
    names = [step[0] for step in store.steps]
    assert names == ["load_resolved", "pending", "load_resolved", "watcher_started"]
    assert len(_identity_requests(store)) == 1
    assert '"user_id": "uid"' in store.steps[-1][1]


def test_remote_server_credits_get_the_tenant_after_the_prompt_is_pending(store, monkeypatch):
    monkeypatch.setattr(store, "service_url_is_local", lambda *a: False)
    asyncio.run(store._store(_PROMPT, {}))
    assert store.steps == [
        ("load_resolved", {"identity": False}),
        ("pending", _PROMPT),
        ("load_resolved", {}),
        ("credits", {"tenant_id": "tid"}),
    ]


def test_the_server_is_asked_once_for_both_answers(store, monkeypatch):
    monkeypatch.setattr(store, "_watcher_alive", lambda: False)
    monkeypatch.setattr(store, "service_url_is_local", lambda *a: False)
    asyncio.run(store._store(_PROMPT, {}))
    assert len(_identity_requests(store)) == 1
    assert store.steps[-1] == ("credits", {"tenant_id": "tid"})
