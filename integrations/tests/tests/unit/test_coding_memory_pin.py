"""Coding memory keeps its local-mode default after plugin code writes the URL.

Unset ``COGNEE_CODING_MEMORY`` means on in local mode, and local mode means no
``COGNEE_BASE_URL``. Session start and the URL resolvers write the local URL into
``COGNEE_BASE_URL`` of their own process (and of every child): without
``pin_coding_memory`` before the write, the rest of that process, the bootstrap
worker and the watchers read local mode as cloud mode and turn coding memory off.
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
    ef = env_file["_env_file"]
    ef.pin_coding_memory()
    # A child of session start inherits the local URL that its parent wrote.
    monkeypatch.setenv("COGNEE_BASE_URL", LOCAL)

    ef.pin_coding_memory()

    assert env_file["on"]()


@pytest.mark.parametrize(("setting", "expected"), [("false", False), ("true", True)])
def test_an_explicit_setting_wins_over_the_pin(env_file, monkeypatch, setting, expected):
    ef = env_file["_env_file"]
    monkeypatch.setenv("COGNEE_BASE_URL", CLOUD if expected else LOCAL)
    ef.pin_coding_memory()

    monkeypatch.setenv("COGNEE_CODING_MEMORY", setting)

    assert env_file["on"]() is expected
    assert not ef.coding_memory_is_default()
