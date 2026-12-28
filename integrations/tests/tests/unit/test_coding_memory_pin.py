"""Coding memory keeps its local-mode default after plugin code writes the URL.

Unset ``COGNEE_CODING_MEMORY`` means on in local mode: no ``COGNEE_BASE_URL``,
or one on this machine. Session start and the URL resolvers write a URL into
``COGNEE_BASE_URL`` of their own process (and of every child), and
``pin_coding_memory`` records the decision before each write, so the rest of
that process and its children keep it. The subprocess tests are in
``tests/integration/test_coding_memory_default_processes.py``.
"""

from __future__ import annotations

import sys

import pytest

LOCAL = "http://localhost:8011"
CLOUD = "https://tenant.cognee.example"


@pytest.fixture
def env_file(suite, isolated_modules, monkeypatch):
    if suite.name != "claude-code":
        pytest.skip(f"{suite.name}: coding memory is not on by default here")
    pc = isolated_modules(suite, "_plugin_common")
    # The harness pins coding memory off for determinism; these tests need the default.
    for var in ("COGNEE_CODING_MEMORY", "COGNEE_PLUGIN_CODING_MEMORY", "COGNEE_BASE_URL"):
        monkeypatch.delenv(var, raising=False)
    ef = sys.modules["_env_file"]
    return {"_plugin_common": pc, "_env_file": ef, "on": ef.coding_memory_on}


def test_the_resolver_writing_the_local_url_keeps_coding_memory_on(env_file):
    pc, on = env_file["_plugin_common"], env_file["on"]
    assert on()

    pc.resolved_http_endpoint_auth()  # writes COGNEE_BASE_URL=http://localhost:8011

    assert pc.os.environ["COGNEE_BASE_URL"] == LOCAL
    assert on()
    assert env_file["_env_file"].coding_memory_is_default()


def test_a_pin_made_in_cloud_mode_stays_off(env_file, monkeypatch):
    ef = env_file["_env_file"]
    monkeypatch.setenv("COGNEE_BASE_URL", CLOUD)

    ef.pin_coding_memory()
    monkeypatch.setenv("COGNEE_BASE_URL", LOCAL)

    assert not env_file["on"]()


def test_a_child_keeps_the_parent_pin(env_file, monkeypatch):
    """A pin already made stays, even when this process would decide otherwise."""
    ef = env_file["_env_file"]
    monkeypatch.setenv("COGNEE_BASE_URL", CLOUD)
    ef.pin_coding_memory()  # the parent: cloud mode, off
    # The child sees an explicit setting at its own pin, which must not replace the parent's.
    monkeypatch.setenv("COGNEE_CODING_MEMORY", "true")

    ef.pin_coding_memory()

    assert ef.os.environ["COGNEE_PLUGIN_CODING_MEMORY"] == "false"
    monkeypatch.delenv("COGNEE_CODING_MEMORY")
    assert not env_file["on"]()


@pytest.mark.parametrize(("setting", "expected"), [("false", False), ("true", True)])
def test_an_explicit_setting_wins_over_the_pin(env_file, monkeypatch, setting, expected):
    ef = env_file["_env_file"]
    monkeypatch.setenv("COGNEE_BASE_URL", CLOUD if expected else LOCAL)
    ef.pin_coding_memory()

    monkeypatch.setenv("COGNEE_CODING_MEMORY", setting)

    assert env_file["on"]() is expected
    assert not ef.coding_memory_is_default()


def test_a_failed_notice_marker_shows_nothing_and_is_logged(env_file, monkeypatch):
    """The marker is written before the notice is returned: a failed write must not
    show the one-time notice at every session start."""
    pc = env_file["_plugin_common"]
    marker = pc._CODING_DEFAULT_NOTICE_MARKER
    marker.parent.mkdir(parents=True, exist_ok=True)
    blocker = marker.parent / "not-a-dir"
    blocker.write_text("x", encoding="utf-8")
    cs = sys.modules["_coding_server"]
    monkeypatch.setattr(cs, "_CODING_DEFAULT_NOTICE_MARKER", blocker / "marker")
    logged = []
    monkeypatch.setattr(pc, "hook_log", lambda event, detail=None: logged.append(event))

    assert cs.coding_default_notice("the notice") == ""
    assert logged == ["coding_default_notice_failed"]
