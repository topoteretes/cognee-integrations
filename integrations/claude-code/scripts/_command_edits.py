"""The files a Bash command changed (SDK-2026a).

An edit tool names the file it changes. A command does not: ``sed -i``, a ``>``
redirect, a formatter, a script. So the tracked folder is compared around the
command:

- ``save_changed_files_before_command`` keeps, before it runs, which files git sees
  as changed or new and each one's size and change time;
- ``track_command_changes`` lists them again after it, and records every file that
  differs as an edit of the turn, with a verdict (``_edits``).

A command that only reads (``cat``, ``grep``, ``ls``, as ``_read_intent`` knows them)
is not compared: git is not started for it. A command gives no diff of its own, so
its change is classified only when the index already holds the file as it is now, from
the file's whole ``git diff``; otherwise it is unknown (``index_behind``) and the end
of the turn settles it.

Limits. Files that git ignores are not seen. A command started in the background is
compared when it starts, so what it writes later is not seen. Whatever else writes in
the folder while the command runs is taken for the command's: the user's editor
during a long test run, a server that writes files. Only an edit that a hook of the
edit tools recorded meanwhile is told apart.
"""

from __future__ import annotations

import json
import os
import time
from typing import NamedTuple

import _edit_area
import _edit_record
import _edits
from _edit_checkout import TrackedCheckout, find_tracked_checkout, name_file_in_checkout
from _injection_ledger import atomic_json

#: git has this long to list the changed files, before and after a command.
_GIT_SECONDS = 2.0
#: A command that changed more code files than this is recorded without asking enola
#: about any: every one is unknown, and the end of the turn settles them.
MAX_FILES_ASKED = 50


class ChangedFile(NamedTuple):
    """One file that differs after a command. ``content_hash`` is None for a removed
    file; ``restored`` says the command put it back as the last commit has it."""

    path: str
    content_hash: object
    restored: bool


def _find_checkout_of_command(payload: dict):
    """The tracked checkout a Bash command runs in, or None when its changes are not tracked."""
    from _read_intent import classify_read_intent

    if str(payload.get("tool_name") or "") != "Bash" or not payload.get("session_id"):
        return None
    if not _edits.is_counted_agent(payload):
        return None
    cwd = str(payload.get("cwd") or "")
    if classify_read_intent("Bash", payload.get("tool_input"), cwd) is not None:
        return None  # a command that only reads changes nothing
    return find_tracked_checkout(cwd, str(payload["session_id"]))


def _read_stamp(path: str):
    """The file's size and change time, or None when there is no such file."""
    try:
        status = os.stat(path)
    except OSError:
        return None
    return [status.st_size, status.st_mtime_ns]


def _read_names_from_git_status(listed: str) -> list:
    """The paths in the output of ``git status --porcelain -z``, relative to git's root."""
    entries, names = iter(listed.split("\0")), []
    for entry in entries:
        if len(entry) < 4:
            continue
        names.append(entry[3:])
        if entry[0] in "RC":
            next(entries, None)  # a rename or copy is followed by the path it came from
    return names


def _list_changed_files_with_stamps(checkout: TrackedCheckout) -> dict:
    """``{absolute path: stamp}`` of the files under the scope git sees as changed or new."""
    import _index_age

    # Listed from git's root, and only below the scope: git names every path from its
    # root, wherever it is asked. Without optional locks: this runs around every
    # command, and must not hold the index's lock while the command's own git wants it.
    scope = os.path.relpath(checkout.scope, checkout.root)
    listed = _index_age.run_git_or_raise(
        checkout.root,
        _GIT_SECONDS,
        "--no-optional-locks",
        "status",
        "--porcelain",
        "-z",
        "--untracked-files=all",
        "--",
        scope,
    )
    # git names a path with "/" on every system: normalized, a path on Windows matches
    # the one an edit tool names, so one file is not recorded under two paths.
    paths = [
        os.path.normpath(os.path.join(checkout.root, name))
        for name in _read_names_from_git_status(listed)
    ]
    counted = [p for p in paths if not (_edits.is_adhoc_path(p) or _edits.is_generated_path(p))]
    return {path: _read_stamp(path) for path in counted}


