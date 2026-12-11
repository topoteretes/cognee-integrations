"""The edits of a turn, and whether each is trivial (SDK-2026a).

Every change Claude makes to a file with an edit tool is recorded with the turn it
belongs to, from the main conversation and from every subagent except Cognee's own
reviewers. Each gets a verdict (``_edit_verdict``): ``trivial`` when the file is not
code or no other file uses what changed, ``nontrivial`` when one does, ``unknown``
when that could not be told, as for code in a language enola does not read. Nothing
is stopped. A trivial edit to code shows one line per file per turn; the record is
what the review at the end of the turn reads (SDK-2028).

- ``save_file_before_edit`` runs before the tool: it keeps the file as it is.
- ``track_edit`` runs after it: it compares, records, classifies and gives the line.
- ``classify_from_diff`` settles, at the end of a turn, the edits that were unknown
  because the code index was behind.

An edit is classified only against the content the index holds, by hash
(``_enola.index_state``): the file as it was before the edit, or as it is after it.
Against any other content enola would place the changed lines in the wrong symbols.

The record is ``sessions/<id>/edits.json``, by ``prompt_id``, under a lock. The area
runs with coding memory, in a checkout the server in use has indexed from this disk,
unless ``COGNEE_CODING_EDITS=false``. Any failure only reaches hook.log.
"""

from __future__ import annotations

import difflib
import hashlib
import json
import os
import time
from pathlib import Path
from typing import NamedTuple

from _file_lock import file_lock
from _injection_ledger import atomic_json, session_dir
from _logfiles import append_event

_HOOK_LOG = Path.home() / ".cognee-plugin" / "claude-code" / "hook.log"
EDIT_TOOLS = ("Edit", "Write", "NotebookEdit", "MultiEdit")
#: The reason of an edit the index had neither side of; the review waits for these.
INDEX_BEHIND = "index_behind"
#: Code that enola 0.5.4 finds symbols in: checked with one small file per extension.
CODE_EXTENSIONS = frozenset(
    """
    .c .cc .cpp .cs .cxx .dart .fs .go .h .hh .hpp .hxx .java .js .jsx .kt .mjs .php
    .proto .py .rb .rs .scala .svelte .swift .tf .ts .tsx .vb .vue
    """.split()
)
#: Code that enola 0.5.4 finds no symbol in. An edit to it is unknown, and not asked
#: about: calling it trivial would say that nothing uses it, which nobody checked.
UNREAD_CODE_EXTENSIONS = frozenset(
    """
    .bash .cjs .clj .cts .erl .ex .exs .groovy .hs .ipynb .jl .kts .lua .m .ml .mm
    .mts .pl .pyi .pyx .r .sh .sql .zig
    """.split()
)
#: Agents whose writes are not edits of the turn: Cognee's reviewers test, they do not change.
REVIEWER = "cognee-review-"
_ADHOC = ".cognee/adhoc/"
#: A file larger than this is not kept before an edit: its edit stays unknown.
_MAX_KEPT_BYTES = 1024 * 1024
_TURNS_KEPT = 8
_PENDING_SECONDS = 3600
#: An edit the hook before the tool kept nothing of (it failed, or the note was too old).
#: The edit is recorded all the same, as unknown: no record would read as "no edit".
NOT_KEPT = {"existed": True, "before_hash": None, "before": None, "not_kept": True}
#: How long ``classify_from_diff`` has for all its files, unless its caller says.
FROM_DIFF_SECONDS = 8.0
_CHECKOUT_SECONDS = 300


class Classified(NamedTuple):
    """An edit's verdict, the diff it was made from, and the session's late line if any."""

    verdict: object
    diff: str = ""
    late_line: str = ""


def _log(event: str, **detail) -> None:
    append_event(_HOOK_LOG, "_edits", event, **detail)


def log_failure(step: str, error: Exception) -> None:
    _log("failed", step=step, error=str(error)[:200])


