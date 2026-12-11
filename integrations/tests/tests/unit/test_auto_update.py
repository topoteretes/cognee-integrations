"""Automatic plugin updates (session-start ``_apply_update_nudge``, ``_update_check``).

When the background check has found a newer version of an install from this
repo's ``cognee`` marketplace, session start launches ``cognee-auto-update.py``
in the background and says so in one line; the outcome is reported once at a
later start. ``COGNEE_AUTO_UPDATE=false`` gives the one-time "update available"
line instead. Nothing happens after a compaction or in a headless run. Installs
from another marketplace are left to Claude Code: the check marks no update.

The update itself (``run_auto_update``) runs ``claude plugin marketplace update``
and ``claude plugin update`` for the install that is running, and succeeds only
when Claude Code's registry then records the new version.

claude-code only: Codex and Cursor build their nudge differently.
"""

from __future__ import annotations

import json
import subprocess
import time
from pathlib import Path

import pytest
from utils.statusline import write_json


@pytest.fixture
def ss(suite, hook_module, monkeypatch):
    module = hook_module(suite, "session-start.py")
    if not hasattr(module, "_spawn_auto_update"):
        pytest.skip(f"{suite.name}: no automatic update")
    for name in ("COGNEE_UPDATE_CHECK", "COGNEE_AUTO_UPDATE", "CLAUDE_CODE_ENTRYPOINT"):
        monkeypatch.delenv(name, raising=False)
    spawned: list[str] = []
    monkeypatch.setattr(module, "_spawn_auto_update", lambda latest: spawned.append(latest) or True)
    module.spawned = spawned
    return module


@pytest.fixture
def common(ss):
    import _plugin_common

    return _plugin_common


def _marker(installed: str, latest: str = "99.0.0", **extra) -> dict:
    return {
        "update_available": True,
        "installed_version": installed,
        "latest_version": latest,
        "notified_version": "",
        "last_checked_at": 0,
        **extra,
    }


def _install(key="cognee-memory@cognee", scope="user", version="1.0.0", path="", project=""):
    entry = {"scope": scope, "version": version, "installPath": path}
    if project:
        entry["projectPath"] = project
    return key, entry


def _registry(*installs) -> dict:
    plugins: dict = {}
    for key, entry in installs:
        plugins.setdefault(key, []).append(entry)
    return {"version": 2, "plugins": plugins}


def _start(ss, common, source="startup", **marker_extra):
    running = common._installed_plugin_version()
    write_json(common._UPDATE_CHECK_FILE, _marker(running, **marker_extra))
    return ss._apply_update_nudge({}, {"source": source})


def _read_marker(common) -> dict:
    return json.loads(Path(common._UPDATE_CHECK_FILE).read_text(encoding="utf-8"))


# ── session start ──────────────────────────────────────────────────────────


def test_start_launches_the_update_and_says_so(ss, common):
    out = _start(ss, common)
    assert ss.spawned == ["99.0.0"]
    assert "updating in the background" in out["systemMessage"]
    assert "COGNEE_AUTO_UPDATE=false" in out["systemMessage"]
    assert _read_marker(common)["auto_update"]["status"] == "running"


def test_a_second_start_does_not_launch_it_again(ss, common):
    _start(ss, common)
    assert ss._apply_update_nudge({}, {"source": "startup"}) == {}
    assert ss.spawned == ["99.0.0"]


def test_a_stale_running_record_is_started_again(ss, common):
    _start(ss, common, auto_update={"version": "99.0.0", "status": "running", "at": 0})
    assert ss.spawned == ["99.0.0"]


def test_a_failure_is_retried_only_after_a_day(ss, common):
    now = time.time()
    record = {"version": "99.0.0", "status": "failed", "at": now, "reported": True}
    _start(ss, common, auto_update=record)
    assert ss.spawned == []
    _start(ss, common, auto_update={**record, "at": now - 2 * 86400})
    assert ss.spawned == ["99.0.0"]


