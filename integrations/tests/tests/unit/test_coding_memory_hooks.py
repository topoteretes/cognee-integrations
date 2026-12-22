"""Coding memory (SDK-1336) at SessionStart and the shared local server's mode.

A shared local server keeps the distillation mode it booted with; a session that
joins it learns that mode from the server pidfile and says so when it differs
from its own setting (it never restarts the shared server). In coding mode,
SessionStart keeps what other parts put in the model's context (an offline
instruction, the sync notice) and appends the lessons block after a compaction.
"""

from __future__ import annotations

import asyncio
import importlib
import io
import json
import os
import shutil
import subprocess
import sys
import time

import pytest
from utils.coding_memory import SESSION_KEY, require_coding


@pytest.fixture
def session_start(suite, hook_module, monkeypatch):
    require_coding(suite)
    module = hook_module(suite, "session-start.py")
    monkeypatch.setattr(module, "hook_log", lambda *a, **k: None)
    monkeypatch.setenv("COGNEE_PRESENCE_REPROBE_DELAY", "0.05")
    return module


@pytest.fixture
def pc(session_start, monkeypatch):
    """The ``_plugin_common`` the session-start module is bound to."""
    module = sys.modules["_plugin_common"]
    # The test process stands in for the server: alive, and "looks like" it.
    monkeypatch.setattr(module, "_pid_looks_like_server", lambda pid: True)
    return module


@pytest.fixture
def cm(session_start, monkeypatch):
    """``_coding_memory`` with the server check and the background spawn faked."""
    module = importlib.import_module("_coding_memory")
    monkeypatch.setattr(module, "check_server_support", lambda **k: {"ok": True})
    spawned: list = []
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **k: spawned.append(a))
    module.spawned = spawned
    return module


def _port(url: str) -> int:
    return int(url.rsplit(":", 1)[1])


# --- the pidfile records the spawn's mode ------------------------------------------------


def _spawn(session_start, closed_port_url, monkeypatch) -> list:
    """Drive the boot point with uvicorn faked; return the pidfile write calls."""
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
    return writes


@pytest.mark.parametrize("mode, coding", [("coding", True), (None, False)])
def test_spawn_records_the_distillation_mode(
    session_start, closed_port_url, monkeypatch, mode, coding
):
    if mode:
        monkeypatch.setenv("DISTILLATION_MODE", mode)
    else:
        monkeypatch.delenv("DISTILLATION_MODE", raising=False)
    writes = _spawn(session_start, closed_port_url, monkeypatch)
    assert writes and writes[0][1]["coding_memory"] is coding


# --- the note when a session joins a running server ---------------------------------------


def _join(session_start, closed_port_url, monkeypatch, *, coding: bool) -> dict:
    """Run ``_start`` against an already-running local server (heavy path faked)."""
    # Explicit both ways: a localhost URL is local mode, where Claude Code's default is on.
    monkeypatch.setenv("COGNEE_CODING_MEMORY", "true" if coding else "false")
    monkeypatch.setenv("COGNEE_BASE_URL", closed_port_url)
    monkeypatch.setattr(
        session_start, "server_presence", lambda *a, **k: (session_start.PRESENCE_READY, {})
    )

    async def fake_heavy(*a, **k):
        return "", "", True

    monkeypatch.setattr(session_start, "_run_heavy", fake_heavy)
    monkeypatch.setattr(session_start, "_spawn_idle_watcher", lambda *a, **k: None)
    monkeypatch.setattr(session_start, "_spawn_exit_watcher", lambda *a, **k: None)
    return asyncio.run(session_start._start({"session_id": "s1", "source": "startup"}))


def _messages(result: dict) -> str:
    return str(result.get("systemMessage") or "") + "\n" + json.dumps(result)


