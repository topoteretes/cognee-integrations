"""The files a Bash command changed (SDK-2026a).

An edit tool names the file it changes. A command does not: ``sed -i``, a ``>``
redirect, a formatter, a script. So the tracked folder is compared around the
command:

- ``save_changed_files_before_command`` keeps, before it runs, which files git sees
  as changed or new and each one's size and change time, the text of those that are
  code, so that the lines of the command's own change can be counted, when each of
  those last changed, and the commit ``HEAD`` names;
- ``track_command_changes`` lists them again after it, and records every file that
  differs as an edit of the turn, with a verdict and the lines it changed (``_edits``).

A command that only reads (``cat``, ``grep``, ``ls``, as ``_read_intent`` knows them)
is not compared: git is not started for it. A command gives no diff of its own, so
the diff of its change is made here, from the file's text before the command: the text
kept for a file git already listed as changed, and the text the commit ``HEAD`` named
has for a file that was as that commit has it. It is asked about when the index holds
that text, by hash, as an edit tool's change is (``_edits.classify_diff_on_side``).
When the index already holds the file as it is now, the file's whole ``git diff`` is
asked about instead. Otherwise a file the command created is trivial, unless a code
file is gone, which may be the same one, moved (``_is_code_file_gone``); a file the index
leaves out is ``not_indexed`` (``_edit_verdict.explain_missing_side``); and any other
is unknown (``index_behind``) until the end of the turn settles it.

``track_command_changes`` also gives its changes to code other files use: the hook asks
Claude for a check of them (``_edit_check.build_check_request_after_command``).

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
from _edit_verdict import NONTRIVIAL
from _injection_ledger import atomic_json

#: git has this long to list the changed files, before and after a command.
_GIT_SECONDS = 2.0
#: The time the lines of a command's changes have to be counted, before the server is
#: asked about them: the count needs git and the kept text only, never the server. It
#: comes out of the server's time, so the hook takes no longer than it did before.
_COUNT_SECONDS = 1.0
#: All the text kept before a command, of the code files git already sees as changed:
#: the files changed last first, each within ``_edits``' limit for one file. The change
#: a command makes to a changed file whose text was not kept is not counted.
_MAX_TEXT_KEPT_BYTES = 4 * 1024 * 1024
#: A command that changed more code files than this is recorded without asking enola
#: about any: every one is unknown, and the end of the turn settles them.
MAX_FILES_ASKED = 50


class Earlier(NamedTuple):
    """What is known of a changed file from before the command: whether the command
    created it, and when it last changed before the command. That time is None for a
    file that was as the last commit has it: git did not list it, so nothing was kept.
    ``text`` is its text from before the command when that was kept, and ``commit`` the
    commit that has its text when it was as that commit has it ("" otherwise)."""

    created: bool = False
    changed_at: object = None
    text: object = None
    commit: str = ""


class Tracked(NamedTuple):
    """What the hook after a command gives: the ``line`` to show, and ``shared``, the
    changes (``_edits.Change``) this command made to code other files use."""

    line: str = ""
    shared: tuple = ()


class ChangedFile(NamedTuple):
    """One file that differs after a command. ``content_hash`` is None for a removed
    file; ``restored`` says the command put it back as the last commit has it, the
    commit it started from (one that also commits the file changed it)."""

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


def _read_head(root: str) -> str:
    """The commit ``HEAD`` names; "" before the first commit, or when git cannot say."""
    import _index_age

    try:
        named = _index_age.run_git_or_raise(
            root, _GIT_SECONDS, "--no-optional-locks", "rev-parse", "-q", "--verify", "HEAD"
        )
    except OSError:
        return ""
    return named.strip()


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


def _keep_texts_of_changed_code(files: dict) -> dict:
    """``{path: text}`` of the code files among ``files`` (``{path: stamp}``), the
    files changed last first, within ``_MAX_TEXT_KEPT_BYTES`` in all; never a file
    ``_edits`` would not keep before an edit (a sensitive path, a large file, not text)."""
    code = [
        path
        for path, stamp in files.items()
        if stamp and _edits.name_kind_of_file(path) != _edits.NOT_CODE
    ]
    texts, kept = {}, 0
    for path in sorted(code, key=lambda path: files[path][1], reverse=True):
        content = _edits.read_file_bytes(path)
        if content is None or kept + len(content) > _MAX_TEXT_KEPT_BYTES:
            continue
        text = _edits.read_text_to_keep(path, content)
        if text is not None:
            texts[path] = text
            kept += len(content)
    return texts


def _read_times_of_changed_code(files: dict) -> dict:
    """``{path: when it last changed}`` of the files among ``files`` (``{path: stamp}``)
    that the index is asked about: whether its last build saw the file is told from
    that time, and after the command the file's own times say nothing."""
    import _edit_verdict as verdicts

    code = [
        path
        for path, stamp in files.items()
        if stamp and _edits.name_kind_of_file(path) == _edits.READ_CODE
    ]
    return {path: verdicts.read_changed_at(path) for path in code}


