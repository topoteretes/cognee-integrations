"""Review of the whole change before Claude answers (SDK-2028).

When Claude is about to finish a turn that made a non-trivial edit (one that
changes code other files use), the Stop hook holds the end of the turn once and
tells Claude to start the reviewers: subagents that test the change as a whole.
A hook cannot start a subagent, it can only tell Claude to.

- ``at_stop`` decides at Stop: no line, a "no review" line, or the hold with its
  reason; at the Stop after the hold it gives the review's result line.
- ``guard`` is the reviewers' PreToolUse: after the time limit every tool call is
  refused, a write outside ``.cognee/adhoc/`` is refused, a ``cognee-adhoc`` run
  gets the time that is left, and a reviewer started by Claude runs in the
  foreground.
- ``reviewer_started`` and ``reviewer_returned`` keep which reviewer is working
  and what it concluded; ``late_context`` hands Claude a problem that arrived
  after its turn had ended.

The state is ``sessions/<id>/review.json``: the last few turns by ``prompt_id``,
under a lock, since the hooks of one turn run at the same time.

Built on the shared foundation of SDK-2026a, which this module only reads and
calls (``foundation``): the turn's edits and their verdicts (``edits.json``),
``_edits.classify_from_diff``, ``_hold``, ``_conclusions.parse``, and
``_enola.index_state``, which that issue adds to the code index's client. Without
it, with Cognee Cloud, or in a checkout that is not indexed, the area is off:
nothing is held and nothing shown.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import subprocess
import time
from pathlib import Path
from types import SimpleNamespace
from typing import NamedTuple

import _messages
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

BEHAVIOUR, CROSS_SYSTEM, SECURITY = "behaviour", "cross-system", "security"
REVIEWERS = (BEHAVIOUR, CROSS_SYSTEM, SECURITY)
#: A reviewer's agent is ``<plugin>:cognee-review-<name>`` (``agents/``).
AGENT_PREFIX = "cognee-review-"
PLUGIN = "cognee-memory"
#: The key of the review's hold in ``_hold`` (SDK-2026a).
HOLD_KEY = "review"

TRIVIAL, NONTRIVIAL, UNKNOWN = "trivial", "nontrivial", "unknown"
INDEX_BEHIND = "index_behind"

_HOOK_LOG = Path.home() / ".cognee-plugin" / "claude-code" / "hook.log"
_TURNS_KEPT = 8
_TEXT_CAP = 600
_FILES_SHOWN = 20
#: ``cognee-adhoc`` stops a script after this long by itself (below the Bash tool's 120 s).
_ADHOC_DEFAULT_SECONDS = 100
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


class Stop(NamedTuple):
    """What the Stop hook does: hold the turn with ``block`` as the reason, and show ``lines``."""

    block: str = ""
    lines: tuple = ()
    #: This Stop ended a review: the turn that was held is over now.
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


def checkout(cwd: str) -> str:
    """The indexed checkout that holds ``cwd`` when the server reads it from this disk, else "".

    Indexed on the server in use now. A graph a remote server built from its own
    clone (Cognee Cloud) cannot say what an edit on this disk changed, so it does
    not count.
    """
    try:
        from _code_graph import find_indexed_repo
        from _plugin_common import _local_api_url

        state = find_indexed_repo(cwd, service_url=_local_api_url())
    except Exception:
        return ""
    if state.get("spec_kind") != "path":
        return ""
    return str(state.get("repo_root") or "")


def foundation():
    """The modules of SDK-2026a the review calls, or None while the plugin has none."""
    try:
        import _conclusions
        import _edits
        import _enola
        import _hold
    except ImportError:
        return None
    return SimpleNamespace(conclusions=_conclusions, edits=_edits, enola=_enola, hold=_hold)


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
    try:
        record = json.loads((session_dir(session_id) / "edits.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(record, dict):
        return {}
    turns = record.get("turns") if isinstance(record.get("turns"), dict) else record
    turn = turns.get(prompt_id)
    return turn if isinstance(turn, dict) else {}


def _edits(turn: dict) -> list:
    return [edit for edit in turn.get("edits") or [] if isinstance(edit, dict) and edit.get("path")]


def _changed_files(turn: dict) -> list:
    files = [str(path) for path in turn.get("changed_files") or [] if path]
    for edit in _edits(turn):
        if str(edit["path"]) not in files:
            files.append(str(edit["path"]))
    return files


def _with(edits: list, verdict: str) -> list:
    return [edit for edit in edits if edit.get("verdict") == verdict]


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
    try:
        with open(path if os.path.isabs(path) else os.path.join(root, path), "rb") as stream:
            return hashlib.sha256(stream.read()).hexdigest()
    except OSError:
        return None


def _classify_once_index_is_current(base, session_id: str, prompt_id: str, root: str, edits):
    """Wait a bounded time for the index to hold ``edits``, then classify them; the new edits.

    For a turn whose edits could not be classified because the index was behind and
    that has no non-trivial edit: the one case where Stop waits before it decides.
    """
    paths = sorted({str(edit["path"]) for edit in edits})
    index_state = getattr(base.enola, "index_state", None)
    if index_state is None:
        # A code index client that cannot say what the index holds: nothing to wait for.
        _log("index_waited", prompt_id=prompt_id, files=len(paths), current=False, waited_s=0)
        return list(edits)
    base.enola.request_enola_refresh(root)
    limit = _seconds(ENV_INDEX_WAIT, INDEX_WAIT_SECONDS)
    started = time.monotonic()
    current, error = False, ""
    while True:
        state = index_state(root, paths) or {}
        hashes = state.get("hashes") or {}
        current = all(hashes.get(path) == _file_hash(root, path) for path in paths)
        error = str(state.get("last_error") or "")
        if current or error or time.monotonic() - started >= limit:
            break
        time.sleep(0.25)
    waited = round(time.monotonic() - started, 3)
    _log("index_waited", prompt_id=prompt_id, files=len(paths), current=current, waited_s=waited)
    if current:
        base.edits.classify_from_diff(session_id, prompt_id, root, paths)
    return _edits(turn_edits(session_id, prompt_id))


# -- Does the diff call for the security reviewer? -------------------------------------------

#: Permissions, and which user sees which data.
_SECURITY_WORDS = re.compile(
    r"(?i)(permission|authoriz|authentic|\bauth\b|\bacl\b|\brbac\b|\broles?\b|is_admin|is_owner"
    r"|owner_id|tenant|login_required|access_control|api[_-]?key|secret|password|passwd"
    r"|credential|\bjwt\b|bearer|access[_-]?token)"
)
#: File or network access, and deletion.
_SECURITY_APIS = re.compile(
    r"(\bopen\(|\bos\.(remove|unlink|rmdir|chmod|chown|system|popen)\b|\bshutil\.|\bsubprocess\."
    r"|\beval\(|\bexec\(|\bpickle\.|\brequests\.|\bhttpx\.|\burllib\b|\baiohttp\b|\bsocket\."
    r"|\bfetch\(|\baxios\b|child_process|\bfs\.(unlink|rm|writeFile|readFile|chmod)"
    r"|DELETE\s+FROM|DROP\s+(TABLE|DATABASE)|\bTRUNCATE\b|\.delete\(|\.unlink\(|\brmtree\()"
)
_SECURITY_PATHS = re.compile(
    r"(?i)(^|/)(auth|authn|authz|permissions?|acl|rbac|security|polic(y|ies)|secrets?)([/_.]|$)"
)
_MAX_DIFF_BYTES = 2 * 1024 * 1024


def _changed_lines(root: str, files: list) -> list:
    """The lines the working tree adds or removes in ``files``, and the text of new files."""
    lines: list = []
    relative = [_relative(root, path) for path in files]
    try:
        diff = subprocess.run(
            ["git", "diff", "HEAD", "--no-color", "-U0", "--", *relative],
            cwd=root,
            capture_output=True,
            text=True,
            errors="replace",
            timeout=5,
        ).stdout
        untracked = subprocess.run(
            ["git", "ls-files", "--others", "--exclude-standard", "--", *relative],
            cwd=root,
            capture_output=True,
            text=True,
            timeout=5,
        ).stdout.splitlines()
    except (OSError, subprocess.SubprocessError):
        return lines
    for line in diff[:_MAX_DIFF_BYTES].splitlines():
        if line[:1] in "+-" and not line.startswith(("+++", "---")):
            lines.append(line[1:])
    for name in untracked:
        try:
            with open(os.path.join(root, name), "rb") as stream:
                text = stream.read(_MAX_DIFF_BYTES).decode("utf-8", errors="replace")
        except OSError:
            continue
        lines.extend(text.splitlines())
    return lines


def security_reasons(root: str, files: list) -> list:
    """Why the diff of ``files`` calls for the security reviewer; [] when it does not.

    Heuristics, with no model: a changed line that names permissions or
    credentials, or uses a file, network, process or deletion API, or a changed
    file under a path such as ``auth/``.
    """
    reasons = []
    for path in files:
        if _SECURITY_PATHS.search(_relative(root, path)):
            reasons.append("path " + _relative(root, path))
            break
    for line in _changed_lines(root, files):
        for kind, pattern in (("word", _SECURITY_WORDS), ("api", _SECURITY_APIS)):
            found = pattern.search(line)
            if found and not any(reason.startswith(kind + " ") for reason in reasons):
                reasons.append("{} {}".format(kind, found.group(0).strip().lower()[:40]))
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
    return "\n".join(
        [
            _messages.header("review of the whole change"),
            "This turn changed code that other files use, so reviewers test the whole "
            "change before you answer.",
            "1. In one message, start these subagents with the Agent tool: {}. Run them in "
            "the foreground, not in the background, and wait for all of them.".format(agents),
            "2. Give each of them: the user's request of this turn, word for word; the "
            "changed files ({}); and the record of this turn's check-script runs "
            "({}).".format(listed, _manifest_path(session_id)),
            "3. When they have returned, fix each problem a reviewer proved with a test, or "
            "decide not to and say why.",
            "4. In your answer, name every proved problem and say for each whether you fixed it.",
            "The review has {} and happens once: after you have handled its results, "
            "finish the turn.".format(_limit_text()),
        ]
    )


def _manifest_path(session_id: str) -> str:
    """Where ``cognee-adhoc`` records the session's runs (SDK-2026a)."""
    try:
        import _adhoc

        return str(_adhoc.manifest_path(session_id))
    except Exception:
        return str(session_dir(session_id) / "adhoc-runs.jsonl")


