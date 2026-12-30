"""When a turn is worth learning from before the session ends (SDK-2027).

A learning run (the server's ``improve``) normally waits for the end of the
session. At the end of a turn, three signals start one
in the background, with no model involved:

* **A command was fixed** (``command_fixed``): a command failed, and a later run
  of the same program in the turn succeeded (``pytest``, then ``ENV=test
  pytest``). Programs that answer with exit code 1 (``grep``, ``test``,
  ``diff``) do not fail that way. A run piped into another program
  (``pytest | tail``) ends with that program's exit code, so its failure is
  read from the summary a test runner printed.
* **A change reached a file that uses it** (``change_reached``): Claude edited a
  file and also a file that imports it. Tests are left out: a test changes with
  the code it tests in most turns.
* **A review proved a problem** (``review_problem``): a reviewer of the whole
  change (``_review``, SDK-2028) showed a problem with a test in this turn.

``signal`` finds the first of them. ``claim`` allows one run per project at a
time and one per ``gap_seconds()`` (10 minutes, ``COGNEE_LEARNING_GAP``), in
``coding/projects/<project>/``. While ``COGNEE_LEARNING_SIGNALS=log`` a signal
is only logged. ``learning-run.py`` does the run; ``learned`` later says what
it stored.
"""

from __future__ import annotations

import hashlib
import math
import os
import re
import shlex
import time
from pathlib import Path

import _messages
import _turn_lines
from _file_lock import file_lock
from _injection_ledger import atomic_json
from _plugin_common import hook_log

DEFAULT_GAP_SECONDS = 600.0
ENV_GAP = "COGNEE_LEARNING_GAP"
ENV_SIGNALS = "COGNEE_LEARNING_SIGNALS"
#: A run that reported nothing after this long is no longer waited for.
PENDING_SECONDS = 3600.0
#: Edited files compared for imports, and bytes of a file read for its imports.
MAX_EDITED_FILES = 20
MAX_IMPORT_BYTES = 512 * 1024

