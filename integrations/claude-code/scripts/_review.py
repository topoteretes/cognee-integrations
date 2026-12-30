"""Review of the whole change before Claude answers (SDK-2028).

When Claude is about to finish a turn that made a non-trivial edit (one that
changes code other files use), the Stop hook holds the end of the turn once and
tells Claude to start the reviewers: subagents that test the change as a whole.
A hook cannot start a subagent, it can only tell Claude to.

- ``at_stop`` decides at Stop: no line, a "no review" line, or the hold with its
  reason; at the Stop after the hold it gives the review's result line. It keeps
  to one budget (``STOP_SECONDS``) so that the Stop hook ends within its limit.
- ``guard`` is the reviewers' PreToolUse: after the time limit every tool call is
  refused, a write outside ``.cognee/adhoc/`` (by the Write tool, or by a Bash
  command that changes files or git state) is refused, a Bash command gets the
  time that is left, and a reviewer started by Claude runs in the foreground.
- ``reviewer_started`` and ``reviewer_returned`` keep which reviewer is working
  and what it concluded; ``late_context`` hands Claude a problem that arrived
  after its turn had ended, and ``close_interrupted`` ends a review whose turn the
  user interrupted.

Claude Code runs subagents in the background (SDK-2158): the turn ends while the
reviewers work, and each one's report reaches Claude as a message in a turn of its
own. The Stop payload's ``background_tasks`` says which still work, by agent id. While
a reviewer does, the review stays open (``waiting``) instead of ending "incomplete",
and the first Stop after they have all returned closes it, in whichever turn. A
reviewer's return is found by its ``agent_id``, since its SubagentStop carries the
prompt current when it stops; a turn is a report turn only when its prompt names a
reviewer (``note_report_turn``). While the edit or the check subagent of a handed change
still works (``waiting``, from ``_edit_handover``), the review is not decided: the turn
is deferred, and reviewed with the turn that ends after they have returned.

The state is ``sessions/<id>/review.json``: the last few turns by ``prompt_id``,
under a lock, since the hooks of one turn run at the same time. The review's
inputs are ``sessions/<id>/review-inputs/<sha256 of prompt_id>.json``, written
once at the hold and never changed: the commit the turn started from, every
changed file, the turn's own check-script runs, each current or stale, and what the
edit and check subagents of the turn concluded (``inputs_path``). The security
heuristics and every reviewer work from them, so a commit in the turn, a long
file list or another prompt's runs give no reviewer a different change.

Built on the edits area of SDK-2026a: the turn's edits and their verdicts
(``_edit_record``), ``_edits.classify_from_diff``, ``_hold``, ``_conclusions`` and
``_enola.index_state``. With the edits area or coding memory off, with Cognee
Cloud, or in a checkout that is not indexed from this disk, nothing is held and
nothing shown.
"""

from __future__ import annotations

import copy
import hashlib
import json
import math
import os
import re
import shlex
import subprocess
import time
from pathlib import Path
from typing import NamedTuple

import _adhoc
import _conclusions
import _edit_record
import _hold
import _messages
from _edit_verdict import (
    INDEX_BEHIND,
    NONTRIVIAL,
    NOT_INDEXED,
    TOO_MANY_SYMBOLS,
    TRIVIAL,
    UNKNOWN,
)
from _file_lock import file_lock
from _injection_ledger import atomic_json, session_dir
from _logfiles import append_event

#: How long a review may take, from the hold; ``COGNEE_REVIEW_LIMIT`` in seconds.
LIMIT_SECONDS = 300.0
ENV_LIMIT = "COGNEE_REVIEW_LIMIT"
#: How long Stop waits for the index to hold edits it could not classify. A refresh
#: after a one-file edit took 3.6 s on a 1150-file repository (enola 0.5.4).
INDEX_WAIT_SECONDS = 10.0
ENV_INDEX_WAIT = "COGNEE_REVIEW_INDEX_WAIT"
#: All the review may take at one Stop, below the Stop hook's 20 s (``hooks.json``), so
#: that the rest of the turn's end still runs.
STOP_SECONDS = 15.0
#: A code file whose edits in the turns reviewed add and remove more lines than this,
#: counted together, is a large change: it is reviewed whatever its verdicts (SDK-2026's
#: rule, restored by SDK-2161).
LARGE_CHANGE_LINES = 100
#: Why a change is reviewed: an edit changed code another file uses (``shared``), or the
#: change is too large to tell edit by edit (``large``).
SHARED, LARGE = "shared", "large"

BEHAVIOUR, CROSS_SYSTEM, SECURITY = "behaviour", "cross-system", "security"
REVIEWERS = (BEHAVIOUR, CROSS_SYSTEM, SECURITY)
#: A reviewer's agent is ``<plugin>:cognee-review-<name>`` (``agents/``).
AGENT_PREFIX = "cognee-review-"
PLUGIN = "cognee-memory"
#: The key of the review's hold in ``_hold`` (SDK-2026a).
HOLD_KEY = "review"

_HOOK_LOG = Path.home() / ".cognee-plugin" / "claude-code" / "hook.log"
_TURNS_KEPT = 8
_FILES_SHOWN = 20
#: The check-script runs the review's inputs keep, the last ones of the turn.
_RUNS_KEPT = 200
#: What the subagents concluded that the inputs keep: every reviewer reads all of it.
_CHECKS_KEPT = 20
_CONCLUSIONS_KEPT = 20
#: ``cognee-adhoc`` stops a script after this long by itself (below the Bash tool's 120 s).
_ADHOC_DEFAULT_SECONDS = 100
#: The Bash tool's own limit for a command that asks for none, in milliseconds.
_BASH_DEFAULT_MS = 120000
#: The shortest a git call at Stop may take, however little of the budget is left.
_GIT_MIN_SECONDS = 0.5
#: A review the status row still shows this long after its limit (a last answer being written).
_STATUS_GRACE_SECONDS = 120.0

DEADLINE_REASON = _messages.line(
    "the review's time is over: call no more tools, write your conclusion list now, "
    "and mark every conclusion you did not test as unchecked"
)
WRITE_REASON = _messages.line(
    "a reviewer writes only check scripts under .cognee/adhoc/: write the script there, "
    "or report the conclusion as unchecked"
)
CHANGE_REASON = _messages.line(
    "a reviewer does not change the project's files or git state: test without it "
    "(read an older version with git show <base_commit>:<file> > .cognee/adhoc/<name>, "
    "base_commit from the review's inputs), "
    "or report the conclusion as unchecked"
)


class Stop(NamedTuple):
    """What the Stop hook does: hold the turn with ``block`` as the reason, and show ``lines``."""

    block: str = ""
    lines: tuple = ()
    #: This Stop ends a turn a review held: its review ended, or goes on in the
    #: background. Or it ends an earlier turn's review.
    closed: bool = False


def _log(event: str, **detail) -> None:
    append_event(_HOOK_LOG, "_review", event, **detail)


def _seconds(env: str, default: float) -> float:
    try:
        value = float(os.environ.get(env, "").strip())
    except ValueError:
        return default
    return value if math.isfinite(value) and value > 0 else default


def limit_seconds() -> float:
    return _seconds(ENV_LIMIT, LIMIT_SECONDS)


def _limit_text() -> str:
    return "{:g} min".format(limit_seconds() / 60)


def reviewer_name(agent_type) -> str:
    """``behaviour`` for ``cognee-memory:cognee-review-behaviour``; "" for any other agent."""
    tail = str(agent_type or "").rsplit(":", 1)[-1]
    name = tail[len(AGENT_PREFIX) :] if tail.startswith(AGENT_PREFIX) else ""
    return name if name in REVIEWERS else ""


def agent_type(name: str) -> str:
    return "{}:{}{}".format(PLUGIN, AGENT_PREFIX, name)


def enabled() -> bool:
    from config import coding_area_enabled, coding_memory_enabled

    return coding_memory_enabled() and coding_area_enabled("review")


def checkout(cwd: str, session_id: str = "") -> str:
    """The git checkout whose edits the edits area tracks for ``cwd``, else "".

    The edits area (``_edit_checkout``) records edits under the folder the server
    in use indexed from this disk, and names the index, git and the check scripts'
    folder by the git checkout that holds it: the review does the same. A graph a
    remote server built from its own clone (Cognee Cloud) does not count.
    """
    try:
        from _edit_checkout import find_tracked_checkout

        tracked = find_tracked_checkout(cwd, session_id)
    except Exception:
        return ""
    return str(tracked.root) if tracked else ""


# -- The review's state ---------------------------------------------------------------------


def _path(session_id: str) -> Path:
    return session_dir(session_id) / "review.json"


def _load(path: Path) -> dict:
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        record = None
    if not isinstance(record, dict) or not isinstance(record.get("turns"), dict):
        return {"order": [], "turns": {}, "late": []}
    return record


