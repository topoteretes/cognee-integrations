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

Whatever else writes in the checkout while the command runs is taken for the
command's: the user's editor during a long test run, a server that writes files. Only
an edit that a hook of the edit tools recorded meanwhile is told apart.
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import NamedTuple

import _edits
from _injection_ledger import atomic_json

#: git has this long to list the checkout's changed files, before and after a command.
_GIT_SECONDS = 2.0
_ADHOC = ".cognee/adhoc/"
#: A command that changed more code files than this is recorded without asking enola
#: about any: every one is unknown, and the end of the turn settles them.
MAX_FILES_ASKED = 50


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


class ChangedFile(NamedTuple):
    """One file that differs after a command. ``content_hash`` is None for a removed
    file; ``restored`` says the command put it back as the last commit has it."""

    name: str  # relative to the checkout, as git lists it
    path: str
    content_hash: object
    restored: bool


def _list_differences(checkout: str, before: dict) -> list:
    """``(name, restored)`` of the files that differ from ``before``."""
    after = _list_changed_files(checkout)
    changed = [(name, False) for name, stamp in after.items() if before.get(name, "") != stamp]
    for name, stamp in before.items():
        if name in after or not stamp:
            continue
        # Listed before, and not any more. Gone: a new file the command removed again.
        # There with another stamp: put back as the last commit has it (`git checkout
        # -- file`, `git stash`), which is a change to it. There unchanged: committed.
        now = _read_stamp(os.path.join(checkout, name))
        if now != stamp:
            changed.append((name, now is not None))
    return changed


def _describe_changed_files(session_id: str, checkout: str, before: dict) -> list:
    """The files the command changed, without those an edit hook recorded meanwhile.

    A subagent that edits while the command runs has its own hooks: its edit is in
    the record already, with the content the file has now, and is not this command's.
    """
    recorded, files = _edits.list_recorded_contents(session_id), []
    for name, restored in _list_differences(checkout, before):
        path = str(Path(checkout) / name)
        content = _edits.read_file(path)
        content_hash = None if content is None else _edits.hash_content(content)
        if (path, content_hash) not in recorded:
            files.append(ChangedFile(name, path, content_hash, restored))
    return files


def _classify_changed_code(file: ChangedFile, call: dict, checkout: str, state, deadline):
    """The verdict for a code file a command changed: asked only of an index that has it."""
    import _edit_verdict as verdicts

    if file.content_hash is None:  # removed: who used it cannot be asked any more
        return _edits.Classified(verdicts.Verdict(verdicts.UNKNOWN, "deleted"))
    if file.restored:  # nothing differs from the last commit, so there is no diff to place
        return _edits.Classified(verdicts.Verdict(verdicts.UNKNOWN, "restored"))
    if state is None:
        return _edits.Classified(verdicts.Verdict(verdicts.UNKNOWN, "too_many_files"))
    if _edits.choose_side(state, file.path, None, file.content_hash) != "new":
        return _edits.Classified(_edits.explain_no_side(state))
    verdict = _edits.classify_file_from_diff(
        call["session_id"], call["prompt_id"], checkout, file.name, deadline
    )
    return _edits.Classified(verdict)


def _track_changed_files(payload: dict, checkout: str, files: list) -> str:
    """Record the files a command changed, each with its verdict; the line to show, or "".

    The server is asked once for all of them which content its index holds, and for a
    new index once: a formatter can change a hundred files in one command.
    """
    import _enola
    import _server_wait

    started, deadline = time.monotonic(), _server_wait.start_deadline()
    code = [f.path for f in files if Path(f.path).suffix.lower() in _edits.CODE_EXTENSIONS]
    asked = [path for path in code if os.path.exists(path)]
    state = None
    if asked and len(asked) <= MAX_FILES_ASKED:
        state = _enola.index_state(checkout, asked, _server_wait.seconds_left(deadline))
    changes = []
    for file in files:
        call = _edits.build_edit_call(payload, file.path)
        classified = _edits.classify_by_kind_of_file(
            file.path,
            lambda f=file, c=call: _classify_changed_code(f, c, checkout, state, deadline),
        )
        changes.append((call, classified, (None, file.content_hash)))
    if code:
        _enola.request_enola_refresh(checkout)  # so that later questions see these changes
    return _edits.record_changes(changes, checkout, started)


def track_command_changes(payload: dict) -> str:
    """PostToolUse ``Bash``: record the files the command changed; the line to show, or ""."""
    try:
        kept = _take_kept_checkout(payload)
        if kept is None or not payload.get("prompt_id") or not _edits.is_area_on():
            return ""
        checkout, session_id = str(kept.get("checkout") or ""), str(payload["session_id"])
        files = _describe_changed_files(session_id, checkout, kept["files"])
        return _track_changed_files(payload, checkout, files)
    except Exception as exc:
        _edits.log_failure("after_command", exc)
        return ""
