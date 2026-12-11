"""The files a Bash command changed (SDK-2026a).

An edit tool names the file it changes. A command does not: ``sed -i``, a ``>``
redirect, a formatter, a script. So the checkout is compared around the command:

- ``save_checkout_before_command`` keeps, before it runs, which files git sees as
  changed or new and each one's size and change time;
- ``track_command_changes`` lists them again after it, and records every file that
  differs as an edit of the turn, with a verdict (``_edits``).

A command that only reads (``cat``, ``grep``, ``ls``, as ``_read_intent`` knows them)
is not compared: git is not started for it. A command gives no diff of its own, so
its change is classified only when the index already holds the file as it is now, from
the file's whole ``git diff``; otherwise it is unknown (``index_behind``) and the end
of the turn settles it. Files that git ignores are not seen.
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

import _edits
from _injection_ledger import atomic_json

#: git has this long to list the checkout's changed files, before and after a command.
_GIT_SECONDS = 2.0
_ADHOC = ".cognee/adhoc/"


def _find_checkout_of_command(payload: dict) -> str:
    """The indexed checkout a Bash command runs in, or "" when its changes are not tracked."""
    from _read_intent import classify_read_intent

    if str(payload.get("tool_name") or "") != "Bash" or not payload.get("session_id"):
        return ""
    if _edits.REVIEWER in str(payload.get("agent_type") or ""):
        return ""
    cwd = str(payload.get("cwd") or "")
    if classify_read_intent("Bash", payload.get("tool_input"), cwd) is not None:
        return ""  # a command that only reads changes nothing
    return _edits.find_indexed_checkout(cwd, str(payload["session_id"]))


def _read_stamp(path: str):
    """The file's size and change time, or None when there is no such file."""
    try:
        status = os.stat(path)
    except OSError:
        return None
    return [status.st_size, status.st_mtime_ns]


def _list_changed_files(checkout: str) -> dict:
    """``{path relative to the checkout: stamp}`` of the files git sees as changed or new."""
    import _enola

    listed = _enola.run_git(
        checkout, _GIT_SECONDS, "status", "--porcelain", "-z", "--untracked-files=all"
    )
    entries, names = listed.split("\0"), []
    while entries:
        entry = entries.pop(0)
        if len(entry) < 4:
            continue
        names.append(entry[3:])
        if entry[0] in "RC":
            entries.pop(0)  # a rename or copy is followed by the path it came from
    return {name: _read_stamp(os.path.join(checkout, name)) for name in names if _ADHOC not in name}


def save_checkout_before_command(payload: dict) -> None:
    """PreToolUse ``Bash``: keep which files are changed, and each one's stamp."""
    try:
        checkout = _find_checkout_of_command(payload)
        if not checkout:
            return
        session_id, call_id = str(payload["session_id"]), str(payload.get("tool_use_id") or "")
        pending = _edits.find_pending_path(session_id, "bash-" + call_id)
        _edits.drop_old_pending(pending.parent)
        kept = {"checkout": checkout, "files": _list_changed_files(checkout)}
        atomic_json(pending, kept)
    except Exception as exc:
        _edits.log_failure("before_command", exc)


def _take_kept_checkout(payload: dict):
    """What ``save_checkout_before_command`` kept for this call, removed; None for nothing."""
    call_id = str(payload.get("tool_use_id") or "")
    pending = _edits.find_pending_path(str(payload.get("session_id") or ""), "bash-" + call_id)
    try:
        kept = json.loads(pending.read_text(encoding="utf-8"))
        pending.unlink()
    except (OSError, ValueError):
        return None
    return kept if isinstance(kept, dict) and isinstance(kept.get("files"), dict) else None


def _classify_changed_code(
    call: dict, checkout: str, rel_path: str, after_hash
) -> _edits.Classified:
    """The verdict for a code file a command changed: asked only of an index that has it."""
    import _enola

    state = _enola.index_state(checkout, [call["path"]])
    if _edits.choose_side(state, call["path"], None, after_hash) != "new":
        verdict = _edits.explain_no_side(state)
    else:
        verdict = _edits.classify_file_from_diff(
            call["session_id"], call["prompt_id"], checkout, rel_path
        )
    _enola.request_enola_refresh(checkout)  # so that later questions see this change
    return _edits.Classified(verdict)


def _track_changed_file(payload: dict, checkout: str, rel_path: str) -> str:
    """Record one file a command changed, with its verdict; the line to show, or ""."""
    import _edit_verdict as verdicts

    started = time.monotonic()
    call = _edits.build_edit_call(payload, str(Path(checkout) / rel_path))
    content = _edits.read_file(call["path"])
    after_hash = None if content is None else _edits.hash_content(content)

    def classify_code() -> _edits.Classified:
        if content is None:  # the command removed it: who used it cannot be asked any more
            return _edits.Classified(verdicts.Verdict(verdicts.UNKNOWN, "deleted"))
        return _classify_changed_code(call, checkout, rel_path, after_hash)

    classified = _edits.classify_by_kind_of_file(call["path"], classify_code)
    return _edits.record_change(call, checkout, classified, (None, after_hash), started)


def _list_differences(checkout: str, before: dict) -> list:
    """The files that differ from ``before``: changed, new, or removed by the command."""
    after = _list_changed_files(checkout)
    changed = [name for name, stamp in after.items() if before.get(name, "absent") != stamp]
    # A new file the command removed again is no longer listed. One that is no longer
    # listed and still there was committed or restored: not a change of this command.
    unlisted = [name for name, stamp in before.items() if name not in after and stamp]
    return changed + [n for n in unlisted if not os.path.exists(os.path.join(checkout, n))]


def track_command_changes(payload: dict) -> str:
    """PostToolUse ``Bash``: record the files the command changed; the line to show, or ""."""
    try:
        kept = _take_kept_checkout(payload)
        if kept is None or not payload.get("prompt_id") or not _edits.is_area_on():
            return ""
        checkout = str(kept.get("checkout") or "")
        changed = _list_differences(checkout, kept["files"])
        lines = [_track_changed_file(payload, checkout, name) for name in changed]
        return next((line for line in lines if line), "")
    except Exception as exc:
        _edits.log_failure("after_command", exc)
        return ""