def save_changed_files_before_command(payload: dict) -> None:
    """PreToolUse ``Bash``: keep which files are changed, each one's stamp, the text
    of those that are code, and when each of those last changed."""
    try:
        checkout = _find_checkout_of_command(payload)
        if checkout is None:
            return
        session_id, call_id = str(payload["session_id"]), str(payload.get("tool_use_id") or "")
        kept_path = _edits.build_kept_path(session_id, "bash-" + call_id)
        _edits.delete_stale_kept_files(kept_path.parent)
        files = _list_changed_files_with_stamps(checkout)
        kept = {"scope": checkout.scope, "root": checkout.root, "files": files}
        kept.update(head=_read_head(checkout.root), texts=_keep_texts_of_changed_code(files))
        kept.update(changed_at=_read_times_of_changed_code(files))
        atomic_json(kept_path, kept)
    except Exception as exc:
        _edits.log_edit_failure("before_command", exc)


def _take_files_saved_before_command(payload: dict):
    """``(checkout, files, kept)`` that the hook before this command kept, removed;
    None for nothing. ``kept`` has the ``texts``, the ``head`` commit and ``changed_at``."""
    call_id = str(payload.get("tool_use_id") or "")
    session_id = str(payload.get("session_id") or "")
    kept_path = _edits.build_kept_path(session_id, "bash-" + call_id)
    try:
        kept = json.loads(kept_path.read_text(encoding="utf-8"))
        kept_path.unlink()
        checkout = TrackedCheckout(str(kept["scope"]), str(kept["root"]))
        more = {
            "texts": dict(kept.get("texts") or {}),
            "head": str(kept.get("head") or ""),
            "changed_at": dict(kept.get("changed_at") or {}),
        }
        return checkout, dict(kept["files"]), more
    except (OSError, ValueError, KeyError, TypeError):
        return None


def _list_files_changed_by_command(checkout: TrackedCheckout, before: dict, moved: bool) -> list:
    """``(path, restored)`` of the files that differ from ``before``. ``moved``: the
    command moved ``HEAD``, by a commit for one."""
    after = _list_changed_files_with_stamps(checkout)
    changed = [(path, False) for path, stamp in after.items() if before.get(path, "") != stamp]
    for path, stamp in before.items():
        if path in after or not stamp:
            continue
        # Listed before, and not any more. Gone: a new file the command removed again.
        # There with another stamp: put back as the last commit has it (`git checkout
        # -- file`, `git stash`), which is a change to it; or, when HEAD moved, changed
        # and committed (`ruff format . && git commit -am …`). There unchanged: committed.
        now = _read_stamp(path)
        if now != stamp:
            changed.append((path, now is not None and not moved))
    return changed


