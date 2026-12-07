"""Hooks run through hook_runner.py, launched the way each host launches them.

Every other tier runs a hook as ``[sys.executable, script]`` with a hand-built
environment and PYTHONIOENCODING pinned. The hosts do neither: they substitute
the plugin root into the hooks.json command string and hand it to their shell
(see utils.host_launch for exactly how). On Windows every Codex hook exited 1
with nothing in hook.log, because the failure happened before any hook's own
error handling.

Covered here, for both plugins:

* hook_runner.py itself: a crash (including an import-time one) exits 0, lands
  in hook-crash.log with its traceback and surfaces a rate-limited
  systemMessage; an explicit ``sys.exit`` is left alone; stdio is UTF-8.
* hooks.json as the host executes it, against stub scripts: the quoting, the
  argument passing, that no hook runs twice, and which interpreter each
  real-world Python setup ends up with (py launcher only, python only, the
  Microsoft Store aliases, no Python at all).
* Claude Code on a Windows machine without Git Bash, where it falls back to
  PowerShell.

The real hook scripts, in a whole session, are driven in e2e/test_host_session.py.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

import pytest
from utils import host_launch as hl
from utils.hooklog import hook_events
from utils.suites import ALL_SUITES, state_dir

_RUNNER = hl.RUNNER


@pytest.fixture
def host(suite):
    if not hl.launches_through_runner(suite):
        pytest.skip(f"{suite.name}: hooks are not launched through hook_runner.py")
    return suite


@pytest.fixture
def host_shell(host):
    if not hl.host_shell_available(host):
        pytest.skip(f"{host.name}: the host's shell is not installed")
    return host


def _env(home: Path, **extra: str) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith(("COGNEE_", "PYTHONIO"))}
    env.pop("PYTHONUTF8", None)
    env["HOME"] = str(home)
    env["USERPROFILE"] = str(home)
    env.update(extra)
    return env


def _run_runner(suite, home: Path, script: Path, *args: str, stdin: str = "{}"):
    return subprocess.run(
        [sys.executable, str(suite.scripts_dir / _RUNNER), str(script), *args],
        input=stdin.encode("utf-8"),
        env=_env(home),
        capture_output=True,
        timeout=60,
    )


def _crash_log(suite, home: Path) -> Path:
    return home / ".cognee-plugin" / suite.state_subdir / "hook-crash.log"


def test_runner_copies_differ_only_in_the_state_dir():
    """Every plugin that ships the runner (Cursor's adapter launches its inner
    hooks through it too); a fix to one copy must reach the others."""
    shipping = [s for s in ALL_SUITES if (s.scripts_dir / _RUNNER).is_file()]
    assert {s.name for s in shipping} >= set(hl.PLACEHOLDERS) | {"cursor"}
    texts = {}
    for suite in shipping:
        path = suite.scripts_dir / _RUNNER
        texts[suite.name] = path.read_text(encoding="utf-8").replace(
            f'_STATE_SUBDIR = "{suite.state_subdir}"', '_STATE_SUBDIR = "<plugin>"'
        )
    assert len(set(texts.values())) == 1, "hook_runner.py copies have drifted apart"


# --- the runner --------------------------------------------------------------


def test_import_time_crash_is_logged_reported_once_and_exits_zero(host, temp_home, tmp_path):
    script = tmp_path / "broken-hook.py"
    script.write_text("import _no_such_plugin_module\n", encoding="utf-8")

    first = _run_runner(host, temp_home, script)
    assert first.returncode == 0, first.stderr
    message = json.loads(first.stdout.decode("utf-8"))["systemMessage"]
    assert "broken-hook.py" in message and "ModuleNotFoundError" in message
    assert "hook-crash.log" in message
    assert b"ModuleNotFoundError" in first.stderr

    log = _crash_log(host, temp_home).read_text(encoding="utf-8")
    assert "Traceback" in log and "_no_such_plugin_module" in log

    # PostToolUse fires on every tool call: the same crash must not repeat the
    # message each time, but it is still logged.
    second = _run_runner(host, temp_home, script)
    assert second.returncode == 0
    assert second.stdout == b""
    assert _crash_log(host, temp_home).read_text(encoding="utf-8").count("Traceback") == 2


def test_crash_after_output_does_not_append_a_second_json_document(host, temp_home, tmp_path):
    script = tmp_path / "half-done.py"
    script.write_text(
        'import json\nprint(json.dumps({"ok": True}))\nraise RuntimeError("late")\n',
        encoding="utf-8",
    )
    result = _run_runner(host, temp_home, script)
    assert result.returncode == 0
    assert json.loads(result.stdout.decode("utf-8")) == {"ok": True}
    assert "RuntimeError: late" in _crash_log(host, temp_home).read_text(encoding="utf-8")


def test_explicit_exit_status_is_preserved(host, temp_home, tmp_path):
    script = tmp_path / "exits.py"
    script.write_text("import sys\nsys.exit(3)\n", encoding="utf-8")
    result = _run_runner(host, temp_home, script)
    assert result.returncode == 3
    assert not _crash_log(host, temp_home).exists()


def test_script_runs_as_main_with_its_own_argv_and_utf8_stdio(host, temp_home, tmp_path):
    script = tmp_path / "echo-hook.py"
    script.write_text(
        "import json, os, sys\n"
        "payload = json.loads(sys.stdin.read())\n"
        "print(json.dumps({'name': __name__, 'argv': sys.argv,\n"
        "                  'file': os.path.basename(__file__),\n"
        "                  'prompt': payload['prompt'],\n"
        "                  'runner': os.environ.get('COGNEE_HOOK_RUNNER', '')},\n"
        "                 ensure_ascii=False))\n",
        encoding="utf-8",
    )
    prompt = "naïve — café ✓ 记忆"
    result = _run_runner(
        host, temp_home, script, "--stop", stdin=json.dumps({"prompt": prompt}, ensure_ascii=False)
    )
    assert result.returncode == 0, result.stderr
    out = json.loads(result.stdout.decode("utf-8"))
    assert out["name"] == "__main__"
    assert out["file"] == "echo-hook.py"
    assert out["argv"] == [str(script), "--stop"]
    assert out["prompt"] == prompt
    assert Path(out["runner"]).name == _RUNNER


# --- the hook_run record in hook.log -------------------------------------------

_PAYLOAD = {
    "hook_event_name": "PreToolUse",
    "tool_name": "Read",
    "session_id": "session-1",
    "agent_id": "agent-7",
    "prompt_id": "prompt-3c9e",
    "tool_use_id": "toolu_01AbC",
    "prompt": "SENTINEL-PROMPT-6d1f",
    "tool_input": {"file_path": "/repo/SENTINEL-PATH-6d1f/queue.py"},
}


def _runs(suite, home: Path) -> list[dict]:
    return [detail for event, detail in hook_events(suite, home) if event == "hook_run"]


def test_a_run_records_what_the_host_received(host, temp_home, tmp_path):
    script = tmp_path / "inject-hook.py"
    script.write_text(
        "import json, sys\n"
        "json.loads(sys.stdin.read())\n"
        "print(json.dumps({'systemMessage': 'Cognee · 2 lessons for queue.py',\n"
        "                  'hookSpecificOutput': {'hookEventName': 'PreToolUse',\n"
        "                                         'additionalContext': 'Lessons:\\n- one'}}))\n",
        encoding="utf-8",
    )
    result = _run_runner(host, temp_home, script, stdin=json.dumps(_PAYLOAD))
    assert result.returncode == 0, result.stderr

    [run] = _runs(host, temp_home)
    assert run["script"] == "inject-hook.py"
    assert (run["hook"], run["tool"], run["session"], run["agent_id"]) == (
        "PreToolUse",
        "Read",
        "session-1",
        "agent-7",
    )
    # The turn and the tool call the run belongs to, for the inspector (SDK-2024).
    assert (run["prompt_id"], run["tool_use_id"]) == ("prompt-3c9e", "toolu_01AbC")
    record = json.loads((state_dir(host, temp_home) / "hook.log").read_text().splitlines()[-1])
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}\+00:00", record["ts"])
    assert run["outcome"] == "ok"
    assert isinstance(run["duration_ms"], int) and run["duration_ms"] >= 0
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}\+00:00", run["started_at"])
    assert run["shown"] == "Cognee · 2 lessons for queue.py"
    assert run["added_for_claude"] == "Lessons:\n- one"
    assert run["added_chars"] == len("Lessons:\n- one")
    assert not {"silent", "truncated", "reexec"} & set(run)
    # The payload says which hook ran; what the user typed and what the tool read stay out.
    log = (state_dir(host, temp_home) / "hook.log").read_text(encoding="utf-8")
    assert "SENTINEL-PROMPT-6d1f" not in log and "SENTINEL-PATH-6d1f" not in log


def test_a_hook_that_hands_back_nothing_is_recorded_as_silent(host, temp_home, tmp_path):
    script = tmp_path / "quiet-hook.py"
    script.write_text("import sys\nsys.stdin.read()\n", encoding="utf-8")
    result = _run_runner(host, temp_home, script, "--stop", stdin=json.dumps(_PAYLOAD))
    assert result.returncode == 0, result.stderr

    [run] = _runs(host, temp_home)
    assert run["silent"] is True
    assert run["args"] == ["--stop"]
    assert not {"shown", "added_for_claude", "decision"} & set(run)


def test_only_what_the_host_uses_is_recorded_as_shown_or_added(host, temp_home, tmp_path):
    # The recall hook's shape: a systemMessage inside hookSpecificOutput, which Claude
    # Code does not show, and an additionalContext at the top level, which it ignores.
    script = tmp_path / "misplaced-hook.py"
    script.write_text(
        "import json, sys\n"
        "sys.stdin.read()\n"
        "print(json.dumps({'additionalContext': 'ignored by the host',\n"
        "                  'hookSpecificOutput': {'hookEventName': 'UserPromptSubmit',\n"
        "                                         'systemMessage': 'never shown',\n"
        "                                         'additionalContext': 'memory'}}))\n",
        encoding="utf-8",
    )
    _run_runner(host, temp_home, script, stdin=json.dumps({"hook_event_name": "UserPromptSubmit"}))

    [run] = _runs(host, temp_home)
    assert "shown" not in run
    assert run["added_for_claude"] == "memory"


def test_exits_crashes_and_denials_are_recorded_with_their_outcome(host, temp_home, tmp_path):
    exits = tmp_path / "exits.py"
    exits.write_text("import sys\nsys.exit(3)\n", encoding="utf-8")
    crashes = tmp_path / "crashes.py"
    crashes.write_text("raise RuntimeError('boom')\n", encoding="utf-8")
    denies = tmp_path / "denies.py"
    denies.write_text(
        "import json\n"
        "print(json.dumps({'hookSpecificOutput': {'hookEventName': 'PreToolUse',\n"
        "    'permissionDecision': 'deny', 'permissionDecisionReason': 'read lines 1-200'}}))\n",
        encoding="utf-8",
    )
    for script in (exits, crashes, denies):
        _run_runner(host, temp_home, script)

    by_script = {run["script"]: run for run in _runs(host, temp_home)}
    assert (by_script["exits.py"]["outcome"], by_script["exits.py"]["exit_code"]) == ("exit", 3)
    crash = by_script["crashes.py"]
    assert crash["outcome"] == "crash" and "RuntimeError: boom" in crash["error"]
    assert "crashes.py failed" in crash["shown"]  # the crash message the user saw
    deny = by_script["denies.py"]
    assert (deny["decision"], deny["reason"]) == ("deny", "read lines 1-200")


def test_long_model_text_is_capped_and_says_so(host, temp_home, tmp_path):
    script = tmp_path / "long-hook.py"
    script.write_text(
        "import json\n"
        "print(json.dumps({'hookSpecificOutput': {'hookEventName': 'UserPromptSubmit',\n"
        "    'additionalContext': 'x' * 70000}}))\n",
        encoding="utf-8",
    )
    _run_runner(host, temp_home, script)

    [run] = _runs(host, temp_home)
    assert run["added_chars"] == 70000
    assert len(run["added_for_claude"]) == 65536
    assert run["truncated"] == ["added_for_claude"]


_SECRET = "sk-ant-api03-abcdefghijklmnopqrstuvwxyz0123456789"
_LEAKY_HOOK = (
    "import json\n"
    "text = 'Earlier: <private>SENTINEL-PRIVATE-6d1f</private> api_key=%s done'\n"
    "print(json.dumps({'hookSpecificOutput': {'hookEventName': 'PreToolUse',\n"
    "    'additionalContext': text, 'permissionDecision': 'deny',\n"
    "    'permissionDecisionReason': text}}))\n"
) % _SECRET


def test_model_text_is_logged_without_private_spans_or_secrets(host, temp_home, tmp_path):
    script = tmp_path / "leaky-hook.py"
    script.write_text(_LEAKY_HOOK, encoding="utf-8")
    result = _run_runner(host, temp_home, script)
    assert result.returncode == 0, result.stderr
    # The host still gets the hook's own text: only the log is cleaned.
    assert _SECRET in result.stdout.decode("utf-8")

    [run] = _runs(host, temp_home)
    assert run["added_for_claude"] == run["reason"]
    assert run["added_for_claude"].startswith("Earlier: [private] ")
    assert run["added_chars"] == len(
        "Earlier: <private>SENTINEL-PRIVATE-6d1f</private> api_key= done"
    ) + len(_SECRET)
    log = (state_dir(host, temp_home) / "hook.log").read_text(encoding="utf-8")
    assert "SENTINEL-PRIVATE-6d1f" not in log and _SECRET not in log


def test_model_text_that_cannot_be_sanitized_is_left_out(host, temp_home, tmp_path):
    # A runner whose plugin modules are gone still runs the hook, and logs no raw text.
    runner = tmp_path / "alone" / _RUNNER
    runner.parent.mkdir()
    shutil.copy(host.scripts_dir / _RUNNER, runner)
    script = tmp_path / "leaky-hook.py"
    script.write_text(_LEAKY_HOOK, encoding="utf-8")
    result = subprocess.run(
        [sys.executable, str(runner), str(script)],
        input=b"{}",
        env=_env(temp_home),
        capture_output=True,
        timeout=60,
    )
    assert result.returncode == 0, result.stderr
    assert _SECRET in result.stdout.decode("utf-8")

    [run] = _runs(host, temp_home)
    assert run["withheld"] == ["added_for_claude", "reason"]
    assert run["added_chars"] > 0 and run["decision"] == "deny"
    assert not {"added_for_claude", "reason"} & set(run)
    assert _SECRET not in (state_dir(host, temp_home) / "hook.log").read_text(encoding="utf-8")


@pytest.mark.skipif(os.name == "nt", reason="POSIX file modes")
def test_a_log_from_an_earlier_version_becomes_private_to_its_owner(host, temp_home, tmp_path):
    log = state_dir(host, temp_home) / "hook.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    log.write_text("", encoding="utf-8")
    log.chmod(0o644)
    script = tmp_path / "quiet-hook.py"
    script.write_text("pass\n", encoding="utf-8")
    _run_runner(host, temp_home, script)
    assert log.stat().st_mode & 0o777 == 0o600


def test_plain_stdout_of_a_prompt_hook_is_recorded_as_model_text(host, temp_home, tmp_path):
    script = tmp_path / "plain-hook.py"
    script.write_text(
        "import sys\nsys.stdin.read()\nprint('Relevant memory: one')\n", encoding="utf-8"
    )
    _run_runner(host, temp_home, script, stdin=json.dumps({"hook_event_name": "UserPromptSubmit"}))

    [run] = _runs(host, temp_home)
    assert run["added_for_claude"] == "Relevant memory: one"


@pytest.mark.skipif(sys.platform == "win32", reason="os.execv starts a new process on Windows")
def test_a_reexec_keeps_stdin_whole_counts_from_the_first_start_and_records_once(
    host, temp_home, tmp_path
):
    # What _plugin_common._reexec_into_venv does: the process image is replaced by
    # the runner again, with the same pid and environment, before stdin is read.
    script = tmp_path / "reexec-hook.py"
    script.write_text(
        "import json, os, sys, time\n"
        "if os.environ.get('TEST_REEXECED') != '1':\n"
        "    os.environ['TEST_REEXECED'] = '1'\n"
        "    time.sleep(0.3)\n"
        "    os.execv(sys.executable,\n"
        "             [sys.executable, os.environ['COGNEE_HOOK_RUNNER'], *sys.argv])\n"
        "payload = json.loads(sys.stdin.read())\n"
        "print(json.dumps({'systemMessage': 'got ' + payload['hook_event_name']}))\n",
        encoding="utf-8",
    )
    launched = time.time()
    result = _run_runner(host, temp_home, script, stdin=json.dumps(_PAYLOAD))
    ended = time.time()
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout.decode("utf-8")) == {"systemMessage": "got PreToolUse"}

    [run] = _runs(host, temp_home)
    assert run["reexec"] is True
    assert run["duration_ms"] >= 300
    # started_at is the first start, before the re-exec, not the second image's start.
    started = datetime.fromisoformat(run["started_at"]).timestamp()
    assert launched - 0.01 <= started <= ended - 0.3


def test_a_start_mark_left_by_another_process_is_ignored(host, temp_home, tmp_path):
    script = tmp_path / "quick-hook.py"
    script.write_text("", encoding="utf-8")
    subprocess.run(
        [sys.executable, str(host.scripts_dir / _RUNNER), str(script)],
        input=b"{}",
        env=_env(temp_home, COGNEE_HOOK_STARTED_AT="1:1000.0"),
        capture_output=True,
        timeout=60,
    )
    [run] = _runs(host, temp_home)
    assert "reexec" not in run
    assert run["duration_ms"] < 60_000


def test_an_unwritable_log_never_fails_the_hook(host, temp_home, tmp_path):
    (temp_home / ".cognee-plugin").write_text("not a directory", encoding="utf-8")
    script = tmp_path / "ok-hook.py"
    script.write_text("import json\nprint(json.dumps({'ok': True}))\n", encoding="utf-8")
    result = _run_runner(host, temp_home, script)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout.decode("utf-8")) == {"ok": True}


# --- hooks.json, executed the way the host executes it -----------------------


def test_every_hook_goes_through_the_runner(host):
    pattern = hl.script_pattern(host)
    keys = ("command", "commandWindows") if host.name == "codex" else ("command",)
    for event, hook in hl.all_hook_entries(host):
        for key in keys:
            command = hook.get(key, "")
            assert command, f"{event}: no {key}"
            scripts = pattern.findall(command)
            assert scripts and scripts[0] == _RUNNER, (
                f"{event} {key} bypasses the runner: {command}"
            )
            assert len(scripts) >= 2 and scripts[1] != _RUNNER, (
                f"{event} {key}: runner without a hook"
            )
        if "commandWindows" in keys:
            # Both variants must launch the same script with the same arguments.
            posix_tail = hook["command"].split(" || ")[0].split(" ", 1)[1]
            windows_tail = hook["commandWindows"].split(" || ")[0].split(" ", 2)[2]
            assert posix_tail == windows_tail, event


_STUB = (
    "import json, os, sys, uuid\n"
    "record = {'script': os.path.basename(__file__), 'args': sys.argv[1:],\n"
    "          'stdin': sys.stdin.read(),\n"
    "          'interpreter': os.environ.get('COGNEE_TEST_INTERPRETER', '')}\n"
    "out = os.path.join(os.environ['STUB_CALLS'], uuid.uuid4().hex + '.json')\n"
    "with open(out, 'w', encoding='utf-8') as f:\n"
    "    json.dump(record, f, ensure_ascii=False)\n"
)


def _stub_plugin_root(suite, tmp_path: Path) -> tuple[Path, Path]:
    """A plugin root whose hook scripts only record how they were invoked."""
    root = tmp_path / "Plugin Root With Spaces"
    scripts = root / "scripts"
    scripts.mkdir(parents=True)
    shutil.copy2(suite.scripts_dir / _RUNNER, scripts / _RUNNER)
    calls = tmp_path / "calls"
    calls.mkdir()
    pattern = hl.script_pattern(suite)
    for _, hook in hl.all_hook_entries(suite):
        for name in set(pattern.findall(hook["command"])) - {_RUNNER}:
            (scripts / name).write_text(_STUB, encoding="utf-8")
    return root, calls


def _records(calls: Path) -> list[dict]:
    return [json.loads(p.read_text(encoding="utf-8")) for p in calls.iterdir()]


def _run_host(suite, hook, root, home, calls, stdin: bytes, *, path_env=None, login_shell=True):
    env = _env(home, STUB_CALLS=str(calls))
    env.update(hl.host_env(suite, home, root, quiet=False))
    env["STUB_CALLS"] = str(calls)
    if path_env:
        env.update(path_env)
    return subprocess.run(
        hl.host_command(suite, hook, root, login_shell=login_shell),
        input=stdin,
        env=env,
        capture_output=True,
        timeout=60,
    )


def test_hooks_json_commands_run_once_through_the_host_shell(host_shell, temp_home, tmp_path):
    root, calls = _stub_plugin_root(host_shell, tmp_path)
    pattern = hl.script_pattern(host_shell)
    payload = json.dumps({"hook_event_name": "probe", "prompt": "café ✓"}, ensure_ascii=False)

    for event, hook in hl.all_hook_entries(host_shell):
        for stale in calls.iterdir():
            stale.unlink()
        result = _run_host(host_shell, hook, root, temp_home, calls, payload.encode("utf-8"))
        assert result.returncode == 0, f"{event}: {result.stderr.decode('utf-8', 'replace')}"

        records = _records(calls)
        assert len(records) == 1, f"{event}: hook ran {len(records)} times"
        expected_script, *expected_args = (
            pattern.findall(hook["command"])[1:2]
            + hook["command"].split(" || ")[0].rsplit('"', 1)[1].split()
        )
        assert records[0]["script"] == expected_script, event
        assert records[0]["args"] == expected_args, event
        assert records[0]["stdin"] == payload, event


def test_hooks_json_command_survives_a_crashing_hook(host_shell, temp_home, tmp_path):
    root, calls = _stub_plugin_root(host_shell, tmp_path)
    _, hook = hl.all_hook_entries(host_shell)[0]
    target = hl.script_pattern(host_shell).findall(hook["command"])[1]
    (root / "scripts" / target).write_text("raise RuntimeError('boom')\n", encoding="utf-8")

    result = _run_host(host_shell, hook, root, temp_home, calls, b"{}")
    assert result.returncode == 0, result.stderr
    # Exactly one crash: the `||` fallback must not rerun a hook that started.
    log = _crash_log(host_shell, temp_home).read_text(encoding="utf-8")
    assert log.count("RuntimeError: boom") == 1


# --- which Python a real machine ends up with ---------------------------------
#
# (present, Store aliases, interpreter cmd.exe picks, interpreter a POSIX/Git
# Bash shell picks). None means no hook can start: the host must see a failure
# with the reason on stderr rather than a silent success. cmd.exe is Codex on
# Windows (`py -3 … || python …`); the POSIX shell is Codex elsewhere and Claude
# Code everywhere (`python3 … || python …`).
_INTERPRETER_SETUPS = {
    "python.org": (("py", "python"), ("python3",), "py", "python"),
    "python-only": (("python",), (), "python", "python"),
    "store-python": (("python3", "python"), (), "python", "python3"),
    "store-aliases-only": ((), ("python3", "python"), None, None),
    "python3-only": (("python3",), (), None, "python3"),
    "nothing": ((), (), None, None),
}


def _uses_cmd(suite) -> bool:
    return suite.name == "codex" and os.name == "nt"


@pytest.mark.parametrize("setup", list(_INTERPRETER_SETUPS))
def test_each_python_setup_starts_the_hook_once_or_fails_loudly(
    host_shell, temp_home, tmp_path, setup
):
    present, stores, via_cmd, via_sh = _INTERPRETER_SETUPS[setup]
    expected = via_cmd if _uses_cmd(host_shell) else via_sh
    root, calls = _stub_plugin_root(host_shell, tmp_path)
    shims = hl.make_shims(tmp_path / "bin", present=present, store_stubs=stores)
    _, hook = hl.all_hook_entries(host_shell)[0]

    result = _run_host(
        host_shell,
        hook,
        root,
        temp_home,
        calls,
        b"{}",
        path_env=hl.shim_path_env(shims),
        # A login shell may rebuild PATH from the system profile (macOS
        # path_helper), which would put the real interpreters back.
        login_shell=False,
    )
    records = _records(calls)
    stderr = result.stderr.decode("utf-8", "replace")
    if expected is None:
        assert records == [], f"{setup}: a hook ran with no usable Python: {records}"
        assert result.returncode != 0, f"{setup}: no Python, yet the host would see success"
        assert stderr.strip(), f"{setup}: the failure gives the user no reason"
        return
    assert result.returncode == 0, f"{setup}: {stderr}"
    assert [r["interpreter"] for r in records] == [expected], f"{setup}: {records}"


# --- Claude Code on Windows without Git Bash ----------------------------------


def _powershells() -> list:
    windows_ps = shutil.which("powershell.exe")
    pwsh = shutil.which("pwsh.exe") or shutil.which("pwsh")
    return [
        pytest.param(
            windows_ps,
            id="windows-powershell-5.1",
            marks=[
                pytest.mark.skipif(not windows_ps, reason="Windows PowerShell is not installed"),
                # Windows PowerShell 5.1 has no `||` operator, and every hook
                # command uses it for the python3 -> python fallback.
                pytest.mark.xfail(
                    strict=True,
                    reason="hooks.json's `||` fallback is a parse error in Windows PowerShell 5.1",
                ),
            ],
        ),
        pytest.param(
            pwsh,
            id="powershell-7",
            marks=pytest.mark.skipif(not pwsh, reason="PowerShell 7 is not installed"),
        ),
    ]


@pytest.mark.skipif(os.name != "nt", reason="the PowerShell fallback exists only on Windows")
@pytest.mark.parametrize("powershell", _powershells())
def test_claude_code_hooks_run_under_the_powershell_fallback(
    suite, temp_home, tmp_path, powershell
):
    """Claude Code runs hooks with PowerShell when Git Bash isn't installed."""
    if suite.name != "claude-code":
        pytest.skip(f"{suite.name}: only Claude Code falls back to PowerShell")
    root, calls = _stub_plugin_root(suite, tmp_path)
    shims = hl.make_shims(tmp_path / "bin", present=("python3", "python"))
    env = _env(temp_home, STUB_CALLS=str(calls), **hl.shim_path_env(shims))
    env["CLAUDE_PLUGIN_ROOT"] = str(root)

    for event, hook in hl.all_hook_entries(suite):
        for stale in calls.iterdir():
            stale.unlink()
        command = hook["command"].replace(hl.PLACEHOLDERS["claude-code"], root.as_posix())
        result = subprocess.run(
            [powershell, "-NoProfile", "-NonInteractive", "-Command", command],
            input=b"{}",
            env=env,
            capture_output=True,
            timeout=60,
        )
        assert result.returncode == 0, f"{event}: {result.stderr.decode('utf-8', 'replace')}"
        assert len(_records(calls)) == 1, event


