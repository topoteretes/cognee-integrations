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
* appends one ``hook_run`` record per run to ``hook.log``: which hook, how long
  it held the host, the line the user was shown (or that the hook stayed
  silent) and the text added for the model (see ``_log_run``).

Stdlib only, and nothing from the plugin is imported to run a hook: this file
has to work precisely when the plugin's own modules don't. The one plugin import
is ``_capture_policy.sanitize``, made while a record is written and only for a
hook that added text (``_sanitized``); when it fails, that text is left out. The
Claude Code, Codex and Cursor plugins carry identical copies apart from
``_STATE_SUBDIR``.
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
#: ``<pid>:<epoch seconds>`` of the first start of this hook process. The venv
#: re-exec replaces the process image but keeps its pid and environment, so the
#: runner in the new image measures from the first start; a child process the
#: hook spawns has another pid and starts its own clock.
STARTED_ENV = "COGNEE_HOOK_STARTED_AT"
_HOOK_LOG_NAME = "hook.log"
_RUN_EVENT = "hook_run"
#: Canonical name, as event_names.EVENT_NAMES["hook_runner:hook_run"] (not imported).
_RUN_EVENT_NAME = "runner.hook_run"
#: Longest text kept per field of a run record; past it the record says so.
_RUN_TEXT_CAP = 65536
_RUN_LINE_CAP = 4096
_RUN_FIELD_CAP = 200
#: Events whose plain-text stdout the host adds to the model's context.
_TEXT_CONTEXT_EVENTS = ("SessionStart", "UserPromptSubmit")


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
    """Proxy for sys.stdout that remembers what the hook printed.

    A crash report goes to stdout as JSON only when stdout is still empty, so it
    can never be appended to half a reply and corrupt what the host parses. The
    text itself is kept for the run record.
    """

    def __init__(self, stream):
        self._stream = stream
        self.written = False
        self._chunks = []

    def write(self, data):
        if data:
            self.written = True
            self._chunks.append(data)
        return self._stream.write(data)

    def text(self) -> str:
        return "".join(_as_text(chunk) for chunk in self._chunks)

    def __getattr__(self, name):
        return getattr(self._stream, name)


class _ReadRecorder:
    """Proxy for sys.stdin that keeps a copy of what the hook reads.

    The payload is recorded as the script consumes it and never read ahead: a
    hook that re-execs into the plugin venv must find stdin untouched in its new
    process image.
    """

    def __init__(self, stream):
        self._stream = stream
        self._chunks = []

    def _keep(self, data):
        if data:
            self._chunks.append(data)
        return data

    def read(self, *args):
        return self._keep(self._stream.read(*args))

    def readline(self, *args):
        return self._keep(self._stream.readline(*args))

    def readlines(self, *args):
        lines = self._stream.readlines(*args)
        self._chunks.extend(lines)
        return lines

    def __iter__(self):
        for line in self._stream:
            self._chunks.append(line)
            yield line

    def text(self) -> str:
        return "".join(_as_text(chunk) for chunk in self._chunks)

    def __getattr__(self, name):
        return getattr(self._stream, name)


def _as_text(chunk) -> str:
    if isinstance(chunk, bytes):
        return chunk.decode("utf-8", "replace")
    return str(chunk)


def _append_crash_log(log_dir: str, script: str, detail: str) -> str:
    path = os.path.join(log_dir, _CRASH_LOG_NAME)
    try:
        os.makedirs(log_dir, exist_ok=True)
        if os.path.exists(path) and os.path.getsize(path) > _CRASH_LOG_MAX_BYTES:
            os.replace(path, path + ".1")
        stamp = _utc_ms(time.time())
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
    message = "Cognee · hook {} failed ({}); details in {}".format(name, summary, log_path)
    try:
        sys.stderr.write(message + "\n")
    except Exception:
        pass
    if not stdout.written and _should_report(log_dir, "{}|{}".format(name, summary)):
        try:
            stdout.write(json.dumps({"systemMessage": message}) + "\n")
            stdout.flush()
        except Exception:
            pass
    return 0


# --- the run record ------------------------------------------------------------


def _read_or_set_start_mark() -> tuple:
    """(start time of this hook process, whether an earlier image recorded it)."""
    now = time.time()
    pid, _, stamp = os.environ.get(STARTED_ENV, "").partition(":")
    if pid == str(os.getpid()):
        try:
            return float(stamp), True
        except ValueError:
            pass
    os.environ[STARTED_ENV] = "{}:{}".format(os.getpid(), now)
    return now, False