def _describe_changed_files(
    session_id: str, checkout: TrackedCheckout, before: dict, moved: bool
) -> list:
    """The files the command changed, without those an edit hook recorded meanwhile.

    A subagent that edits while the command runs has its own hooks: its edit is in
    the record already, with the content the file has now, and is not this command's.
    """
    recorded, files = _edit_record.list_recorded_contents(session_id), []
    for path, restored in _list_files_changed_by_command(checkout, before, moved):
        content = _edits.read_file_bytes(path)
        content_hash = None if content is None else _edits.hash_content(content)
        if (path, content_hash) not in recorded:
            files.append(ChangedFile(path, content_hash, restored))
    return files


def _read_text_before_command(path: str, root: str, earlier: Earlier, deadline: float):
    """The file's text before the command, or None when it is not known: the text
    kept before it, or what the commit the command started from has for a file that
    was as that commit has it. Never a text ``_edits`` would not keep before an edit.

    git gives the text with every line ending as ``\n``: of a file with other line
    endings this is not the text, its hash is not the one the index holds, and the
    change is not asked about.
    """
    import _index_age
    import _server_wait

    if earlier.text is not None or not earlier.commit:
        return earlier.text
    named = earlier.commit + ":" + name_file_in_checkout(root, path)
    seconds = min(_GIT_SECONDS, _server_wait.seconds_left(deadline))
    try:
        text = _index_age.run_git_or_raise(root, seconds, "--no-optional-locks", "show", named)
        return _edits.read_text_to_keep(path, text.encode("utf-8"))
    except (OSError, UnicodeError):  # not in that commit, not text, or git too late
        return None


def _classify_command_diff(file: ChangedFile, call, root: str, state, deadline, before: str):
    """The verdict of a command's change to a file the index holds as it was before
    the command, from the diff of that text and the file as it is now."""
    content = _edits.read_file_bytes(file.path)
    try:
        after = None if content is None else content.decode("utf-8")
    except UnicodeDecodeError:
        after = None
    if after is None or _edits.hash_content(content) != file.content_hash:
        return _edits.build_unknown("no_diff")  # not text, or changed again since
    diff = _edits.build_diff(name_file_in_checkout(root, file.path), before, after)
    return _edits.classify_diff_on_side(call, root, state, diff, "old", deadline)


def _classify_changed_code(file: ChangedFile, call, root: str, state, deadline, earlier: Earlier):
    """The verdict for a code file a command changed: asked only of an index that
    holds the file as it is now, or as it was before the command."""
    import _edit_verdict as verdicts
    import _server_wait

    if file.content_hash is None:  # removed: who used it cannot be asked any more
        return _edits.build_unknown("deleted")
    if file.restored:  # nothing differs from the last commit, so there is no diff to place
        return _edits.build_unknown("restored")
    if state is None:
        return _edits.build_unknown("too_many_files")
    if verdicts.find_side_index_holds(state, file.path, None, file.content_hash) == "new":
        return _edits.Classified(_edits.classify_file_against_git_diff(call, root, deadline))
    # The text is read only for a file the index holds some content of, and with time
    # left to ask: a formatter changes many files at once, and one late answer stops
    # the questions about the checkout for a while. The end of the turn settles the rest.
    held = (state.get("hashes") or {}).get(file.path)
    asked = held and _server_wait.seconds_left(deadline) > 0
    before = _read_text_before_command(file.path, root, earlier, deadline) if asked else None
    if before is not None and _edits.hash_content(before.encode("utf-8")) == held:
        return _classify_command_diff(file, call, root, state, deadline, before)
    return _edits.Classified(
        verdicts.explain_missing_side(state, file.path, earlier.created, earlier.changed_at)
    )


