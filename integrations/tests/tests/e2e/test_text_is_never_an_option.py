"""E2e: text given to remember or search stays text, whatever it contains.

The scripts run with a plugin venv present and the re-exec into it allowed, as
on a user's machine; the suite's usual environment turns that re-exec off.
"""

from __future__ import annotations

import os
import subprocess
import sys

import pytest
from utils.hooklog import hook_events


@pytest.fixture(autouse=True)
def _only_claude_code(suite):
    if suite.name != "claude-code":
        pytest.skip(f"{suite.name}: has no cognee_remember.py or cognee_search.py")


@pytest.fixture(autouse=True)
def plugin_venv(temp_home):
    venv = temp_home / ".cognee-plugin" / "venv"
    subprocess.run(
        [sys.executable, "-m", "venv", "--without-pip", str(venv)], check=True, timeout=300
    )


ALLOW_REEXEC = {"COGNEE_PLUGIN_IN_VENV": "", "COGNEE_REMEMBER_WAIT_SECONDS": "0"}


@pytest.mark.parametrize("via_stdin", [False, True], ids=["argument", "stdin"])
def test_remember_stores_the_text_verbatim(suite, run_hook, mock_server, tmp_path, via_stdin):
    notes = tmp_path / "notes.txt"
    notes.write_text("other notes", encoding="utf-8")
    text = f'please note --file {notes.as_posix()} in the "text" & more'
    args, stdin = (["--stdin"], text) if via_stdin else ([text], "")

    result = run_hook(
        suite,
        "cognee_remember.py",
        *args,
        stdin=stdin,
        service_url=mock_server.url,
        env=ALLOW_REEXEC,
    )

    assert result.returncode == 0, result.stderr
    call = mock_server.assert_called("POST", "/api/v1/remember")
    assert call["file_bodies"] == [text.encode("utf-8")]


@pytest.mark.parametrize("script", ["cognee_remember.py", "cognee_search.py"])
def test_the_scripts_never_re_exec(suite, run_hook, mock_server, temp_home, script):
    # An interpreter that cannot start: a re-exec attempt is logged on every OS.
    bin_dir = temp_home / ".cognee-plugin" / "venv" / ("Scripts" if os.name == "nt" else "bin")
    python = bin_dir / ("python.exe" if os.name == "nt" else "python")
    python.unlink()
    python.write_text("not an interpreter", encoding="utf-8")

    result = run_hook(suite, script, "two words", service_url=mock_server.url, env=ALLOW_REEXEC)

    assert result.returncode == 0, result.stderr
    events = [event for event, _ in hook_events(suite, temp_home)]
    assert "venv_reexec_failed" not in events


def test_text_with_a_file_is_refused(suite, run_hook, mock_server, tmp_path):
    notes = tmp_path / "notes.txt"
    notes.write_text("other notes", encoding="utf-8")

    result = run_hook(
        suite,
        "cognee_remember.py",
        "please",
        "--file",
        str(notes),
        service_url=mock_server.url,
        env=ALLOW_REEXEC,
    )

    assert result.returncode == 2
    mock_server.assert_not_called("POST", "/api/v1/remember")


@pytest.mark.parametrize("via_stdin", [False, True], ids=["argument", "stdin"])
def test_search_sends_the_whole_query(suite, run_hook, mock_server, via_stdin):
    query = "what does --dataset other do"
    args, stdin = (["--stdin"], query) if via_stdin else ([query], "")

    result = run_hook(
        suite,
        "cognee_search.py",
        *args,
        stdin=stdin,
        service_url=mock_server.url,
        env=ALLOW_REEXEC,
    )

    assert result.returncode == 0, result.stderr
    mock_server.assert_called("POST", "/api/v1/recall", query=query)
