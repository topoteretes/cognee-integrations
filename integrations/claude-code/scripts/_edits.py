"""The edits of a turn, and whether each is trivial (SDK-2026a).

Every change Claude makes to a file with an edit tool is recorded with the turn it
belongs to, from the main conversation and from every subagent except Cognee's own
reviewers. Each gets a verdict (``_edit_verdict``): ``trivial`` when the file is not
code or no other file uses what changed, ``nontrivial`` when one does, ``unknown``
when that could not be told, as for code in a language enola does not read. Nothing
is stopped. The first small edit of a turn shows a line, the others are counted in
the turn's summary; the record (``_edit_record``) is what the review at the end of
the turn reads.

- ``save_file_before_edit`` runs before the tool: it keeps the file as it is.
- ``track_edit`` runs after it: it compares, classifies, records and gives the line.
- ``classify_from_diff`` settles, at the end of a turn, the edits that were unknown
  because the code index was behind.

An edit is classified only against the content the index holds, by hash
(``_enola.index_state``): the file as it was before the edit, or as it is after it.
Against any other content enola would place the changed lines in the wrong symbols.
When the index holds neither, two edits still get their verdict at once
(``_edit_verdict.explain_missing_side``): one that creates a file is trivial, and one
to a file the index leaves out is ``not_indexed``. When it holds other content of the
file and a build is under way, as right after the session's own edit to that file,
the hook waits for the build within its limit (``wait_for_index_to_hold_side``).

An edit that happened is always recorded: as ``unknown`` when anything about its
verdict fails. A missing record would read as "no edit", which says less. The area
runs with coding memory, in a folder the server in use has indexed from this disk
(``_edit_checkout``), unless ``COGNEE_CODING_EDITS=false``. Any failure only reaches
hook.log.
"""

from __future__ import annotations

import difflib
import hashlib
import json
import os
import time
from pathlib import Path
from typing import NamedTuple

import _edit_area
import _edit_record
from _edit_checkout import find_tracked_checkout, is_under, name_file_in_checkout
from _edit_verdict import ANSWER_START_CHARS, TRIVIAL, UNKNOWN, Verdict, read_changed_at
from _injection_ledger import atomic_json, session_dir
from _logfiles import append_event

_HOOK_LOG = Path.home() / ".cognee-plugin" / "claude-code" / "hook.log"
EDIT_TOOLS = ("Edit", "Write", "NotebookEdit", "MultiEdit")
#: Code that enola 0.5.4 finds symbols in: checked with one small file per extension.
#: (``_code_graph.CODE_EXTENSIONS`` is another list: what cognee's own loader takes.)
ENOLA_READ_EXTENSIONS = frozenset(
    """
    .c .cc .cpp .cs .cxx .dart .fs .go .h .hh .hpp .hxx .java .js .jsx .kt .mjs .php
    .proto .py .rb .rs .scala .svelte .swift .tf .ts .tsx .vb .vue
    """.split()
)
#: Code that enola 0.5.4 finds no symbol in. An edit to it is unknown, and not asked
#: about: calling it trivial would say that nothing uses it, which nobody checked.
ENOLA_UNREAD_EXTENSIONS = frozenset(
    """
    .bash .cjs .clj .cts .erl .ex .exs .groovy .hs .ipynb .jl .kts .lua .m .ml .mm
    .mts .pl .pyi .pyx .r .sh .sql .zig
    """.split()
)
#: The three kinds of file an edit can be to.
READ_CODE, UNREAD_CODE, NOT_CODE = "read_code", "unread_code", "not_code"
#: Agents whose writes are not edits of the turn: Cognee's reviewers test, they do not change.
_REVIEWER = "cognee-review-"
_ADHOC = ".cognee/adhoc/"
#: A file larger than this is not kept before an edit: its edit stays unknown.
_MAX_KEPT_BYTES = 1024 * 1024
_KEPT_SECONDS = 3600
#: The same for what is kept before a command, which holds the text of the code files
#: already changed: longer than a command may run (10 minutes), and not much more.
_KEPT_COMMAND_SECONDS = 15 * 60
#: Up to this many lines on a side, a change's lines are counted from a diff; past it,
#: without their order, so that the count of a large file cannot outlast the hook
#: (difflib took 8.5 s for 20,000 lines with every other one changed).
_MAX_LINES_DIFFED = 2000
#: How long ``classify_from_diff`` has for all its files, unless its caller says.
FROM_DIFF_SECONDS = 8.0
#: How long the hook of an edit tool waits for a build that is under way to bring the
#: index to a side of the edit. The server starts a build 1 s after it is asked for one.
INDEX_CATCH_UP_SECONDS = 1.5
#: What that wait leaves of the hook's limit for the questions about the edit.
_QUESTION_SECONDS = 0.5
_INDEX_POLL_SECONDS = 0.1
#: After a build that did not end within that wait, the builds of its checkout are not
#: waited for this long: a large repository would pay the wait at every such edit.
INDEX_SLOW_SECONDS = 60