def test_turned_off_gives_the_one_time_line(ss, common, monkeypatch):
    monkeypatch.setenv("COGNEE_AUTO_UPDATE", "false")
    out = _start(ss, common)
    assert ss.spawned == []
    assert "/plugin update cognee-memory@cognee" in out["systemMessage"]
    assert ss._apply_update_nudge({}, {"source": "startup"}) == {}


def test_a_failed_launch_falls_back_to_the_line(ss, common, monkeypatch):
    monkeypatch.setattr(ss, "_spawn_auto_update", lambda latest: False)
    out = _start(ss, common)
    assert "/plugin update" in out["systemMessage"]


@pytest.mark.parametrize("source", ["compact"])
def test_nothing_after_a_compaction(ss, common, source):
    assert _start(ss, common, source=source) == {}
    assert ss.spawned == []
    assert "auto_update" not in _read_marker(common)


def test_nothing_in_a_headless_run(ss, common, monkeypatch):
    monkeypatch.setenv("CLAUDE_CODE_ENTRYPOINT", "sdk-py")
    assert _start(ss, common) == {}
    assert ss.spawned == []
    marker = _read_marker(common)
    assert "auto_update" not in marker and marker["notified_version"] == ""


def test_the_outcome_is_reported_once(ss, common):
    write_json(
        common._UPDATE_CHECK_FILE,
        {"auto_update": {"version": "99.0.0", "status": "updated", "at": 0, "reported": False}},
    )
    out = ss._apply_update_nudge({}, {"source": "startup"})
    assert "Cognee was updated to 99.0.0" in out["systemMessage"]
    assert ss._apply_update_nudge({}, {"source": "startup"}) == {}


def test_a_failure_is_reported_with_the_manual_command(ss, common):
    record = {"version": "99.0.0", "status": "failed", "error": "boom", "at": 0, "reported": False}
    write_json(common._UPDATE_CHECK_FILE, {"auto_update": record})
    out = ss._apply_update_nudge({}, {"source": "startup"})
    assert "could not update itself to 99.0.0 (boom)" in out["systemMessage"]
    assert "/plugin update cognee-memory@cognee" in out["systemMessage"]


def test_the_line_joins_existing_output(ss, common):
    running = common._installed_plugin_version()
    write_json(common._UPDATE_CHECK_FILE, _marker(running))
    out = ss._apply_update_nudge(
        {"systemMessage": "first", "hookSpecificOutput": {"hookEventName": "SessionStart"}},
        {"source": "startup"},
    )
    assert out["systemMessage"].startswith("first\n\n")
    assert "updating in the background" in out["hookSpecificOutput"]["systemMessage"]


# ── which install runs ─────────────────────────────────────────────────────


def test_running_install_is_the_one_in_this_folder(common, monkeypatch, tmp_path):
    user, project = tmp_path / "user-1.0.0", tmp_path / "project-1.0.1"
    user.mkdir()
    project.mkdir()
    monkeypatch.setenv("CLAUDE_PLUGIN_ROOT", str(user))
    write_json(
        common._INSTALLED_PLUGINS_FILE,
        _registry(
            _install(version="1.0.0", path=str(user)),
            _install(scope="project", version="1.0.1", path=str(project), project="/w/other"),
        ),
    )
    assert common.running_install()["scope"] == "user"
    monkeypatch.setenv("CLAUDE_PLUGIN_ROOT", str(project))
    install = common.running_install()
    assert (install["scope"], install["project_path"]) == ("project", "/w/other")


def test_running_install_falls_back_to_the_user_install(common, monkeypatch, tmp_path):
    monkeypatch.setenv("CLAUDE_PLUGIN_ROOT", str(tmp_path / "elsewhere"))
    write_json(
        common._INSTALLED_PLUGINS_FILE,
        _registry(
            _install(scope="project", version="2.0.0", path="/a", project="/w/p"),
            _install(version="1.0.0", path="/b"),
        ),
    )
    assert common.running_install()["scope"] == "user"


