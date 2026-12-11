"""What happens to one read before it runs (SDK-2025).

``decide_read`` takes the payload of a PreToolUse hook and returns what the hook does
about the call, or None when the call goes through untouched:

- a ``Refusal`` for a read of content this context has already read and that has not
  changed since: a whole file of ``MIN_REPEAT_BYTES`` or more, or a range of lines
  inside the lines already read;
- a ``Refusal`` that carries the code index's answer in place of the call
  (``_read_answers``): where a name is defined and used, for a search of the whole
  checkout for it; the repository's overview, for a listing of every file; a file's
  map, for a first full read of ``LARGE_FILE_BYTES`` or more. Only with the answer in
  hand, and only from an index newer than the files it speaks of: when enola cannot
  say, or its index may describe older code, the call goes through;
- an ``Addition`` for any other text search, ``git log`` or ``git blame``: the call
  goes through, and Claude also gets what memory holds about that text or file, with
  one line for the user.

The server has ``_server_wait``'s 2 s for everything one call asks it; a late answer
adds nothing.

Each happens once per context: the same read sent again goes through, and so does
every later one while the file stays as it is (``_claim_refusal``); memory about a
text is added the first time it is searched. The record of what a context has read
and been given is ``_context_record``, kept apart for the main conversation and each
subagent. ``COGNEE_CODING_READS=false`` turns the area off. Any failure lets the call
through and only reaches hook.log.
"""

from __future__ import annotations

import hashlib
import os
import shlex
import time
from pathlib import Path
from typing import NamedTuple

from _read_intent import FileRead, History, Layout, Search, classify_read_intent

#: A repeated read of a whole file is refused from this size on.
MIN_REPEAT_BYTES = 4 * 1024
#: A first full read of a file is answered with its map from this size on.
LARGE_FILE_BYTES = 32 * 1024
#: A shorter search text says too little to recall anything by.
MIN_MEMORY_QUERY = 3
#: How much memory one search or history lookup adds: hits, and characters of each.
MEMORY_HITS = 3
MEMORY_HIT_CHARS = 400

_HOOK_LOG = Path.home() / ".cognee-plugin" / "claude-code" / "hook.log"


class Refusal(NamedTuple):
    """``reason`` is the text for Claude; ``line`` the one for the user, ``""`` if not shown."""

    reason: str
    line: str = ""


class Addition(NamedTuple):
    """The call goes through: ``context`` is added for Claude, ``line`` shown to the user."""

    context: str = ""
    line: str = ""


def _log(event: str, **detail) -> None:
    from _logfiles import append_event

    append_event(_HOOK_LOG, "_read_gate", event, **detail)


def _claim_refusal(session_id: str, context: str, key: str) -> bool:
    """True the first time ``key`` is refused in ``context``, and never again.

    This is the one place that says how often a refusal happens.
    """
    import _context_record as record

    return record.record_handled_target(session_id, context, key)


def _lines_read_before(intent: FileRead, stamp: dict, stored: dict, ranges: list) -> str:
    """Which lines the call repeats (``"the whole file"``, ``"lines 10 to 20"``), or ``""``."""
    if any(stored.get(key) != stamp[key] for key in ("size", "mtime_ns")):
        return ""  # never read, or changed since
    if intent.whole:
        whole = stored.get("whole") and stamp["size"] >= MIN_REPEAT_BYTES
        return "the whole file" if whole else ""
    if 0 < intent.first <= intent.last:
        inside = any(start <= intent.first and intent.last <= end for start, end in ranges)
        return "lines {} to {}".format(intent.first, intent.last) if inside else ""
    return ""