def test_coding_session_on_a_normal_server_is_told(session_start, pc, closed_port_url, monkeypatch):
    pid = os.getpid()
    pc.write_server_pidfile(_port(closed_port_url), pid, coding_memory=False)
    result = _join(session_start, closed_port_url, monkeypatch, coding=True)
    note = result["systemMessage"]
    assert "this session expects a Cognee server in coding mode" in note
    assert f"(pid {pid}) was started in normal mode" in note
    assert f"`kill {pid}`" in note
    _assert_lasting_fix(note)
    assert "wasn't started by the plugin" not in note
    assert result["hookSpecificOutput"]["systemMessage"].endswith(note.split("\n\n")[-1])


def test_normal_session_on_a_coding_server_is_told(session_start, pc, closed_port_url, monkeypatch):
    pid = os.getpid()
    pc.write_server_pidfile(_port(closed_port_url), pid, coding_memory=True)
    result = _join(session_start, closed_port_url, monkeypatch, coding=False)
    note = result["systemMessage"]
    assert "this session expects a Cognee server in normal mode" in note
    assert f"(pid {pid}) was started in coding memory mode" in note
    assert f"`kill {pid}`" in note
    _assert_lasting_fix(note)


def _assert_lasting_fix(note: str) -> None:
    """The note names the one setting that ends a mismatch, for every plugin, and no
    longer promises which mode the next session picks."""
    assert "keeps the mode of the session that started it" in note
    assert "COGNEE_CODING_MEMORY=true for coding mode" in note
    assert "COGNEE_CODING_MEMORY=false for normal mode" in note
    assert "~/.cognee/.env" in note
    assert "starts it in that mode" in note
    assert "next session starts it in coding mode" not in note
    assert "next session starts it in normal mode" not in note


@pytest.mark.parametrize("coding", [True, False])
def test_matching_modes_give_no_note(session_start, pc, closed_port_url, monkeypatch, coding):
    pc.write_server_pidfile(_port(closed_port_url), os.getpid(), coding_memory=coding)
    result = _join(session_start, closed_port_url, monkeypatch, coding=coding)
    messages = _messages(result)
    # Every mode note names how the server was started and how to restart it.
    assert "was started" not in messages and "`kill " not in messages


def test_unknown_server_mode_is_quiet_for_a_normal_session(
    session_start, pc, closed_port_url, monkeypatch
):
    pc.write_server_pidfile(_port(closed_port_url), os.getpid())
    result = _join(session_start, closed_port_url, monkeypatch, coding=False)
    assert "coding mode" not in _messages(result)


def test_no_pidfile_says_shut_down_and_restart(session_start, pc, closed_port_url, monkeypatch):
    # A live local server with no pidfile record was not started by the plugin:
    # it never stops on its own when the sessions close.
    result = _join(session_start, closed_port_url, monkeypatch, coding=True)
    note = result["systemMessage"]
    assert "wasn't started by the plugin" in note
    assert "Shut it down and restart the plugin" in note
    assert "stops on its own" not in note
    assert "COGNEE_BASE_URL" not in note
    assert "unknown whether it runs coding mode" in note


def test_older_pidfile_keeps_the_close_sessions_advice(
    session_start, pc, closed_port_url, monkeypatch
):
    # An older pidfile (no coding_memory field): a server started elsewhere.
    pc.write_server_pidfile(_port(closed_port_url), os.getpid())
    note = _join(session_start, closed_port_url, monkeypatch, coding=True)["systemMessage"]
    assert "unknown whether it runs coding mode" in note
    assert "stops on its own" in note
    assert "wasn't started by the plugin" not in note


# --- a server the plugin did not start: its mode is read from its process ----------------

_LISTENER = (
    "import socket, sys, time\n"
    "s = socket.socket(); s.bind(('127.0.0.1', 0)); s.listen()\n"
    "print(s.getsockname()[1], flush=True); time.sleep(60)\n"
)