def _ask_what_index_holds(root: str, files: list, deadline: float):
    """One question for all the code files a command changed; None when they are too many."""
    import _enola
    import _server_wait

    code = [f.path for f in files if _edits.name_kind_of_file(f.path) == _edits.READ_CODE]
    asked = [path for path in code if os.path.exists(path)]
    if not asked or len(asked) > MAX_FILES_ASKED:
        return None
    return _enola.index_state(root, asked, _server_wait.seconds_left(deadline))


def _classify_changed_file(file: ChangedFile, call, root: str, state, deadline, earlier: Earlier):
    """The verdict of one file a command changed. Never raises: a failure is ``unknown``."""
    try:
        without_enola = _edits.classify_without_enola(_edits.name_kind_of_file(file.path))
        return without_enola or _classify_changed_code(file, call, root, state, deadline, earlier)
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


def _count_lines_of_unchanged_files(root: str, paths: list, deadline: float) -> dict:
    """``{path: (lines, lines_from)}`` of files that were as the last commit has them
    before the command: all they differ from it now is the command's change. A file
    git lists nothing for is not in the last commit: one the command created, whose
    lines do not count, as a file staged as new is not counted either."""
    import _index_age
    import _server_wait

    named = {name_file_in_checkout(root, path): path for path in paths}
    try:
        listed = _index_age.run_git_or_raise(
            root,
            min(_GIT_SECONDS, _server_wait.seconds_left(deadline)),
            "--no-optional-locks",
            "--literal-pathspecs",
            "diff",
            "--numstat",
            "--no-renames",
            "--diff-filter=a",
            "-z",
            "HEAD",
            "--",
            *named,
        )
    except OSError:  # no commit yet, or git too late
        return {path: (0, _edits.LINES_NOT_COUNTED) for path in paths}
    counts = _read_numstat(listed)
    return {
        path: (counts[name], _edits.LINES_OF_COMMAND)
        if name in counts
        else (0, _edits.LINES_OF_NEW_FILE if os.path.exists(path) else _edits.LINES_OF_COMMAND)
        for name, path in named.items()
    }


def _count_lines_of_changed_file(file: ChangedFile, text, deadline: float) -> tuple:
    """``(lines, lines_from)`` of a file that was changed before the command already:
    against its text from then, when it was kept and there is time to compare."""
    import _server_wait

    if text is None or _server_wait.seconds_left(deadline) <= 0:
        return 0, _edits.LINES_NOT_COUNTED
    content = b"" if file.content_hash is None else _edits.read_file_bytes(file.path)
    after = None if content is None else _edits.read_text_to_keep(file.path, content)
    if after is None:
        return 0, _edits.LINES_NOT_COUNTED
    return _edits.count_lines_between(text, after), _edits.LINES_OF_COMMAND


def _count_lines_of_command(
    root: str, files: list, before: dict, texts: dict, deadline: float
) -> dict:
    """``{path: (lines, lines_from)}``: what the command's own change to each code file
    adds and removes (SDK-2161). Not what the file differs from the last commit: that
    holds the earlier turns' changes, and the user's, which are not the command's.

    A file that was as the last commit has it is compared with that commit, one that
    was changed already with its text kept before the command. A file the command put
    back as the last commit has it counts 0, in the place of what was counted for it.
    """
    code = [f for f in files if _edits.name_kind_of_file(f.path) != _edits.NOT_CODE]
    counts = {f.path: (0, _edits.LINES_SINCE_COMMIT) for f in code if f.restored}
    unchanged = [f.path for f in code if not f.restored and f.path not in before]
    if unchanged:
        counts.update(_count_lines_of_unchanged_files(root, unchanged, deadline))
    for file in code:
        if file.path not in counts:
            counts[file.path] = _count_lines_of_changed_file(file, texts.get(file.path), deadline)
    return counts