def save_changed_files_before_command(payload: dict) -> None:
    """PreToolUse ``Bash``: keep which files are changed, and each one's stamp."""
    try:
        checkout = _find_checkout_of_command(payload)
        if checkout is None:
            return
        session_id, call_id = str(payload["session_id"]), str(payload.get("tool_use_id") or "")
        kept_path = _edits.build_kept_path(session_id, "bash-" + call_id)
        _edits.delete_stale_kept_files(kept_path.parent)
        files = _list_changed_files_with_stamps(checkout)
        atomic_json(kept_path, {"scope": checkout.scope, "root": checkout.root, "files": files})
    except Exception as exc:
        _edits.log_edit_failure("before_command", exc)


def _take_files_saved_before_command(payload: dict):
    """``(checkout, files)`` that the hook before this command kept, removed; None for nothing."""
    call_id = str(payload.get("tool_use_id") or "")
    session_id = str(payload.get("session_id") or "")
    kept_path = _edits.build_kept_path(session_id, "bash-" + call_id)
    try:
        kept = json.loads(kept_path.read_text(encoding="utf-8"))
        kept_path.unlink()
        return TrackedCheckout(str(kept["scope"]), str(kept["root"])), dict(kept["files"])
    except (OSError, ValueError, KeyError, TypeError):
        return None


def _list_files_changed_by_command(checkout: TrackedCheckout, before: dict) -> list:
    """``(path, restored)`` of the files that differ from ``before``."""
    after = _list_changed_files_with_stamps(checkout)
    changed = [(path, False) for path, stamp in after.items() if before.get(path, "") != stamp]
    for path, stamp in before.items():
        if path in after or not stamp:
            continue
        # Listed before, and not any more. Gone: a new file the command removed again.
        # There with another stamp: put back as the last commit has it (`git checkout
        # -- file`, `git stash`), which is a change to it. There unchanged: committed.
        now = _read_stamp(path)
        if now != stamp:
            changed.append((path, now is not None))
    return changed


def _describe_changed_files(session_id: str, checkout: TrackedCheckout, before: dict) -> list:
    """The files the command changed, without those an edit hook recorded meanwhile.

    A subagent that edits while the command runs has its own hooks: its edit is in
    the record already, with the content the file has now, and is not this command's.
    """
    recorded, files = _edit_record.list_recorded_contents(session_id), []
    for path, restored in _list_files_changed_by_command(checkout, before):
        content = _edits.read_file_bytes(path)
        content_hash = None if content is None else _edits.hash_content(content)
        if (path, content_hash) not in recorded:
            files.append(ChangedFile(path, content_hash, restored))
    return files


def _classify_changed_code(file: ChangedFile, call, root: str, state, deadline):
    """The verdict for a code file a command changed: asked only of an index that has it."""
    import _edit_verdict as verdicts

    if file.content_hash is None:  # removed: who used it cannot be asked any more
        return _edits.build_unknown("deleted")
    if file.restored:  # nothing differs from the last commit, so there is no diff to place
        return _edits.build_unknown("restored")
    if state is None:
        return _edits.build_unknown("too_many_files")
    if verdicts.find_side_index_holds(state, file.path, None, file.content_hash) != "new":
        return _edits.Classified(verdicts.explain_missing_side(state))
    return _edits.Classified(_edits.classify_file_against_git_diff(call, root, deadline))


def _ask_what_index_holds(root: str, files: list, deadline: float):
    """One question for all the code files a command changed; None when they are too many."""
    import _enola
    import _server_wait

    code = [f.path for f in files if _edits.name_kind_of_file(f.path) == _edits.READ_CODE]
    asked = [path for path in code if os.path.exists(path)]
    if not asked or len(asked) > MAX_FILES_ASKED:
        return None
    return _enola.index_state(root, asked, _server_wait.seconds_left(deadline))


