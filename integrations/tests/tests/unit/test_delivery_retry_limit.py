"""A local server that stays down is retried for five minutes, then left alone.

``server_usable`` is what every write hook asks before it sends. During an
outage it probes ``/health`` (at most every ten seconds). These tests pin the
limit on that: after ``delivery_retry_seconds`` of failed probes the session
stops probing, so hooks buffer at once; the next session start tries again;
nothing buffered is touched. The probe is faked at ``server_health_ok``.
"""

from __future__ import annotations

import json

import pytest

URL = "http://localhost:8011"


@pytest.fixture
def pc(suite, isolated_modules, monkeypatch):
    if suite.name != "claude-code":
        pytest.skip("the retry limit ships with Claude Code")
    module = isolated_modules(suite, "_plugin_common")
    module.clock = [1_000_000.0]
    module.probes = []
    module.logged = []
    module.healthy = False

    class _Now:
        @staticmethod
        def now(tz=None):
            return _Stamp(module.clock[0])

    class _Stamp:
        def __init__(self, value):
            self.value = value

        def timestamp(self):
            return self.value

    def probe(url, timeout=1.0):
        module.probes.append(module.clock[0])
        return module.healthy

    monkeypatch.setattr(module, "datetime", _Now)
    monkeypatch.setattr(module, "server_health_ok", probe)
    monkeypatch.setattr(module, "server_ready_hint", lambda url="": False)
    monkeypatch.setattr(module, "mark_server_ready", lambda url="": None)
    monkeypatch.setattr(module, "hook_log", lambda *a: module.logged.append(a))
    monkeypatch.delenv("COGNEE_DELIVERY_RETRY_SECONDS", raising=False)
    return module


def ask(pc, after: float) -> bool:
    pc.clock[0] += after
    return pc.server_usable(URL)


def test_a_down_server_is_probed_for_five_minutes_then_left_alone(pc):
    assert not ask(pc, 0)
    for _ in range(29):  # every ten seconds up to 290 s
        assert not ask(pc, 10)
    assert len(pc.probes) == 30 and pc.logged == []

    assert not ask(pc, 10)  # 300 s down: the last probe, and the session stops
    assert len(pc.probes) == 31
    assert pc.logged == [("delivery_retry_stopped", {"down_seconds": 300, "limit": 300.0})]

    for _ in range(50):  # the rest of the session: no probe, no second log line
        assert not ask(pc, 60)
    assert len(pc.probes) == 31 and len(pc.logged) == 1


def test_the_next_session_start_tries_again(pc):
    assert not ask(pc, 0)
    assert not ask(pc, 400)
    assert not ask(pc, 60)
    probes = len(pc.probes)

    pc.reset_delivery_retries()
    assert not ask(pc, 1)  # tried again, and a new five minutes begin
    assert len(pc.probes) == probes + 1
    assert not ask(pc, 290)
    assert len(pc.probes) == probes + 2 and len(pc.logged) == 1

    pc.reset_delivery_retries()
    pc.healthy = True
    assert ask(pc, 1)
    assert not pc._PROBE_FAIL_MEMO.exists()


def test_a_server_that_comes_back_within_the_limit_ends_the_outage(pc):
    assert not ask(pc, 0)
    assert not ask(pc, 200)
    pc.healthy = True
    assert ask(pc, 10)
    pc.healthy = False
    assert not ask(pc, 10)  # a new outage: its five minutes start here
    assert not ask(pc, 250)
    assert pc.logged == []


def test_the_limit_is_per_server_and_configurable(pc, monkeypatch):
    monkeypatch.setenv("COGNEE_DELIVERY_RETRY_SECONDS", "30")
    assert not ask(pc, 0)
    assert not ask(pc, 30)
    assert pc.logged[0][1]["limit"] == 30.0
    probes = len(pc.probes)
    # Another server is not held back by this one's outage.
    pc.clock[0] += 60
    assert not pc.server_usable("http://localhost:9999")
    assert len(pc.probes) == probes + 1
    assert json.loads(pc._PROBE_FAIL_MEMO.read_text())["stopped"] is False


def test_stopping_keeps_what_is_buffered(pc):
    pc.append_warmup_entry("agent_sessions", "claude_s1", {"type": "qa", "question": "q"})
    before = pc._bridge_file("claude_s1").read_text()
    assert not ask(pc, 0)
    assert not ask(pc, 400)
    assert not ask(pc, 60)
    assert pc._bridge_file("claude_s1").read_text() == before