class EditCall(NamedTuple):
    """One change as the record needs it: whose it is, and the file. ``tool`` is the
    edit tool, or ``Bash`` for a file a command changed."""

    session_id: str
    prompt_id: str
    agent_id: str
    tool: str
    path: str


class Classified(NamedTuple):
    """A change's verdict, the diff it was made from, and the session's late line if any."""

    verdict: Verdict
    diff: str = ""
    late_line: str = ""


#: How a change's ``lines`` were counted (SDK-2161): the change an edit tool made; a
#: file an edit tool or a command created, whose lines never make a change large; the
#: change a command made; a file a command put back as the last commit has it, which
#: counts 0 and takes the place of what the turn counted before; or a file a command
#: changed whose text from before it was not kept, so its change is not counted.
LINES_OF_EDIT, LINES_OF_NEW_FILE = "edit", "new_file"
LINES_OF_COMMAND, LINES_SINCE_COMMIT, LINES_NOT_COUNTED = "command", "last_commit", "not_counted"


class Change(NamedTuple):
    """One file's change, ready to record: hashes of its content before and after, and
    the lines it added and removed, counted as ``lines_from`` says."""

    call: EditCall
    classified: Classified
    before_hash: object
    after_hash: object
    lines: int = 0
    lines_from: str = LINES_OF_EDIT


def _log(event: str, **detail) -> None:
    append_event(_HOOK_LOG, "_edits", event, **detail)


def log_edit_failure(step: str, error: Exception) -> None:
    _log("failed", step=step, error=str(error)[:200])


def build_unknown(reason: str, diff: str = "") -> Classified:
    return Classified(Verdict(UNKNOWN, reason), diff)


def build_edit_call(payload: dict, path: str) -> EditCall:
    return EditCall(
        session_id=str(payload.get("session_id") or ""),
        prompt_id=str(payload.get("prompt_id") or ""),
        agent_id=str(payload.get("agent_id") or ""),
        tool=str(payload.get("tool_name") or ""),
        path=path,
    )


def is_counted_agent(payload: dict) -> bool:
    """False for Cognee's reviewers, whose writes are not edits of the turn."""
    return _REVIEWER not in str(payload.get("agent_type") or "")


def is_adhoc_path(path: str) -> bool:
    """Whether ``path`` is in a check-script folder, which is never an edit of the turn."""
    return _ADHOC in Path(path).as_posix() + "/"


def is_generated_path(path: str) -> bool:
    """Whether ``path`` is a file Python writes by itself when a script runs: its
    bytecode. A repository that does not ignore it would list one for every module
    a test run imported."""
    file = Path(path)
    return "__pycache__" in file.parts or file.suffix.lower() in (".pyc", ".pyo")


def name_kind_of_file(path: str) -> str:
    extension = Path(path).suffix.lower()
    if extension in ENOLA_READ_EXTENSIONS:
        return READ_CODE
    return UNREAD_CODE if extension in ENOLA_UNREAD_EXTENSIONS else NOT_CODE


def classify_without_enola(kind: str):
    """The verdict of a file enola is not asked about; None for code it reads."""
    if kind == UNREAD_CODE:
        return build_unknown("not_indexed")
    # Not code: anything else, such as a README or a configuration file.
    return Classified(Verdict(TRIVIAL, "not_code")) if kind == NOT_CODE else None


