#!/usr/bin/env python3
"""Run one hook script so that a crash is reported instead of swallowed.

hooks.json launches every hook as ``python hook_runner.py <script> [args...]``.
Without this, anything that fails before a hook's own ``try`` (an import-time
error in ``_plugin_common``, an unreadable stdin, an unsupported interpreter)
exits the interpreter with status 1. The host then shows at most "Hook
failed" (nothing at all for an async hook), no traceback reaches ``hook.log``,
and the ``|| python`` fallback in hooks.json runs the hook a second time.

The runner:

* forces UTF-8 on the hook's stdio (Windows pipes default to the ANSI code
  page, which can neither decode every prompt nor encode every reply);
* runs the script as ``__main__`` with the script as ``sys.argv[0]``, exactly as
  ``python <script>`` would;
* on an uncaught exception, appends the traceback to
  ``~/.cognee-plugin/<plugin>/hook-crash.log`` (the temp dir if no home can be
  resolved), prints one line to stderr, surfaces a rate-limited
  ``systemMessage`` so the user learns memory is off, and exits 0;
* leaves an explicit ``sys.exit(code)`` from the script untouched;
* with hook tracing on (the file ``hook-trace.on`` exists in the plugin's state
  dir), appends one ``hook_started`` and one ``hook_finished`` line per run to
  ``hook-trace.log`` there: the host's event, the script, the session, the tool,
  how long it took and how it ended. Off by default; a development aid.

Stdlib only, and nothing from the plugin is imported here: this file has to
work precisely when the plugin's own modules don't. The Claude Code, Codex and
Cursor plugins carry identical copies apart from ``_STATE_SUBDIR``.
"""

from __future__ import annotations

import json
import os
import runpy
import sys
import tempfile
import time
import traceback

#: The plugin's state dir under ~/.cognee-plugin (the only line that differs per plugin).
_STATE_SUBDIR = "claude-code"
_MIN_PYTHON = (3, 9)
_CRASH_LOG_NAME = "hook-crash.log"
_CRASH_LOG_MAX_BYTES = 1_000_000
_REPORTED_NAME = "hook-crash-reported.json"
# One systemMessage per distinct crash per hour: PostToolUse fires on every
# tool call, and repeating the same message each time would drown the session.
_REPORT_INTERVAL_SECONDS = 3600
#: Read by _plugin_common._reexec_into_venv so the venv re-exec keeps the runner.
RUNNER_ENV = "COGNEE_HOOK_RUNNER"
#: Hook tracing: on while this file exists in the state dir (touch it, remove it).
_TRACE_SWITCH_NAME = "hook-trace.on"
_TRACE_LOG_NAME = "hook-trace.log"
_TRACE_LOG_MAX_BYTES = 2_000_000
#: Carries a traced run across the hook's re-exec into the plugin's interpreter.
_TRACE_RUN_ENV = "COGNEE_HOOK_TRACE_RUN"


def _log_dir() -> str:
    home = os.path.expanduser("~")
    if home and home != "~":
        return os.path.join(home, ".cognee-plugin", _STATE_SUBDIR)
    return tempfile.gettempdir()


def _force_utf8_stdio() -> None:
    for name, errors in (
        ("stdin", "surrogateescape"),
        ("stdout", "surrogateescape"),
        ("stderr", "backslashreplace"),
    ):
        stream = getattr(sys, name, None)
        encoding = (
            (getattr(stream, "encoding", None) or "").lower().replace("-", "").replace("_", "")
        )
        if encoding == "utf8" or not hasattr(stream, "reconfigure"):
            continue
        try:
            stream.reconfigure(encoding="utf-8", errors=errors)
        except Exception:
            pass  # a stream that can't be reconfigured keeps working as it was


class _WriteTracker:
    """Proxy for sys.stdout that remembers whether the hook printed anything.

    A crash report goes to stdout as JSON only when stdout is still empty, so it
    can never be appended to half a reply and corrupt what the host parses.
    """

    def __init__(self, stream):
        self._stream = stream
        self.written = False

    def write(self, data):
        if data:
            self.written = True
        return self._stream.write(data)

    def __getattr__(self, name):
        return getattr(self._stream, name)


def _append_crash_log(log_dir: str, script: str, detail: str) -> str:
    path = os.path.join(log_dir, _CRASH_LOG_NAME)
    try:
        os.makedirs(log_dir, exist_ok=True)
        if os.path.exists(path) and os.path.getsize(path) > _CRASH_LOG_MAX_BYTES:
            os.replace(path, path + ".1")
        stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        header = "--- {} {} pid={} python={} ({})\n".format(
            stamp,
            os.path.basename(script),
            os.getpid(),
            ".".join(str(part) for part in sys.version_info[:3]),
            sys.executable,
        )
        with open(path, "a", encoding="utf-8", errors="backslashreplace") as handle:
            handle.write(header + detail.rstrip("\n") + "\n")
    except Exception:
        pass
    return path


def _should_report(log_dir: str, signature: str) -> bool:
    path = os.path.join(log_dir, _REPORTED_NAME)
    now = time.time()
    try:
        with open(path, encoding="utf-8") as handle:
            reported = json.load(handle)
        if not isinstance(reported, dict):
            reported = {}
    except Exception:
        reported = {}
    last = reported.get(signature)
    if isinstance(last, (int, float)) and now - last < _REPORT_INTERVAL_SECONDS:
        return False
    reported = {
        key: value
        for key, value in reported.items()
        if isinstance(value, (int, float)) and now - value < _REPORT_INTERVAL_SECONDS
    }
    reported[signature] = now
    try:
        os.makedirs(log_dir, exist_ok=True)
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(reported, handle)
    except Exception:
        pass
    return True