@pytest.fixture
def unowned_server(tmp_path):
    """Start a listener standing in for a hand-started server: ``start(env_file,
    environ)`` writes ``.env`` (when given) into a project directory, starts the
    listener there with that environment and returns its port."""
    if sys.platform.startswith("win") or not shutil.which("lsof"):
        pytest.skip("reads the server process with lsof")
    children: list = []

    def start(env_file: str | None, environ: dict | None = None) -> int:
        project = tmp_path / "server"
        (project / ".git").mkdir(parents=True)  # the project root bounds the .env search
        if env_file is not None:
            (project / ".env").write_text(env_file, encoding="utf-8")
        env = {"PATH": os.environ.get("PATH", ""), "HOME": str(tmp_path), **(environ or {})}
        child = subprocess.Popen(
            [sys.executable, "-c", _LISTENER],
            cwd=project,
            env=env,
            stdout=subprocess.PIPE,
            text=True,
        )
        children.append(child)
        return int(child.stdout.readline())

    yield start
    for child in children:
        child.kill()
        child.wait()


@pytest.mark.parametrize(
    "env_file, environ, expected",
    [
        ("DISTILLATION_MODE=coding\nAUTO_FEEDBACK=false\n", None, True),
        ('export DISTILLATION_MODE="coding"  \n', None, True),
        ("DISTILLATION_MODE=coding # the plugin's mode\n", None, True),
        ("LLM_MODEL=x\n", {"DISTILLATION_MODE": "coding"}, True),
        ("LLM_MODEL=x\n", None, False),
        # The .env wins over the process environment, as it does in cognee.
        ("DISTILLATION_MODE=\n", {"DISTILLATION_MODE": "coding"}, False),
        # No .env up to the project root: cognee looks beside its package.
        (None, {"DISTILLATION_MODE": "coding"}, None),
    ],
)
def test_unowned_server_mode_is_read_from_its_process(
    pc, unowned_server, env_file, environ, expected
):
    port = unowned_server(env_file, environ)
    assert pc.unowned_server_coding_mode(port) is expected


def test_unowned_server_mode_follows_cognee_env_file(pc, unowned_server, tmp_path):
    elsewhere = tmp_path / "elsewhere.env"
    elsewhere.write_text("DISTILLATION_MODE=coding\n", encoding="utf-8")
    port = unowned_server("LLM_MODEL=x\n", {"COGNEE_ENV_FILE": str(elsewhere)})
    assert pc.unowned_server_coding_mode(port) is True


def test_unowned_server_env_file_edited_after_start_is_unknown(pc, unowned_server, tmp_path):
    port = unowned_server("LLM_MODEL=x\n")
    env_file = tmp_path / "server" / ".env"
    env_file.write_text("DISTILLATION_MODE=coding\n", encoding="utf-8")
    later = time.time() + 5
    os.utime(env_file, (later, later))
    # The server still holds what the file said when it started.
    assert pc.unowned_server_coding_mode(port) is None


def test_unowned_coding_server_gives_no_note(pc, unowned_server, monkeypatch):
    port = unowned_server("DISTILLATION_MODE=coding\n")
    assert pc.coding_server_note(port, True) == ""


def test_unowned_normal_server_is_named_as_not_coding(pc, unowned_server):
    port = unowned_server("LLM_MODEL=x\n")
    note = pc.coding_server_note(port, True)
    assert "wasn't started by the plugin and runs without coding mode" in note
    assert "DISTILLATION_MODE=coding and AUTO_FEEDBACK=false" in note
    assert "shut it down and restart the plugin" in note
    assert "unknown" not in note
    assert pc.coding_server_note(port, False) == ""