def _decide_repeated_read(intent: FileRead, payload: dict, session_id: str):
    """Rule 1: refuse once a read of unchanged content this context already read."""
    import _context_record as record
    import _messages
    import _turn_lines

    agent_id = str(payload.get("agent_id") or "")
    context = record.context_name(agent_id)
    stamp = record.read_file_stamp(intent.path)
    if stamp is None:
        return None
    stored = record.stamps(session_id, context).get(intent.path) or {}
    ranges = record.reads(session_id, context).get(intent.path) or []
    repeated = _lines_read_before(intent, stamp, stored, ranges)
    if not repeated:
        return None
    tool = str(payload.get("tool_name") or "")
    key = "repeat:{}:{}:{}".format(intent.path, stamp["size"], stamp["mtime_ns"])
    if not _claim_refusal(session_id, context, key):
        _log("passed", reason="handled_before", tool=tool, target=intent.path)
        return None
    _log("refused", rule="repeat", tool=tool, target=intent.path, lines=repeated)
    line = _messages.line(
        "skipped a repeated read of " + os.path.basename(intent.path),
        reason="unchanged since you read it",
    )
    shown = _turn_lines.admit_chat_line(
        session_id, str(payload.get("prompt_id") or ""), "read_skipped", line, agent_id=agent_id
    )
    reason = (
        "You already read `{}` ({}) in this context and it has not changed since. "
        "If that text is no longer in your context, repeat this read and it goes through."
    ).format(intent.path, repeated)
    return Refusal(reason, shown)


def _memory_query(intent, cwd: str) -> str:
    """What to ask memory about: the search text, or the file's path under ``cwd``."""
    if isinstance(intent, Search):
        return intent.pattern.strip()
    if not intent.path:
        return ""
    try:
        return Path(os.path.relpath(intent.path, cwd or os.getcwd())).as_posix()
    except ValueError:  # another drive on Windows
        return Path(intent.path).name


def _format_memory(query: str, results, session: str = "") -> str:
    """The passages a recall found about ``query``, under one header; ``""`` when none.

    Since cognee 1.6.0 a recall item is the whole prompt the server's own LLM would
    get: the question template around the retrieved context. Only the passages of
    that context are memory about the query (``_coding_memory.recalled_passages``, as
    the lessons read them). A passage of this session's own transcript is left out:
    Claude has it in its context already.
    """
    import _messages
    from _coding_memory import recalled_passages
    from _recall_text import passage_session_id

    hits = []
    for passage in recalled_passages(results, query):
        if session and passage_session_id(passage) == session:
            continue
        hits.append("- " + " ".join(passage.split())[:MEMORY_HIT_CHARS])
        if len(hits) == MEMORY_HITS:
            break
    if not hits:
        return ""
    return "\n".join([_messages.header("memory about " + _messages.shorten_quote(query)), *hits])


def _ask_memory(query: str, payload: dict, session_id: str, deadline: float):
    """``(_server_wait's answer to a recall of query, this session's Cognee id)``, or None.

    None when memory is not asked: the server is known to be down, or no dataset.
    """
    import _server_wait

    common = _server_wait.load_plugin_common()
    tool = str(payload.get("tool_name") or "")
    state = str(common.read_connection_state().get("state") or "")
    if state in common.DEFINITIVE_FAILURE_STATES:
        _log("passed", reason="server_down", tool=tool)
        return None
    session_key, _source = common.resolve_session_key_from_payload(payload)
    if session_key:
        common.set_session_key(session_key)
    resolved = common.load_resolved(session_key, identity=False)
    dataset = str(resolved.get("dataset") or "")
    if not dataset:
        _log("passed", reason="no_dataset", tool=tool)
        return None

    def request():
        # Without the session id: with it the server puts the session's last ten
        # questions and answers in front of what it found (see session-context-lookup).
        return common.recall_via_http(
            query,
            session_id="",
            top_k=MEMORY_HITS,
            scope=["graph"],
            search_type="HYBRID_COMPLETION",
            dataset=dataset,
            dataset_ids=list(resolved.get("dataset_ids") or []),
            timeout=max(_seconds_left(deadline), 0.05),
        )

    answer = _server_wait.read_within_limit(
        request,
        session_id=session_id,
        prompt_id=str(payload.get("prompt_id") or ""),
        agent_id=str(payload.get("agent_id") or ""),
        waited_for="Cognee memory",
        instead="this search went through unchanged",
        seconds=_seconds_left(deadline),
        limit_named=_server_wait.wait_seconds(),
    )
    return answer, str(resolved.get("session_id") or "")


