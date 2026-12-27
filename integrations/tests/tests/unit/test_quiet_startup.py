"""``COGNEE_PLUGIN_QUIET_STARTUP`` hides the routine SessionStart text, not failures or notices."""

import io
import json
import sys

import pytest

STARTUP = {"source": "startup", "session_id": "quiet"}
OBSERVER = {"active": True, "wanted": True, "model": "haiku", "shim_running": False}


@pytest.fixture
def start(suite, hook_module):
    if suite.name != "claude-code":
        pytest.skip(f"{suite.name}: no user-visible startup banner")
    return hook_module(suite, "session-start.py")


@pytest.mark.parametrize("quiet", ["", "true"])
def test_quiet_startup(start, monkeypatch, capsys, quiet):
    import _plugin_common
    import _session_stats
    import _telemetry

    async def _fake_start(_payload):
        guidance = start._session_start_guidance("local", "ds", "s1", True)
        return start._with_observer_note(guidance, OBSERVER)

    monkeypatch.setenv("COGNEE_PLUGIN_QUIET_STARTUP", quiet)
    monkeypatch.setattr(start, "_start", _fake_start)
    monkeypatch.setattr(start, "_send_session_started", lambda _payload: None)
    monkeypatch.setattr(start, "coding_memory_enabled", lambda: False)
    monkeypatch.setattr(_session_stats, "summary", lambda _data: "last session: recap")
    monkeypatch.setattr(_plugin_common, "rejected_key_notice", lambda: "key REFUSED")
    monkeypatch.setattr(_telemetry, "first_run_notice", lambda: "telemetry NOTICE")
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(STARTUP)))

    start.main()

    output = json.loads(capsys.readouterr().out)
    shown = output["systemMessage"]
    for routine in ("three categories", "Claude subscription", "last session: recap"):
        assert (routine in shown) is not bool(quiet)
    for kept in ("observer shim is not running", "key REFUSED", "telemetry NOTICE"):
        assert kept in shown
    # The model still gets the recap.
    assert "last session: recap" in output["hookSpecificOutput"]["additionalContext"]