def _utc_ms(epoch: float) -> str:
    """``epoch`` in UTC with milliseconds, as in ``2026-12-09T10:43:15.482+00:00``."""
    seconds, millis = divmod(int(round(epoch * 1000)), 1000)
    return "{}.{:03d}+00:00".format(
        time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(seconds)), millis
    )


def _exit_status(code) -> int:
    if code is None:
        return 0
    if isinstance(code, int):
        return code
    return 1  # sys.exit("message") prints the message and exits 1


def _store_capped_text(detail: dict, field: str, value: str, cap: int) -> None:
    if len(value) > cap:
        detail.setdefault("truncated", []).append(field)
        value = value[:cap]
    detail[field] = value


def _sanitized(text: str):
    """``text`` as every plugin log stores text, or None when that cannot be done.

    ``_capture_policy.sanitize`` drops ``<private>`` spans and masks secrets: the
    text a hook adds for the model can quote earlier prompts and answers.
    """
    try:
        from _capture_policy import sanitize

        clean = sanitize(text)
    except Exception:
        return None
    return clean if isinstance(clean, str) else None


def _model_text(detail: dict, field: str, value: str) -> None:
    """Record text the hook gave the model, sanitized; unsanitized text is withheld."""
    clean = _sanitized(value)
    if clean is None:
        detail.setdefault("withheld", []).append(field)
        return
    _store_capped_text(detail, field, clean, _RUN_TEXT_CAP)


def _payload_fields(text: str) -> dict:
    """Which hook ran, from its stdin payload: never the prompt or the tool input."""
    try:
        payload = json.loads(text) if text.strip() else None
    except ValueError:
        return {"payload": "unreadable"}
    if not isinstance(payload, dict):
        return {}
    fields = {}
    for field, keys in (
        ("hook", ("hook_event_name", "hookEventName")),
        ("tool", ("tool_name", "toolName")),
        ("session", ("session_id", "sessionId", "conversation_id")),
        ("agent_id", ("agent_id",)),
        ("agent_type", ("agent_type",)),
        ("prompt_id", ("prompt_id",)),
        ("tool_use_id", ("tool_use_id",)),
    ):
        for key in keys:
            value = payload.get(key)
            if isinstance(value, str) and value:
                fields[field] = value[:_RUN_FIELD_CAP]
                break
    return fields


def _output_fields(text: str, hook: str) -> dict:
    """What the host received: the line shown, the text added for the model, a decision.

    The host reads stdout as JSON only when all of it is one JSON document; any
    other stdout is plain text to it, and is recorded as such.
    """
    text = text.strip()
    if not text:
        return {"silent": True}
    detail = {}
    try:
        document = json.loads(text)
    except ValueError:
        document = None
    if not isinstance(document, dict):
        if hook in _TEXT_CONTEXT_EVENTS:
            detail["added_chars"] = len(text)
            _model_text(detail, "added_for_claude", text)
        else:
            _store_capped_text(detail, "stdout", text, _RUN_LINE_CAP)
        return detail
    specific = document.get("hookSpecificOutput")
    specific = specific if isinstance(specific, dict) else {}
    # Claude Code shows only the top-level systemMessage and reads additionalContext
    # only inside hookSpecificOutput; a field in the other place reaches nobody.
    shown = document.get("systemMessage")
    if isinstance(shown, str) and shown:
        _store_capped_text(detail, "shown", shown, _RUN_LINE_CAP)
    added = specific.get("additionalContext")
    if isinstance(added, str) and added:
        detail["added_chars"] = len(added)
        _model_text(detail, "added_for_claude", added)
    decision = specific.get("permissionDecision") or document.get("decision")
    if isinstance(decision, str) and decision:
        detail["decision"] = decision[:_RUN_FIELD_CAP]
    reason = specific.get("permissionDecisionReason") or document.get("reason")
    if isinstance(reason, str) and reason:
        _model_text(detail, "reason", reason)
    if document.get("continue") is False:
        detail["continue"] = False
    if not detail:
        detail["silent"] = True
    return detail