def _hold(base, session_id: str, prompt_id: str, root: str, turn: dict) -> Stop:
    try:
        # Not waited for: cognee-enola waits when a reviewer asks.
        base.enola.request_enola_refresh(root)
    except Exception as exc:
        _log("failed", step="refresh", error=str(exc)[:200])
    files = [_relative(root, path) for path in _changed_files(turn)]
    security = security_reasons(root, files)
    reviewers = [BEHAVIOUR, CROSS_SYSTEM] + ([SECURITY] if security else [])
    now = time.time()
    state = {
        "held": True,
        "root": root,
        "started_at": now,
        "deadline": now + limit_seconds(),
        "reviewers": reviewers,
        "files": files,
        "security": security,
        "agents": {},
    }
    if not base.hold.hold(session_id, prompt_id, HOLD_KEY):
        _log("decided", prompt_id=prompt_id, decision="already_held")
        return Stop()

    def start(record: dict) -> None:
        record["turns"][prompt_id] = state
        order = [p for p in record.get("order") or [] if p in record["turns"] and p != prompt_id]
        order.append(prompt_id)
        for old in order[:-_TURNS_KEPT]:
            record["turns"].pop(old, None)
        record["order"] = order[-_TURNS_KEPT:]

    try:
        _change(session_id, start)
    except Exception:
        base.hold.release(session_id, prompt_id, HOLD_KEY, "no_review")
        raise
    _log(
        "decided",
        prompt_id=prompt_id,
        decision="hold",
        files=len(files),
        reviewers=reviewers,
        security=security,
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


def _result(state: dict) -> tuple:
    """``(line type, line)`` for a review whose reviewers have all returned."""
    agents = {key: agent for key, agent in state["agents"].items() if agent.get("stopped")}
    names = ", ".join(dict.fromkeys(str(agent.get("type")) for agent in agents.values()))
    totals = _totals(agents)
    problems = [p for agent in agents.values() for p in agent.get("problems") or []]
    if state.get("limit_hit"):
        text = _messages.line(
            "review reached its {} limit".format(_limit_text()), _totals_text(totals)
        )
        return "review_limit", text
    if problems:
        return "review_problems", _messages.line(
            "review found " + _count(len(problems), "problem"),
            _messages.shorten_quote(problems[0].get("conclusion")),
            reason=names,
        )
    if not any(agent.get("list") for agent in agents.values()):
        return "review_incomplete", _messages.line(
            "review gave no result: no reviewer returned a conclusion list", reason=names
        )
    tested = _count(totals["passed"], "conclusion") + " tested"
    unchecked = "{} unchecked".format(totals["unchecked"]) if totals["unchecked"] else ""
    return "review_passed", _messages.line("review passed", tested, unchecked, reason=names)


def _after_hold(base, session_id: str, prompt_id: str, state: dict) -> Stop:
    """The Stop after the hold: the result, an unfinished review, or no review. Never a hold."""
    if state.get("outcome"):
        return Stop()
    agents = state.get("agents") or {}
    returned = sum(1 for agent in agents.values() if agent.get("stopped"))
    expected = max(len(agents), len(state.get("reviewers") or []))
    kind = line = ""
    if not agents:
        outcome = "no_review"
    elif returned < expected:
        outcome = "incomplete"
        kind = "review_incomplete"
        line = _messages.line(
            "review didn't finish: {} of {} returned".format(returned, _count(expected, "reviewer"))
        )
    else:
        outcome = "reviewed"
        kind, line = _result(state)

    def close(turn: dict) -> None:
        turn["outcome"] = outcome

    _change_turn(session_id, prompt_id, close)
    if base is not None:
        base.hold.release(session_id, prompt_id, HOLD_KEY, outcome)
    _log(
        "result",
        prompt_id=prompt_id,
        outcome=outcome,
        reviewers_started=len(agents),
        reviewers_returned=returned,
        limit_hit=bool(state.get("limit_hit")),
        **_totals(agents),
    )
    return Stop(lines=_admit(session_id, prompt_id, kind, line) if line else (), closed=True)


def at_stop(payload: dict) -> Stop:
    """Stop: hold the turn once for a review, or say why there is none.

    Every edit trivial: ``no review needed``. No non-trivial edit and some that
    could not be checked: ``no review``, after one bounded wait for the index when
    it was only behind. A non-trivial edit: the hold, unless the turn was already
    continued by a Stop hook (``stop_hook_active``), when it is never held.
    """
    session_id = str(payload.get("session_id") or "")
    prompt_id = str(payload.get("prompt_id") or "")
    if not (session_id and prompt_id) or not enabled():
        return Stop()
    base = foundation()
    state = read_turn(session_id, prompt_id)
    if state.get("held"):
        return _after_hold(base, session_id, prompt_id, state)
    turn = turn_edits(session_id, prompt_id)
    edits = _edits(turn)
    if not edits:
        return Stop()
    root = checkout(str(payload.get("cwd") or os.getcwd()))
    if base is None or not root:
        _log("decided", prompt_id=prompt_id, decision="off", foundation=base is not None)
        return Stop()
    if not _with(edits, NONTRIVIAL):
        behind = [e for e in _with(edits, UNKNOWN) if e.get("reason") == INDEX_BEHIND]
        if behind:
            try:
                edits = _classify_once_index_is_current(base, session_id, prompt_id, root, behind)
            except Exception as exc:
                _log("failed", step="index_wait", error=str(exc)[:200])
            turn = turn_edits(session_id, prompt_id) or turn
    if not _with(edits, NONTRIVIAL):
        unchecked = [edit for edit in edits if edit.get("verdict") != TRIVIAL]
        if unchecked:
            names = list(dict.fromkeys(os.path.basename(str(e["path"])) for e in unchecked))
            shown = ", ".join(names[:3]) + (
                " and {} more".format(len(names) - 3) if len(names) > 3 else ""
            )
            kind = "review_unknown"
            line = _messages.line("no review: couldn't check who uses the edits in " + shown)
        else:
            kind = "no_review"
            line = _messages.line("no review needed: every edit stayed inside its file")
        _log("decided", prompt_id=prompt_id, decision=kind, edits=len(edits))
        return Stop(lines=_admit(session_id, prompt_id, kind, line))
    if payload.get("stop_hook_active"):
        _log("decided", prompt_id=prompt_id, decision="not_held", reason="stop_hook_active")
        return Stop()
    return _hold(base, session_id, prompt_id, root, turn)


# -- The reviewers' runs ----------------------------------------------------------------------


def _short(text) -> str:
    """Model text as the record and the log keep it: without secrets, cut."""
    flat = " ".join(str(text or "").split())[:_TEXT_CAP]
    try:
        from _capture_policy import sanitize

        return str(sanitize(flat))
    except Exception:
        return ""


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
    """
    session_id, prompt_id = (
        str(payload.get("session_id") or ""),
        str(payload.get("prompt_id") or ""),
    )
    name, agent_id = reviewer_name(payload.get("agent_type")), str(payload.get("agent_id") or "")
    if not (session_id and prompt_id and name and agent_id):
        return
    base = foundation()
    parsed = None
    if base is not None:
        parsed = base.conclusions.parse(str(payload.get("last_assistant_message") or ""))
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
                    "conclusion": _short(item.get("conclusion")),
                    "command": _short(item.get("command")),
                    "output": _short(item.get("output")),
                }
            )
    lessons = [str(lesson) for lesson in (parsed or {}).get("lessons") or []][:50]

    took: list = []

    def returned(record: dict):
        turn = record["turns"].get(prompt_id)
        if not isinstance(turn, dict):
            return None
        agent = turn.setdefault("agents", {}).setdefault(agent_id, {"type": name})
        agent.update(
            stopped=time.time(),
            list=parsed is not None,
            counts=counts,
            problems=problems,
            lessons=lessons,
        )
        took.append(round(agent["stopped"] - float(agent.get("started") or agent["stopped"]), 1))
        late = bool(turn.get("outcome")) and bool(problems)
        if late:
            waiting = record.setdefault("late", [])
            for problem in problems:
                waiting.append(
                    {
                        "prompt_id": prompt_id,
                        "reviewer": name,
                        "conclusion": problem["conclusion"],
                        "files": list(turn.get("files") or [])[:_FILES_SHOWN],
                    }
                )
        return late

    late = _change(session_id, returned)
    _log(
        "reviewer_returned",
        prompt_id=prompt_id,
        reviewer=name,
        agent_id=agent_id,
        list=parsed is not None,
        held=late is not None,
        late=bool(late),
        took_s=took[0] if took else None,
        problems=[problem["conclusion"] for problem in problems],
        **counts,
    )
    for problem in problems:
        _log("problem", prompt_id=prompt_id, reviewer=name, agent_id=agent_id, **problem)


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
    return "\n".join(lines)


# -- PreToolUse for reviewers -------------------------------------------------------------------

_ADHOC_CALL = re.compile(
    r"""(?P<launcher>"[^"\n]*cognee-adhoc"|'[^'\n]*cognee-adhoc'|[^\s;&|()"']*cognee-adhoc)"""
    r"""(?P<timeout>\s+--timeout(?:=|\s+)(?P<seconds>[0-9.]+))?(?=\s|$)(?!\s+--(?:allow|decline)\b)"""
)