# --- hook tracing (a development aid, off by default) ---------------------------


def _trace_lines(suite, home: Path) -> list[dict]:
    path = home / ".cognee-plugin" / suite.state_subdir / "hook-trace.log"
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def _trace_on(suite, home: Path) -> None:
    state = home / ".cognee-plugin" / suite.state_subdir
    state.mkdir(parents=True, exist_ok=True)
    (state / "hook-trace.on").write_text("")


_ECHO_HOOK = (
    "import json, sys\n"
    "payload = json.load(sys.stdin)\n"
    "print(json.dumps({'session': payload['session_id']}))\n"
)
_PAYLOAD = json.dumps(
    {"session_id": "s-1", "hook_event_name": "PostToolUse", "tool_name": "Bash", "prompt": "secret"}
)


def test_tracing_is_off_unless_switched_on(host, tmp_path):
    script = tmp_path / "hook.py"
    script.write_text(_ECHO_HOOK)
    result = _run_runner(host, tmp_path, script, stdin=_PAYLOAD)
    assert json.loads(result.stdout) == {"session": "s-1"}
    assert _trace_lines(host, tmp_path) == []


def test_a_traced_hook_logs_its_start_and_end_and_still_gets_its_payload(host, tmp_path):
    script = tmp_path / "hook.py"
    script.write_text(_ECHO_HOOK)
    _trace_on(host, tmp_path)
    result = _run_runner(host, tmp_path, script, "--stop", stdin=_PAYLOAD)
    # The payload is read for the trace and handed on to the hook unchanged.
    assert json.loads(result.stdout) == {"session": "s-1"}
    started, finished = _trace_lines(host, tmp_path)
    assert started["event"] == "hook_started" and finished["event"] == "hook_finished"
    assert started["pid"] == finished["pid"]
    assert started["detail"] == {
        "hook": "PostToolUse",
        "session": "s-1",
        "tool": "Bash",
        "script": "hook.py --stop",
    }
    assert finished["detail"]["outcome"] == "ok" and finished["detail"]["printed"] is True
    assert isinstance(finished["detail"]["ms"], int)
    # Milliseconds, so runs that start within one second keep their order.
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}\+00:00", started["ts"])
    # Names only: nothing of the prompt or the tool input is written.
    assert "secret" not in json.dumps([started, finished])