def _append_run_record(record: dict) -> None:
    """Append one line with a single write on an append-mode descriptor.

    The plugin's other writers of hook.log go through _logfiles (lock and
    rotation), which this file cannot import. An append-mode write lands whole
    at the end of the file; if a rotation renames the file meanwhile, the line
    lands in the rotated generation. Rotation stays with those writers.
    """
    home = os.path.expanduser("~")
    if not home or home == "~":
        return  # no state dir to write to; the temp dir is no place for this log
    log_dir = _log_dir()
    os.makedirs(log_dir, exist_ok=True)
    line = (json.dumps(record, default=str) + "\n").encode("utf-8", "backslashreplace")
    flags = os.O_WRONLY | os.O_APPEND | os.O_CREAT | getattr(os, "O_BINARY", 0)
    fd = os.open(os.path.join(log_dir, _HOOK_LOG_NAME), flags, 0o600)
    try:
        try:
            os.fchmod(fd, 0o600)  # a log from before this record keeps its old mode
        except (AttributeError, OSError):
            pass  # no fchmod on this platform, or not our file
        view = memoryview(line)
        while view:
            written = os.write(fd, view)
            if written <= 0:
                break
            view = view[written:]
    finally:
        os.close(fd)


def _log_run(script, args, started, reexec, stdin, stdout, outcome) -> None:
    """Record one hook run in hook.log. Never raises: a log must not fail a hook."""
    try:
        detail = {"script": os.path.basename(script)}
        if args:
            detail["args"] = [str(arg)[:_RUN_FIELD_CAP] for arg in args[:5]]
        detail.update(_payload_fields(stdin.text() if stdin is not None else ""))
        detail["started_at"] = _utc_ms(started)
        detail["duration_ms"] = max(0, int(round((time.time() - started) * 1000)))
        if reexec:
            detail["reexec"] = True
        detail.update(outcome)
        detail.update(_output_fields(stdout.text(), detail.get("hook", "")))
        record = {
            "ts": _utc_ms(time.time()),
            "pid": os.getpid(),
            "event": _RUN_EVENT,
            "event_name": _RUN_EVENT_NAME,
            "event_schema": 2,
            "detail": detail,
        }
        if os.environ.get("COGNEE_LOG_EVENT_SCHEMA") == "2":
            record.update(event=_RUN_EVENT_NAME, legacy_event=_RUN_EVENT)
        _append_run_record(record)
    except Exception:
        pass


# --- entry point -----------------------------------------------------------------


def main(argv: list) -> int:
    started, reexec = _read_or_set_start_mark()
    owner = os.getpid()
    _force_utf8_stdio()
    stdout = _WriteTracker(sys.stdout)
    sys.stdout = stdout
    stdin = _ReadRecorder(sys.stdin) if sys.stdin is not None else None
    if stdin is not None:
        sys.stdin = stdin

    if len(argv) < 2:
        sys.stderr.write("usage: hook_runner.py <hook-script.py> [args...]\n")
        return 0
    script = os.path.abspath(argv[1])
    outcome = {"outcome": "ok"}
    try:
        return _run(script, argv[2:], stdout, outcome)
    finally:
        # Only the process that started the hook records it, never a forked child.
        if os.getpid() == owner:
            _log_run(script, argv[2:], started, reexec, stdin, stdout, outcome)


def _run(script: str, args: list, stdout: _WriteTracker, outcome: dict) -> int:
    if sys.version_info < _MIN_PYTHON:
        summary = "Python {}.{} is too old; the hooks need {}.{} or newer".format(
            sys.version_info[0], sys.version_info[1], *_MIN_PYTHON
        )
        outcome.update(outcome="crash", error=summary)
        return _report(script, summary, summary + ": " + sys.executable, stdout)

    os.environ[RUNNER_ENV] = os.path.abspath(__file__)
    sys.argv = [script, *args]
    script_dir = os.path.dirname(script)
    if script_dir not in sys.path:
        sys.path.insert(0, script_dir)
    try:
        runpy.run_path(script, run_name="__main__")
    except SystemExit as exc:
        outcome.update(outcome="exit", exit_code=_exit_status(exc.code))
        raise  # the script chose its exit status
    except Exception as exc:
        summary = "{}: {}".format(type(exc).__name__, str(exc)[:200])
        outcome.update(outcome="crash", error=summary)
        return _report(script, summary, traceback.format_exc(), stdout)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