def _join_remote(session_start, monkeypatch, url: str, *, coding: bool = True) -> dict:
    """Run ``_start`` against a live remote URL (heavy path and cloud worker faked)."""
    if coding:
        monkeypatch.setenv("COGNEE_CODING_MEMORY", "true")
    else:
        monkeypatch.delenv("COGNEE_CODING_MEMORY", raising=False)
    monkeypatch.setenv("COGNEE_BASE_URL", url)
    monkeypatch.setattr(session_start, "_health_ok", lambda *a, **k: True)

    async def fake_heavy(*a, **k):
        return "", "", True

    monkeypatch.setattr(session_start, "_run_heavy", fake_heavy)
    monkeypatch.setattr(session_start, "_spawn_idle_watcher", lambda *a, **k: None)
    monkeypatch.setattr(session_start, "_spawn_exit_watcher", lambda *a, **k: None)
    if hasattr(session_start, "server_ready_hint"):
        monkeypatch.setattr(session_start, "server_ready_hint", lambda *a, **k: True)
    try:
        cloud_worker = importlib.import_module("_cloud_worker")
        monkeypatch.setattr(cloud_worker, "register_session", lambda *a, **k: None)
    except ImportError:
        pass
    return asyncio.run(session_start._start({"session_id": "s1", "source": "startup"}))


def test_remote_url_in_coding_mode_names_the_server(session_start, pc, monkeypatch):
    url = "https://memory.example.com"
    note = _join_remote(session_start, monkeypatch, url)["systemMessage"]
    assert f"the Cognee server at {url} wasn't started by the plugin" in note
    assert "Shut it down and restart the plugin" in note
    assert "Remove COGNEE_BASE_URL" in note
    assert "reconnects to the same server" in note


def test_remote_url_in_normal_mode_gives_no_note(session_start, pc, monkeypatch):
    result = _join_remote(session_start, monkeypatch, "https://memory.example.com", coding=False)
    assert "coding mode" not in _messages(result)


def test_cognee_cloud_gives_no_note(session_start, pc, monkeypatch):
    result = _join_remote(session_start, monkeypatch, "https://tenant-abc.aws.cognee.ai")
    assert "coding mode" not in _messages(result)
    monkeypatch.setenv("COGNEE_CODING_MEMORY", "true")
    assert (
        session_start._coding_server_note(
            "https://memory.example.com", True, managed=False, cloud_backend=True
        )
        == ""
    )


def test_managed_endpoint_names_the_setting(session_start, pc, closed_port_url, monkeypatch):
    monkeypatch.setenv("COGNEE_CODING_MEMORY", "true")
    note = session_start._coding_server_note(closed_port_url, True, managed=True)
    assert f"the Cognee server at {closed_port_url} wasn't started by the plugin" in note
    assert "Remove COGNEE_MANAGED_ENDPOINT" in note
    assert "COGNEE_BASE_URL" not in note
    remote = session_start._coding_server_note("https://memory.example.com", True, managed=True)
    assert "Remove COGNEE_BASE_URL and COGNEE_MANAGED_ENDPOINT" in remote


def test_queued_project_memory_note_reaches_both_messages(
    session_start, pc, closed_port_url, monkeypatch
):
    # Showing it once is pending_notice's job (test_project_memory_retry); this
    # pins that session start puts its note in both output copies.
    pm = importlib.import_module("_project_memory")
    monkeypatch.setattr(pm, "pending_notice", lambda dataset, session_id: pm.PENDING_NOTICE)
    result = _join(session_start, closed_port_url, monkeypatch, coding=False)
    assert pm.PENDING_NOTICE in result["systemMessage"]
    assert pm.PENDING_NOTICE in result["hookSpecificOutput"]["systemMessage"]


def test_doctor_line_shows_the_server_mode(suite, session_start, pc, monkeypatch):
    monkeypatch.setenv("COGNEE_CODING_MEMORY", "true")
    monkeypatch.setenv("COGNEE_LOCAL_API_URL", "http://localhost:8125")
    cm = importlib.import_module("_coding_memory")
    monkeypatch.setattr(cm, "check_server_support", lambda **k: {"ok": True})
    monkeypatch.setattr(cm, "delete_permission", lambda dataset: True)
    pid = os.getpid()
    pc.write_server_pidfile(8125, pid, coding_memory=False)
    assert f"local server (pid {pid}) not in coding mode" in cm.doctor_line("ds")
    pc.write_server_pidfile(8125, pid, coding_memory=True)
    assert f"local server (pid {pid}) in coding mode" in cm.doctor_line("ds")
    pc.write_server_pidfile(8125, pid)
    assert "coding mode unknown" in cm.doctor_line("ds")