def hash_content(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def read_file_bytes(path: str):
    """The file's bytes, or None when there is no such file."""
    try:
        with open(path, "rb") as stream:
            return stream.read()
    except OSError:
        return None


def hash_file(path: str):
    """The hash of the file's content now, or None when there is no such file. The one
    way every record of a file is hashed: the review compares them with each other."""
    content = read_file_bytes(path)
    return None if content is None else hash_content(content)


# ---------------------------------------------------------------------------
# Before an edit tool runs: keep the file as it is
# ---------------------------------------------------------------------------


def build_kept_path(session_id: str, call_id: str) -> Path:
    """Where what a hook keeps before a tool call waits for the hook after it."""
    name = "".join(c for c in call_id if c.isalnum() or c in "_-") or "edit"
    return session_dir(session_id) / "edits-pending" / (name + ".json")


def delete_stale_kept_files(folder: Path) -> None:
    """Remove what a call that never ran left behind (a refused permission)."""
    try:
        for each in folder.iterdir():
            kept = _KEPT_COMMAND_SECONDS if each.name.startswith("bash-") else _KEPT_SECONDS
            if time.time() - each.stat().st_mtime > kept:
                each.unlink()
    except OSError:
        pass


def delete_kept_files(session_id: str) -> None:
    """At the end of a session: remove all its hooks kept before a call that never ended."""
    folder = build_kept_path(session_id, "edit").parent
    for each in folder.glob("*.json") if folder.is_dir() else ():
        try:
            each.unlink()
        except OSError:
            pass


def find_counted_edit_path(payload: dict) -> str:
    """The absolute path of the file an edit tool call names, or "" when it is not counted."""
    from _read_intent import resolve_path

    tool_input = payload.get("tool_input") if isinstance(payload.get("tool_input"), dict) else {}
    named = str(tool_input.get("file_path") or tool_input.get("notebook_path") or "")
    counted = str(payload.get("tool_name") or "") in EDIT_TOOLS and is_counted_agent(payload)
    if not named or not counted:
        return ""
    path = resolve_path(named, str(payload.get("cwd") or ""))
    return "" if is_adhoc_path(path) else path


def read_text_to_keep(path: str, content: bytes):
    """The file's text when it may be kept for a diff, else None: not for a path the
    plugin treats as sensitive, nor a large file, nor one that is not text."""
    from _capture_policy import _sensitive_path

    if len(content) > _MAX_KEPT_BYTES or _sensitive_path(path):
        return None
    try:
        return content.decode("utf-8")
    except UnicodeDecodeError:
        return None


def save_file_before_edit(payload: dict):
    """PreToolUse of an edit tool: keep the file's hash and text as they are now, and
    when it last changed.

    Returns what was kept, or None when the call is not one that is tracked.
    """
    try:
        path = find_counted_edit_path(payload)
        session_id = str(payload.get("session_id") or "")
        if not path or not session_id or not _edit_area.is_area_on():
            return None
        content = read_file_bytes(path)
        kept = {"path": path, "existed": content is not None, "before_hash": None, "before": None}
        if content is not None:
            kept["before_hash"] = hash_content(content)
            kept["before"] = read_text_to_keep(path, content)
            # Whether the last build saw the file: after the edit its times say nothing.
            kept["changed_at"] = read_changed_at(path)
        kept_path = build_kept_path(session_id, str(payload.get("tool_use_id") or ""))
        delete_stale_kept_files(kept_path.parent)
        atomic_json(kept_path, kept)
        return kept
    except Exception as exc:
        log_edit_failure("before", exc)
        return None


def save_verdict_made_before_edit(
    session_id: str, call_id: str, kept: dict, verdict: Verdict, after_text: str
) -> None:
    """Leave the verdict the hook before an edit made with the kept file.

    The kept file has three states: the file as it was (``save_file_before_edit``);
    the same with ``known``, the verdict and the hash the file will have if the edit
    does what its input says; and gone, once the hook after the edit took it. That
    hook uses ``known`` only when the file ended with that hash, so that enola is
    asked once per edit and never believed about another change.
    """
    known = {
        "verdict": verdict.verdict,
        "reason": verdict.reason,
        "users": list(verdict.users),
        "symbols": list(verdict.symbols),
        "answer_start": verdict.answer_start,
        "after_hash": hash_content(after_text.encode("utf-8")),
    }
    atomic_json(build_kept_path(session_id, call_id), {**kept, "known": known})


def delete_kept_file(session_id: str, call_id: str) -> None:
    """Remove what was kept for a call that will not run."""
    build_kept_path(session_id, call_id).unlink(missing_ok=True)


def _take_file_kept_before_edit(session_id: str, call_id: str, path: str):
    """What ``save_file_before_edit`` kept for this call, removed; None when nothing fits."""
    kept_path = build_kept_path(session_id, call_id)
    try:
        kept = json.loads(kept_path.read_text(encoding="utf-8"))
        kept_path.unlink()
    except (OSError, ValueError):
        return None
    return kept if isinstance(kept, dict) and kept.get("path") == path else None


# ---------------------------------------------------------------------------
# The verdict of an edit tool's change
# ---------------------------------------------------------------------------


def build_diff(rel_path: str, before: str, after: str) -> str:
    """The change as a unified diff, with the file named as enola names it."""
    old = "a/" + rel_path if before else "/dev/null"
    new = "b/" + rel_path if after else "/dev/null"
    lines = difflib.unified_diff(before.splitlines(True), after.splitlines(True), old, new)
    return "".join(line if line.endswith("\n") else line + "\n" for line in lines)


def _count_changed_lines(diff: str) -> int:
    changes = [line for line in diff.splitlines() if not line.startswith(("+++", "---"))]
    return sum(1 for line in changes if line.startswith(("+", "-")))


def count_lines_between(before: str, after: str) -> int:
    """The lines that turning ``before`` into ``after`` adds and removes: from their
    diff, or past ``_MAX_LINES_DIFFED`` lines on a side, as the lines each has that the
    other has not, so a line that only moved does not count."""
    old, new = before.splitlines(True), after.splitlines(True)
    if max(len(old), len(new)) <= _MAX_LINES_DIFFED:
        return _count_changed_lines(build_diff("file", before, after))
    from collections import Counter

    removed, added = Counter(old) - Counter(new), Counter(new) - Counter(old)
    return sum(removed.values()) + sum(added.values())


def count_lines_of_edit(path: str, classified: Classified, kept, after: bytes) -> int:
    """The lines an edit tool's change to a code file added and removed: from the diff
    made for enola, else from the text kept before the edit, as for code enola does not
    read. 0 when neither is there, and for a file that is not code."""
    if classified.diff:
        return _count_changed_lines(classified.diff)
    if name_kind_of_file(path) == NOT_CODE:
        return 0
    before = _read_text_before_edit(kept)
    if before is None:
        return 0
    try:
        return count_lines_between(before, after.decode("utf-8"))
    except UnicodeDecodeError:
        return 0


def _read_text_before_edit(kept) -> str | None:
    """The file's text before the edit; None when it was not kept, so there is no diff."""
    if kept is None:
        return None  # the hook before the tool kept nothing
    return kept["before"] if kept["existed"] else ""  # a new file: every line is added


def wait_for_index_to_hold_side(
    root: str, path: str, state: dict, before_hash, after_hash, deadline: float
) -> tuple:
    """``(state, side)`` once a build that is under way has ended, or the wait has.

    For an edit the index holds neither side of (``side`` is ""), although it holds
    other content of the file and a build runs or is asked for. That is the edit that
    follows the session's own edit to the file: the hook after that one asked for the
    build, which brings the file as this edit found it. ``state`` is what
    ``_enola.index_state`` said, and the result is what it says last, with the side of
    the edit that index holds, "" when it still holds neither.

    Not waited for: a file the index has no content of (new, or left out), an index
    that failed, and one nothing is building, since no wait would change those. The
    wait ends ``_QUESTION_SECONDS`` before ``deadline``, the hook's one limit, and
    after ``INDEX_CATCH_UP_SECONDS`` at most. Nothing is guessed: an index that did
    not catch up leaves the edit ``index_behind``, for the end of the turn to settle.
    """
    import _edit_verdict as verdicts
    import _enola
    import _server_wait

    def may_catch_up(state: dict) -> bool:
        held = (state.get("hashes") or {}).get(path)
        return bool(held and state.get("refreshing") and not state.get("last_error"))

    slow = "index-slow:" + root
    started = time.monotonic()
    wait_end = min(deadline - _QUESTION_SECONDS, started + INDEX_CATCH_UP_SECONDS)
    side, polls = "", 0
    if _server_wait.is_marker_recent(slow, INDEX_SLOW_SECONDS):
        return state, side
    while not side and may_catch_up(state) and time.monotonic() < wait_end:
        time.sleep(min(_INDEX_POLL_SECONDS, max(wait_end - time.monotonic(), 0.0)))
        left = max(wait_end - time.monotonic(), _server_wait.MIN_REQUEST_SECONDS)
        state = _enola.index_state(root, [path], left)
        side = verdicts.find_side_index_holds(state, path, before_hash, after_hash)
        polls += 1
    if not polls:
        return state, side
    if not side and may_catch_up(state):
        _server_wait.touch_marker(slow)
    _log(
        "index_waited",
        path=name_file_in_checkout(root, path),
        side=side,
        waited_ms=round((time.monotonic() - started) * 1000),
    )
    return state, side


def _classify_code_edit(call: EditCall, root: str, kept, after: bytes) -> Classified:
    """The verdict for an edit to code enola reads, asked under the hook's one limit."""
    import _edit_verdict as verdicts
    import _enola
    import _server_wait

    before = _read_text_before_edit(kept)
    if before is None:
        return build_unknown("not_kept" if kept is None else "no_diff")
    try:
        diff = build_diff(name_file_in_checkout(root, call.path), before, after.decode("utf-8"))
    except UnicodeDecodeError:
        return build_unknown("no_diff")
    after_hash = hash_content(after)
    known = kept.get("known")
    if known and known.get("after_hash") == after_hash:
        # The hook before the edit asked already, and the file ended as it predicted.
        users, symbols = tuple(known["users"]), tuple(known["symbols"])
        start = str(known.get("answer_start") or "")  # absent in a file kept before SDK-2155
        verdict = Verdict(known["verdict"], known["reason"], users, symbols, start)
        return Classified(verdict, diff)
    deadline = _server_wait.start_deadline()
    state = _enola.index_state(root, [call.path], _server_wait.seconds_left(deadline))
    side = verdicts.find_side_index_holds(state, call.path, kept["before_hash"], after_hash)
    if not side:
        state, side = wait_for_index_to_hold_side(
            root, call.path, state, kept["before_hash"], after_hash, deadline
        )
    if not side:
        created, changed_at = not kept["existed"], kept.get("changed_at")
        verdict = verdicts.explain_missing_side(state, call.path, created, changed_at)
        return Classified(verdict, diff)
    return classify_diff_on_side(call, root, state, diff, side, deadline)


def classify_diff_on_side(
    call: EditCall, root: str, state: dict, diff: str, side: str, deadline: float
) -> Classified:
    """The verdict of the change ``diff`` to the file of ``call``, asked on the ``side``
    of it that the index described by ``state`` holds, until ``deadline``."""
    import _edit_verdict as verdicts
    import _enola

    questions = _enola.EnolaCheckoutClient(
        root,
        session_id=call.session_id,
        prompt_id=call.prompt_id,
        agent_id=call.agent_id,
        instead="this edit was not checked",
        deadline=deadline,
        # Each answer says which content of the file its index holds (cognee #7314),
        # and only one from this side's content, which ``state`` named, is taken.
        content={call.path: state["hashes"][call.path]},
        # A build is under way, and it reads the file as it is now. enola answers from
        # the new index a moment before the server changes its hashes (cognee #7141):
        # asked about the old side then, it names other symbols and reports no error.
        # An answer that does not say its content, from a server before #7314, is
        # therefore not taken then.
        needs_hashes=side == "old" and bool(state.get("refreshing")),
    )
    rel_path = name_file_in_checkout(root, call.path)
    verdict = verdicts.classify_change(questions, rel_path, diff, side)
    if questions.index_behind or questions.answered_from_another_index(state.get("indexed_at")):
        # The side was chosen in one index, and an answer came from another: one with
        # other content of the file, or one built between the question about the
        # index and enola's answers.
        verdict = Verdict(UNKNOWN, verdicts.INDEX_BEHIND)
    return Classified(verdict, diff, questions.late_line)


def _classify_edit(call: EditCall, root: str, kept, after: bytes) -> Classified:
    """The verdict for one edit tool's change. Never raises: a failure is ``unknown``."""
    try:
        without_enola = classify_without_enola(name_kind_of_file(call.path))
        return without_enola or _classify_code_edit(call, root, kept, after)
    except Exception as exc:
        log_edit_failure("classify", exc)
        return build_unknown("failed")


# ---------------------------------------------------------------------------
# Recording changes, and the line of a small edit
# ---------------------------------------------------------------------------


def _describe_edit(change: Change) -> dict:
    """One change as the record keeps it: never its content."""
    verdict = change.classified.verdict
    return {
        "path": change.call.path,
        "tool": change.call.tool,
        "agent_id": change.call.agent_id,
        "lines": change.lines,
        "lines_from": change.lines_from,
        "before_hash": change.before_hash,
        "after_hash": change.after_hash,
        "verdict": verdict.verdict,
        "users": list(verdict.users),
        "reason": verdict.reason,
    }


def _mask_answer_start(text: str) -> str:
    """``text`` with secrets and ``<private>`` spans masked; "" when that cannot be done."""
    try:
        from _capture_policy import sanitize

        return str(sanitize(text))
    except Exception:
        return ""


def _log_verdict(verdict: Verdict, rel_path: str, tool: str, **detail) -> None:
    """One ``classified`` event: the verdict and its counts, never the edit's content.

    For ``enola_unparseable``, also ``answer_start``: the first line of enola's answer,
    masked, then cut to ``ANSWER_START_CHARS``. It shows what stood in the way, such as
    a new notice of enola's before its answer (SDK-2155).
    """
    if verdict.answer_start:
        masked = _mask_answer_start(verdict.answer_start)[:ANSWER_START_CHARS]
        if masked:
            detail["answer_start"] = masked
    _log(
        "classified",
        path=rel_path,
        tool=tool,
        verdict=verdict.verdict,
        reason=verdict.reason,
        users=len(verdict.users),
        symbols=len(verdict.symbols),
        **detail,
    )


def log_refused_edit(rel_path: str, call: EditCall, verdict: Verdict) -> None:
    """One ``refused`` event: an edit to code other files use was stopped once."""
    ids = {"agent_id": call.agent_id, "prompt_id": call.prompt_id}
    _log("refused", path=rel_path, tool=call.tool, users=len(verdict.users), **ids)


def _admit_small_edit_line(call: EditCall, rel_path: str, symbols) -> str:
    """The line of a small edit as the turn shows it now, or "" when it only counts it."""
    import _messages
    import _turn_lines
    from _read_answers import _get_unqualified_name

    names = [_get_unqualified_name(name) for name in symbols]
    what = " or ".join(names) if len(names) <= 2 else "its {} changed symbols".format(len(names))
    small = "small edit to " + os.path.basename(rel_path)
    line = _messages.line("{}: nothing outside it uses {}".format(small, what))
    return _turn_lines.admit_chat_line(
        call.session_id, call.prompt_id, "small_edit", line, agent_id=call.agent_id
    )


def record_changes(changes: list, root: str, started: float) -> str:
    """Record the changes of one hook with their verdicts and log them; the line to show, or "".

    All are of one session and turn, and are written at once. ``started`` is when the
    hook began (``time.monotonic``), for the log.
    """
    if not changes:
        return ""
    verdicts_ = [change.classified.verdict for change in changes]
    small = [bool(v.verdict == TRIVIAL and v.symbols) for v in verdicts_]
    first = changes[0].call
    edits = [_describe_edit(change) for change in changes]
    due = _edit_record.add_edits(first.session_id, first.prompt_id, edits, small)
    took_ms, lines = round((time.monotonic() - started) * 1000), []
    for change, line_is_due in zip(changes, due):
        call, verdict = change.call, change.classified.verdict
        rel_path = name_file_in_checkout(root, call.path)
        ids = {"agent_id": call.agent_id, "prompt_id": call.prompt_id}
        if name_kind_of_file(call.path) != NOT_CODE:
            ids.update(lines=change.lines, lines_from=change.lines_from)
        _log_verdict(verdict, rel_path, call.tool, took_ms=took_ms, **ids)
        line = _admit_small_edit_line(call, rel_path, verdict.symbols) if line_is_due else ""
        lines.append(line or change.classified.late_line)
    # The structure before and after these changes is compared once the index has them.
    import _edit_structure

    code = {
        change.call.path: change.after_hash
        for change in changes
        if change.after_hash and name_kind_of_file(change.call.path) == READ_CODE
    }
    _edit_structure.wait_for_index_of_changed_code(first.session_id, root, code)
    return next((line for line in lines if line), "")


def request_new_index(root: str) -> None:
    """Ask for an index that has the change just recorded. After the record, always:
    the request can take as long as the hook has left, and must not cost the record."""
    try:
        import _enola

        _enola.request_enola_refresh(root, after_change=True)
    except Exception as exc:
        log_edit_failure("refresh", exc)


def track_edit(payload: dict) -> str:
    """PostToolUse of an edit tool: record the change and its verdict; the line to show, or ""."""
    try:
        path = find_counted_edit_path(payload)
        call = build_edit_call(payload, path)
        if not (path and call.session_id and call.prompt_id and _edit_area.is_area_on()):
            return ""
        call_id = str(payload.get("tool_use_id") or "")
        kept = _take_file_kept_before_edit(call.session_id, call_id, path)
        after = read_file_bytes(path)
        before_hash = kept["before_hash"] if kept else None
        if after is None or before_hash == hash_content(after):
            return ""  # the file is gone, or nothing changed
        checkout = find_tracked_checkout(str(payload.get("cwd") or ""), call.session_id)
        if checkout is None or not is_under(checkout.scope, path):
            return ""
        started = time.monotonic()
        classified = _classify_edit(call, checkout.root, kept, after)
        lines = count_lines_of_edit(path, classified, kept, after)
        created = bool(kept) and not kept["existed"]
        lines_from = LINES_OF_NEW_FILE if created else LINES_OF_EDIT
        change = Change(call, classified, before_hash, hash_content(after), lines, lines_from)
        line = record_changes([change], checkout.root, started)
        if name_kind_of_file(path) == READ_CODE:
            request_new_index(checkout.root)
        return line
    except Exception as exc:
        log_edit_failure("after", exc)
        return ""


# ---------------------------------------------------------------------------
# At the end of a turn: the edits the index was behind for
# ---------------------------------------------------------------------------


def _build_diff_from_git(root: str, rel_path: str, seconds: float) -> str:
    """Everything that differs in the file from the last commit, as a unified diff."""
    import _index_age

    diff = _index_age.run_git_or_raise(root, seconds, "diff", "HEAD", "--", rel_path)
    if diff.strip():
        return diff
    content = read_file_bytes(os.path.join(root, rel_path))  # a file git does not track yet
    return build_diff(rel_path, "", content.decode("utf-8")) if content else ""


def classify_file_against_git_diff(call: EditCall, root: str, deadline: float | None = None):
    """The verdict for a file from all that differs in it since the last commit.

    Asked on the new side, so only of an index that holds the file as it is now, and
    until ``deadline`` (by default the limit of one hook).
    """
    import _edit_verdict as verdicts
    import _enola
    import _server_wait

    deadline = _server_wait.start_deadline() if deadline is None else deadline
    rel_path = name_file_in_checkout(root, call.path)
    try:
        diff = _build_diff_from_git(root, rel_path, _server_wait.seconds_left(deadline))
    except (OSError, UnicodeDecodeError):
        diff = ""
    if not diff:
        return Verdict(UNKNOWN, "no_diff")
    questions = _enola.EnolaCheckoutClient(
        root,
        session_id=call.session_id,
        prompt_id=call.prompt_id,
        agent_id=call.agent_id,
        instead="this edit was not checked",
        deadline=deadline,
    )
    return verdicts.classify_change(questions, rel_path, diff, "new")


def _find_files_index_holds(root: str, files: list, seconds: float) -> tuple:
    """``(held, left_out)``: those of ``files`` the index holds as they are on disk
    now, and those it leaves out (``_edit_verdict.is_left_out_of_index``)."""
    import _edit_verdict as verdicts
    import _enola

    state, held, left_out = _enola.index_state(root, files, seconds), [], []
    for path in files:
        content = read_file_bytes(path)
        on_disk = None if content is None else hash_content(content)
        if verdicts.find_side_index_holds(state, path, None, on_disk) == "new":
            held.append(path)
        elif verdicts.is_left_out_of_index(state, path, verdicts.read_changed_at(path)):
            left_out.append(path)
    return held, left_out


def classify_from_diff(
    session_id: str,
    prompt_id: str,
    checkout: str,
    paths,
    seconds: float | None = None,
    left_out=(),
) -> None:
    """Give the turn's unknown edits of ``paths`` a verdict, from each file's whole diff.

    For the review, at the end of the turn. ``paths`` are absolute, or relative to
    ``checkout``. Only a file the index holds as it is now is asked about. A file the
    index leaves out gets ``not_indexed``, and the others stay unknown. ``left_out``
    names files the caller already knows the index leaves out: while a new build runs,
    the index cannot say so. A symbol such an edit deleted is not seen: the index no
    longer has it.

    All the files together have ``seconds`` (``FROM_DIFF_SECONDS`` by default), and
    each at most the limit of one hook. The caller runs inside a hook with a limit of
    its own: files there was no time for stay unknown, and are logged as ``stopped``.
    """
    import _edit_verdict as verdicts
    import _enola
    import _server_wait

    def absolute(each) -> list:
        named = [p if os.path.isabs(p) else os.path.join(checkout, p) for p in map(str, each)]
        return list(dict.fromkeys(os.path.normpath(path) for path in named))

    try:
        files, known_left_out = absolute(paths), absolute(left_out)
        end = time.monotonic() + (FROM_DIFF_SECONDS if seconds is None else max(seconds, 0.0))
        root = _enola.find_checkout(checkout)
        left = _server_wait.seconds_left(end)
        asked = [path for path in files if path not in known_left_out]
        held, found_left_out = (
            _find_files_index_holds(root, asked, left) if root and asked and left > 0 else ([], [])
        )
        found = {}
        for path in dict.fromkeys([*known_left_out, *found_left_out]):
            # No build will hold it: nothing waits for it, and it is not "behind".
            verdict = Verdict(UNKNOWN, verdicts.NOT_INDEXED)
            named = name_file_in_checkout(root or checkout, path)
            _log_verdict(verdict, named, "diff", prompt_id=prompt_id)
            found[path] = {"verdict": verdict.verdict, "reason": verdict.reason, "users": []}
        for path in held:
            if _server_wait.seconds_left(end) <= 0:
                break
            call = EditCall(session_id, prompt_id, "", "diff", path)
            deadline = min(_server_wait.start_deadline(), end)
            verdict = classify_file_against_git_diff(call, root, deadline)
            _log_verdict(verdict, name_file_in_checkout(root, path), "diff", prompt_id=prompt_id)
            found[path] = {
                "verdict": verdict.verdict,
                "reason": verdict.reason,
                "users": list(verdict.users),
            }
        if len(found) < len(files):
            _log(
                "stopped", prompt_id=prompt_id, classified=len(found), left=len(files) - len(found)
            )
        _edit_record.update_unknown_edits(session_id, prompt_id, found)
    except Exception as exc:
        log_edit_failure("from_diff", exc)