def _report(script: str, summary: str, detail: str, stdout: _WriteTracker) -> int:
    log_dir = _log_dir()
    log_path = _append_crash_log(log_dir, script, detail)
    name = os.path.basename(script)
    message = "Cognee memory: hook {} failed ({}). Details: {}".format(name, summary, log_path)
    try:
        sys.stderr.write("cognee-plugin: {}\n".format(message))
    except Exception:
        pass
    if not stdout.written and _should_report(log_dir, "{}|{}".format(name, summary)):
        try:
            stdout.write(json.dumps({"systemMessage": message}) + "\n")
            stdout.flush()
        except Exception:
            pass
    return 0


def _trace_enabled(log_dir: str) -> bool:
    try:
        return os.path.exists(os.path.join(log_dir, _TRACE_SWITCH_NAME))
    except Exception:
        return False


def _trace_payload() -> dict:
    """The fields of the host's payload a trace line names, read without losing it.

    The payload arrives once, on stdin, and the hook script reads it itself,
    possibly in a second process: the plugin re-executes a hook under its own
    interpreter (``os.execv``), and that process inherits file descriptor 0.
    So the text is copied into an unnamed temporary file that takes stdin's
    place: this process and any it execs read the payload from its start. An
    unreadable or non-JSON payload gives no fields.
    """
    import io

    try:
        raw = sys.stdin.buffer.read()
        holder = tempfile.TemporaryFile()
        holder.write(raw)
        holder.flush()
        holder.seek(0)
        os.dup2(holder.fileno(), 0)
        os.lseek(0, 0, os.SEEK_SET)
        holder.close()
        sys.stdin = io.TextIOWrapper(
            io.FileIO(0, closefd=False), encoding="utf-8", errors="surrogateescape"
        )
    except Exception:
        return {}
    try:
        payload = json.loads(raw.decode("utf-8", errors="replace")) if raw.strip() else {}
    except ValueError:
        return {}
    if not isinstance(payload, dict):
        return {}
    fields = {}
    for name, key in (
        ("hook", "hook_event_name"),
        ("session", "session_id"),
        ("tool", "tool_name"),
        ("source", "source"),
    ):
        value = payload.get(key)
        if isinstance(value, str) and value:
            fields[name] = value
    return fields


def _trace(log_dir: str, event: str, detail: dict) -> None:
    """Append one trace line; same shape as the plugin's hook.log lines."""
    path = os.path.join(log_dir, _TRACE_LOG_NAME)
    try:
        os.makedirs(log_dir, exist_ok=True)
        if os.path.exists(path) and os.path.getsize(path) > _TRACE_LOG_MAX_BYTES:
            os.replace(path, path + ".1")
        line = json.dumps(
            {
                "ts": time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime()),
                "pid": os.getpid(),
                "event": event,
                "detail": detail,
            }
        )
        with open(path, "a", encoding="utf-8", errors="backslashreplace") as handle:
            handle.write(line + "\n")
    except Exception:
        pass


def main(argv: list) -> int:
    _force_utf8_stdio()
    stdout = _WriteTracker(sys.stdout)
    sys.stdout = stdout

    if len(argv) < 2:
        sys.stderr.write("usage: hook_runner.py <hook-script.py> [args...]\n")
        return 0
    script = os.path.abspath(argv[1])

    if sys.version_info < _MIN_PYTHON:
        summary = "Python {}.{} is too old; the hooks need {}.{} or newer".format(
            sys.version_info[0], sys.version_info[1], *_MIN_PYTHON
        )
        return _report(script, summary, summary + ": " + sys.executable, stdout)

    os.environ[RUNNER_ENV] = os.path.abspath(__file__)
    sys.argv = [script, *argv[2:]]
    script_dir = os.path.dirname(script)
    if script_dir not in sys.path:
        sys.path.insert(0, script_dir)

    log_dir = _log_dir()
    traced, started = None, time.time()
    if _trace_enabled(log_dir):
        # A hook that re-executes itself under the plugin's interpreter keeps
        # its pid: its run was announced, with the payload's fields, before the
        # exec. The variable is removed either way, so no child inherits it.
        run = None
        try:
            run = json.loads(os.environ.pop(_TRACE_RUN_ENV, "") or "null")
        except ValueError:
            pass
        if isinstance(run, dict) and run.get("pid") == os.getpid():
            traced, started = dict(run.get("detail") or {}), float(run.get("started") or started)
        else:
            traced = _trace_payload()
            traced["script"] = " ".join([os.path.basename(script), *argv[2:]])
            _trace(log_dir, "hook_started", traced)
        os.environ[_TRACE_RUN_ENV] = json.dumps(
            {"pid": os.getpid(), "detail": traced, "started": started}
        )

    def finished(outcome: str) -> None:
        if traced is not None:
            detail = dict(traced, ms=int((time.time() - started) * 1000), outcome=outcome)
            detail["printed"] = bool(getattr(stdout, "written", False))
            _trace(log_dir, "hook_finished", detail)

    try:
        runpy.run_path(script, run_name="__main__")
    except SystemExit as exit_request:
        finished("exit {}".format(exit_request.code if exit_request.code is not None else 0))
        raise  # the script chose its exit status
    except Exception as exc:
        summary = "{}: {}".format(type(exc).__name__, str(exc)[:200])
        finished("crashed: " + summary)
        return _report(script, summary, traceback.format_exc(), stdout)
    finished("ok")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