def _is_code_file_gone(root: str, files: list, deadline: float) -> bool:
    """Whether a code file the last commit or the command's start had is gone: a new
    file may then be that one, moved, and other files may use what it holds. True when
    git cannot say."""
    import _index_age
    import _server_wait

    def is_code(path) -> bool:
        return _edits.name_kind_of_file(path) != _edits.NOT_CODE

    if any(file.content_hash is None and is_code(file.path) for file in files):
        return True
    try:
        listed = _index_age.run_git_or_raise(
            root,
            min(_GIT_SECONDS, _server_wait.seconds_left(deadline)),
            "--no-optional-locks",
            "diff",
            "--name-only",
            "--no-renames",
            "--diff-filter=D",
            "-z",
            "HEAD",
        )
    except Exception:  # no commit yet, or git too late: the change is recorded all the same
        return True
    return any(is_code(name) for name in listed.split("\0") if name)


def _describe_earlier(file: ChangedFile, counted_from: str, before: dict, kept: dict) -> Earlier:
    """What is known of ``file`` from before the command. ``before`` are the files git
    listed as changed then, and ``kept`` what the hook before the command kept:
    ``texts``, ``changed_at`` and ``head``."""
    # Created: the count found it in neither the last commit nor git's list from before.
    created = counted_from == _edits.LINES_OF_NEW_FILE
    listed = file.path in before
    return Earlier(
        created,
        kept["changed_at"].get(file.path),
        kept["texts"].get(file.path) if listed else None,
        "" if listed or created else kept["head"],
    )


def _track_changed_files(
    payload: dict, root: str, files: list, before: dict, kept: dict
) -> Tracked:
    """Record the files a command changed, each with its verdict; the line to show, and
    the changes to code other files use.

    The server is asked once for all of them which content its index holds, and for a
    new index once, after the record: a formatter can change a hundred files at once.
    """
    import _server_wait

    started, deadline = time.monotonic(), _server_wait.start_deadline()
    # Counted first, in a time of its own: a slow server must not leave the count none.
    # The server has what is left of its time.
    try:
        count_end = started + _COUNT_SECONDS
        lines = _count_lines_of_command(root, files, before, kept["texts"], count_end)
    except Exception as exc:
        _edits.log_edit_failure("count_lines", exc)
        lines = {}
    try:
        state = _ask_what_index_holds(root, files, deadline)
    except Exception as exc:
        _edits.log_edit_failure("index_state", exc)
        state = None
    new = [path for path, (_, source) in lines.items() if source == _edits.LINES_OF_NEW_FILE]
    moved = bool(new) and _is_code_file_gone(root, files, deadline)
    changes = []
    for file in files:
        call = _edits.build_edit_call(payload, file.path)
        counted, counted_from = lines.get(file.path, (0, _edits.LINES_NOT_COUNTED))
        earlier = _describe_earlier(file, counted_from, before, kept)
        if moved:  # what it holds may not be new: other files may use it
            earlier = earlier._replace(created=False)
        classified = _classify_changed_file(file, call, root, state, deadline, earlier)
        change = _edits.Change(call, classified, None, file.content_hash)
        change = change._replace(lines=counted, lines_from=counted_from)
        changes.append(change)
    line = _edits.record_changes(changes, root, started)
    if any(_edits.name_kind_of_file(file.path) == _edits.READ_CODE for file in files):
        _edits.request_new_index(root)
    shared = [c for c in changes if c.classified.verdict.verdict == NONTRIVIAL]
    return Tracked(line, tuple(shared))


def track_command_changes(payload: dict) -> Tracked:
    """PostToolUse ``Bash``: record the files the command changed; the line to show,
    and its changes to code other files use."""
    try:
        saved = _take_files_saved_before_command(payload)
        if saved is None or not payload.get("prompt_id") or not _edit_area.is_area_on():
            return Tracked()
        checkout, before, kept = saved
        moved = _read_head(checkout.root) != kept["head"]
        files = _describe_changed_files(str(payload["session_id"]), checkout, before, moved)
        return _track_changed_files(payload, checkout.root, files, before, kept)
    except Exception as exc:
        _edits.log_edit_failure("after_command", exc)
        return Tracked()
