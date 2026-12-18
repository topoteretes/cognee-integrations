"""Coding mode of the shared local server, seen from Cursor and Antigravity.

All plugins share one local server. Claude Code and Codex can start it in
coding mode, which makes every other client learn less. Cursor and Antigravity
start it in coding mode only when ``COGNEE_CODING_MEMORY`` is explicitly on,
stamp the mode in the server pidfile, read a running server's mode from
``/health`` (falling back to the pidfile), and say at session start when the
shared server runs coding mode they did not ask for.
"""

from __future__ import annotations

import io
import json
import os
import sys

import pytest

HOSTS = {"cursor": "Cursor", "antigravity": "Antigravity"}
SERVER_VARS = ("DISTILLATION_MODE", "AUTO_FEEDBACK", "ACCEPT_LOCAL_FILE_PATH")
FEEDBACK_CLAUSE = "it doesn't learn from feedback on its answers, and "


@pytest.fixture
def session_start(suite, hook_module, monkeypatch):
    if suite.name not in HOSTS:
        pytest.skip("Cursor and Antigravity only")
    module = hook_module(suite, "session-start.py")
    monkeypatch.setattr(module, "hook_log", lambda *a, **k: None)
    monkeypatch.setenv("COGNEE_PRESENCE_REPROBE_DELAY", "0.05")
    return module


@pytest.fixture
def pc(session_start, monkeypatch):
    """The ``_plugin_common`` the session-start module is bound to."""
    module = sys.modules["_plugin_common"]
    monkeypatch.setattr(module, "hook_log", lambda *a, **k: None)
    # The test process stands in for the server: alive, and "looks like" it.
    monkeypatch.setattr(module, "_pid_looks_like_server", lambda pid: True)
    for var in SERVER_VARS:
        monkeypatch.delenv(var, raising=False)
    monkeypatch.delenv("COGNEE_CODING_MEMORY", raising=False)
    return module


def _port(url: str) -> int:
    return int(url.rsplit(":", 1)[1])


# --- explicit setting starts coding mode -------------------------------------------------


@pytest.mark.parametrize("value", ["true", " TRUE ", "1", "yes", "On"])
def test_explicit_on_sets_the_server_variables(pc, monkeypatch, value):
    monkeypatch.setenv("COGNEE_CODING_MEMORY", value)
    pc.apply_cognee_env()
    assert os.environ["DISTILLATION_MODE"] == "coding"
    assert os.environ["AUTO_FEEDBACK"] == "false"
    assert os.environ["ACCEPT_LOCAL_FILE_PATH"] == "true"


@pytest.mark.parametrize("value", [None, "false", "0", "off", "", "maybe"])
def test_unset_or_off_sets_none(pc, monkeypatch, value):
    if value is not None:
        monkeypatch.setenv("COGNEE_CODING_MEMORY", value)
    pc.apply_cognee_env()
    assert "DISTILLATION_MODE" not in os.environ
    assert "ACCEPT_LOCAL_FILE_PATH" not in os.environ
    assert os.environ["AUTO_FEEDBACK"] == "true"


def test_explicit_server_setting_wins(pc, monkeypatch):
    monkeypatch.setenv("COGNEE_CODING_MEMORY", "true")
    monkeypatch.setenv("AUTO_FEEDBACK", "true")
    pc.apply_cognee_env()
    assert os.environ["AUTO_FEEDBACK"] == "true"
    assert os.environ["DISTILLATION_MODE"] == "coding"


# --- pidfile stamp -------------------------------------------------------------------------


@pytest.mark.parametrize("coding", [True, False])
def test_pidfile_records_coding_memory(pc, coding):
    pc.write_server_pidfile(8125, os.getpid(), coding_memory=coding)
    assert pc.live_server_record(8125)["coding_memory"] is coding


def test_pidfile_without_the_keyword_has_no_stamp(pc):
    pc.write_server_pidfile(8125, os.getpid())
    assert "coding_memory" not in pc.live_server_record(8125)