def test_a_traced_hook_that_exits_or_crashes_says_how_it_ended(host, tmp_path):
    _trace_on(host, tmp_path)
    exiting = tmp_path / "exiting.py"
    exiting.write_text("import sys\nsys.exit(2)\n")
    assert _run_runner(host, tmp_path, exiting, stdin=_PAYLOAD).returncode == 2
    crashing = tmp_path / "crashing.py"
    crashing.write_text("raise RuntimeError('boom')\n")
    assert _run_runner(host, tmp_path, crashing, stdin="not json").returncode == 0
    outcomes = [
        line["detail"]["outcome"]
        for line in _trace_lines(host, tmp_path)
        if line["event"] == "hook_finished"
    ]
    assert outcomes == ["exit 2", "crashed: RuntimeError: boom"]
    # A payload that is not JSON gives a trace line without its fields.
    assert _trace_lines(host, tmp_path)[2]["detail"] == {"script": "crashing.py"}


_REEXEC_HOOK = (
    "import json, os, sys\n"
    "if not os.environ.get('STUB_REEXECED'):\n"
    "    # As _plugin_common._reexec_into_venv does: same script, through the runner.\n"
    "    os.environ['STUB_REEXECED'] = '1'\n"
    "    os.execv(sys.executable, [sys.executable, os.environ['COGNEE_HOOK_RUNNER'], *sys.argv])\n"
    "payload = json.load(sys.stdin)\n"
    "print(json.dumps({'session': payload['session_id'], 'reexeced': True}))\n"
)