def _admit_memory_line(query: str, hits: int, payload: dict, session_id: str) -> str:
    """The user's line for memory added to a search, or ``""`` when the turn does not show it."""
    import _messages
    import _turn_lines

    notes = "1 note" if hits == 1 else "{} notes".format(hits)
    line = _messages.line(
        "added {} from memory about {}".format(notes, _messages.shorten_quote(query))
    )
    return _turn_lines.admit_chat_line(
        session_id,
        str(payload.get("prompt_id") or ""),
        "memory_added",
        line,
        agent_id=str(payload.get("agent_id") or ""),
    )


def _decide_memory(intent, payload: dict, session_id: str, deadline: float):
    """Rule 5: what memory holds about a search text or a file, the first time it is asked."""
    query = _memory_query(intent, str(payload.get("cwd") or ""))
    if len(query) < MIN_MEMORY_QUERY:
        return None
    import _context_record as record

    context = record.context_name(str(payload.get("agent_id") or ""))
    key = "memory:" + hashlib.sha256(query.encode("utf-8")).hexdigest()[:16]
    if record.was_target_handled(session_id, context, key):
        return None
    asked = _ask_memory(query, payload, session_id, deadline)
    if asked is None:
        return None
    answer, cognee_session = asked
    tool = str(payload.get("tool_name") or "")
    if answer.late:
        _log("passed", reason="late", tool=tool)
        return Addition(line=answer.line) if answer.line else None
    if not record.record_handled_target(session_id, context, key):
        return None  # another hook of this context got the same answer a moment ago
    added = _format_memory(query, answer.value, cognee_session)
    hits = added.count("\n- ") if added else 0
    _log("passed", reason="memory", tool=tool, memory_hits=hits)
    if not added:
        return None
    return Addition(context=added, line=_admit_memory_line(query, hits, payload, session_id))


# ---------------------------------------------------------------------------
# Answers from the code index, in place of the call (rules 2, 3 and 4)
# ---------------------------------------------------------------------------


def _seconds_left(deadline: float) -> float:
    return max(deadline - time.monotonic(), 0.0)


def _run_git(folder: str, deadline: float, *args: str) -> str:
    """git's output for ``args`` in ``folder``, within what is left of the hook's limit.

    Raises OSError when git fails or does not answer in that time: the caller then
    takes the cautious side.
    """
    import subprocess

    try:
        done = subprocess.run(
            ["git", "-C", folder, *args],
            capture_output=True,
            text=True,
            timeout=max(_seconds_left(deadline), 0.05),
        )
    except subprocess.SubprocessError as exc:
        raise OSError(str(exc)[:200]) from exc
    if done.returncode:
        raise OSError(done.stderr.strip()[:200])
    return done.stdout


def _find_checkout(cwd: str, deadline: float) -> str:
    """The checkout that contains ``cwd``, in the one form paths have here.

    The folder itself outside git, or when git does not answer in time.
    """
    from _read_intent import resolve_path

    folder = cwd or os.getcwd()
    try:
        root = _run_git(folder, deadline, "rev-parse", "--show-toplevel").strip()
    except OSError:
        root = ""
    return resolve_path(root or folder, folder)


def _name_command(payload: dict, programs: tuple, default: str) -> str:
    """How the user's line names the call: the program of a Bash command, or ``default``."""
    command = str((payload.get("tool_input") or {}).get("command") or "")
    try:
        words = shlex.split(command)
    except ValueError:
        words = command.split()
    named = [word for word in words if word in programs]
    if not named:
        return default
    return "ls -R" if named[0] == "ls" else named[0]


def _list_changed_files(checkout: str, deadline: float) -> list:
    """What may differ from an index of ``checkout``: files git sees as changed, deleted
    or new, and git's own log of the checkout's moves (a commit, a branch switch, a pull)."""
    listed = _run_git(
        checkout, deadline, "ls-files", "--modified", "--others", "--exclude-standard", "-z"
    ).split("\0")
    moves = _run_git(checkout, deadline, "rev-parse", "--git-path", "logs/HEAD").strip()
    return [os.path.join(checkout, name) for name in (*listed, moves) if name]


def _read_change_time(path: str) -> int:
    """When ``path`` last changed, to the second. For a file that is gone, when its
    folder last changed: deleting a file changes the folder it was in."""
    while not os.path.lexists(path):
        parent = os.path.dirname(path)
        if parent == path:
            break
        path = parent
    return int(os.stat(path).st_mtime)