@pytest.mark.parametrize("mode, coding", [("coding", True), (None, False)])
def test_spawn_stamps_the_mode(session_start, pc, closed_port_url, monkeypatch, mode, coding):
    if mode:
        monkeypatch.setenv("DISTILLATION_MODE", mode)
    writes: list = []
    spawned: dict = {}

    class _FakeProc:
        pid = 4242

        def poll(self):
            return None

    def fake_popen(argv, **kwargs):
        spawned["env"] = kwargs.get("env")
        return _FakeProc()

    monkeypatch.setattr(session_start, "ensure_cognee_installed", lambda *a, **k: True)
    monkeypatch.setattr(session_start.subprocess, "Popen", fake_popen)
    monkeypatch.setattr(session_start, "_start_console_capture", lambda *a, **k: None)
    monkeypatch.setattr(session_start, "_health_ok", lambda *a, **k: "env" in spawned)
    monkeypatch.setattr(
        session_start, "write_server_pidfile", lambda *a, **k: writes.append((a, k))
    )
    monkeypatch.setattr(
        session_start, "server_presence", lambda *a, **k: (session_start.PRESENCE_ABSENT, {})
    )
    session_start._ensure_local_server_running({"base_url": closed_port_url}, health_timeout=2.0)
    assert writes and writes[0][1]["coding_memory"] is coding


# --- reading the running server's mode ---------------------------------------------------


class _Resp(io.BytesIO):
    status = 200

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _fake_health(monkeypatch, pc, body):
    calls: list = []

    def urlopen(url, timeout=None, **kwargs):
        calls.append((url, timeout))
        if isinstance(body, Exception):
            raise body
        return _Resp(json.dumps(body).encode("utf-8"))

    monkeypatch.setattr(pc.urllib.request, "urlopen", urlopen)
    return calls


@pytest.mark.parametrize(
    "modes, expected",
    [
        ({"distillation": "coding", "auto_feedback": False}, (True, False)),
        ({"distillation": "coding", "auto_feedback": True}, (True, True)),
        ({"distillation": "default", "auto_feedback": True}, (False, True)),
        ({"distillation": "coding"}, (True, None)),
    ],
)
def test_server_mode_reads_health(pc, monkeypatch, modes, expected):
    calls = _fake_health(monkeypatch, pc, {"status": "ready", "modes": modes})
    mode = pc.server_coding_mode(8125)
    assert (mode["coding"], mode["auto_feedback"]) == expected
    assert calls == [("http://127.0.0.1:8125/health", 1.5)]


def test_health_beats_the_pidfile(pc, monkeypatch):
    pc.write_server_pidfile(8125, os.getpid(), coding_memory=True)
    _fake_health(monkeypatch, pc, {"modes": {"distillation": "default"}})
    assert pc.server_coding_mode(8125)["coding"] is False


@pytest.mark.parametrize("body", [{"status": "ready"}, {"modes": {}}, OSError("refused")])
@pytest.mark.parametrize("stamp", [True, False])
def test_server_mode_falls_back_to_the_pidfile(pc, monkeypatch, body, stamp):
    pc.write_server_pidfile(8125, os.getpid(), coding_memory=stamp)
    _fake_health(monkeypatch, pc, body)
    assert pc.server_coding_mode(8125)["coding"] is stamp


def test_server_mode_falls_back_over_a_real_refused_port(pc, closed_port_url):
    port = _port(closed_port_url)
    pc.write_server_pidfile(port, os.getpid(), coding_memory=True)
    assert pc.server_coding_mode(port) == {"coding": True, "auto_feedback": None}


@pytest.mark.parametrize("body", [{"status": "ready"}, OSError("refused")])
def test_server_mode_unknown_without_either(pc, monkeypatch, body):
    pc.write_server_pidfile(8125, os.getpid())  # no stamp
    _fake_health(monkeypatch, pc, body)
    assert pc.server_coding_mode(8125)["coding"] is None
    pc.clear_server_pidfile(8125)
    assert pc.server_coding_mode(8125)["coding"] is None