def _change(session_id: str, change):
    """Run ``change(record)`` on the session's review record under its lock, and save."""
    path = _path(session_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    with file_lock(path.with_name(path.name + ".lock"), timeout=1.0) as acquired:
        if not acquired:
            raise OSError("review record is busy")
        record = _load(path)
        result = change(record)
        atomic_json(path, record)
    return result


def _change_turn(session_id: str, prompt_id: str, change):
    """Run ``change(turn)`` on a held turn; None when the record has no such turn."""

    def apply(record: dict):
        turn = record["turns"].get(prompt_id)
        return change(turn) if isinstance(turn, dict) else None

    return _change(session_id, apply)


def read_turn(session_id: str, prompt_id: str) -> dict:
    """The review of this turn, or {} when the turn was not held."""
    try:
        turn = _load(_path(session_id))["turns"].get(prompt_id)
    except (OSError, ValueError):
        return {}
    return turn if isinstance(turn, dict) else {}


def _latest_turn(session_id: str) -> dict:
    try:
        record = _load(_path(session_id))
    except (OSError, ValueError):
        return {}
    for prompt_id in reversed(record.get("order") or []):
        turn = record["turns"].get(prompt_id)
        if isinstance(turn, dict):
            return turn
    return {}


# -- The turn's edits (written by SDK-2026a) --------------------------------------------------


def turn_edits(session_id: str, prompt_id: str) -> dict:
    """``{edits: [{path, verdict, reason, ...}], changed_files}`` of the turn, or {}."""
    return _edit_record.read_turn_edits(session_id, prompt_id)


def _list_edits(turn: dict) -> list:
    return [edit for edit in turn.get("edits") or [] if isinstance(edit, dict) and edit.get("path")]


def _changed_files(turn: dict) -> list:
    files = [str(path) for path in turn.get("changed_files") or [] if path]
    for edit in _list_edits(turn):
        if str(edit["path"]) not in files:
            files.append(str(edit["path"]))
    return files


def _with(edits: list, verdict: str) -> list:
    return [edit for edit in edits if edit.get("verdict") == verdict]


def _count_lines(edit: dict) -> int:
    lines = edit.get("lines")
    return lines if isinstance(lines, int) and not isinstance(lines, bool) else 0


def why_review(edits: list) -> list:
    """Why the change of ``edits`` is reviewed; empty when it is not.

    ``shared``: an edit changed code another file uses. ``large``: an edit changed more
    symbols than are asked about and none of those has a user elsewhere
    (``too_many_symbols``), or a code file's edits add and remove more than
    ``LARGE_CHANGE_LINES`` lines. Files that are not code never count, and neither does
    a file an edit or a command of these turns created, whatever is done to it after.
    A command counts its own change; one that put a file back as the last commit has
    it counts 0, in the place of what was counted for the file before it.
    """
    import _edits

    why = [SHARED] if _with(edits, NONTRIVIAL) else []
    lines: dict = {}
    created = set()
    for edit in edits:  # in the order they were made
        path = str(edit["path"])
        if _edits.name_kind_of_file(path) == _edits.NOT_CODE or path in created:
            continue
        counted = edit.get("lines_from")
        if counted == _edits.LINES_OF_NEW_FILE:
            created.add(path)  # what was counted before, such as removing it, still counts
        elif counted == _edits.LINES_SINCE_COMMIT:
            lines[path] = _count_lines(edit)
        else:
            lines[path] = lines.get(path, 0) + _count_lines(edit)
    many = [edit for edit in edits if edit.get("reason") == TOO_MANY_SYMBOLS]
    if many or any(count > LARGE_CHANGE_LINES for count in lines.values()):
        why.append(LARGE)
    return why


def _relative(root: str, path: str) -> str:
    if root and os.path.isabs(path):
        try:
            relative = os.path.relpath(os.path.realpath(path), os.path.realpath(root))
        except ValueError:
            return path
        if not relative.startswith(".."):
            return relative.replace(os.sep, "/")
    return path


def _file_hash(root: str, path: str):
    """The SHA-256 of the file's content, as the index keeps it; None for no file."""
    import _edits

    return _edits.hash_file(path if os.path.isabs(path) else os.path.join(root, path))


def _git_seconds(end: float) -> float:
    return max(_GIT_MIN_SECONDS, min(5.0, end - time.monotonic()))


def _classify_once_index_is_current(session_id: str, prompt_id: str, root: str, edits, end: float):
    """Wait a bounded time for the index to hold ``edits``, then classify them.

    For a turn whose edits could not be classified because the index was behind and
    that has no non-trivial edit: the one case where Stop waits before it decides.
    A file the index leaves out is not waited for: it gets ``not_indexed``.
    Both steps keep to the Stop's budget, which ends at ``end`` (monotonic).
    Returns the turn's edits now, whether time ran out before the index held them all
    (``late``), and whether a new build was asked for: none is when the index already
    holds or leaves out every file, and the review's hold then asks for it instead.
    """
    import _edit_verdict as verdicts
    import _edits
    import _enola
    import _server_wait

    paths = sorted({str(edit["path"]) for edit in edits})
    changed_at = {
        path: verdicts.read_changed_at(path if os.path.isabs(path) else os.path.join(root, path))
        for path in paths
    }
    # Files the index leaves out (test files, among others): no build adds them, so
    # they are not waited for. Kept once seen, since the index cannot tell them from
    # files it is behind on while a build runs.
    left_out: set = set()

    def settled(state: dict) -> bool:
        """Whether the index holds every file as it is on disk, or leaves it out."""
        left_out.update(
            path for path in paths if verdicts.is_left_out_of_index(state, path, changed_at[path])
        )
        hashes = state.get("hashes") or {}
        return all(path in left_out or hashes.get(path) == _file_hash(root, path) for path in paths)

    wait_end = min(end, time.monotonic() + _seconds(ENV_INDEX_WAIT, INDEX_WAIT_SECONDS))
    started = time.monotonic()
    # Before a new build is asked for, the last finished one says what it left out.
    # When it already holds or leaves out every file (a turn whose only unclassified
    # edits are test files), the wait asks for no build: nothing it does would read one.
    first = min(_server_wait.wait_seconds(), max(wait_end - time.monotonic(), 0.05))
    current, error = settled(_enola.index_state(root, paths, first) or {}), ""
    asked = not current
    if asked:
        _enola.request_enola_refresh(root)
    while not current:
        left = wait_end - time.monotonic()
        if left <= 0:
            break
        state = _enola.index_state(root, paths, min(_server_wait.wait_seconds(), left)) or {}
        current = settled(state)
        error = str(state.get("last_error") or "")
        if current or error:
            break
        time.sleep(min(0.25, max(wait_end - time.monotonic(), 0)))
    waited = round(time.monotonic() - started, 3)
    _log(
        "index_waited",
        prompt_id=prompt_id,
        files=len(paths),
        current=current,
        left_out=len(left_out),
        waited_s=waited,
    )
    left = end - time.monotonic()
    if current and left > 0:
        _edits.classify_from_diff(
            session_id, prompt_id, root, paths, seconds=left, left_out=sorted(left_out)
        )
    elif left_out:
        # No time left, or a file is still behind: the files the index leaves out get
        # their reason all the same, so that the line names only the files behind.
        _edits.classify_from_diff(
            session_id, prompt_id, root, sorted(left_out), seconds=0, left_out=sorted(left_out)
        )
    now = _list_edits(turn_edits(session_id, prompt_id))
    still_behind = [
        e for e in now if e.get("verdict") == UNKNOWN and e.get("reason") == INDEX_BEHIND
    ]
    late = bool(still_behind) and not error
    return now, late, asked


# -- Does the diff call for the security reviewer? -------------------------------------------
#
# Heuristics, with no model, on the code the change adds or removes. What counts is code
# that decides permissions or which user sees which data, or that reads, writes, sends or
# deletes: not a word in a comment, a string, a docstring or a document, and not a test,
# which can call for nothing the product does. A line the heuristics cannot place counts.

#: Permissions, and which user sees which data.
_SECURITY_WORDS = re.compile(
    r"(?i)(permission|authoriz|authentic|\bauth\b|\bacl\b|\brbac\b|\broles?\b|is_admin|is_owner"
    r"|owner_id|tenant|login_required|access_control|api[_-]?key|secret|password|passwd"
    r"|credential|\bjwt\b|bearer|access[_-]?token)"
)
#: File or network access, and deletion. Of a module, a function it names or a call of
#: one of its classes: ``httpx.get``, ``httpx.AsyncClient(``, not the type ``httpx.Request``.
_SECURITY_APIS = re.compile(
    r"(\bopen\(|\bos\.(remove|unlink|rmdir|chmod|chown|system|popen)\b"
    r"|\b(shutil|subprocess|pickle|requests|httpx|socket)\.([a-z_]\w*|\w+(\.\w+)*\()"
    r"|\beval\(|\bexec\(|\burllib\b|\baiohttp\b"
    r"|\bfetch\(|\baxios\b|child_process|\bfs\.(unlink|rm|writeFile|readFile|chmod)"
    r"|DELETE\s+FROM|DROP\s+(TABLE|DATABASE)|\bTRUNCATE\b|\.delete\(|\.unlink\(|\brmtree\()"
)
_SECURITY_PATHS = re.compile(
    r"(?i)(^|/)(auth|authn|authz|permissions?|acl|rbac|security|polic(y|ies)|secrets?)([/_.]|$)"
)
#: A test, by its folder or its name: it decides nothing the product does.
_TEST_FILES = re.compile(
    r"(?i)((^|/)(tests?|__tests__|specs?|e2e)/"
    r"|(^|/)(test_[^/]*|conftest\.py|[^/]*_test\.\w+|[^/]*\.(test|spec)\.\w+)$)"
)
#: Documents: text about the code.
_DOCUMENTS = frozenset({".md", ".mdx", ".rst", ".txt", ".adoc"})
#: Languages whose comments start with ``#``; the others' start with ``//``.
_HASH_COMMENTS = frozenset({".py", ".pyi", ".pyx", ".rb", ".sh", ".bash", ".pl", ".r", ".tf"})
#: A string that starts and ends on the line, and text between backquotes.
_STRINGS = re.compile(
    r'"""[^\n]*?"""|\'\'\'[^\n]*?\'\'\'|"(?:\\.|[^"\\\n])*"|\'(?:\\.|[^\'\\\n])*\'|``[^`\n]*``|`[^`\n]*`'
)
#: What a string holds when it is one name, such as a key: ``user["role"]``.
_NAME_IN_STRING = re.compile(r"[\w.:-]+")
#: An SQL statement, by its first word in capitals.
_QUERY = re.compile(r"\b(SELECT|INSERT|UPDATE|DELETE|DROP|TRUNCATE|GRANT|REVOKE|ALTER)\s+[\w*]")
#: A line that only imports modules by their names: what it brings is used under those
#: names, on lines of their own.
_PLAIN_IMPORT = re.compile(r"^\s*import\s+[\w.]+(\s*,\s*[\w.]+)*\s*;?\s*$")
#: What a line of code has and a line of a docstring's sentences does not: brackets or
#: an assignment, a name in several parts, a statement's first word, ``name:``, or one
#: name alone.
_CODE_SHAPE = re.compile(
    r"[()\[\]{}=]|\w_\w|[a-z][A-Z]|\w\.\w"
    r"|^\s*(return|raise|if|elif|else|for|while|with|await|yield|assert|del|except|import"
    r"|from|def|class|const|let|var|throw|export|case|new)\b"
    r"|^\s*[\w.]+\s*:|^\s*[\w.]+,?\s*$"
)
_MAX_DIFF_BYTES = 2 * 1024 * 1024


def _read_text(root: str, name: str):
    try:
        with open(os.path.join(root, name), "rb") as stream:
            return stream.read(_MAX_DIFF_BYTES).decode("utf-8", errors="replace")
    except OSError:
        return None


def _changed_lines(root: str, files: list, seconds: float = 5.0, base="HEAD") -> list:
    """``(file, line)`` for each line the working tree adds or removes in ``files``
    since ``base``, and for each line of a new file.

    ``base`` is the commit the turn started from, so a commit made in the turn stays
    in the diff. None, in a repository with no commit yet: every file there is
    new, and each listed file that exists is read whole.
    """
    lines: list = []
    relative = [_relative(root, path) for path in files]
    if base is None:
        for name in relative:
            text = _read_text(root, name)
            if text is not None:
                lines.extend((name, line) for line in text.splitlines())
        return lines
    try:
        diff = subprocess.run(
            ["git", "diff", base, "--no-color", "-U0", "--", *relative],
            cwd=root,
            capture_output=True,
            text=True,
            errors="replace",
            timeout=seconds,
        ).stdout
        untracked = subprocess.run(
            ["git", "ls-files", "--others", "--exclude-standard", "--", *relative],
            cwd=root,
            capture_output=True,
            text=True,
            timeout=seconds,
        ).stdout.splitlines()
    except (OSError, subprocess.SubprocessError):
        return lines
    name, in_head = "", False
    for line in diff[:_MAX_DIFF_BYTES].splitlines():
        if line.startswith("diff --git "):
            name, in_head = "", True
        elif line.startswith("@@"):
            in_head = False
        elif in_head:
            # ``--- a/<old>`` then ``+++ b/<new>``: the new name, or the old one of a
            # file that was removed.
            if line.startswith(("--- a/", "+++ b/")):
                name = line[6:]
        elif line[:1] in "+-":
            lines.append((name, line[1:]))
    for name in untracked:
        text = _read_text(root, name)
        if text is not None:
            lines.extend((name, line) for line in text.splitlines())
    return lines


def _keep_name(found) -> str:
    """What stays of a string for the words: the one name it holds, or nothing."""
    text = found.group(0)
    inner = text.strip("\"'")
    return inner if text[0] != "`" and _NAME_IN_STRING.fullmatch(inner) else '""'


def _security_texts(name: str, line: str) -> tuple:
    """``(text the words are looked for in, text the calls are looked for in)`` for one
    changed line of file ``name``; "" for a text in which nothing counts.

    A file that is not code (a configuration file) counts as it is. In code, a comment
    counts for neither, and the sentence a string holds does not count for the words: a
    message that says "no permission" decides none, while one name in quotes does, as in
    ``user["role"]``, and ``open("x")`` is a call with its string. A line with an SQL
    statement counts as it is, in a ``.sql`` file and in a query over several lines. A line
    of sentences, as in a docstring, and a plain ``import`` count for neither.
    """
    import _edits

    if _edits.name_kind_of_file(name) == _edits.NOT_CODE:
        return line, line
    mark = "#" if Path(name).suffix.lower() in _HASH_COMMENTS else "//"
    # In Python a line may start with ``*`` and be code: ``**auth_headers(),``.
    marks = (mark,) if mark == "#" else (mark, "/*", "*", "<!--")
    if line.lstrip().startswith(marks) or _PLAIN_IMPORT.match(line):
        return "", ""
    if _QUERY.search(line):
        return line, line
    words = _STRINGS.sub(_keep_name, line).split(mark, 1)[0]
    if not _CODE_SHAPE.search(words):
        return "", ""
    return words, line


def security_reasons(root: str, files: list, seconds: float = 5.0, base="HEAD") -> list:
    """Why the diff of ``files`` since ``base`` calls for the security reviewer; [] when
    it does not. At most one reason of each kind, each with the file it was found in.

    ``path``: a changed file under a path such as ``auth/``. ``word``: a changed line
    of code that names permissions or credentials. ``api``: one that uses a file,
    network, process or deletion API. Tests and documents never count
    (``_security_texts`` says what counts in a line).
    """

    def counts(name: str) -> bool:
        return not _TEST_FILES.search(name) and Path(name).suffix.lower() not in _DOCUMENTS

    reasons = []
    for path in files:
        name = _relative(root, path)
        if counts(name) and _SECURITY_PATHS.search(name):
            reasons.append("path " + name)
            break
    for name, line in _changed_lines(root, files, seconds, base):
        if not counts(name):
            continue
        texts = _security_texts(name, line)
        for kind, pattern, text in zip(("word", "api"), (_SECURITY_WORDS, _SECURITY_APIS), texts):
            found = pattern.search(text)
            if found and not any(reason.startswith(kind + " ") for reason in reasons):
                match = found.group(0).strip().lower()[:40]
                reasons.append("{} {} in {}".format(kind, match, name))
    return reasons


# -- Stop ---------------------------------------------------------------------------------------


def _count(number: int, one: str, many: str = "") -> str:
    return "{} {}".format(number, one if number == 1 else many or one + "s")


def _admit(session_id: str, prompt_id: str, kind: str, line: str) -> tuple:
    import _turn_lines

    shown = _turn_lines.admit_chat_line(session_id, prompt_id, kind, line)
    return (shown,) if shown else ()


def _hold_reason(session_id: str, state: dict) -> str:
    """What Claude is told when the turn is held: the only place it is told to fix or explain."""
    agents = ", ".join(agent_type(name) for name in state["reviewers"])
    files = state["files"]
    listed = ", ".join(files[:_FILES_SHOWN])
    if len(files) > _FILES_SHOWN:
        listed += " and {} more".format(len(files) - _FILES_SHOWN)
    if state.get("covered"):
        # A review of turns that waited for it (``covered``): the change spans them.
        changed = "The last turns changed"
        given = (
            "2. Give each of them, word for word, the user's requests this change answers, "
            "and the path of the review's inputs: {}. That file holds the commit the change "
            "started from, every changed file ({}) and the check-script runs of those turns."
        )
    else:
        changed = "This turn changed"
        given = (
            "2. Give each of them the user's request of this turn, word for word, and the "
            "path of the review's inputs: {}. That file holds the commit the turn started "
            "from, every changed file ({}) and this turn's check-script runs."
        )
    # A review held before ``why`` was kept was always one of shared code.
    shared = SHARED in (state.get("why") or [SHARED])
    what = " code that other files use" if shared else " a lot of code"
    return "\n".join(
        [
            _messages.header("review of the whole change"),
            changed + what + ", so reviewers test the whole change before you answer.",
            "1. In one message, start these subagents with the Agent tool: {}. Wait for all "
            "of them: when they run in the background, each one's report reaches you as a "
            "message of its own.".format(agents),
            given.format(state["inputs"], listed),
            "3. When they have returned, fix each problem a reviewer proved with a test, or "
            "decide not to and say why.",
            "4. In your answer, name every proved problem and say for each whether you fixed it.",
            "The review has {} and happens once: after you have handled its results, "
            "finish the turn.".format(_limit_text()),
        ]
    )


def inputs_path(session_id: str, prompt_id: str) -> Path:
    """Where the review of ``prompt_id`` keeps its inputs: one file per held turn."""
    digest = hashlib.sha256(prompt_id.encode("utf-8")).hexdigest()
    return session_dir(session_id) / "review-inputs" / (digest + ".json")


def _git_out(root: str, args: list, seconds: float) -> str:
    """git's output in ``root``; "" when git fails or says nothing."""
    try:
        result = subprocess.run(
            ["git", *args], cwd=root, capture_output=True, text=True, timeout=seconds
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    return result.stdout.strip() if result.returncode == 0 else ""


def _base_commit(payload: dict, prompt_id: str, root: str, seconds: float) -> tuple:
    """``(commit, where it came from)``: the commit the turn started from.

    The start commit the prompt hook recorded for this exact prompt, when it is a
    commit of ``root`` (the prompt's folder may have been another repository);
    else the current ``HEAD``, which misses what the turn committed; else None, in
    a repository with no commit. Never another prompt's commit.
    """
    start = ""
    try:
        import _plugin_loader

        # Stop has read its input: _plugin_common must not start the hook again.
        common = _plugin_loader.load_plugin_common_without_reexec()
        import _coding_memory

        candidate, _source = common.resolve_session_key_from_payload(payload)
        key = common._sanitize_session_key(candidate)
        start = _coding_memory.start_commit_of(key, prompt_id)
    except Exception as exc:
        _log("failed", step="start_commit", error=str(exc)[:200])
    if start and _git_out(root, ["rev-parse", "--verify", "-q", start + "^{commit}"], seconds):
        return start, "start"
    head = _git_out(root, ["rev-parse", "--verify", "-q", "HEAD"], seconds)
    return (head, "head") if head else (None, "none")


def _turn_runs(session_id: str, prompt_ids, hashes: dict) -> tuple:
    """``(runs, dropped)``: these turns' finished ``cognee-adhoc`` runs, oldest first.

    From the session's manifest, read once: the rows of this session and prompts
    with an exit code (124 for a script stopped at its time limit). A row without
    one is a launcher that ended before its script did: running it again would
    compare with nothing. Rows that cannot be read are skipped. The last
    ``_RUNS_KEPT`` are kept, and ``dropped`` counts the others.

    ``stale``: one of the changed files (``hashes``, as they are now) did not have
    this content when the script started, so the script tested other code and its
    exit code then says nothing about the code now. A run recorded without the
    files' hashes (before they were kept) cannot be shown current: it is stale.
    """
    try:
        text = _adhoc.manifest_path(session_id).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return [], 0
    runs = []
    for line in text.splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if not isinstance(row, dict):
            continue
        if row.get("session_id") != session_id or row.get("prompt_id") not in prompt_ids:
            continue
        code, script, args = row.get("exit_code"), row.get("script"), row.get("args")
        if not isinstance(code, int) or isinstance(code, bool):
            continue
        if not isinstance(script, str) or not script:
            continue
        runs.append(
            {
                "script": script,
                "args": [str(arg) for arg in args] if isinstance(args, list) else [],
                "exit_code": code,
                "agent_id": str(row.get("agent_id") or ""),
                "stale": not _has_contents(row.get("files"), hashes),
            }
        )
    return runs[-_RUNS_KEPT:], max(0, len(runs) - _RUNS_KEPT)


def _has_contents(then, hashes: dict, paths=None) -> bool:
    """Whether ``paths`` (every changed file, without them) have now, in ``hashes``,
    the content that ``then`` (path -> hash) recorded for them. A file ``then`` does
    not hold had not been changed yet, or was not looked at: it does not match."""
    if not isinstance(then, dict):
        return False
    return all(path in then and then[path] == hashes.get(path) for path in paths or hashes)


#: The subagents of a handed change, as ``_edit_stop`` names them.
_CHECK_AGENT = "cognee-check"


def _turn_checks(root: str, agents: list) -> tuple:
    """``(checks, dropped)``: what the edit and check subagents of the reviewed turns
    concluded, for the reviewers: ``agent``, the ``files`` it changed or checked, its
    ``conclusions``, and ``unchanged``, whether each of those files still has the
    content it had then.

    The last ``_CHECKS_KEPT`` returns are kept, and ``dropped`` counts the others. Of
    each, ``_CONCLUSIONS_KEPT`` conclusions are kept: the problems first, then what was
    left unchecked, and what passed last, since a reviewer can test that again.
    """
    order = {"problem": 0, "unchecked": 1}
    concluded = [a for a in agents if a.get("conclusions") and isinstance(a.get("files"), dict)]
    checks = []
    for agent in concluded[-_CHECKS_KEPT:]:
        files = agent["files"]
        conclusions = sorted(agent["conclusions"], key=lambda c: order.get(c.get("verdict"), 2))
        checks.append(
            {
                "agent": str(agent.get("agent") or ""),
                "files": [_relative(root, path) for path in files],
                "unchanged": bool(files)
                and all(_file_hash(root, path) == then for path, then in files.items()),
                "conclusions": conclusions[:_CONCLUSIONS_KEPT],
                "conclusions_dropped": max(0, len(conclusions) - _CONCLUSIONS_KEPT),
            }
        )
    return checks, max(0, len(concluded) - _CHECKS_KEPT)


def _is_shared_code_checked(edits: list, agents: list, hashes: dict) -> bool:
    """Whether a check subagent already tested every file that makes the change one of
    shared code, as the file is now.

    Those files are the ones with a non-trivial edit. One is checked when a check
    subagent of the reviewed turns was given it by name, returned a conclusion list
    with at least one ``passed`` and neither a ``problem`` nor an ``unchecked``, and
    the file has now the content it had for that check: no edit since.
    """
    passed = [
        agent["files"]
        for agent in agents
        if agent.get("agent") == _CHECK_AGENT
        and agent.get("list")
        and agent.get("passed")
        and not agent.get("problem")
        and not agent.get("unchecked")
        and isinstance(agent.get("files"), dict)
    ]
    shared = {str(edit["path"]) for edit in _with(edits, NONTRIVIAL)}
    return bool(shared) and all(
        hashes.get(path) is not None
        and any(_has_contents(files, hashes, [path]) for files in passed)
        for path in shared
    )


#: What the review's inputs tell a reviewer about their ``runs`` and ``checks``.
_INPUT_NOTES = (
    "runs: a run with stale true ran against code that has changed since. Run it again "
    "only as a starting point: when it fails, read what it asserts and judge that against "
    "the code as it is now and the user's request. A recorded script that fails now is "
    "never a problem by itself.",
    "checks: what the edit and check subagents already concluded in these turns. A "
    "conclusion with the verdict passed, in an entry with unchanged true, was tested on "
    "the code as it is now: do not test it again. A conclusion with the verdict problem, in "
    "such an entry, was already reported to Claude and the code has not changed since: do "
    "not test it again and do not list it. checks_dropped counts the older entries "
    "left out here, and conclusions_dropped the conclusions left out of an entry, starting "
    "with those that passed: test what they may have been about like anything else.",
)


def _remove(path: Path) -> None:
    try:
        path.unlink()
    except OSError:
        pass  # already gone, or kept by a reader: an orphan file is only a few bytes


def _start_review(
    session_id: str,
    prompt_id: str,
    root: str,
    turn: dict,
    end: float,
    refreshed: bool,
    payload: dict,
    covered: tuple = (),
    why: tuple = (SHARED,),
) -> Stop:
    """Hold the turn for the review of ``turn``, the edits of the turns ``covered``:
    this one, and those deferred while a subagent of a handed change worked. ``why``
    is ``why_review``'s answer."""
    covered = tuple(covered) or (prompt_id,)
    if not refreshed:
        try:
            import _enola

            # Not waited for: cognee-enola waits when a reviewer asks.
            _enola.request_enola_refresh(root)
        except Exception as exc:
            _log("failed", step="refresh", error=str(exc)[:200])
    files = [_relative(root, path) for path in _changed_files(turn)]
    base, base_from = _base_commit(payload, covered[0], root, _git_seconds(end))
    security = security_reasons(root, files, _git_seconds(end), base)
    # The changed files as they are now: what a recorded run or check is compared with.
    hashes = {path: _file_hash(root, path) for path in _changed_files(turn)}
    agents = turn.get("agents") or []
    # A change reviewed only because it is one of shared code, all of which a check
    # subagent has tested as it is now: the behaviour reviewer would test it again.
    checked = tuple(why) == (SHARED,) and _is_shared_code_checked(_list_edits(turn), agents, hashes)
    reviewers = ([] if checked else [BEHAVIOUR]) + [CROSS_SYSTEM]
    reviewers += [SECURITY] if security else []
    path = inputs_path(session_id, prompt_id)
    now = time.time()
    state = {
        "held": True,
        "root": root,
        "started_at": now,
        "deadline": now + limit_seconds(),
        "reviewers": reviewers,
        "files": files,
        "security": security,
        "inputs": str(path),
        "agents": {},
        "why": list(why),
        "shared_checked": checked,
    }
    if covered != (prompt_id,):
        state["covered"] = list(covered)
    if not _hold.hold(session_id, prompt_id, HOLD_KEY):
        decision = "already_held" if _hold.held(session_id, prompt_id, HOLD_KEY) else "hold_failed"
        _log("decided", prompt_id=prompt_id, decision=decision)
        return Stop()
    runs, dropped = _turn_runs(session_id, covered, hashes)
    checks, checks_dropped = _turn_checks(root, agents)
    inputs = {
        "prompt_id": prompt_id,
        "prompts": list(covered),
        "root": root,
        "base_commit": base,
        "base": base_from,
        "files": files,
        "runs": runs,
        "runs_dropped": dropped,
        "checks": checks,
        "checks_dropped": checks_dropped,
        "notes": list(_INPUT_NOTES),
        "written_at": now,
    }
    pruned: list = []

    def start(record: dict) -> None:
        record["turns"][prompt_id] = state
        # The turns this review covers are decided here, in the write that holds the
        # turn, and only once the hold was taken: a hold that fails leaves them
        # deferred, for the next review.
        record["deferred"] = [each for each in record.get("deferred") or [] if each not in covered]
        order = [p for p in record.get("order") or [] if p in record["turns"] and p != prompt_id]
        order.append(prompt_id)
        for old in order[:-_TURNS_KEPT]:
            record["turns"].pop(old, None)
            pruned.append(old)
        record["order"] = order[-_TURNS_KEPT:]

    step = "inputs"
    try:
        # Written once, before the turn is held in the record: a later Stop or a
        # reviewer's run never changes what the reviewers were given.
        atomic_json(path, inputs)
        step = "record"
        _change(session_id, start)
    except Exception as exc:
        _remove(path)
        _hold.release(session_id, prompt_id, HOLD_KEY, "no_review")
        _log("failed", step=step, prompt_id=prompt_id, error=str(exc)[:200])
        raise
    for old in pruned:
        _remove(inputs_path(session_id, old))
    _log(
        "decided",
        prompt_id=prompt_id,
        decision="hold",
        why=list(why),
        files=len(files),
        reviewers=reviewers,
        security=security,
        base=base_from,
        runs=len(runs),
        stale_runs=sum(1 for run in runs if run["stale"]),
        checks=len(checks),
        shared_checked=checked,
        **({"covered": list(covered)} if covered != (prompt_id,) else {}),
    )
    line = _messages.line(
        "reviewing {} before Claude finishes".format(_count(len(files), "changed file")),
        reason=", ".join(reviewers),
    )
    return Stop(
        block=_hold_reason(session_id, state),
        lines=_admit(session_id, prompt_id, "review_started", line),
    )


def _totals(agents: dict) -> dict:
    totals = {"problem": 0, "passed": 0, "unchecked": 0}
    for agent in agents.values():
        for verdict in totals:
            totals[verdict] += int((agent.get("counts") or {}).get(verdict) or 0)
    return totals


def _totals_text(totals: dict) -> str:
    parts = [_count(totals["problem"], "problem")] if totals["problem"] else []
    if totals["passed"]:
        parts.append("{} passed".format(totals["passed"]))
    if totals["unchecked"]:
        parts.append("{} unchecked".format(totals["unchecked"]))
    return ", ".join(parts) or "no conclusions"


def _by_reviewer(state: dict) -> dict:
    """Each reviewer asked for, and every other one started: ``name -> its runs``."""
    runs: dict = {name: [] for name in state.get("reviewers") or []}
    for agent in (state.get("agents") or {}).values():
        runs.setdefault(str(agent.get("type")), []).append(agent)
    return runs


def _reviewer_outcome(name: str, runs: list, gone=()) -> tuple:
    """``(text, done)`` for one reviewer over all its runs. ``done``: it returned a list.

    ``behaviour passed`` or ``… found 2 problems`` are done; ``… gave no readable
    list``, ``… still working``, ``… didn't return`` and ``… didn't run`` are not.
    ``gone``: the reviewers Claude Code no longer lists at work, which did not return.
    """
    if not runs:
        return name + " didn't run", False
    if not all(run.get("stopped") for run in runs):
        return name + (" didn't return" if name in gone else " still working"), False
    problems = sum(len(run.get("problems") or []) for run in runs)
    if problems:
        return "{} found {}".format(name, _count(problems, "problem")), True
    if not any(run.get("list") for run in runs):
        return name + " gave no readable list", False
    return name + " passed", True


def _result(state: dict, gone=()) -> tuple:
    """``(outcome, line type, line)`` for a review some reviewer was started for.

    Each reviewer counts by its name, whatever number of runs it had: one Claude
    started twice does not stand for one it never started. A reviewer that did not
    return, or whose answer had no readable list, makes the review incomplete, and
    the line says so for each reviewer; a proved problem still leads the line. So
    does a review in which no conclusion was tested: an unchecked one is never a pass.
    ``gone``: see ``_reviewer_outcome``.
    """
    runs = _by_reviewer(state)
    outcomes = [_reviewer_outcome(name, own, gone) for name, own in runs.items()]
    every = ", ".join(text for text, _done in outcomes)
    gaps = [text for text, done in outcomes if not done]
    stopped = {k: a for k, a in (state.get("agents") or {}).items() if a.get("stopped")}
    totals = _totals(stopped)
    problems = [p for agent in stopped.values() for p in agent.get("problems") or []]
    names = ", ".join(name for name, own in runs.items() if own)
    returned = all(own and all(run.get("stopped") for run in own) for own in runs.values())
    outcome = "reviewed" if returned and not gaps else "incomplete"
    if not returned:
        return (
            outcome,
            "review_incomplete",
            _messages.line("review incomplete", every),
        )
    if state.get("limit_hit"):
        text = _messages.line(
            "review reached its {} limit".format(_limit_text()), _totals_text(totals), *gaps
        )
        return outcome, "review_limit", text
    if problems:
        return (
            outcome,
            "review_problems",
            _messages.line(
                "review found " + _count(len(problems), "problem"),
                _messages.shorten_quote(problems[0].get("conclusion")),
                ", ".join(gaps),
                reason=names,
            ),
        )
    if gaps:
        return (
            outcome,
            "review_incomplete",
            _messages.line("review incomplete", every),
        )
    if totals["passed"] == 0:
        return (
            "incomplete",
            "review_incomplete",
            _messages.line("review incomplete", "no conclusions tested"),
        )
    tested = _count(totals["passed"], "conclusion") + " tested"
    unchecked = "{} unchecked".format(totals["unchecked"]) if totals["unchecked"] else ""
    return (
        outcome,
        "review_passed",
        _messages.line("review passed", tested, unchecked, reason=names),
    )


def _reviewers_at_work(payload: dict, state: dict) -> list:
    """The names of this review's reviewers that still work in the background.

    A reviewer works while Claude Code lists one of its runs at work in the Stop
    payload's ``background_tasks``, by agent id (``_agent_report.still_working``, which
    the edit handover asks too), for at most the review's time and
    ``_STATUS_GRACE_SECONDS`` after the run started. A run that stopped with a
    conclusion list has ended, listed or not. One that stopped without a list has not
    while it is listed: in auto mode Claude Code sends it back to hand its answer in,
    and it stops a second time (SDK-2158). Without that list (an older Claude Code),
    none: the review ends at this Stop, as one whose reviewers ran in the foreground,
    the only way such a Claude Code runs them in a held turn.
    """
    import _agent_report

    if _agent_report.tasks_at_work(payload) is None:
        return []
    limit = limit_seconds() + _STATUS_GRACE_SECONDS
    working = []
    for key, agent in (state.get("agents") or {}).items():
        if not isinstance(agent, dict) or agent.get("list"):
            continue
        started = float(agent.get("started") or state.get("started_at") or 0)
        name = str(agent.get("type") or "")
        if (
            name
            and name not in working
            and _agent_report.still_working(payload, key, started, limit)
        ):
            working.append(name)
    order = list(state.get("reviewers") or [])
    return sorted(working, key=lambda name: order.index(name) if name in order else len(order))


def _after_hold(
    session_id: str, prompt_id: str, state: dict, payload=None, shown_in: str = ""
) -> Stop:
    """The Stop after the hold: the result, an unfinished review, or no review. Never a hold.

    While a reviewer still works in the background, the review stays open
    (``waiting``), up to ``_STATUS_GRACE_SECONDS`` after its time: the first such Stop
    says so, and the review ends at a later one. ``shown_in`` is the turn whose Stop
    this is, when the review is an earlier turn's: the line counts there.

    The decision is made and written in one step under the record's lock, from the
    record as it is then (``_decide_after_hold``): a reviewer whose return is written at
    the same moment is either in the result, or returns after it and is ``late``, its
    problems given with the next prompt (SDK-2158 review). A record that cannot be
    written now still ends the turn: the decision is made from ``state``, the hold is
    released and the result shown, so that the rest of the turn's end runs.
    """
    if state.get("outcome"):
        return Stop()
    here = shown_in or prompt_id
    elsewhere = {"stop_of": here} if here != prompt_id else {}

    def decide(turn: dict):
        return _decide_after_hold(turn, payload or {}, here)

    try:
        decided = _change_turn(session_id, prompt_id, decide)
    except Exception as exc:
        decided = _decide_after_hold(copy.deepcopy(state), payload or {}, here)
        step = "wait" if decided and decided[0] == "waiting" else "close"
        _log("failed", step=step, prompt_id=prompt_id, error=str(exc)[:200])
    if decided is None:
        # The record no longer holds the turn: the hold is still released.
        decided = _decide_after_hold(copy.deepcopy(state), payload or {}, here)
    if decided[0] == "closed_before":
        return Stop()
    if decided[0] == "waiting":
        _kind, working, first = decided
        import _agent_report

        listed = _agent_report.listed_for_log(payload or {})
        _log(
            "waiting",
            prompt_id=prompt_id,
            reviewers=working,
            **elsewhere,
            **({"listed": listed} if listed is not None else {}),
        )
        if not first:
            return Stop()
        line = _messages.line("review running in the background", reason=", ".join(working))
        return Stop(lines=_admit(session_id, here, "review_waiting", line), closed=True)
    _kind, outcome, kind, line, agents, limit_hit = decided
    _hold.release(session_id, prompt_id, HOLD_KEY, outcome)
    returned = sum(1 for agent in agents.values() if agent.get("stopped"))
    _log(
        "result",
        prompt_id=prompt_id,
        outcome=outcome,
        reviewers_started=len(agents),
        reviewers_returned=returned,
        limit_hit=limit_hit,
        **_totals(agents),
        **elsewhere,
    )
    return Stop(lines=_admit(session_id, here, kind, line), closed=True)


def _decide_after_hold(turn: dict, payload: dict, here: str):
    """What the Stop after the hold does with ``turn``, the held turn as the record holds
    it, which it changes to match:

    - ``("closed_before",)``: another Stop ended the review already;
    - ``("waiting", reviewers, first)``: a reviewer still works, and the review stays
      open (``waiting``); ``first``, whether this is the first Stop that says so;
    - ``("closed", outcome, line type, line, agents, limit_hit)``: the review ends here
      (``outcome``, ``closed_in``).
    """
    if turn.get("outcome"):
        return ("closed_before",)
    agents = copy.deepcopy(turn.get("agents") or {})
    working = _reviewers_at_work(payload, turn) if agents else []
    if working and time.time() < float(turn.get("deadline") or 0) + _STATUS_GRACE_SECONDS:
        first = not turn.get("waiting")
        turn["waiting"] = True
        return ("waiting", working, first)
    if not agents:
        outcome, kind = "no_review", "review_incomplete"
        line = _messages.line("review didn't run: Claude started no reviewer")
    else:
        # A reviewer Claude Code no longer lists at work has ended without a report.
        listed = isinstance(payload.get("background_tasks"), list)
        gone = set(_by_reviewer(turn)) - set(working) if listed else set()
        outcome, kind, line = _result(turn, gone)
    turn["outcome"] = outcome
    turn["closed_in"] = here
    return ("closed", outcome, kind, line, agents, bool(turn.get("limit_hit")))


def _open_review(session_id: str, prompt_id: str):
    """``(prompt_id, state)`` of an earlier turn's review that waits for reviewers in the
    background, or None."""
    try:
        record = _load(_path(session_id))
    except (OSError, ValueError):
        return None
    for key in reversed(record.get("order") or []):
        turn = record["turns"].get(key)
        if key == prompt_id or not isinstance(turn, dict):
            continue
        if turn.get("held") and turn.get("waiting") and not turn.get("outcome"):
            return key, turn
    return None


def _read_deferred(session_id: str) -> list:
    """The turns deferred while a subagent of a handed change worked, oldest first."""
    path = _path(session_id)
    if not path.is_file():
        return []
    try:
        deferred = _load(path).get("deferred")
    except (OSError, ValueError):
        return []
    return [str(each) for each in deferred if each] if isinstance(deferred, list) else []


def _defer(session_id: str, prompt_id: str) -> None:
    def add(record: dict) -> None:
        kept = [each for each in record.get("deferred") or [] if each != prompt_id]
        record["deferred"] = [*kept, prompt_id][-_TURNS_KEPT:]

    try:
        _change(session_id, add)
    except Exception as exc:
        _log("failed", step="defer", prompt_id=prompt_id, error=str(exc)[:200])


def _settle_deferred(session_id: str, covered) -> None:
    """The deferred turns among ``covered`` are decided now."""
    if not set(_read_deferred(session_id)) & set(covered):
        return

    def settle(record: dict) -> None:
        record["deferred"] = [each for each in record.get("deferred") or [] if each not in covered]

    try:
        _change(session_id, settle)
    except Exception as exc:
        _log("failed", step="settle_deferred", error=str(exc)[:200])


def _merge_turns(session_id: str, covered) -> dict:
    """The edits and changed files of the turns ``covered``, each edit with its ``_turn``,
    and what the subagents of a handed change returned in them (``agents``)."""
    merged: dict = {"edits": [], "changed_files": [], "agents": []}
    for prompt_id in covered:
        turn = turn_edits(session_id, prompt_id)
        merged["agents"].extend(a for a in turn.get("agents") or [] if isinstance(a, dict))
        merged["edits"].extend({**edit, "_turn": prompt_id} for edit in _list_edits(turn))
        for path in turn.get("changed_files") or []:
            if path and path not in merged["changed_files"]:
                merged["changed_files"].append(path)
    return merged


def _name_files(edits: list) -> str:
    """The files of ``edits`` for a line: three names at most, then how many more."""
    names = list(dict.fromkeys(os.path.basename(str(e["path"])) for e in edits))
    more = " and {} more".format(len(names) - 3) if len(names) > 3 else ""
    return ", ".join(names[:3]) + more


def at_stop(payload: dict, waiting=()) -> Stop:
    """Stop: hold the turn once for a review, or say why there is none.

    Every edit trivial, and no large change: ``no review needed``. No non-trivial
    edit, no large change, and some edits that could not be checked: ``no review``,
    after one bounded wait for the index when it was only behind. A non-trivial edit
    or a large change (``why_review``): the hold, unless the turn was already
    continued by a Stop hook (``stop_hook_active``), when it is never held. All of
    it within ``STOP_SECONDS``.

    In the background (SDK-2158): a review an earlier turn left open is ended at the
    first Stop after its reviewers have returned. A turn that ends while it is open is
    deferred, and reviewed with the next review: the one this Stop starts once the open
    one has ended, or a later one. Not a turn that brings a reviewer's report: what
    Claude changes there handles the review's results, and is reviewed by nothing, as
    in a turn the review held. ``waiting`` names the subagents of a handed change that
    still work: the turn is deferred too.
    """
    end = time.monotonic() + STOP_SECONDS
    session_id = str(payload.get("session_id") or "")
    prompt_id = str(payload.get("prompt_id") or "")
    if not (session_id and prompt_id) or not enabled():
        return Stop()
    state = read_turn(session_id, prompt_id)
    if state.get("held"):
        return _after_hold(session_id, prompt_id, state, payload)
    earlier = _open_review(session_id, prompt_id)
    if not earlier:
        return _decide(payload, session_id, prompt_id, waiting, end)
    key, open_state = earlier
    report = prompt_id in (open_state.get("report_turns") or [])
    stop = _after_hold(session_id, key, open_state, payload, shown_in=prompt_id)
    if not stop.closed:
        if report:
            _log("decided", prompt_id=prompt_id, decision="not_held", reason="review_running")
        else:
            _defer(session_id, prompt_id)
            _log("decided", prompt_id=prompt_id, decision="deferred", reason="review_running")
        return stop
    # The open review ended at this Stop: the turns that waited for it are reviewed now.
    after = _decide(payload, session_id, prompt_id, waiting, end, own=not report)
    return Stop(block=after.block, lines=(*stop.lines, *after.lines), closed=True)


def _decide(
    payload: dict, session_id: str, prompt_id: str, waiting, end: float, own: bool = True
) -> Stop:
    """The review of this turn and of the turns deferred before it; ``own`` false: of
    the deferred turns only, this one being a turn that brought a reviewer's report."""
    if waiting:
        if own:
            _defer(session_id, prompt_id)
            _log("decided", prompt_id=prompt_id, decision="deferred", waiting=list(waiting))
        return Stop()
    deferred = tuple(each for each in _read_deferred(session_id) if each != prompt_id)
    covered = (*deferred, prompt_id) if own else deferred
    if not covered:
        return Stop()
    turn = _merge_turns(session_id, covered)
    edits = _list_edits(turn)
    if not edits:
        _settle_deferred(session_id, covered)
        return Stop()
    root = checkout(str(payload.get("cwd") or os.getcwd()), session_id)
    if not root:
        _settle_deferred(session_id, covered)
        _log("decided", prompt_id=prompt_id, decision="off")
        return Stop()
    refreshed = late = False
    if not why_review(edits):
        behind = [e for e in _with(edits, UNKNOWN) if e.get("reason") == INDEX_BEHIND]
        if behind:
            try:
                for each in covered:
                    own_behind = [edit for edit in behind if edit.get("_turn") == each]
                    if own_behind:
                        _now, own_late, own_asked = _classify_once_index_is_current(
                            session_id, each, root, own_behind, end
                        )
                        late = late or own_late
                        refreshed = refreshed or own_asked
            except Exception as exc:
                _log("failed", step="index_wait", error=str(exc)[:200])
            turn = _merge_turns(session_id, covered)
            edits = _list_edits(turn)
    why = why_review(edits)
    if not why:
        _settle_deferred(session_id, covered)
        unchecked = [edit for edit in edits if edit.get("verdict") != TRIVIAL]
        if unchecked:
            kind = "review_unknown"
            if late:
                # A file the index leaves out is not one it failed to catch up with.
                behind = [e for e in unchecked if e.get("reason") != NOT_INDEXED] or unchecked
                line = _messages.line(
                    "no review: the code index didn't catch up in time for " + _name_files(behind)
                )
            else:
                what = "no review: couldn't check who uses the edits in " + _name_files(unchecked)
                # The user cannot tell this from an edit enola has no answer for.
                broken = any(edit.get("reason") == "enola_unavailable" for edit in unchecked)
                line = _messages.problem(what, "the code index is not working" if broken else "")
        else:
            kind = "no_review"
            line = _messages.line("no review needed: no edit changed code that other files used")
        _log("decided", prompt_id=prompt_id, decision=kind, edits=len(edits), late=late)
        return Stop(lines=_admit(session_id, prompt_id, kind, line))
    if payload.get("stop_hook_active"):
        if own and deferred:
            # A deferred change still has its review to come: this turn joins it.
            _defer(session_id, prompt_id)
        _log("decided", prompt_id=prompt_id, decision="not_held", reason="stop_hook_active")
        return Stop()
    # The deferred turns leave the list with the hold itself (``_start_review``).
    return _start_review(
        session_id, prompt_id, root, turn, end, refreshed, payload, covered, tuple(why)
    )


# -- The reviewers' runs ----------------------------------------------------------------------


def reviewer_started(payload: dict) -> None:
    """SubagentStart of a reviewer: it is working (for the Stop after the hold, and the row)."""
    session_id, prompt_id = (
        str(payload.get("session_id") or ""),
        str(payload.get("prompt_id") or ""),
    )
    name, agent_id = reviewer_name(payload.get("agent_type")), str(payload.get("agent_id") or "")
    if not (session_id and prompt_id and name and agent_id):
        return

    def start(turn: dict) -> bool:
        turn.setdefault("agents", {})[agent_id] = {"type": name, "started": time.time()}
        return True

    held = _change_turn(session_id, prompt_id, start)
    _log("reviewer_started", prompt_id=prompt_id, reviewer=name, agent_id=agent_id, held=bool(held))


def reviewer_returned(payload: dict) -> None:
    """SubagentStop of a reviewer: parse its conclusion list and keep the problems it proved.

    A reviewer that returns after its turn has ended is kept with that turn all
    the same, and a problem it proved waits for the next prompt (``late_context``).

    In auto mode a reviewer that ends without handing its answer back is asked to hand
    it back, and stops a second time (SDK-2158). The later stop replaces the earlier
    one, unless it holds no list where the earlier one did; a problem is waited for
    once (``again`` in the log).
    """
    session_id, prompt_id = (
        str(payload.get("session_id") or ""),
        str(payload.get("prompt_id") or ""),
    )
    name, agent_id = reviewer_name(payload.get("agent_type")), str(payload.get("agent_id") or "")
    if not (session_id and prompt_id and name and agent_id):
        return
    import _agent_report

    # A reviewer that hands its answer back (SubagentHandback) ends on that tool call:
    # its last message is then empty, and the answer is in its transcript.
    text, found_in = _agent_report.answer(
        str(payload.get("last_assistant_message") or ""), "last_message", payload, agent_id
    )
    parsed = _conclusions.parse(text)
    conclusions = [c for c in (parsed or {}).get("conclusions") or [] if isinstance(c, dict)]
    counts = {"problem": 0, "passed": 0, "unchecked": 0}
    problems = []
    for item in conclusions:
        verdict = str(item.get("verdict"))
        if verdict in counts:
            counts[verdict] += 1
        if verdict == "problem":
            problems.append(
                {
                    "conclusion": _conclusions.shorten_text(item.get("conclusion")),
                    "command": _conclusions.shorten_text(item.get("command")),
                    "output": _conclusions.shorten_text(item.get("output")),
                }
            )
    lessons = [str(lesson) for lesson in (parsed or {}).get("lessons") or []][:50]

    took: list = []
    found: list = []
    # One entry when this reviewer stopped before: whether that stop held a list.
    again: list = []

    def returned(record: dict):
        # By the reviewer's own id first: in the background its SubagentStop carries the
        # prompt current when it stops, not the turn it reviews.
        key, turn = prompt_id, None
        for each in reversed(record.get("order") or []):
            other = record["turns"].get(each)
            if isinstance(other, dict) and agent_id in (other.get("agents") or {}):
                key, turn = each, other
                break
        if turn is None:
            turn = record["turns"].get(prompt_id)
        if not isinstance(turn, dict):
            return None
        found.append(key)
        agent = turn.setdefault("agents", {}).setdefault(agent_id, {"type": name})
        # This reviewer stopped before; its list, if it had one, is kept.
        listed_before = "stopped" in agent and bool(agent.get("list"))
        if "stopped" in agent:
            again.append(listed_before)
        if listed_before and parsed is None:
            return False
        agent.update(
            stopped=time.time(),
            list=parsed is not None,
            counts=counts,
            problems=problems,
            lessons=lessons,
        )
        took.append(round(agent["stopped"] - float(agent.get("started") or agent["stopped"]), 1))
        late = bool(turn.get("outcome")) and bool(problems) and not listed_before
        if late:
            waiting = record.setdefault("late", [])
            for problem in problems:
                waiting.append(
                    {
                        "prompt_id": key,
                        "reviewer": name,
                        "conclusion": problem["conclusion"],
                        "files": list(turn.get("files") or [])[:_FILES_SHOWN],
                    }
                )
        return late

    late = _change(session_id, returned)
    reviewed = found[0] if found else prompt_id
    _log(
        "reviewer_returned",
        prompt_id=reviewed,
        **({"returned_in": prompt_id} if reviewed != prompt_id else {}),
        reviewer=name,
        agent_id=agent_id,
        list=parsed is not None,
        found_in=found_in,
        held=late is not None,
        late=bool(late),
        took_s=took[0] if took else None,
        problems=[problem["conclusion"] for problem in problems],
        **counts,
        **({"again": True} if again else {}),
    )
    if again and again[0]:
        return  # the problems of its list were logged at its earlier stop
    for problem in problems:
        _log("problem", prompt_id=reviewed, reviewer=name, agent_id=agent_id, **problem)


def note_report_turn(payload: dict) -> None:
    """UserPromptSubmit: a prompt that brings a reviewer's report starts a report turn of
    the open review that reviewer works for (``at_stop``): what Claude changes there
    handles the review's results.

    Claude Code brings a background subagent's report as a prompt of its own, which
    names the subagent by its id (``<agent-message from="…">``, or a task notification).
    Only such a prompt: a reviewer's SubagentStop carries the prompt current when it
    stops, and that can be a request of the user's, whose edits are to be reviewed
    (SDK-2158).
    """
    session_id, prompt_id = (
        str(payload.get("session_id") or ""),
        str(payload.get("prompt_id") or ""),
    )
    prompt = str(payload.get("prompt") or "")
    if payload.get("agent_id") or not (session_id and prompt_id and prompt):
        return
    if not _path(session_id).is_file():
        return

    def names_reviewer(turn) -> bool:
        if not (isinstance(turn, dict) and turn.get("held") and not turn.get("outcome")):
            return False
        return any(key and key in prompt for key in turn.get("agents") or {})

    def mark(record: dict) -> list:
        marked = []
        for key, turn in record["turns"].items():
            if key != prompt_id and names_reviewer(turn):
                reports = [each for each in turn.get("report_turns") or [] if each != prompt_id]
                turn["report_turns"] = [*reports, prompt_id][-_TURNS_KEPT:]
                marked.append(key)
        return marked

    try:
        if not any(names_reviewer(turn) for turn in _load(_path(session_id))["turns"].values()):
            return
        marked = _change(session_id, mark)
    except Exception as exc:
        _log("failed", step="report_turn", prompt_id=prompt_id, error=str(exc)[:200])
        return
    for key in marked:
        _log("report_turn", prompt_id=prompt_id, review_of=key)


def close_interrupted(payload: dict) -> None:
    """UserPromptSubmit: end the reviews of earlier turns that never had their last Stop.

    Claude Code runs no Stop after the user interrupts a turn, so a review held in
    it would stay open: its hold, and the status row's "working". A new prompt
    closes it as ``interrupted``. Not a review left open for its reviewers in the
    background (``waiting``): the prompt that brings a reviewer's report is not an
    interruption, and the next Stop ends that review.
    """
    session_id, prompt_id = (
        str(payload.get("session_id") or ""),
        str(payload.get("prompt_id") or ""),
    )
    if not session_id or not _path(session_id).is_file():
        return
    try:
        record = _load(_path(session_id))
    except (OSError, ValueError):
        return

    def interrupted(key: str, turn) -> bool:
        return (
            isinstance(turn, dict)
            and bool(turn.get("held"))
            and not turn.get("outcome")
            and not turn.get("waiting")
            and key != prompt_id
        )

    if not any(interrupted(key, turn) for key, turn in record["turns"].items()):
        return

    def close(record: dict) -> list:
        closed = []
        for key, turn in record["turns"].items():
            if interrupted(key, turn):
                turn["outcome"] = "interrupted"
                closed.append((key, turn))
        return closed

    try:
        closed = _change(session_id, close)
    except Exception as exc:
        _log("failed", step="close_interrupted", error=str(exc)[:200])
        return
    for key, turn in closed:
        _hold.release(session_id, key, HOLD_KEY, "interrupted")
        agents = turn.get("agents") or {}
        _log(
            "result",
            prompt_id=key,
            outcome="interrupted",
            reviewers_started=len(agents),
            reviewers_returned=sum(1 for agent in agents.values() if agent.get("stopped")),
            limit_hit=bool(turn.get("limit_hit")),
            **_totals(agents),
        )


def late_context(payload: dict) -> str:
    """UserPromptSubmit: the problems reviewers proved after their turn had ended, once."""
    session_id = str(payload.get("session_id") or "")
    if not session_id or not _path(session_id).is_file():
        return ""

    def take(record: dict) -> list:
        waiting, record["late"] = record.get("late") or [], []
        return waiting

    try:
        if not _load(_path(session_id)).get("late"):
            return ""
        waiting = [item for item in _change(session_id, take) if isinstance(item, dict)]
    except Exception as exc:
        _log("failed", step="late_context", error=str(exc)[:200])
        return ""
    if not waiting:
        return ""
    _log("late_problems_given", problems=len(waiting))
    lines = [
        _messages.header("review finished after the turn ended"),
        "A reviewer proved each of these with a test after you had answered. "
        "Fix each one, or tell the user why not:",
    ]
    for item in waiting:
        files = ", ".join(str(name) for name in item.get("files") or [])
        lines.append(
            "- {} reviewer: {}{}".format(
                item.get("reviewer"),
                _messages.shorten_quote(item.get("conclusion"), 300),
                " (changed files: {})".format(files) if files else "",
            )
        )
    import _credit

    prompt_id = str(payload.get("prompt_id") or "")
    return _credit.add_instruction("\n".join(lines), session_id, prompt_id)


# -- PreToolUse for reviewers -------------------------------------------------------------------

#: ``cognee-adhoc`` where a command starts (the start of the line, or after ``;``, ``&``,
#: ``|``, ``(`` or a newline, with ``VAR=value`` prefixes), never a word that only names it.
_ADHOC_CALL = re.compile(
    r"""(?P<head>(?:^|[;&|(\n])[ \t]*(?:[A-Za-z_][A-Za-z0-9_]*=\S*[ \t]+)*)"""
    r"""(?P<launcher>"[^"\n]*cognee-adhoc"|'[^'\n]*cognee-adhoc'|[^\s;&|()"'=]*cognee-adhoc)"""
    r"""(?P<timeout>[ \t]+--timeout(?:=|[ \t]+)(?P<seconds>[^\s;&|()]+))?"""
    r"""(?=[\s;&|)]|$)(?![ \t]+--(?:allow|decline)\b)"""
)


def adhoc_with_time_left(command: str, left: float) -> str:
    """``command`` with each ``cognee-adhoc`` run stopped after the review's time that is left.

    A shorter ``--timeout`` the reviewer asked for stays, and any other is replaced;
    without one the script would get ``cognee-adhoc``'s own 100 s, whatever is left
    of the review. A command that only names the launcher (``grep cognee-adhoc``) is
    left alone. Text matching: a launcher run through ``bash -c`` is not seen, and
    keeps its own limit.
    """

    def with_timeout(match) -> str:
        try:
            asked = float(match.group("seconds")) if match.group("seconds") else float("inf")
        except ValueError:
            asked = float("inf")
        if not math.isfinite(asked) and match.group("seconds"):
            asked = float("inf")
        seconds = max(1, int(min(left, asked, _ADHOC_DEFAULT_SECONDS)))
        return "{}{} --timeout {}".format(match.group("head"), match.group("launcher"), seconds)

    return _ADHOC_CALL.sub(with_timeout, command)


def _inside_adhoc(root: str, path: str, cwd: str = "") -> bool:
    folder = os.path.realpath(os.path.join(root, ".cognee", "adhoc"))
    target = os.path.realpath(path if os.path.isabs(path) else os.path.join(cwd or root, path))
    return target.startswith(folder + os.sep)


#: Between two commands of one Bash call.
_SEPARATORS = frozenset({";", "&&", "||", "|", "&", "(", ")", "|&", ";;"})
#: Redirections that write their target.
_WRITES = frozenset({">", ">>", ">|", "&>", "&>>"})
#: git commands that change the working tree, the index or the history.
_GIT_CHANGES = frozenset(
    {
        "am",
        "apply",
        "checkout",
        "cherry-pick",
        "clean",
        "commit",
        "merge",
        "mv",
        "pull",
        "rebase",
        "reset",
        "restore",
        "revert",
        "rm",
        "stash",
        "switch",
    }
)
_HARMLESS_TARGETS = frozenset({"/dev/null", "/dev/stdout", "/dev/stderr"})


def changes_files(command: str, root: str, cwd: str = "") -> str:
    """Why a reviewer's Bash ``command`` would change the project, or "".

    A git command that changes the working tree or git state, ``sed`` or ``perl``
    editing in place, and ``>``, ``>>`` or ``tee`` writing a file outside
    ``.cognee/adhoc/``. Text matching on the command's words: a script that writes
    files, or a command inside ``bash -c "…"``, is not seen.
    """
    try:
        lexer = shlex.shlex(command.replace("\n", " ; "), posix=True, punctuation_chars=True)
        lexer.whitespace_split = True
        tokens = list(lexer)
    except ValueError:
        return ""

    def harmless(target: str) -> bool:
        return target in _HARMLESS_TARGETS or _inside_adhoc(root, target, cwd)

    at_start, index = True, 0
    while index < len(tokens):
        token = tokens[index]
        if token in _SEPARATORS:
            at_start, index = True, index + 1
            continue
        if token in _WRITES:
            target = tokens[index + 1] if index + 1 < len(tokens) else ""
            if target and not harmless(target):
                return "redirect"
            index += 2
            continue
        if token == ">&":  # 2>&1, >&2: to another stream
            index += 2
            continue
        if at_start and re.match(r"[A-Za-z_][A-Za-z0-9_]*=", token):
            index += 1  # VAR=value before the command
            continue
        if at_start:
            word = os.path.basename(token)
            rest = []
            for each in tokens[index + 1 :]:
                if each in _SEPARATORS or each in _WRITES or each == ">&":
                    break
                rest.append(each)
            if word == "git":
                position = 0
                while position < len(rest) and rest[position].startswith("-"):
                    skip = rest[position] in ("-C", "-c", "--git-dir", "--work-tree")
                    position += 2 if skip else 1
                if position < len(rest) and rest[position] in _GIT_CHANGES:
                    return "git " + rest[position]
            elif word in ("sed", "perl"):
                for each in rest:
                    short = each.startswith("-") and not each.startswith("--")
                    if each.startswith("--in-place") or (short and "i" in each[1:]):
                        return word + " in place"
            elif word == "tee":
                if any(not each.startswith("-") and not harmless(each) for each in rest):
                    return "tee"
            at_start = False
        index += 1
    return ""


def _decision(**fields) -> dict:
    return {"hookSpecificOutput": {"hookEventName": "PreToolUse", **fields}}


def _bash_with_time_left(tool_input: dict, left: float) -> dict:
    """The Bash input stopped after the review's time that is left, in the foreground."""
    command = str(tool_input.get("command") or "")
    try:
        asked = float(tool_input.get("timeout") or _BASH_DEFAULT_MS)
    except (TypeError, ValueError):
        asked = _BASH_DEFAULT_MS
    timeout = max(1000, int(min(asked, left * 1000)))
    return {
        **tool_input,
        "command": adhoc_with_time_left(command, left),
        "timeout": timeout,
        "run_in_background": False,
    }


def guard(payload: dict):
    """PreToolUse: the hook's output for a reviewer's tool call or a reviewer's start, or None.

    Inside a reviewer: every call is refused once the review's time is over, with
    the instruction to write the list; a write outside ``.cognee/adhoc/`` is
    refused, by the Write tool or by a Bash command that changes files or git state
    (``changes_files``); in a held turn a Bash call runs in the foreground and is
    stopped after the time that is left, and so is each ``cognee-adhoc`` run in it.
    In the main conversation: an Agent call that starts a reviewer runs in the
    foreground. Inputs are rewritten without a permission decision, so the user's
    own rules still decide whether the call runs.
    """
    tool = str(payload.get("tool_name") or "")
    tool_input = payload.get("tool_input") if isinstance(payload.get("tool_input"), dict) else {}
    session_id, prompt_id = (
        str(payload.get("session_id") or ""),
        str(payload.get("prompt_id") or ""),
    )
    name = reviewer_name(payload.get("agent_type"))
    if not name:
        starts = reviewer_name(tool_input.get("subagent_type"))
        if (
            tool in ("Agent", "Task")
            and starts
            and tool_input.get("run_in_background") is not False
        ):
            _log("rewritten", prompt_id=prompt_id, what="foreground", reviewer=starts)
            return _decision(updatedInput={**tool_input, "run_in_background": False})
        return None
    # A subagent's hooks carry the prompt_id of the turn that started it: a reviewer of a
    # turn that was not held has no time limit, whatever an earlier review's was.
    state = read_turn(session_id, prompt_id) if session_id and prompt_id else {}
    deadline = float(state.get("deadline") or 0)
    now = time.time()
    if deadline and now >= deadline:
        if not state.get("limit_hit"):

            def hit(turn: dict) -> None:
                turn["limit_hit"] = True

            try:
                _change_turn(session_id, prompt_id, hit)
            except Exception as exc:
                _log("failed", step="limit_hit", error=str(exc)[:200])
        _log("refused", prompt_id=prompt_id, reviewer=name, tool=tool, reason="deadline")
        return _decision(permissionDecision="deny", permissionDecisionReason=DEADLINE_REASON)
    cwd = str(payload.get("cwd") or os.getcwd())
    root = str(state.get("root") or "") or _git_root(cwd)
    if tool in ("Write", "Edit", "MultiEdit", "NotebookEdit"):
        path = str(tool_input.get("file_path") or tool_input.get("notebook_path") or "")
        if not path or not _inside_adhoc(root, path):
            _log("refused", prompt_id=prompt_id, reviewer=name, tool=tool, reason="write_path")
            return _decision(permissionDecision="deny", permissionDecisionReason=WRITE_REASON)
    if tool == "Bash":
        command = str(tool_input.get("command") or "")
        changes = changes_files(command, root, cwd)
        if changes:
            _log("refused", prompt_id=prompt_id, reviewer=name, tool=tool, reason=changes)
            return _decision(permissionDecision="deny", permissionDecisionReason=CHANGE_REASON)
        if deadline:
            rewritten = _bash_with_time_left(tool_input, deadline - now)
            if rewritten != tool_input:
                _log("rewritten", prompt_id=prompt_id, what="bash_time_left", reviewer=name)
                return _decision(updatedInput=rewritten)
    return None


def _git_root(cwd: str) -> str:
    return _adhoc.git_root(cwd) or cwd


# -- The status row, and the learning signal --------------------------------------------------


def status(session_id: str) -> str:
    """``review: behaviour working, cross-system returned`` while a review runs, else ""."""
    try:
        state = _latest_turn(session_id)
    except ValueError:
        return ""
    if not state.get("held") or state.get("outcome"):
        return ""
    if time.time() > float(state.get("deadline") or 0) + _STATUS_GRACE_SECONDS:
        return ""
    agents = list((state.get("agents") or {}).values())
    parts = []
    for name in state.get("reviewers") or []:
        own = [agent for agent in agents if agent.get("type") == name]
        if own and all(agent.get("stopped") for agent in own):
            parts.append(name + " returned")
        elif own:
            parts.append(name + " working")
        else:
            parts.append(name + " not started")
    return "review: " + ", ".join(parts) if parts else ""


def learning_signal(session_id: str, prompt_id: str):
    """The turn's signal for a learning run (SDK-2027): a reviewer proved a problem, or None.

    Shaped as ``_coding_learning``'s own signals, which call this next to
    ``command_fixed`` and ``change_reached``.
    """
    try:
        record = _load(_path(session_id))
    except (OSError, ValueError):
        return None
    # The review of this turn, or one an earlier turn left open that ended at this Stop.
    reviews = [
        turn
        for key, turn in record["turns"].items()
        if isinstance(turn, dict) and (key == prompt_id or turn.get("closed_in") == prompt_id)
    ]
    agents = [agent for turn in reviews for agent in (turn.get("agents") or {}).values()]
    proved = [(agent.get("type"), len(agent.get("problems") or [])) for agent in agents]
    proved = [(name, count) for name, count in proved if count]
    if not proved:
        return None
    return {
        "signal": "review_problem",
        "reason": "a review proved a problem",
        "reviewer": str(proved[0][0]),
        "problems": sum(count for _name, count in proved),
    }