def _has_changed_since(checkout: str, indexed_at: float, path: str, deadline: float) -> bool:
    """Whether ``path``, or without it anything in ``checkout``, is newer than the index.

    True also when that cannot be told (no index time, no git, git too slow): an
    answer that may describe older code is not given in place of the call.
    """
    if not indexed_at:
        return True
    try:
        paths = [path] if path else _list_changed_files(checkout, deadline)
        # enola dates its index to the second: a change in that second counts as later.
        return any(_read_change_time(each) >= int(indexed_at) for each in paths)
    except (OSError, ValueError):
        return True


def _refuse_with_index_answer(payload: dict, session_id: str, checkout: str, rule: dict, build):
    """Refuse once with what ``build(ask)`` gets from the code index, or let the call through.

    ``rule`` names the refusal: its ``key`` in the context's record, its ``name`` in the
    log, the ``kind`` of its line and what happened ``instead`` when enola is late.
    ``rule["file"]`` is the one file the answer is about, when there is one.
    Returns a ``Refusal``; an ``Addition`` with the late line when enola did not
    answer in time; None when the index has nothing to put in place of the call.

    The index answers only for the code it was built from. enola answers from its
    earlier index while it builds a new one, and that index can date from an earlier
    session, so its age is asked for first, and compared with the files on disk.
    """
    import _context_record as record
    import _enola
    import _turn_lines

    agent_id = str(payload.get("agent_id") or "")
    prompt_id = str(payload.get("prompt_id") or "")
    context = record.context_name(agent_id)
    late_lines, unanswered = [], []

    def ask(tool: str, arguments: dict):
        answer = _enola.ask_enola(
            checkout,
            tool,
            arguments,
            session_id=session_id,
            prompt_id=prompt_id,
            agent_id=agent_id,
            instead=rule["instead"],
            seconds=_seconds_left(rule["deadline"]),
        )
        if answer.line:
            late_lines.append(answer.line)
        if not answer.available:
            unanswered.append(tool)
        return answer

    tool = str(payload.get("tool_name") or "")
    receipt = ask("snapshot_receipt", {})
    if not receipt.available or receipt.is_error:
        return Addition(line=late_lines[0]) if late_lines else None
    indexed_at = _enola.parse_snapshot_time(receipt.text)
    if _has_changed_since(checkout, indexed_at, rule.get("file", ""), rule["deadline"]):
        # Ask for a new index, so that a later call can be answered from it.
        _enola.request_enola_refresh(checkout)
        _log("passed", reason="stale_index", tool=tool, target=rule["target"])
        return None
    found = build(ask)
    if found is None:
        if not unanswered:
            # enola answered, and has nothing to put in place of this call (a name it
            # does not know, or knows in several places): it is not asked again here.
            record.record_handled_target(session_id, context, rule["key"])
        return Addition(line=late_lines[0]) if late_lines else None
    if not _claim_refusal(session_id, context, rule["key"]):
        return None
    _log("refused", rule=rule["name"], tool=tool, target=rule["target"])
    shown = _turn_lines.admit_chat_line(
        session_id, prompt_id, rule["kind"], found.line, agent_id=agent_id
    )
    return Refusal(found.text, shown)


def _was_handled(payload: dict, session_id: str, key: str) -> bool:
    import _context_record as record

    context = record.context_name(str(payload.get("agent_id") or ""))
    return record.was_target_handled(session_id, context, key)


def _decide_large_file(intent: FileRead, payload: dict, session_id: str, deadline: float):
    """Rule 2: the first full read of a large file gets the file's map in its place."""
    import _context_record as record
    import _read_answers

    stamp = record.read_file_stamp(intent.path) if intent.whole else None
    key = "map:" + intent.path
    if stamp is None or stamp["size"] < LARGE_FILE_BYTES or _was_handled(payload, session_id, key):
        return None
    checkout = _find_checkout(str(payload.get("cwd") or ""), deadline)
    rel_path = Path(os.path.relpath(intent.path, checkout)).as_posix()
    if rel_path.startswith(".."):
        return None  # outside the checkout: not in its index
    rule = {
        "key": key,
        "name": "map",
        "kind": "map_sent",
        "target": intent.path,
        "file": intent.path,
        "instead": "this read went through unchanged",
        "deadline": deadline,
    }
    size = stamp["size"]
    return _refuse_with_index_answer(
        payload,
        session_id,
        checkout,
        rule,
        lambda ask: _read_answers.answer_large_file(ask, rel_path, size),
    )