@pytest.mark.skipif(os.name == "nt", reason="os.execv starts a new process on Windows")
def test_a_traced_hook_keeps_its_payload_across_the_plugins_reexec(host, tmp_path):
    """The plugin re-executes each hook under its own interpreter before the hook
    reads stdin. Tracing reads the payload first, so it must still be there for the
    second process, and the run is one start and one end, with the payload's fields."""
    script = tmp_path / "hook.py"
    script.write_text(_REEXEC_HOOK)
    _trace_on(host, tmp_path)
    result = _run_runner(host, tmp_path, script, stdin=_PAYLOAD)
    assert json.loads(result.stdout) == {"session": "s-1", "reexeced": True}
    started, finished = _trace_lines(host, tmp_path)
    assert (started["event"], finished["event"]) == ("hook_started", "hook_finished")
    assert finished["detail"]["hook"] == "PostToolUse"
    assert finished["detail"]["session"] == "s-1"
    assert finished["detail"]["outcome"] == "ok"


@pytest.mark.skipif(os.name == "nt", reason="os.execv starts a new process on Windows")
def test_an_untraced_hook_reexecs_as_before(host, tmp_path):
    script = tmp_path / "hook.py"
    script.write_text(_REEXEC_HOOK)
    result = _run_runner(host, tmp_path, script, stdin=_PAYLOAD)
    assert json.loads(result.stdout) == {"session": "s-1", "reexeced": True}
    assert _trace_lines(host, tmp_path) == []
