"""The SessionStart update offer (session-start ``_apply_update_nudge``).

When the background check has found a newer published version, the user sees
one line, and Claude is told to ask them (AskUserQuestion) whether to update,
and on a yes to run the two commands that do it: refresh the marketplace the
install came from, then ``claude plugin update`` in the install's own scope.
Offered once per version, never after a compaction, and in a run with nobody
to answer only the line is shown.

claude-code only: Codex and Cursor build their nudge differently.
"""

from __future__ import annotations

import pytest
from utils.statusline import write_json


@pytest.fixture
def ss(suite, hook_module, monkeypatch):
    module = hook_module(suite, "session-start.py")
    if not hasattr(module, "_update_offer_text"):
        pytest.skip(f"{suite.name}: no update offer")
    monkeypatch.delenv("COGNEE_UPDATE_CHECK", raising=False)
    monkeypatch.delenv("CLAUDE_CODE_ENTRYPOINT", raising=False)
    return module


@pytest.fixture
def common(ss):
    import _plugin_common

    return _plugin_common


def _marker(installed: str, latest: str = "99.0.0", notified: str = "") -> dict:
    return {
        "update_available": True,
        "installed_version": installed,
        "latest_version": latest,
        "notified_version": notified,
        "last_checked_at": 0,
    }


def _registry(key: str, scope: str = "user", project_path: str = "") -> dict:
    install = {"scope": scope, "version": "1.0.0"}
    if project_path:
        install["projectPath"] = project_path
    return {"version": 2, "plugins": {key: [install]}}


def _offer(ss, common, payload=None, registry=None, notified=""):
    running = common._installed_plugin_version()
    write_json(common._UPDATE_CHECK_FILE, _marker(running, notified=notified))
    if registry is not None:
        write_json(common._INSTALLED_PLUGINS_FILE, registry)
    return ss._apply_update_nudge({}, payload or {"source": "startup"})


def _context(output: dict) -> str:
    return str((output.get("hookSpecificOutput") or {}).get("additionalContext") or "")


def test_offer_asks_and_gives_the_update_commands(ss, common):
    out = _offer(ss, common)
    text = _context(out)
    assert "AskUserQuestion" in text
    assert "to 99.0.0?" in text
    assert "`claude plugin marketplace update cognee`" in text
    assert "`claude plugin update cognee-memory@cognee`" in text
    # Claude Code shows the user only the top-level systemMessage.
    assert "99.0.0" in out.get("systemMessage", "")


def test_offer_is_made_once_per_version(ss, common):
    assert _context(_offer(ss, common))
    assert common._load_json_file(common._UPDATE_CHECK_FILE)["notified_version"] == "99.0.0"
    assert ss._apply_update_nudge({}, {"source": "startup"}) == {}


def test_offer_names_the_directory_marketplace(ss, common):
    text = _context(
        _offer(ss, common, registry=_registry("cognee-memory@anthropic-plugin-directory"))
    )
    assert "`claude plugin marketplace update anthropic-plugin-directory`" in text
    assert "`claude plugin update cognee-memory@anthropic-plugin-directory`" in text


def test_offer_updates_a_project_install_from_its_folder(ss, common):
    registry = _registry("cognee-memory@cognee", scope="project", project_path="/work/my repo")
    text = _context(_offer(ss, common, registry=registry))
    assert "cd '/work/my repo' && claude plugin update cognee-memory@cognee --scope project" in text


def test_no_offer_after_a_compaction(ss, common):
    assert _offer(ss, common, payload={"source": "compact"}) == {}
    # Still offered at the next real start.
    assert common._load_json_file(common._UPDATE_CHECK_FILE)["notified_version"] == ""


def test_headless_run_gets_only_the_line(ss, common, monkeypatch):
    monkeypatch.setenv("CLAUDE_CODE_ENTRYPOINT", "sdk-py")
    out = _offer(ss, common)
    assert _context(out) == ""
    assert "/plugin update cognee-memory@cognee" in out["systemMessage"]


def test_no_offer_once_already_notified(ss, common):
    assert _offer(ss, common, notified="99.0.0") == {}


def test_scope_defaults_to_user_on_a_broken_registry(common):
    for payload in ({}, {"plugins": []}, {"plugins": {"cognee-memory@cognee": [{}]}}):
        write_json(common._INSTALLED_PLUGINS_FILE, payload)
        assert common.installed_plugin_scope("cognee-memory@cognee") == ("user", ""), payload
