"""Transport-level behaviour of _remember_http.py that no server can produce.

A read timeout must read as "the write probably landed" (non-fatal note, no CLI
fallback, no duplicate write), while a genuine connection failure is
UNREACHABLE. Both are raised at the injected-opener seam here; the wire-format
and HTTP-status half lives in integration/test_remember_http.py.

Migrated from claude-code/tests/test_remember_http.py.
"""

from __future__ import annotations

import io
import urllib.error

import pytest


@pytest.fixture
def rh(suite, isolated_modules):
    return isolated_modules(suite, "_remember_http")


def _raises(exc):
    def _open(req, timeout=None):
        raise exc

    return _open


def _remember(rh, opener):
    return rh.do_remember("http://x", "", "c", "ds", "user_context", opener=opener)


def test_background_flag_default_true(rh):
    assert rh._background_flag() == "true"


def test_background_flag_opt_out(rh, monkeypatch):
    for value in ("false", "0", "no", "off", "FALSE"):
        monkeypatch.setenv("COGNEE_REMEMBER_BACKGROUND", value)
        assert rh._background_flag() == "false"


def test_timeout_does_not_fall_back(rh):
    res = _remember(rh, _raises(TimeoutError("timed out")))
    assert res != rh.UNREACHABLE  # caller must NOT fall back to the CLI
    assert isinstance(res, dict) and "error" in res


def test_timeout_wrapped_in_urlerror_does_not_fall_back(rh):
    res = _remember(rh, _raises(urllib.error.URLError(TimeoutError("timed out"))))
    assert res != rh.UNREACHABLE
    assert isinstance(res, dict) and "error" in res


def test_connection_failure_is_unreachable(rh):
    res = _remember(rh, _raises(urllib.error.URLError("Connection refused")))
    assert res == rh.UNREACHABLE


def _capturing(bodies):
    """An opener that keeps each request body and answers 200 ``{}``."""

    def _open(req, timeout=None):
        bodies.append(req.data)
        return io.BytesIO(b"{}")

    return _open


def test_inline_text_is_sanitized_even_with_capture_off(rh, monkeypatch):
    monkeypatch.setenv("COGNEE_CAPTURE", "false")
    bodies = []
    text = "keep <private>SENTINEL</private> password=hunter2"
    res = rh.do_remember("http://x", "", text, "ds", "user_context", opener=_capturing(bodies))
    assert res == {"ok": True, "dataset": "ds"}
    assert b"keep [private]" in bodies[0]
    assert b"SENTINEL" not in bodies[0] and b"hunter2" not in bodies[0]


def test_file_upload_stays_byte_identical(rh, tmp_path):
    raw = b"x = '<private>SENTINEL</private>'\npassword = 'hunter2'\n\xff\xfe"
    path = tmp_path / "keep.py"
    path.write_bytes(raw)
    bodies = []
    rh.do_remember(
        "http://x", "", "", "ds", "project_docs", file_path=str(path), opener=_capturing(bodies)
    )
    assert raw in bodies[0]


# --- A project or agent memory is also saved under the session's project (#807) ---


class _Captured:
    """An opener that keeps the request and answers 200."""

    def __init__(self):
        self.body = b""

    def __call__(self, req, timeout=None):
        self.body = req.data
        return io.BytesIO(b'{"status": "ok"}')


def _node_sets(body: bytes) -> list[str]:
    parts = body.decode("utf-8", "replace").split('name="node_set"\r\n\r\n')[1:]
    return [part.split("\r\n", 1)[0] for part in parts]


def test_extra_node_sets_follow_the_category_as_one_list(rh, monkeypatch):
    monkeypatch.setenv("COGNEE_REMEMBER_WAIT_SECONDS", "0")
    sent = _Captured()
    rh.do_remember(
        "http://x",
        "",
        "we deploy from the release branch",
        "ds",
        "project_docs",
        extra_node_sets=["project-fixed", "project_docs", ""],
        opener=sent,
    )
    assert _node_sets(sent.body) == ["project_docs", "project-fixed"]
    # The upload keeps the name of its category: the same text saved again is
    # still the same upload to the server.
    assert b'filename="project_docs-' in sent.body


def test_a_memory_without_extras_is_sent_with_one_node_set(rh, monkeypatch):
    monkeypatch.setenv("COGNEE_REMEMBER_WAIT_SECONDS", "0")
    sent = _Captured()
    rh.do_remember("http://x", "", "c", "ds", "user_context", opener=sent)
    assert _node_sets(sent.body) == ["user_context"]