def _classify_changed_file(file: ChangedFile, call, root: str, state, deadline):
    """The verdict of one file a command changed. Never raises: a failure is ``unknown``."""
    try:
        without_enola = _edits.classify_without_enola(_edits.name_kind_of_file(file.path))
        return without_enola or _classify_changed_code(file, call, root, state, deadline)
    except Exception as exc:
        _edits.log_edit_failure("classify_command", exc)
        return _edits.build_unknown("failed")


def _read_numstat(listed: str) -> dict:
    """``{path as git names it: lines added and removed}`` from ``git diff --numstat -z``."""
    counts = {}
    for entry in listed.split("\0"):
        added, removed, name = (entry.split("\t", 2) + ["", "", ""])[:3]
        if name:
            # "-" for a file git takes for binary: no lines to count.
            counts[name] = sum(int(n) for n in (added, removed) if n.isdigit())
    return counts


def _count_lines_since_commit(root: str, files: list, deadline: float) -> dict:
    """``{path: lines}``: what each code file a command changed adds and removes against
    the last commit (SDK-2161), or {} when git cannot say.

    The command leaves nothing to compare with but the last commit, so the count holds
    any earlier change to the file that is not committed. A file git lists nothing for
    is as the last commit has it, or not in it: a new file, whose lines do not count.
    """
    import _index_age
    import _server_wait

    code = [f.path for f in files if _edits.name_kind_of_file(f.path) != _edits.NOT_CODE]
    if not code:
        return {}
    named = {name_file_in_checkout(root, path): path for path in code}
    try:
        listed = _index_age.run_git_or_raise(
            root,
            min(_GIT_SECONDS, _server_wait.seconds_left(deadline)),
            "--no-optional-locks",
            "--literal-pathspecs",
            "diff",
            "--numstat",
            "--no-renames",
            "-z",
            "HEAD",
            "--",
            *named,
        )
    except OSError:
        return {}  # no commit yet, or git too late: the lines stay uncounted
    counts = _read_numstat(listed)
    return {path: counts.get(name, 0) for name, path in named.items()}


def _track_changed_files(payload: dict, root: str, files: list) -> str:
    """Record the files a command changed, each with its verdict; the line to show, or "".

    The server is asked once for all of them which content its index holds, and for a
    new index once, after the record: a formatter can change a hundred files at once.
    """
    import _server_wait

    started, deadline = time.monotonic(), _server_wait.start_deadline()
    try:
        state = _ask_what_index_holds(root, files, deadline)
    except Exception as exc:
        _edits.log_edit_failure("index_state", exc)
        state = None
    try:
        lines = _count_lines_since_commit(root, files, deadline)
    except Exception as exc:
        _edits.log_edit_failure("count_lines", exc)
        lines = {}
    changes = []
    for file in files:
        call = _edits.build_edit_call(payload, file.path)
        classified = _classify_changed_file(file, call, root, state, deadline)
        change = _edits.Change(call, classified, None, file.content_hash)
        if file.path in lines:
            change = change._replace(lines=lines[file.path], lines_from=_edits.LINES_SINCE_COMMIT)
        changes.append(change)
    line = _edits.record_changes(changes, root, started)
    if any(_edits.name_kind_of_file(file.path) == _edits.READ_CODE for file in files):
        _edits.request_new_index(root)
    return line


def track_command_changes(payload: dict) -> str:
    """PostToolUse ``Bash``: record the files the command changed; the line to show, or ""."""
    try:
        saved = _take_files_saved_before_command(payload)
        if saved is None or not payload.get("prompt_id") or not _edit_area.is_area_on():
            return ""
        checkout, before = saved
        files = _describe_changed_files(str(payload["session_id"]), checkout, before)
        return _track_changed_files(payload, checkout.root, files)
    except Exception as exc:
        _edits.log_edit_failure("after_command", exc)
        return ""
