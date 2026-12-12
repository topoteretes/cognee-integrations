#!/usr/bin/env python3
"""cognee-adhoc: run one check script from ``.cognee/adhoc/`` with a time limit.

cognee-adhoc [--timeout SECONDS] <script> [args...]
    Run a script that is in the checkout's .cognee/adhoc/, from the checkout's
    root: .py with the checkout's .venv Python when there is one, else this
    Python; .sh with bash. Stopped after SECONDS (COGNEE_ADHOC_TIMEOUT, default
    100); a stopped script exits 124. When this command is itself told to stop,
    it stops the script first. A run a Claude Code session started is added to that
    session's manifest (script, arguments, exit code, duration, turn), never its output.
cognee-adhoc --allow | --decline
    The user's answer to the session-start question: add the allow rules to
    .claude/settings.local.json, or not. Either answer is remembered.
"""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import _adhoc
import _run_notes

#: Below the 120 s after which Claude Code's Bash tool stops a command, so that the
#: limit a user meets is this one, which stops the script and says so.
DEFAULT_TIMEOUT_SECONDS = 100.0


def _interpreter_for(root: str, script: Path) -> list:
    if script.suffix == ".sh":
        return ["bash"]
    if script.suffix == ".py":
        for venv in (
            Path(root, ".venv", "bin", "python"),
            Path(root, ".venv", "Scripts", "python.exe"),
        ):
            if venv.exists():
                return [str(venv)]
        return [sys.executable]
    return []


def _stop(process: subprocess.Popen) -> None:
    """Stop the script and anything it started (its own process group on POSIX)."""
    try:
        if os.name == "nt":
            process.kill()
        else:
            os.killpg(process.pid, signal.SIGTERM)
            try:
                process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass  # it ended on its own meanwhile
    process.wait()


def _stop_script_when_stopped(process: subprocess.Popen) -> None:
    """Stop the script when this command is told to stop.

    The script runs in a session of its own, so a signal sent to this command (the
    host ending a tool call, Ctrl-C) does not reach it: without this it would run on.
    """

    def stop(signum, _frame) -> None:
        _stop(process)
        sys.exit(128 + signum)

    for name in ("SIGTERM", "SIGINT", "SIGHUP"):
        signum = getattr(signal, name, None)
        if signum is not None:
            try:
                signal.signal(signum, stop)
            except (OSError, ValueError):
                pass  # not settable here: the time limit still applies


def run(root: str, name: str, args: list, timeout: float) -> int:
    folder = (Path(root) / _adhoc.ADHOC).resolve()
    script = Path(name) if Path(name).exists() else folder / name
    script = script.resolve()
    command = _interpreter_for(root, script)
    if folder not in script.parents or not script.is_file() or not command:
        print(f"cognee-adhoc: {name} is not a .py or .sh script in {folder}", file=sys.stderr)
        return 2
    tracked = _adhoc.is_tracked(root, script)
    if tracked is None:
        print(
            f"cognee-adhoc: git could not say whether {script.name} is tracked, so it was "
            "not run (see `git status`, or run it directly instead)",
            file=sys.stderr,
        )
        return 2
    if tracked:
        # The allow rule covers scripts written here, not ones a clone brought along.
        print(
            f"cognee-adhoc: {script.name} is tracked by git, and cognee-adhoc runs only "
            "scripts that git does not track (run it directly instead)",
            file=sys.stderr,
        )
        return 2
    try:
        _adhoc.exclude_adhoc_from_git(root)
    except Exception:
        pass  # not a git checkout: nothing to exclude from
    whose = _run_notes.take_run_note(root, script.name)
    started, clock = datetime.now(timezone.utc).isoformat(timespec="seconds"), time.monotonic()
    process = subprocess.Popen(
        [*command, str(script), *args], cwd=root, start_new_session=os.name != "nt"
    )
    _stop_script_when_stopped(process)
    exit_code = None
    try:
        exit_code = _wait_for_script(process, script.name, timeout)
        return exit_code
    finally:
        # The session's manifest: which scripts ran in which turn, for whoever reruns
        # them. Here, so that a run this command was told to stop is recorded too: the
        # signal's handler leaves through ``sys.exit``, with the exit code it chose.
        if exit_code is None:
            exit_code = getattr(sys.exc_info()[1], "code", None)
        run_ = {
            "script": script.relative_to(Path(root).resolve()).as_posix(),
            "args": list(args),
            "exit_code": exit_code,
            "duration": round(time.monotonic() - clock, 3),
            "started": started,
        }
        _adhoc.record_run(whose, run_)


def _wait_for_script(process: subprocess.Popen, name: str, timeout: float) -> int:
    """The script's exit code; 124 when it was stopped at the time limit."""
    try:
        return process.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        _stop(process)
        print(f"cognee-adhoc: {name} stopped after {timeout:g} s", file=sys.stderr)
        return 124


def apply_allow_answer(root: str, allow: bool) -> int:
    try:
        _adhoc.exclude_adhoc_from_git(root)
        if allow:
            _adhoc.add_allow_rules(root)
        _adhoc.record_allow_decision(root, "allowed" if allow else "declined")
    except Exception as exc:
        print(f"cognee-adhoc: the answer was not saved: {exc}", file=sys.stderr)
        return 1
    if allow:
        print("Check scripts in .cognee/adhoc/ now run without a permission prompt.")
    else:
        print("Check scripts will ask for permission each time; not asked again here.")
    return 0


def main(argv: list) -> int:
    root = _adhoc.git_root(os.getcwd()) or os.getcwd()
    if argv[:1] in (["--allow"], ["--decline"]):
        return apply_allow_answer(root, argv[0] == "--allow")
    try:
        timeout = float(os.environ.get("COGNEE_ADHOC_TIMEOUT") or DEFAULT_TIMEOUT_SECONDS)
        if argv[:1] == ["--timeout"]:
            timeout, argv = float(argv[1]), argv[2:]
    except (IndexError, ValueError):
        argv = []
    if not argv:
        print(__doc__, file=sys.stderr)
        return 2
    return run(root, argv[0], argv[1:], timeout)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