# --- SessionStart output in coding mode ---------------------------------------------------


def _run_main(session_start, monkeypatch, capsys, payload: dict) -> dict:
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(payload)))
    session_start.main()
    out = capsys.readouterr().out.strip().splitlines()
    return json.loads(out[-1])


def _fake_start(session_start, monkeypatch, output: dict) -> None:
    async def fake(payload=None):
        return json.loads(json.dumps(output))

    monkeypatch.setattr(session_start, "_start", fake)


def test_coding_mode_keeps_the_offline_instruction(
    suite, session_start, cm, closed_port_url, monkeypatch, capsys
):
    monkeypatch.setenv("COGNEE_CODING_MEMORY", "true")
    monkeypatch.setenv("COGNEE_MANAGED_ENDPOINT", "true")
    monkeypatch.setenv("COGNEE_BASE_URL", closed_port_url)
    monkeypatch.setattr(
        session_start, "server_presence", lambda *a, **k: (session_start.PRESENCE_ABSENT, {})
    )
    result = _run_main(
        session_start, monkeypatch, capsys, {"session_id": "s1", "source": "startup"}
    )
    if suite.name != "claude-code":  # Claude Code shows it in the status line only
        assert "Cognee · memory is offline" in result["systemMessage"]
    assert "OFFLINE" in result["hookSpecificOutput"]["additionalContext"]


def test_coding_mode_keeps_the_sync_notice_on_resume(session_start, cm, monkeypatch, capsys):
    monkeypatch.setenv("COGNEE_CODING_MEMORY", "true")
    _fake_start(session_start, monkeypatch, {})
    recall_text = importlib.import_module("_recall_text")
    monkeypatch.setattr(recall_text, "credit_enabled", lambda *a: True)
    monkeypatch.setattr(recall_text, "sync_notice", lambda state: ("SYNC NOTICE", 123.0))
    monkeypatch.setattr(recall_text, "notice_due", lambda *a: True)
    monkeypatch.setattr(recall_text, "mark_notice_shown", lambda *a: None)
    result = _run_main(session_start, monkeypatch, capsys, {"session_id": "s1", "source": "resume"})
    assert "SYNC NOTICE" in result["systemMessage"]
    assert "SYNC NOTICE" in result["hookSpecificOutput"]["additionalContext"]


def test_compaction_appends_the_lessons_block(suite, session_start, cm, monkeypatch, capsys):
    monkeypatch.setenv("COGNEE_CODING_MEMORY", "true")
    monkeypatch.setattr(cm, "reset_delivery", lambda key: None)
    monkeypatch.setattr(cm, "last_request", lambda key: "fix it")
    monkeypatch.setattr(cm, "deliver", lambda key, request, cwd: "LESSONS BLOCK")
    monkeypatch.setattr(session_start, "get_session_key", lambda: SESSION_KEY)
    asked: list = []
    if suite.name == "claude-code":
        # Claude Code gives the start lessons (SDK-2027): text for the model and
        # lines for the user, again after a compaction.
        lessons = importlib.import_module("_coding_lessons")
        monkeypatch.setattr(lessons, "unsupported_notice", lambda: "")
        monkeypatch.setattr(
            lessons,
            "at_start",
            lambda session_id, cwd, source: (
                asked.append((session_id, source)) or ("LESSONS BLOCK", "Cognee · shop · 1 lesson")
            ),
        )
    # Claude Code runs the whole SessionStart on a compaction, so the block
    # follows what the rest put in (a sync notice here). Codex answers it with
    # the lessons block alone and never calls _start.
    _fake_start(
        session_start,
        monkeypatch,
        {"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": "NOTICE"}},
    )
    result = _run_main(
        session_start, monkeypatch, capsys, {"session_id": "s1", "source": "compact"}
    )
    context = result["hookSpecificOutput"]["additionalContext"]
    if suite.name == "claude-code":
        assert context.index("NOTICE") < context.index("LESSONS BLOCK")
        assert asked == [("s1", "compact")]
        assert "Cognee · shop · 1 lesson" in result["systemMessage"]
    else:
        assert context == "LESSONS BLOCK"