#: Programs whose exit code 1 is an answer ("no match", "differs"), not a failure.
ANSWERS_WITH_ONE = {"grep", "egrep", "fgrep", "rg", "ag", "test", "[", "[[", "diff", "cmp"}
#: Commands that set the scene for the program that matters.
_SCENE = {"cd", "export", "source", ".", "set", "echo", "pushd", "popd", "true", ":"}
_WRAPPERS = {"sudo", "time", "env", "command", "exec", "nohup", "npx", "bunx", "pipx"}
_WRAPPER_PAIRS = {
    ("uv", "run"),
    ("poetry", "run"),
    ("pdm", "run"),
    ("pnpm", "exec"),
    ("npm", "exec"),
    ("bash", "-c"),
    ("sh", "-c"),
    ("zsh", "-c"),
}
_ASSIGNMENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
#: ``NAME=$(program …``: the variable takes the output of the program that follows.
_TAKES_OUTPUT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=\$\((?=[^(])")
_SEGMENT_RE = re.compile(r"(&&|\|\||[;|\n])")
#: An interpreter before ``-m``: by name, with a version, or held in a variable (``"$PY"``).
_PYTHON_RE = re.compile(r"^(?:(?:python|pypy)[\d.]*|\$\{?\w+\}?)$")
#: Flags of ``env`` and ``sudo`` that take a value (``env -u NAME``).
_FLAGS_WITH_VALUE = {"-u", "--unset", "-C", "--chdir"}
#: The summary of a test run that failed: pytest, unittest, jest and vitest, cargo, go.
_FAILED_RUN_RE = re.compile(
    r"^(?:=+ )?(?=[^\n]*\b(?:failed|errors?)\b)\d+ [a-z]+(?:, \d+ [a-z]+)* in \d"
    r"|^FAILED \((?:failures|errors)="
    r"|^\s*Tests:?\s+\d+ failed\b"
    r"|^test result: FAILED"
    r"|^FAIL(?:\t|$)",
    re.MULTILINE,
)
_EDIT_TOOLS = {"Edit", "Write", "MultiEdit", "NotebookEdit"}
_PYTHON = {".py", ".pyi"}
_SCRIPT = {".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".mts", ".cts", ".vue", ".svelte"}
_PY_IMPORT_RE = re.compile(r"^\s*(?:from\s+(\S+)\s+import\s+(.+)|import\s+(.+))$")
_JS_IMPORT_RE = re.compile(
    r"""(?:\bfrom\s*|\brequire\s*\(\s*|\bimport\s*\(\s*|^\s*import\s+)["']([^"']+)["']"""
)
_TEST_NAME_RE = re.compile(r"(^test_|_test\.|\.test\.|\.spec\.|^conftest\.)")


# -- Signal 1: a command failed, then the same program passed ------------------------------


def _words(text: str) -> list:
    try:
        return shlex.split(text)
    except ValueError:
        return text.split()


def _program(words: list) -> str:
    """The program a simple command runs, without variables and wrappers."""
    index = 0
    while index < len(words):
        word = _TAKES_OUTPUT_RE.sub("", words[index])
        name = os.path.basename(word)
        pair = (name, words[index + 1]) if index + 1 < len(words) else None
        if _ASSIGNMENT_RE.match(word) or name in _WRAPPERS:
            index += 1
        elif pair in _WRAPPER_PAIRS or (pair and pair[1] == "-m" and _PYTHON_RE.match(name)):
            index += 2
        elif word.startswith("-") and index:
            # A wrapper's own flag, and the value it takes.
            index += 2 if word in _FLAGS_WITH_VALUE else 1
        else:
            inner = word.split()  # the quoted command of ``bash -c``
            return os.path.basename(inner[0]) if inner else ""
    return ""


def programs(command: str) -> list:
    """The programs of a command line, in order, one per ``&&``, ``;`` or ``|`` part."""
    return [program for program, _piped in _parts(command)]


def _parts(command: str) -> list:
    """``(program, piped)`` per part: ``piped`` for the first program of a pipe."""
    pieces = _SEGMENT_RE.split(str(command or ""))
    found = []
    for index in range(0, len(pieces), 2):
        program = _program(_words(pieces[index].strip()))
        if program:
            starts_pipe = pieces[index + 1 : index + 2] == ["|"] and pieces[index - 1] != "|"
            found.append((program, starts_pipe))
    return found


def _failed(call: dict) -> bool:
    # A failure names its exit code (``Exit code N``); a call without one never
    # ran (denied, or blocked before it started) and is not a failure.
    if not call.get("is_error") or call.get("exit_code") is None:
        return False
    ran = programs((call.get("input") or {}).get("command"))
    # The exit code of a line is its last program's.
    return not (call.get("exit_code") == 1 and ran and ran[-1] in ANSWERS_WITH_ONE)


def _failed_unseen(call: dict) -> set:
    """The programs of a call that did not fail whose failed run a pipe hid.

    ``pytest | tail`` ends with ``tail``'s exit code, so the call is no error.
    The run failed when the output holds a test runner's summary of a failure;
    it is counted for each program that starts a pipe, as the output does not
    say which of them printed it.
    """
    piped = {
        program
        for program, is_piped in _parts(call["input"].get("command"))
        if is_piped and program not in _SCENE and program not in ANSWERS_WITH_ONE
    }
    if piped and _FAILED_RUN_RE.search(str(call.get("output") or "")):
        return piped
    return set()


def command_fixed(calls: list) -> dict | None:
    """A Bash call that failed and a later one of the same program that passed."""
    failed: dict = {}
    for call in calls:
        if call.get("name") != "Bash" or not isinstance(call.get("input"), dict):
            continue
        ran = [p for p in programs(call["input"].get("command")) if p not in _SCENE]
        if _failed(call):
            for program in ran:
                if program not in ANSWERS_WITH_ONE:
                    failed.setdefault(program, call["id"])
        elif not call.get("is_error"):
            unseen = _failed_unseen(call)
            for program in sorted(unseen):
                failed.setdefault(program, call["id"])
            for program in ran:
                if program in failed and program not in unseen:
                    return {
                        "signal": "command_fixed",
                        "reason": "a command failed, then passed",
                        "program": program,
                    }
    return None


# -- Signal 2: a change reached a file that imports the changed one -------------------------


def _is_test(path: Path) -> bool:
    return bool(_TEST_NAME_RE.search(path.name)) or bool(
        {"tests", "test", "__tests__", "spec"} & set(path.parts[:-1])
    )


def _module(path: Path) -> str:
    """The name other files import ``path`` by: its stem, or its folder's for an index."""
    stem = path.name.split(".", 1)[0]
    return path.parent.name if stem in ("__init__", "index") else stem


def edited_files(calls: list) -> list:
    """The files the turn's edits wrote, in order, once each."""
    files: dict = {}
    for call in calls:
        if call.get("name") not in _EDIT_TOOLS or call.get("is_error"):
            continue
        tool_input = call.get("input") if isinstance(call.get("input"), dict) else {}
        path = str(tool_input.get("file_path") or tool_input.get("notebook_path") or "")
        if path:
            files.setdefault(path, None)
    return list(files)[:MAX_EDITED_FILES]


def imports(path: Path) -> set:
    """The module names ``path`` imports: the last part of each import, lowercased."""
    suffix = path.suffix.lower()
    if suffix not in _PYTHON | _SCRIPT:
        return set()
    try:
        with open(path, "rb") as handle:
            text = handle.read(MAX_IMPORT_BYTES).decode("utf-8", errors="replace")
    except OSError:
        return set()
    names: set = set()
    if suffix in _PYTHON:
        for line in text.splitlines():
            match = _PY_IMPORT_RE.match(line.split("#", 1)[0].rstrip())
            if not match:
                continue
            source, imported, plain = match.groups()
            listed = (imported or plain or "").replace("(", " ").replace(")", " ")
            for item in listed.split(","):
                name = item.strip().split(" as ")[0].strip()
                if name and name != "*":
                    names.add(name.rsplit(".", 1)[-1].lower())
            if source:
                names.add(source.strip(".").rsplit(".", 1)[-1].lower())
    else:
        for line in text.splitlines():
            for target in _JS_IMPORT_RE.findall(line):
                last = target.rstrip("/").rsplit("/", 1)[-1]
                names.add(last.split(".", 1)[0].lower() if "." in last else last.lower())
    names.discard("")
    return names


def change_reached(calls: list) -> dict | None:
    """Two files the turn edited, the second importing the first; tests left out."""
    files = [Path(path) for path in edited_files(calls)]
    files = [path for path in files if not _is_test(path)]
    if len(files) < 2:
        return None
    imported = {path: imports(path) for path in files}
    for changed in files:
        module = _module(changed).lower()
        if len(module) < 2:
            continue
        for user in files:
            if user != changed and module in imported[user]:
                return {
                    "signal": "change_reached",
                    "reason": f"a change in {changed.name} reached {user.name}",
                    "changed": changed.name,
                    "user": user.name,
                }
    return None


def signal(calls: list) -> dict | None:
    """The first signal the turn's calls hold, or None."""
    return command_fixed(calls) or change_reached(calls)


# -- Signal 3: a reviewer of the whole change proved a problem -------------------------------


def review_problem(session_id: str, prompt_id: str) -> dict | None:
    """A reviewer proved a problem with a test in this turn (``_review``, SDK-2028).

    Not read from the turn's calls: the review keeps what its reviewers returned.
    """
    try:
        import _review

        return _review.learning_signal(session_id, prompt_id)
    except Exception as exc:
        hook_log("coding_learning_failed", {"step": "review_problem", "error": str(exc)[:200]})
        return None


# -- One run per project at a time, and one per gap ------------------------------------------


def gap_seconds() -> float:
    try:
        value = float(os.environ.get(ENV_GAP, "").strip())
    except ValueError:
        return DEFAULT_GAP_SECONDS
    return value if math.isfinite(value) and value >= 0 else DEFAULT_GAP_SECONDS


def log_only() -> bool:
    """``COGNEE_LEARNING_SIGNALS=log``: signals are logged and start nothing."""
    return os.environ.get(ENV_SIGNALS, "").strip().lower() == "log"


def switched_off() -> bool:
    return os.environ.get(ENV_SIGNALS, "").strip().lower() in ("0", "false", "no", "off")


def project_dir(project_key: str) -> Path:
    import _coding_memory

    digest = hashlib.sha256(str(project_key).encode("utf-8")).hexdigest()[:32]
    return _coding_memory._root() / "projects" / digest


def _read(path: Path) -> dict:
    import _coding_memory

    return _coding_memory._read_json(path)


def run_lock(project_key: str):
    """The lock a learning run of the project holds while it runs (non-blocking)."""
    folder = project_dir(project_key)
    folder.mkdir(parents=True, exist_ok=True)
    return file_lock(folder / "learning.lock", timeout=0)


def claim(project_key: str) -> str:
    """Take the project's next learning run: "" when taken, else ``busy`` or ``gap``."""
    state_file = project_dir(project_key) / "learning.json"
    with run_lock(project_key) as acquired:
        if not acquired:
            return "busy"
        last = float(_read(state_file).get("started_at") or 0)
        if time.time() - last < gap_seconds():
            return "gap"
        atomic_json(state_file, {"started_at": time.time()})
    return ""


# -- What the run learned ----------------------------------------------------------------------


def note_run(session_id: str) -> None:
    """Remember that a run was started for the session, for ``learned``."""
    import _coding_lessons

    def change(data: dict) -> None:
        data["pending_run"] = {"started_at": time.time()}

    _coding_lessons._update_state(session_id, change)


def _stored(rows, since: float) -> list | None:
    """The lessons the session's runs stored since ``since``; None while none reported."""
    from datetime import datetime, timezone

    reported = False
    stored: dict = {}
    for row in rows if isinstance(rows, list) else []:
        lessons = row.get("lessons") if isinstance(row, dict) else None
        if not isinstance(lessons, dict):
            continue
        try:
            parsed = datetime.fromisoformat(
                str(row.get("started_at") or row.get("created_at")).replace("Z", "+00:00")
            )
        except ValueError:
            continue
        # The server keeps times in UTC; on SQLite it sends them without an offset,
        # which Python would read as this machine's local time.
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        started = parsed.timestamp()
        if started < since - 60:
            continue
        reported = True
        for item in lessons.get("stored") or []:
            if isinstance(item, dict) and item.get("statement"):
                stored.setdefault(str(item.get("data_id") or item["statement"]), item)
    return list(stored.values()) if reported else None


def learned(session_id: str, prompt_id: str, deadline: float | None = None) -> str:
    """The line for what the session's last learning run stored, once; else "".

    Asks the server's activity feed for the run started by ``note_run``. Silent
    while the run has not reported and when it stored nothing. ``deadline`` ends
    the prompt hook's limit for the server, which the lessons share.
    """
    import _coding_lessons
    import _coding_memory
    import _server_wait
    from _plugin_common import _json_http_request

    try:
        pending = _coding_lessons.read_state(session_id).get("pending_run")
        if not isinstance(pending, dict):
            return ""
        since = float(pending.get("started_at") or 0)
        cognee_session, _dataset = _coding_memory._session()
        stored = None
        if cognee_session and time.time() - since < PENDING_SECONDS:
            answer = _server_wait.read_within_limit(
                lambda: _json_http_request(
                    f"/api/v1/activity/pipeline-runs?session_id={cognee_session}&limit=20",
                    None,
                    method="GET",
                    timeout=4.0,
                ),
                session_id=session_id,
                prompt_id=prompt_id,
                waited_for="Cognee's learning run",
                instead="its result is shown later",
                seconds=None if deadline is None else _server_wait.seconds_left(deadline),
            )
            if answer.late:
                return answer.line
            stored = _stored(answer.value, since)
            if stored is None:
                return ""  # still running
        _coding_lessons._update_state(session_id, lambda data: data.pop("pending_run", None))
    except Exception as exc:
        hook_log("coding_learning_failed", {"step": "learned", "error": str(exc)[:200]})
        return ""
    if not stored:
        return ""
    hook_log("coding_lesson_learned", {"lessons": [str(item.get("data_id")) for item in stored]})
    more = f" and {len(stored) - 1} more" if len(stored) > 1 else ""
    return _turn_lines.admit_chat_line(
        session_id,
        prompt_id,
        "lesson_learned",
        _messages.line("learned " + _messages.shorten_quote(stored[0]["statement"]) + more),
        count=len(stored),
    )


# -- The end of a turn --------------------------------------------------------------------------


def end_of_turn(session_id: str, prompt_id: str, turn: dict, cwd: str, spawn) -> str:
    """Stop: start a learning run when the turn holds a signal; the line to show.

    ``spawn()`` starts the detached run (``learning-run.py``) and says whether it
    did. Without a signal, inside the gap or while a run of the project is going,
    nothing starts and nothing is shown: the turn is learned from at the end of
    the session.
    """
    import _coding_lessons

    if not session_id or not _coding_lessons.enabled() or switched_off():
        return ""
    try:
        found = signal(turn.get("calls") or []) or review_problem(session_id, prompt_id)
        if not found:
            return ""
        evidence = {key: value for key, value in found.items() if key != "reason"}
        hook_log("coding_learning_signal", {**evidence, "log_only": log_only()})
        if log_only():
            return ""
        from _project_identity import identify_project_and_checkout

        refused = claim(identify_project_and_checkout(cwd)["key"])
        if refused:
            hook_log("coding_learning_skipped", {"reason": refused, **evidence})
            return ""
        if not spawn():
            return ""
        note_run(session_id)
    except Exception as exc:
        hook_log("coding_learning_failed", {"step": "start", "error": str(exc)[:200]})
        return ""
    hook_log("coding_learning_started", evidence)
    return _turn_lines.admit_chat_line(
        session_id,
        prompt_id,
        "learning_started",
        _messages.line("learning from this turn", reason=found["reason"]),
    )