# --- the session-start note --------------------------------------------------------------


def _with_mode(monkeypatch, pc, coding, auto_feedback):
    monkeypatch.setattr(
        pc,
        "server_coding_mode",
        lambda port: {"coding": coding, "auto_feedback": auto_feedback},
    )


@pytest.mark.parametrize("auto_feedback", [False, None])
def test_note_on_a_coding_server_names_the_cost(
    suite, session_start, pc, monkeypatch, auto_feedback
):
    _with_mode(monkeypatch, pc, True, auto_feedback)
    result = session_start._apply_coding_server_notice({"keep": 1})
    host = HOSTS[suite.name]
    expected = (
        "Cognee · the shared Cognee server runs in coding mode, started by a Claude Code "
        f"or Codex session, so {host}'s memory learns less while it runs: {FEEDBACK_CLAUSE}it "
        "adds new lessons only when a session ends. To change that, set "
        "COGNEE_CODING_MEMORY=false in ~/.cognee/.env and close every session that uses "
        "Cognee; the next session starts the server in normal mode."
    )
    assert result["systemMessage"] == expected
    assert result["hookSpecificOutput"]["systemMessage"] == expected
    assert result["keep"] == 1


def test_note_drops_the_feedback_clause_when_feedback_is_on(session_start, pc, monkeypatch):
    _with_mode(monkeypatch, pc, True, True)
    message = session_start._apply_coding_server_notice({})["systemMessage"]
    assert "coding mode" in message
    assert FEEDBACK_CLAUSE not in message
    assert "learns less while it runs: it adds new lessons only when a session ends" in message


def test_note_appends_to_an_existing_message(session_start, pc, monkeypatch):
    _with_mode(monkeypatch, pc, True, False)
    result = session_start._apply_coding_server_notice({"systemMessage": "first"})
    assert result["systemMessage"].startswith("first\n\nCognee · the shared Cognee server")


@pytest.mark.parametrize("coding", [False, None])
def test_no_note_without_a_coding_server(session_start, pc, monkeypatch, coding):
    _with_mode(monkeypatch, pc, coding, False)
    assert session_start._apply_coding_server_notice({}) == {}


def test_no_note_when_this_plugin_asked_for_coding_mode(session_start, pc, monkeypatch):
    monkeypatch.setenv("COGNEE_CODING_MEMORY", "true")
    _with_mode(monkeypatch, pc, True, False)
    assert session_start._apply_coding_server_notice({}) == {}


def test_no_note_in_cloud_mode(session_start, pc, monkeypatch):
    monkeypatch.setenv("COGNEE_BASE_URL", "https://tenant.example.com")
    _with_mode(monkeypatch, pc, True, False)
    assert session_start._apply_coding_server_notice({}) == {}


def test_note_from_the_pidfile_stamp_end_to_end(session_start, pc, closed_port_url, monkeypatch):
    """No mocks on the mode: refused /health, then the pidfile stamp says coding."""
    monkeypatch.setenv("COGNEE_BASE_URL", closed_port_url)
    pc.write_server_pidfile(_port(closed_port_url), os.getpid(), coding_memory=True)
    message = session_start._apply_coding_server_notice({})["systemMessage"]
    assert "runs in coding mode" in message
    assert FEEDBACK_CLAUSE in message


def test_errors_show_nothing(session_start, pc, monkeypatch):
    def boom(port):
        raise RuntimeError("broken")

    monkeypatch.setattr(pc, "server_coding_mode", boom)
    assert session_start._apply_coding_server_notice({"a": 1}) == {"a": 1}


def test_errors_in_config_show_nothing(session_start, pc, monkeypatch):
    def boom():
        raise RuntimeError("broken")

    monkeypatch.setattr(session_start, "load_config", boom)
    assert session_start._apply_coding_server_notice({}) == {}
