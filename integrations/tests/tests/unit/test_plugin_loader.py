"""The plugin loader temporarily suppresses re-execution after stdin has been read."""

import os

import pytest


@pytest.fixture
def loader(suite, isolated_modules):
    if suite.name != "claude-code":
        pytest.skip("Only Claude Code loads the common module after reading stdin")
    return isolated_modules(suite, "_plugin_loader")


def test_the_common_module_is_loaded_without_leaving_the_variable_set(loader, monkeypatch):
    monkeypatch.delenv("COGNEE_PLUGIN_IN_VENV", raising=False)
    assert loader.load_plugin_common_without_reexec().__name__ == "_plugin_common"
    assert "COGNEE_PLUGIN_IN_VENV" not in os.environ


def test_an_earlier_value_of_the_variable_is_put_back(loader, monkeypatch):
    monkeypatch.setenv("COGNEE_PLUGIN_IN_VENV", "0")
    loader.load_plugin_common_without_reexec()
    assert os.environ["COGNEE_PLUGIN_IN_VENV"] == "0"