def test_running_install_with_a_broken_registry(common):
    for payload in ({}, {"plugins": []}, {"plugins": {"cognee-memory@cognee": [{}]}}):
        write_json(common._INSTALLED_PLUGINS_FILE, payload)
        assert common.running_install().get("scope", "user") == "user", payload


def test_the_check_leaves_other_marketplaces_alone(common, monkeypatch, tmp_path):
    monkeypatch.setenv("CLAUDE_PLUGIN_ROOT", str(tmp_path))
    write_json(
        common._INSTALLED_PLUGINS_FILE,
        _registry(_install(key="cognee-memory@anthropic-plugin-directory", path=str(tmp_path))),
    )
    import _update_check

    monkeypatch.setattr(
        _update_check, "_fetch_published_version", lambda *a: pytest.fail("fetched")
    )
    write_json(common._UPDATE_CHECK_FILE, {"notified_version": "1.0.0"})
    _update_check.maybe_check_for_update()
    marker = _read_marker(common)
    assert marker["update_available"] is False
    assert marker["notified_version"] == "1.0.0"


# ── the update itself ──────────────────────────────────────────────────────


@pytest.fixture
def updater(common, monkeypatch, tmp_path):
    """run_auto_update against a fake ``claude`` that records its commands."""
    import _update_check

    root = tmp_path / "plugin"
    root.mkdir()
    monkeypatch.setenv("CLAUDE_PLUGIN_ROOT", str(root))
    monkeypatch.setattr("shutil.which", lambda name: "/bin/claude" if name == "claude" else None)
    calls: list[tuple[list[str], object]] = []
    state = {"install": _install(path=str(root)), "after": "99.0.0", "fail": None}

    def fake_run(cmd, cwd=None, **kwargs):
        calls.append((list(cmd), cwd))
        if state["fail"] and state["fail"] in cmd:
            return subprocess.CompletedProcess(cmd, 1, "", "error: nope\n")
        if cmd[1:3] == ["plugin", "update"]:
            key, entry = state["install"]
            write_json(
                common._INSTALLED_PLUGINS_FILE,
                _registry((key, {**entry, "version": state["after"]})),
            )
        return subprocess.CompletedProcess(cmd, 0, "ok\n", "")

    monkeypatch.setattr(subprocess, "run", fake_run)

    def _run(install=None, **kw):
        state.update(kw)
        if install:
            state["install"] = install
        write_json(common._INSTALLED_PLUGINS_FILE, _registry(state["install"]))
        return _update_check.run_auto_update("99.0.0")

    _run.calls = calls
    _run.root = root
    return _run


def test_update_runs_both_commands_and_records_success(updater, common):
    record = updater()
    assert record["status"] == "updated"
    assert [c for c, _ in updater.calls] == [
        ["/bin/claude", "plugin", "marketplace", "update", "cognee"],
        ["/bin/claude", "plugin", "update", "cognee-memory@cognee"],
    ]
    assert _read_marker(common)["auto_update"]["status"] == "updated"


def test_update_of_a_project_install_runs_from_its_folder(updater):
    install = _install(scope="project", path=str(updater.root), project="/w/my repo")
    updater(install=install)
    command, cwd = updater.calls[-1]
    assert command[-2:] == ["--scope", "project"]
    assert cwd == "/w/my repo"


def test_update_fails_when_nothing_newer_was_installed(updater):
    record = updater(after="1.0.0")
    assert record["status"] == "failed"
    assert "did not offer this version" in record["error"]


def test_update_fails_on_a_command_error(updater):
    record = updater(fail="marketplace")
    assert record["status"] == "failed" and "nope" in record["error"]
    assert len(updater.calls) == 1


def test_update_skips_other_marketplaces(updater):
    install = _install(key="cognee-memory@anthropic-plugin-directory", path=str(updater.root))
    assert updater(install=install)["status"] == "failed"
    assert updater.calls == []


def test_update_without_the_claude_command(updater, monkeypatch):
    monkeypatch.setattr("shutil.which", lambda name: None)
    record = updater()
    assert record["status"] == "failed" and "claude command" in record["error"]