@pytest.fixture
def pinned(suite, isolated_modules, monkeypatch, tmp_path):
    """A session ("primary", "s") that pinned the project "project-fixed" at its start."""
    pm = isolated_modules(suite, "_project_memory")
    common = isolated_modules(suite, "_plugin_common")
    rh = isolated_modules(suite, "_remember_http")
    monkeypatch.setattr(common, "resolved_http_endpoint_auth", lambda: ("https://tenant", "key"))
    monkeypatch.setattr(common, "_PLUGIN_DIR", tmp_path)
    monkeypatch.setenv("COGNEE_PROJECT_NODE_SET", "project-fixed")
    pm.begin("primary", "s", str(tmp_path))
    return rh


@pytest.mark.parametrize(
    "node_set, expected",
    [
        ("project_docs", ["project-fixed"]),
        ("agent_actions", ["project-fixed"]),
        # Also what is saved about the user: it is still read in every project
        # through its own node set, and found in this one whatever the recall reads.
        ("user_context", ["project-fixed"]),
        ("global", ["project-fixed"]),
        ("project-fixed", []),
    ],
)
def test_every_memory_of_a_session_with_a_project_gets_its_tag(pinned, node_set, expected):
    assert pinned.project_node_sets(node_set, "primary", "s") == expected


def test_what_the_recall_reads_does_not_decide_what_a_save_is_tagged_with(pinned, monkeypatch):
    """The setting that brings back memory saved before lists ``project_docs``
    as shared. Were a save to follow it, every new project memory would lose
    its tag, and be hidden again the day the setting is removed."""
    monkeypatch.setenv(
        "COGNEE_RECALL_SHARED_NODE_SETS", "global,user_context,project_docs,agent_actions"
    )
    assert pinned.project_node_sets("project_docs", "primary", "s") == ["project-fixed"]
    monkeypatch.setenv("COGNEE_RECALL_SHARED_NODE_SETS", "global")
    assert pinned.project_node_sets("user_context", "primary", "s") == ["project-fixed"]


def test_a_session_without_a_project_adds_nothing(pinned):
    assert pinned.project_node_sets("project_docs", "primary", "another-session") == []
    assert pinned.project_node_sets("project_docs", "other-dataset", "s") == []
    assert pinned.project_node_sets("project_docs", "primary", "") == []


def test_the_script_entry_point_names_the_launch_for_the_project(pinned, monkeypatch):
    """The shell scripts hand the launch's session and dataset over as the last
    two arguments; the dataset written to (--dataset) may be another one."""
    seen = {}
    monkeypatch.setattr(pinned, "do_remember", lambda *a, **k: seen.update(k) or {"ok": True})
    monkeypatch.setattr(pinned, "report", lambda result: None)
    pinned.main(["http://x", "", "note", "elsewhere", "project_docs", "", "", "s", "primary"])
    assert seen["extra_node_sets"] == ["project-fixed"]
    pinned.main(["http://x", "", "note", "elsewhere", "project_docs", "", ""])
    assert not seen["extra_node_sets"]


def test_looking_up_the_project_does_not_restart_the_script_in_the_venv(
    suite, isolated_modules, monkeypatch, temp_home, tmp_path
):
    """``_plugin_common`` re-executes a script under the plugin venv when it is
    loaded. The upload script is started by a shell that waits for its output,
    and never loaded that module before it looked up the project."""
    import os
    import sys

    rh = isolated_modules(suite, "_remember_http")
    for name in ("_plugin_common", "_project_memory"):
        sys.modules.pop(name, None)
    venv_python = (
        temp_home / ".cognee-plugin" / "venv" / ("Scripts" if os.name == "nt" else "bin")
    ) / ("python.exe" if os.name == "nt" else "python")
    venv_python.parent.mkdir(parents=True, exist_ok=True)
    venv_python.write_text("")
    script = tmp_path / "_remember_http.py"
    script.write_text("")
    monkeypatch.setattr(sys, "argv", [str(script)])
    monkeypatch.delenv("COGNEE_PLUGIN_IN_VENV", raising=False)
    restarted = []
    monkeypatch.setattr(os, "execv", lambda *a: restarted.append(a))
    monkeypatch.setattr(os, "execve", lambda *a: restarted.append(a))
    monkeypatch.setattr("subprocess.call", lambda *a, **k: restarted.append(a) or 0)

    assert rh.project_node_sets("project_docs", "primary", "s") == []
    assert not restarted
    assert "_plugin_common" in sys.modules, "the lookup must have loaded the module for real"