def _log_verdict(verdict, rel_path: str, tool: str, **detail) -> None:
    """One ``classified`` event: the verdict and its counts, never the edit's content."""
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


def is_area_on() -> bool:
    import _edit_area

    return _edit_area.is_area_on()


def _look_up_indexed_checkout(cwd: str) -> str:
    import _server_wait
    from _code_graph import find_indexed_repo

    common = _server_wait.load_plugin_common_without_reexec()
    state = find_indexed_repo(cwd, service_url=common._local_api_url())
    if state.get("spec_kind") != "path":
        return ""  # a graph a remote server built from its own clone says nothing of this disk
    return str(state.get("repo_root") or "")


def find_indexed_checkout(cwd: str, session_id: str = "") -> str:
    """The checkout that holds ``cwd`` when the server in use indexed it from this disk, else "".

    Looking it up loads the plugin's largest modules, which is too much before every
    Bash command. With a ``session_id`` the answer for a folder is remembered in the
    session for ``_CHECKOUT_SECONDS``: a checkout indexed during a session is seen
    that much later.
    """
    if not session_id:
        return _look_up_indexed_checkout(cwd)
    path = session_dir(session_id) / "edits-checkout.json"
    try:
        known = json.loads(path.read_text(encoding="utf-8"))
        found, at = known[cwd]
        if isinstance(found, str) and time.time() - float(at) < _CHECKOUT_SECONDS:
            return found
    except (OSError, ValueError, KeyError, TypeError):
        known = {}
    found = _look_up_indexed_checkout(cwd)
    atomic_json(path, {**(known if isinstance(known, dict) else {}), cwd: [found, time.time()]})
    return found


# ---------------------------------------------------------------------------
# The record of a turn's edits
# ---------------------------------------------------------------------------


def _find_record_path(session_id: str) -> Path:
    return session_dir(session_id) / "edits.json"


def _load_record(path: Path) -> dict:
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        record = None
    if not isinstance(record, dict) or not isinstance(record.get("turns"), dict):
        return {"order": [], "turns": {}}
    return record


def _change_record(session_id: str, change):
    """Run ``change(record)`` on the session's record under its lock, and save."""
    path = _find_record_path(session_id)
    with file_lock(path.with_name(path.name + ".lock"), timeout=0.5) as acquired:
        if not acquired:
            raise OSError("edits record is busy")
        record = _load_record(path)
        result = change(record)
        atomic_json(path, record)
    return result


def _find_or_start_turn(record: dict, prompt_id: str) -> dict:
    turn = record["turns"].get(prompt_id)
    if turn is None:
        turn = {"edits": [], "changed_files": [], "lined": []}
        record["turns"][prompt_id] = turn
        order = [each for each in record.get("order") or [] if each in record["turns"]]
        order.append(prompt_id)
        for old in order[:-_TURNS_KEPT]:
            record["turns"].pop(old, None)
        record["order"] = order[-_TURNS_KEPT:]
    return turn


def read_turn_edits(session_id: str, prompt_id: str) -> dict:
    """``{edits: [...], changed_files: [...]}`` of the turn, or {}."""
    try:
        turn = _load_record(_find_record_path(session_id))["turns"].get(prompt_id)
    except (OSError, ValueError):
        return {}
    return turn if isinstance(turn, dict) else {}


def list_session_files(session_id: str) -> list:
    """The files the session's recent turns changed, as absolute paths."""
    try:
        turns = _load_record(_find_record_path(session_id))["turns"].values()
    except (OSError, ValueError):
        return []
    files = [path for turn in turns for path in turn.get("changed_files") or []]
    return list(dict.fromkeys(str(path) for path in files))


def list_recorded_contents(session_id: str) -> set:
    """``(path, hash of its content after the edit)`` of every edit the session recorded."""
    try:
        turns = _load_record(_find_record_path(session_id))["turns"].values()
    except (OSError, ValueError):
        return set()
    edits = [edit for turn in turns for edit in turn.get("edits") or []]
    return {(str(edit.get("path")), edit.get("after_hash")) for edit in edits}