def test_a_server_without_the_lessons_request_is_named_at_start(
    suite, session_start, cm, monkeypatch, capsys
):
    if suite.name != "claude-code":
        pytest.skip("lessons at session start are a Claude Code feature (SDK-2027)")
    monkeypatch.setenv("COGNEE_CODING_MEMORY", "true")
    lessons = importlib.import_module("_coding_lessons")
    monkeypatch.setattr(lessons, "supported", lambda **k: False)
    monkeypatch.setattr(lessons, "at_start", lambda *a: pytest.fail("no lessons to ask for"))
    _fake_start(session_start, monkeypatch, {})
    result = _run_main(session_start, monkeypatch, capsys, {"session_id": "s1"})
    # The second line, on a machine's first coding-mode start, is the check-script notice.
    assert result["systemMessage"].splitlines()[0] == (
        "Cognee · lessons are off (this Cognee server has no lesson store; update cognee)"
    )


def test_coding_session_is_recorded_without_a_recap(suite, session_start, cm, monkeypatch, capsys):
    if suite.name != "claude-code":
        pytest.skip("session stats are a Claude Code feature")
    monkeypatch.setenv("COGNEE_CODING_MEMORY", "true")
    _fake_start(session_start, monkeypatch, {})
    stats = importlib.import_module("_session_stats")
    updates: list = []
    monkeypatch.setattr(stats, "update", lambda key, **k: updates.append(key) or True)
    monkeypatch.setattr(stats, "summary", lambda previous: "LAST SESSION RECAP")
    result = _run_main(
        session_start, monkeypatch, capsys, {"session_id": "s1", "source": "startup"}
    )
    assert len(updates) == 1
    assert "LAST SESSION RECAP" not in json.dumps(result)


# --- the server's own report on /health (cognee PR #7204) ---------------------------------