def _decide_name_search(intent: Search, payload: dict, session_id: str, deadline: float):
    """Rule 3: a search of the whole checkout for a name enola knows in one place."""
    import _read_answers

    checkout = _find_checkout(str(payload.get("cwd") or ""), deadline)
    if intent.path != checkout:
        return None
    name = intent.literal_name
    program = _name_command(payload, ("grep", "egrep", "fgrep", "rg"), "grep")
    rule = {
        "key": "search:" + name,
        "name": "search",
        "kind": "search_answered",
        "target": name,
        "instead": "this search went through unchanged",
        "deadline": deadline,
    }
    return _refuse_with_index_answer(
        payload,
        session_id,
        checkout,
        rule,
        lambda ask: _read_answers.answer_name_search(ask, name, program, checkout),
    )


def _decide_layout(intent: Layout, payload: dict, session_id: str, deadline: float):
    """Rule 4: the first listing of the whole checkout in a context gets its overview."""
    import _read_answers

    if _was_handled(payload, session_id, "layout"):
        return None
    checkout = _find_checkout(str(payload.get("cwd") or ""), deadline)
    if intent.path != checkout:
        return None
    command = _name_command(payload, ("ls", "find", "tree"), "the full listing")
    rule = {
        "key": "layout",
        "name": "layout",
        "kind": "map_sent",
        "target": checkout,
        "instead": "this listing went through unchanged",
        "deadline": deadline,
    }
    return _refuse_with_index_answer(
        payload,
        session_id,
        checkout,
        rule,
        lambda ask: _read_answers.answer_layout(ask, checkout, command),
    )


def _decide_search(intent: Search, payload: dict, session_id: str, deadline: float):
    """A search: the code index's answer for a name it knows, else what memory holds."""
    if intent.literal_name and intent.whole_tree:
        if _was_handled(payload, session_id, "search:" + intent.literal_name):
            return None  # the index was asked about this name before: the search goes through
        answered = _decide_name_search(intent, payload, session_id, deadline)
        if answered is not None:
            return answered
    return _decide_memory(intent, payload, session_id, deadline)


def decide_read(payload: dict):
    """What the hook does about this tool call (see the module docstring), or None."""
    try:
        session_id = str(payload.get("session_id") or "")
        intent = classify_read_intent(
            str(payload.get("tool_name") or ""),
            payload.get("tool_input"),
            str(payload.get("cwd") or ""),
        )
        if intent is None or not session_id:
            return None
        from config import coding_area_enabled

        if not coding_area_enabled("reads"):
            return None
        import _server_wait

        deadline = time.monotonic() + _server_wait.wait_seconds()
        if isinstance(intent, FileRead):
            repeated = _decide_repeated_read(intent, payload, session_id)
            return repeated or _decide_large_file(intent, payload, session_id, deadline)
        if isinstance(intent, Search):
            return _decide_search(intent, payload, session_id, deadline)
        if isinstance(intent, Layout):
            return _decide_layout(intent, payload, session_id, deadline)
        if isinstance(intent, History):
            return _decide_memory(intent, payload, session_id, deadline)
        return None
    except Exception as exc:
        _log("failed", error=str(exc)[:200])
        return None


def build_hook_output(decision) -> dict:
    """The PreToolUse output for a ``Refusal`` or an ``Addition``."""
    if isinstance(decision, Refusal):
        specific = {
            "permissionDecision": "deny",
            "permissionDecisionReason": decision.reason,
        }
    else:
        specific = {"additionalContext": decision.context} if decision.context else {}
    output = {}
    if specific:
        output["hookSpecificOutput"] = {"hookEventName": "PreToolUse", **specific}
    if decision.line:
        # Claude Code shows only a top-level systemMessage.
        output["systemMessage"] = decision.line
    return output