def _record_edits(session_id: str, prompt_id: str, edits: list, small: list) -> list:
    """Add ``edits`` to their turn in one write.

    ``small`` says for each whether it is a small edit, which shows a line. Returns
    for each whether that line is due now: once per file per turn, counted only when
    an edit of the file is small, so that an unknown first edit does not spend it.
    """

    def change(record: dict) -> list:
        turn, due = _find_or_start_turn(record, prompt_id), []
        for edit, is_small in zip(edits, small):
            turn["edits"].append(edit)
            if edit["path"] not in turn["changed_files"]:
                turn["changed_files"].append(edit["path"])
            due.append(is_small and edit["path"] not in turn["lined"])
            if due[-1]:
                turn["lined"].append(edit["path"])
        return due

    return _change_record(session_id, change)


# ---------------------------------------------------------------------------
# Before the tool runs: keep the file as it is
# ---------------------------------------------------------------------------


def hash_content(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def read_file(path: str):
    """The file's bytes, or None when there is no such file."""
    try:
        with open(path, "rb") as stream:
            return stream.read()
    except OSError:
        return None


def find_pending_path(session_id: str, tool_use_id: str) -> Path:
    name = "".join(c for c in tool_use_id if c.isalnum() or c in "_-") or "edit"
    return session_dir(session_id) / "edits-pending" / (name + ".json")


def drop_old_pending(folder: Path) -> None:
    """Remove what an edit that never ran left behind (a refused permission)."""
    try:
        for each in folder.iterdir():
            if time.time() - each.stat().st_mtime > _PENDING_SECONDS:
                each.unlink()
    except OSError:
        pass


def _name_edited_file(payload: dict) -> str:
    """The absolute path of the file an edit tool call names, or "" when it is not counted."""
    from _read_intent import resolve_path

    tool_input = payload.get("tool_input") if isinstance(payload.get("tool_input"), dict) else {}
    named = str(tool_input.get("file_path") or tool_input.get("notebook_path") or "")
    if not named or str(payload.get("tool_name") or "") not in EDIT_TOOLS:
        return ""
    if REVIEWER in str(payload.get("agent_type") or ""):
        return ""
    path = resolve_path(named, str(payload.get("cwd") or ""))
    return "" if _ADHOC in Path(path).as_posix() + "/" else path


def save_file_before_edit(payload: dict) -> None:
    """PreToolUse of an edit tool: keep the file's hash and text as they are now."""
    try:
        path = _name_edited_file(payload)
        session_id = str(payload.get("session_id") or "")
        if not path or not session_id or not is_area_on():
            return
        from _capture_policy import is_sensitive_path

        content = read_file(path)
        kept = {"path": path, "existed": content is not None, "before_hash": None, "before": None}
        if content is not None:
            kept["before_hash"] = hash_content(content)
        if content is not None and len(content) <= _MAX_KEPT_BYTES and not is_sensitive_path(path):
            try:
                kept["before"] = content.decode("utf-8")
            except UnicodeDecodeError:
                pass  # not text: the edit is recorded, and stays unknown
        pending = find_pending_path(session_id, str(payload.get("tool_use_id") or ""))
        drop_old_pending(pending.parent)
        atomic_json(pending, kept)
    except Exception as exc:
        _log("failed", step="before", error=str(exc)[:200])


def _take_kept_file(session_id: str, tool_use_id: str, path: str):
    """What ``save_file_before_edit`` kept for this call, removed; None when nothing fits."""
    pending = find_pending_path(session_id, tool_use_id)
    try:
        kept = json.loads(pending.read_text(encoding="utf-8"))
        pending.unlink()
    except (OSError, ValueError):
        return None
    return kept if isinstance(kept, dict) and kept.get("path") == path else None


# ---------------------------------------------------------------------------
# After the tool ran: record the change and classify it
# ---------------------------------------------------------------------------


def _build_diff(rel_path: str, before: str, after: str) -> str:
    """The change as a unified diff, with the file named as enola names it."""
    old = "a/" + rel_path if before else "/dev/null"
    new = "b/" + rel_path if after else "/dev/null"
    lines = difflib.unified_diff(before.splitlines(True), after.splitlines(True), old, new)
    return "".join(line if line.endswith("\n") else line + "\n" for line in lines)


def _count_changed_lines(diff: str) -> int:
    changes = [line for line in diff.splitlines() if not line.startswith(("+++", "---"))]
    return sum(1 for line in changes if line.startswith(("+", "-")))


def choose_side(state: dict, path: str, before_hash, after_hash) -> str:
    """Which side of the edit the index holds: ``old``, ``new``, or "" for neither."""
    held = (state.get("hashes") or {}).get(path)
    if held and held == after_hash:
        return "new"
    return "old" if held and held == before_hash else ""


def explain_no_side(state: dict):
    """The verdict when the index holds neither side: it is behind, or cannot be asked."""
    import _edit_verdict as verdicts

    unavailable = state.get("last_error") and not any((state.get("hashes") or {}).values())
    return verdicts.Verdict(verdicts.UNKNOWN, "enola_unavailable" if unavailable else INDEX_BEHIND)


def _classify_code_edit(
    call: dict, checkout: str, rel_path: str, kept: dict, after: bytes
) -> Classified:
    """The verdict for an edit to a code file, asked of enola under the hook's limit."""
    import _edit_verdict as verdicts
    import _enola
    import _server_wait

    if kept.get("not_kept"):
        return Classified(verdicts.Verdict(verdicts.UNKNOWN, "not_kept"))
    deadline = _server_wait.start_deadline()
    try:
        diff = _build_diff(rel_path, kept["before"], after.decode("utf-8"))
    except (TypeError, UnicodeDecodeError):
        return Classified(verdicts.Verdict(verdicts.UNKNOWN, "no_diff"))
    state = _enola.index_state(checkout, [call["path"]], _server_wait.seconds_left(deadline))
    side = choose_side(state, call["path"], kept["before_hash"], hash_content(after))
    if not side:
        return Classified(explain_no_side(state), diff)
    questions = _enola.EnolaQuestions(
        checkout,
        session_id=call["session_id"],
        prompt_id=call["prompt_id"],
        agent_id=call["agent_id"],
        instead="this edit was not checked",
        deadline=deadline,
    )
    verdict = verdicts.classify_change(questions, rel_path, diff, side)
    return Classified(verdict, diff, questions.late_line)


def _write_small_edit_line(rel_path: str, symbols) -> str:
    import _messages
    from _read_answers import shorten_qualified_name

    names = [shorten_qualified_name(name) for name in symbols]
    what = " or ".join(names) if len(names) <= 2 else "its {} changed symbols".format(len(names))
    small = "small edit to " + os.path.basename(rel_path)
    return _messages.line("{}: nothing outside it uses {}".format(small, what))


def _admit_line(call: dict, kind: str, line: str) -> str:
    import _turn_lines

    return _turn_lines.admit_chat_line(
        call["session_id"], call["prompt_id"], kind, line, agent_id=call["agent_id"]
    )


def build_edit_call(payload: dict, path: str) -> dict:
    return {
        "session_id": str(payload.get("session_id") or ""),
        "prompt_id": str(payload.get("prompt_id") or ""),
        "agent_id": str(payload.get("agent_id") or ""),
        "tool": str(payload.get("tool_name") or ""),
        "tool_use_id": str(payload.get("tool_use_id") or ""),
        "path": path,
    }  # for a file a Bash command changed, ``tool`` is "Bash"


def classify_by_kind_of_file(path: str, classify_code) -> Classified:
    """The verdict for a change to ``path``: ``classify_code()`` for code enola reads."""
    import _edit_verdict as verdicts

    extension = Path(path).suffix.lower()
    if extension in CODE_EXTENSIONS:
        return classify_code()
    if extension in UNREAD_CODE_EXTENSIONS:
        return Classified(verdicts.Verdict(verdicts.UNKNOWN, "not_indexed"))
    # Not code: anything else, such as a README or a configuration file.
    return Classified(verdicts.Verdict(verdicts.TRIVIAL, "not_code"))


def _describe_edit(call: dict, classified: Classified, hashes) -> dict:
    """One edit as the record keeps it: never its content."""
    verdict = classified.verdict
    return {
        "path": call["path"],
        "tool": call["tool"],
        "agent_id": call["agent_id"],
        "lines": _count_changed_lines(classified.diff),
        "before_hash": hashes[0],
        "after_hash": hashes[1],
        "verdict": verdict.verdict,
        "users": list(verdict.users),
        "reason": verdict.reason,
    }


def record_changes(changes: list, checkout: str, started: float) -> str:
    """Record the changes of one hook with their verdicts and log them; the line to show, or "".

    ``changes`` holds, per file, the call, its ``Classified`` and the file's content
    hashes before and after; all are of one session and turn, and are written at once.
    ``started`` is when the hook began (``time.monotonic``).
    """
    import _edit_verdict as verdicts

    if not changes:
        return ""
    edits = [_describe_edit(*change) for change in changes]
    verdicts_ = [classified.verdict for _call, classified, _hashes in changes]
    small = [bool(v.verdict == verdicts.TRIVIAL and v.symbols) for v in verdicts_]
    first = changes[0][0]
    due = _record_edits(first["session_id"], first["prompt_id"], edits, small)
    took_ms, lines = round((time.monotonic() - started) * 1000), []
    for (call, classified, _hashes), line_is_due in zip(changes, due):
        rel_path = Path(os.path.relpath(call["path"], checkout)).as_posix()
        ids = {"agent_id": call["agent_id"], "prompt_id": call["prompt_id"]}
        _log_verdict(classified.verdict, rel_path, call["tool"], took_ms=took_ms, **ids)
        line = ""
        if line_is_due:
            written = _write_small_edit_line(rel_path, classified.verdict.symbols)
            line = _admit_line(call, "small_edit", written)
        lines.append(line or classified.late_line)
    return next((line for line in lines if line), "")


def _track_change(call: dict, checkout: str, kept: dict, after: bytes) -> str:
    """Record one edit tool's change with its verdict; the line to show, or ""."""
    import _enola

    started = time.monotonic()
    rel_path = Path(os.path.relpath(call["path"], checkout)).as_posix()

    def classify_code() -> Classified:
        classified = _classify_code_edit(call, checkout, rel_path, kept, after)
        _enola.request_enola_refresh(checkout)  # so that later questions see this edit
        return classified

    classified = classify_by_kind_of_file(call["path"], classify_code)
    hashes = (kept["before_hash"], hash_content(after))
    return record_changes([(call, classified, hashes)], checkout, started)


def track_edit(payload: dict) -> str:
    """PostToolUse of an edit tool: record the change and its verdict; the line to show, or ""."""
    try:
        path = _name_edited_file(payload)
        call = build_edit_call(payload, path)
        if not path or not call["session_id"] or not call["prompt_id"] or not is_area_on():
            return ""
        kept = _take_kept_file(call["session_id"], call["tool_use_id"], path) or NOT_KEPT
        after = read_file(path)
        if after is None or kept["before_hash"] == hash_content(after):
            return ""  # the file is gone, or nothing changed
        if not kept["existed"]:
            kept["before"] = ""  # a new file: every line is added
        checkout = find_indexed_checkout(str(payload.get("cwd") or ""), call["session_id"])
        if not checkout or os.path.relpath(path, checkout).startswith(".."):
            return ""
        return _track_change(call, checkout, kept, after)
    except Exception as exc:
        _log("failed", step="after", error=str(exc)[:200])
        return ""


# ---------------------------------------------------------------------------
# At the end of a turn: the edits the index was behind for
# ---------------------------------------------------------------------------


def _build_diff_from_git(checkout: str, rel_path: str, seconds: float) -> str:
    """Everything that differs in the file from the last commit, as a unified diff."""
    import _enola

    diff = _enola.run_git(checkout, seconds, "diff", "HEAD", "--", rel_path)
    if diff.strip():
        return diff
    content = read_file(os.path.join(checkout, rel_path))  # a file git does not track yet
    return _build_diff(rel_path, "", content.decode("utf-8")) if content else ""


def classify_file_from_diff(
    session_id: str, prompt_id: str, checkout: str, rel_path: str, deadline: float | None = None
):
    """The verdict for a file from all that differs in it since the last commit, on the
    new side, asked until ``deadline`` (by default the limit of one hook)."""
    import _edit_verdict as verdicts
    import _enola
    import _server_wait

    deadline = _server_wait.start_deadline() if deadline is None else deadline
    try:
        diff = _build_diff_from_git(checkout, rel_path, _server_wait.seconds_left(deadline))
    except (OSError, UnicodeDecodeError):
        diff = ""
    if not diff:
        return verdicts.Verdict(verdicts.UNKNOWN, "no_diff")
    questions = _enola.EnolaQuestions(
        checkout,
        session_id=session_id,
        prompt_id=prompt_id,
        agent_id="",
        instead="this edit was not checked",
        deadline=deadline,
    )
    return verdicts.classify_change(questions, rel_path, diff, "new")


def _apply_verdicts(session_id: str, prompt_id: str, found: dict) -> None:
    """Give the turn's unknown edits of the files in ``found`` their file's verdict."""
    import _edit_verdict as verdicts

    def change(record: dict) -> None:
        turn = record["turns"].get(prompt_id) or {}
        unknown = [e for e in turn.get("edits") or [] if e.get("verdict") == verdicts.UNKNOWN]
        for edit in unknown:
            verdict = found.get(edit.get("path"))
            if verdict is not None:
                edit.update(
                    verdict=verdict.verdict, reason=verdict.reason, users=list(verdict.users)
                )

    _change_record(session_id, change)


def classify_from_diff(
    session_id: str, prompt_id: str, checkout: str, paths, seconds: float | None = None
) -> None:
    """Give the turn's unknown edits of ``paths`` a verdict, from each file's whole diff.

    For the caller that has seen the index hold these files as they are now (the
    review, at the end of the turn). A symbol such an edit deleted is not seen: the
    index no longer has it.

    All the files together have ``seconds`` (``FROM_DIFF_SECONDS`` by default), and
    each at most the limit of one hook. The caller runs inside a hook with a limit of
    its own: files there was no time for stay unknown, and are logged as ``stopped``.
    """
    import _server_wait

    try:
        paths = list(dict.fromkeys(str(each) for each in paths))
        end = time.monotonic() + (FROM_DIFF_SECONDS if seconds is None else max(seconds, 0.0))
        found = {}
        for path in paths:
            if _server_wait.seconds_left(end) <= 0:
                _log(
                    "stopped",
                    prompt_id=prompt_id,
                    classified=len(found),
                    left=len(paths) - len(found),
                )
                break
            full = path if os.path.isabs(path) else os.path.join(checkout, path)
            rel_path = Path(os.path.relpath(full, checkout)).as_posix()
            deadline = min(_server_wait.start_deadline(), end)
            found[path] = classify_file_from_diff(
                session_id, prompt_id, checkout, rel_path, deadline
            )
            _log_verdict(found[path], rel_path, "diff", prompt_id=prompt_id)
        _apply_verdicts(session_id, prompt_id, found)
    except Exception as exc:
        _log("failed", step="from_diff", error=str(exc)[:200])