class _HealthResponse(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _fake_health(pc, monkeypatch, body):
    """Answer ``/health`` with ``body`` (a dict), or fail when ``body`` is an exception."""

    def urlopen(url, timeout=None, **kwargs):
        assert url.endswith("/health")
        if isinstance(body, Exception):
            raise body
        return _HealthResponse(json.dumps(body).encode("utf-8"))

    monkeypatch.setattr(pc.urllib.request, "urlopen", urlopen)


@pytest.mark.parametrize(
    "body, expected",
    [
        ({"status": "ready", "modes": {"distillation": "coding", "auto_feedback": False}}, True),
        ({"status": "ready", "modes": {"distillation": "default", "auto_feedback": True}}, False),
        ({"status": "ready"}, None),  # a server older than the field
        ({"status": "ready", "modes": {"distillation": "other"}}, None),
        (OSError("connection refused"), None),
    ],
)
def test_server_coding_mode_comes_from_health(pc, monkeypatch, body, expected):
    _fake_health(pc, monkeypatch, body)
    assert pc.server_coding_mode(8011) is expected


@pytest.mark.parametrize("stamp, reported", [(False, True), (True, False)])
def test_health_wins_over_the_pidfile_stamp(pc, closed_port_url, monkeypatch, stamp, reported):
    port = _port(closed_port_url)
    pid = os.getpid()
    pc.write_server_pidfile(port, pid, coding_memory=stamp)
    mode = "coding" if reported else "default"
    _fake_health(pc, monkeypatch, {"modes": {"distillation": mode}})
    note = pc.coding_server_note(port, True)
    if reported:
        assert note == ""  # the server says coding mode: nothing to tell
    else:
        assert f"(pid {pid}) was started in normal mode" in note


def test_health_answers_for_a_server_the_plugin_did_not_start(pc, closed_port_url, monkeypatch):
    port = _port(closed_port_url)
    monkeypatch.setattr(pc, "unowned_server_coding_mode", lambda port: pytest.fail("not asked"))
    _fake_health(pc, monkeypatch, {"modes": {"distillation": "coding"}})
    assert pc.coding_server_note(port, True) == ""
    _fake_health(pc, monkeypatch, {"modes": {"distillation": "default"}})
    assert "runs without coding mode" in pc.coding_server_note(port, True)


# --- coding memory on by default: the one-time notice and the opt-out ---------------------


def _default_on(suite, monkeypatch):
    """Coding memory on only because it is the local-mode default (Claude Code only)."""
    if suite.name != "claude-code":
        pytest.skip(f"{suite.name}: coding memory is never on by default here")
    _unset(monkeypatch)


def _unset(monkeypatch):
    monkeypatch.setenv("COGNEE_PLUGIN_CODING_MEMORY", "")  # undone after the test
    for name in ("COGNEE_CODING_MEMORY", "COGNEE_BASE_URL", "COGNEE_BACKEND"):
        monkeypatch.delenv(name, raising=False)


def test_the_default_is_announced_once(suite, session_start, pc, closed_port_url, monkeypatch):
    _default_on(suite, monkeypatch)
    first = session_start._coding_server_note(closed_port_url, False, managed=False)
    second = session_start._coding_server_note(closed_port_url, False, managed=False)
    assert "on by default in local mode" in first
    assert "COGNEE_CODING_MEMORY=false" in first
    assert second == ""


@pytest.mark.parametrize("setting", ["true", "false"])
def test_an_explicit_setting_is_never_announced(
    suite, session_start, pc, closed_port_url, monkeypatch, setting
):
    _default_on(suite, monkeypatch)
    monkeypatch.setenv("COGNEE_CODING_MEMORY", setting)
    assert session_start._coding_server_note(closed_port_url, False, managed=False) == ""
    assert not pc._CODING_DEFAULT_NOTICE_MARKER.exists()


def _choose(pc, url, **kwargs):
    """What session start chooses with nothing set, and whether lessons then run."""
    kwargs.setdefault("source", "startup")
    pc.choose_default_mode(url, "sess-follow", **kwargs)
    env_file = importlib.import_module("_env_file")
    return env_file.session_choice("sess-follow"), importlib.import_module("config")


@pytest.mark.parametrize(
    "stamp, lessons",
    [(True, True), (False, False), (None, False)],
    ids=["coding", "normal", "unknown"],
)
def test_with_nothing_set_a_session_follows_the_running_server(
    suite, session_start, pc, closed_port_url, monkeypatch, stamp, lessons
):
    _default_on(suite, monkeypatch)
    monkeypatch.setenv("COGNEE_SESSION_KEY", "sess-follow")
    monkeypatch.setattr(pc, "server_presence", lambda *a, **k: (pc.PRESENCE_READY, {}))
    monkeypatch.setattr(pc, "unowned_server_coding_mode", lambda port: None)
    if stamp is not None:
        pc.write_server_pidfile(_port(closed_port_url), os.getpid(), coding_memory=stamp)
    chosen, config = _choose(pc, closed_port_url)
    assert chosen is lessons
    assert config.coding_memory_enabled() is lessons
    # It follows the server, so there is no mismatch to report.
    note = session_start._coding_server_note(closed_port_url, True, managed=False)
    assert "this session expects" not in note
    assert ("on by default" in note) is lessons


def test_with_nothing_set_and_no_server_the_session_gets_lessons(
    suite, session_start, pc, closed_port_url, monkeypatch
):
    _default_on(suite, monkeypatch)
    assert _choose(pc, closed_port_url)[0] is True


def test_an_absent_server_the_plugin_may_not_start_means_recall(
    suite, session_start, pc, closed_port_url, monkeypatch
):
    _default_on(suite, monkeypatch)
    assert _choose(pc, closed_port_url, managed=True)[0] is False


def test_the_choice_is_kept_for_the_session(suite, session_start, pc, closed_port_url, monkeypatch):
    """The server may restart in the other mode: a session that switched would send its
    transcript again, or lose the request it is in."""
    _default_on(suite, monkeypatch)
    assert _choose(pc, closed_port_url)[0] is True
    pc.write_server_pidfile(_port(closed_port_url), os.getpid(), coding_memory=False)
    for source in ("resume", "compact", "startup"):
        assert _choose(pc, closed_port_url, source=source)[0] is True


@pytest.mark.parametrize("source", ["resume", "compact"])
def test_a_session_from_before_the_default_keeps_the_recall(
    suite, session_start, pc, closed_port_url, monkeypatch, source
):
    _default_on(suite, monkeypatch)
    assert _choose(pc, closed_port_url, source=source)[0] is False


@pytest.mark.parametrize(
    "env, on",
    [
        ({"COGNEE_CODING_MEMORY": "true"}, True),
        ({"COGNEE_CODING_MEMORY": "false"}, False),
        ({"COGNEE_CODING_EDITS": "true"}, True),
        ({"COGNEE_BASE_URL": "https://example.invalid"}, False),
    ],
)
def test_a_setting_or_cloud_mode_makes_no_choice(
    suite, session_start, pc, closed_port_url, monkeypatch, env, on
):
    _default_on(suite, monkeypatch)
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(pc, "server_presence", lambda *a, **k: pytest.fail("server asked"))
    chosen, config = _choose(pc, closed_port_url)
    assert chosen is None
    assert config.coding_memory_enabled() is on


def test_a_session_on_the_recall_takes_back_the_coding_environment(
    suite, session_start, pc, monkeypatch
):
    """A hook sets the server's coding variables at import, before it knows its session."""
    _default_on(suite, monkeypatch)
    for name in ("DISTILLATION_MODE", "AUTO_FEEDBACK", "COGNEE_PROJECT_NODE_SET"):
        monkeypatch.delenv(name, raising=False)
    env_file = importlib.import_module("_env_file")
    env_file.save_session_choice(False, "sess-recall")
    monkeypatch.delenv("COGNEE_PLUGIN_CODING_MEMORY")  # a new hook process has no pin
    monkeypatch.delenv("COGNEE_SESSION_KEY", raising=False)
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)
    pc.apply_cognee_env()
    assert os.environ["DISTILLATION_MODE"] == "coding"
    pc.use_payload_session({"session_id": "sess-recall"})
    assert "DISTILLATION_MODE" not in os.environ
    assert "COGNEE_PROJECT_NODE_SET" not in os.environ
    assert os.environ["AUTO_FEEDBACK"] == "true"


def test_codex_stays_off_by_default_and_names_a_claude_code_coding_server(
    suite, session_start, pc, closed_port_url, monkeypatch
):
    """Only Claude Code turns coding memory on by default. A Codex session with the
    setting unset joins a coding-mode server in normal mode and says so, with no
    announcement of a default that does not apply to it."""
    if suite.name != "codex":
        pytest.skip("Codex only")
    _unset(monkeypatch)
    assert not session_start.coding_memory_enabled()
    pc.write_server_pidfile(_port(closed_port_url), os.getpid(), coding_memory=True)
    note = session_start._coding_server_note(closed_port_url, True, managed=False)
    assert "was started in coding" in note
    _assert_lasting_fix(note)
    assert "now on by default" not in note