def adhoc_with_time_left(command: str, left: float) -> str:
    """``command`` with each ``cognee-adhoc`` run stopped after the review's time that is left.

    A shorter ``--timeout`` the reviewer asked for stays; without one the script
    would get ``cognee-adhoc``'s own 100 s, whatever is left of the review.
    """

    def with_timeout(match) -> str:
        try:
            asked = float(match.group("seconds")) if match.group("seconds") else float("inf")
        except ValueError:
            asked = float("inf")
        seconds = max(1, int(min(left, asked, _ADHOC_DEFAULT_SECONDS)))
        return "{} --timeout {}".format(match.group("launcher"), seconds)

    return _ADHOC_CALL.sub(with_timeout, command)


def _inside_adhoc(root: str, path: str) -> bool:
    folder = os.path.realpath(os.path.join(root, ".cognee", "adhoc"))
    target = os.path.realpath(path if os.path.isabs(path) else os.path.join(root, path))
    return target.startswith(folder + os.sep)


def _decision(**fields) -> dict:
    return {"hookSpecificOutput": {"hookEventName": "PreToolUse", **fields}}


def guard(payload: dict):
    """PreToolUse: the hook's output for a reviewer's tool call or a reviewer's start, or None.

    Inside a reviewer: every call is refused once the review's time is over, with
    the instruction to write the list; a write outside ``.cognee/adhoc/`` is
    refused; a ``cognee-adhoc`` run is stopped after the time that is left. In the
    main conversation: an Agent call that starts a reviewer runs in the foreground.
    Inputs are rewritten without a permission decision, so the user's own rules
    still decide whether the call runs.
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
    if tool in ("Write", "Edit", "MultiEdit", "NotebookEdit"):
        path = str(tool_input.get("file_path") or tool_input.get("notebook_path") or "")
        root = str(state.get("root") or "") or _git_root(str(payload.get("cwd") or os.getcwd()))
        if not path or not _inside_adhoc(root, path):
            _log("refused", prompt_id=prompt_id, reviewer=name, tool=tool, reason="write_path")
            return _decision(permissionDecision="deny", permissionDecisionReason=WRITE_REASON)
    if tool == "Bash" and deadline:
        command = str(tool_input.get("command") or "")
        rewritten = adhoc_with_time_left(command, deadline - now)
        if rewritten != command:
            _log("rewritten", prompt_id=prompt_id, what="adhoc_timeout", reviewer=name)
            return _decision(updatedInput={**tool_input, "command": rewritten})
    return None


def _git_root(cwd: str) -> str:
    try:
        import _adhoc

        return _adhoc.git_root(cwd) or cwd
    except Exception:
        return cwd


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
    agents = (read_turn(session_id, prompt_id).get("agents") or {}).values()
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
