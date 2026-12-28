#!/usr/bin/env python3
"""cognee-enola: ask the code index about this checkout from a command line.

cognee-enola <tool> [json-arguments]
    Call one tool of enola, the code analyser, through the Cognee server, for the
    checkout this command runs in, and print its answer. Examples:
        cognee-enola explore '{"focus": "send_batch"}'
        cognee-enola impact_analysis '{"target": "app/queue.send_batch", "max_depth": 1}'
    Exit 1 when enola has nothing for the question, 3 when it cannot be asked.

For Cognee's subagents, which have Bash and no enola tools of their own. When a
Claude Code session runs it right after editing, the index may not have the edits
yet: the command asks for a new index and waits until it holds the files that turn
changed, up to 20 s (COGNEE_ENOLA_INDEX_WAIT), before it asks. A file the index leaves
out (a test file, say) is not waited for. If the index still does not have them, it
answers anyway and says so on stderr. enola's own "Snapshot may be stale" line is left
out of the answer: whether the index has this session's edits is said on stderr.
"""

from __future__ import annotations

import json
import os
import sys
import time

import _adhoc
import _enola
import _run_notes

DEFAULT_INDEX_WAIT_SECONDS = 20.0
#: How long one answer of enola may take here: the first for a checkout loads it.
ANSWER_SECONDS = 60.0
MAY_BE_OLDER = "cognee-enola: the code index may not include this session's latest edits"


def _read_seconds(name: str, default: float) -> float:
    try:
        value = float(os.environ.get(name) or default)
    except ValueError:
        return default
    return value if 0 <= value <= 600 else default


def _find_files_behind_index(checkout: str, files: list, left_out: set):
    """Those of ``files`` the index does not hold as they are on disk, and its state.

    A file the index leaves out (test files, among others) is never behind: no build
    adds it. It joins ``left_out``, since the index cannot tell it from a file it is
    behind on while a build runs.
    """
    import _edit_verdict as verdicts
    import _edits

    state = _enola.index_state(checkout, files)
    behind = []
    for path in files:
        if path in left_out:
            continue
        content = _edits.read_file_bytes(path)
        on_disk = None if content is None else _edits.hash_content(content)
        if state["hashes"].get(path) == on_disk:
            continue
        if verdicts.is_left_out_of_index(state, path, verdicts.read_changed_at(path)):
            left_out.add(path)
        else:
            behind.append(path)
    return behind, state


def wait_for_index(checkout: str, files: list, limit: float) -> bool:
    """Wait until the index holds ``files`` as they are on disk, or leaves them out;
    False when it does not in ``limit`` seconds."""
    started = time.monotonic()
    left_out: set = set()
    while files:
        behind, state = _find_files_behind_index(checkout, files, left_out)
        if not behind:
            return True
        if state.get("last_error") or time.monotonic() - started >= limit:
            return False
        if not state.get("refreshing"):
            _enola.request_enola_refresh(checkout)
        time.sleep(0.5)
    return True


def _list_files_of_this_turn(checkout: str) -> list:
    """The files of the checkout that the turn running this command changed.

    From the note the hook before the Bash command left. Without one the command was
    run by hand, and there is no session whose edits the index would have to hold.
    """
    import _edit_record
    from _edit_checkout import is_under

    whose = _run_notes.take_run_note(
        _adhoc.git_root(os.getcwd()) or os.getcwd(), _adhoc.ENOLA_COMMAND
    )
    if not whose:
        return []
    files = _edit_record.list_turn_files(
        str(whose["session_id"]), str(whose.get("prompt_id") or "")
    )
    return [path for path in files if is_under(checkout, path)]


def main(argv: list) -> int:
    try:
        arguments = json.loads(argv[1]) if len(argv) > 1 else {}
    except ValueError:
        arguments = None
    if not argv or argv[0].startswith("-") or not isinstance(arguments, dict) or len(argv) > 2:
        print(__doc__, file=sys.stderr)
        return 2
    checkout = _enola.find_checkout(os.getcwd())
    if not checkout:
        print(
            "cognee-enola: the code index cannot be asked: not inside a git checkout",
            file=sys.stderr,
        )
        return 3
    limit = _read_seconds("COGNEE_ENOLA_INDEX_WAIT", DEFAULT_INDEX_WAIT_SECONDS)
    index_is_current = wait_for_index(checkout, _list_files_of_this_turn(checkout), limit)
    answer, reason = _enola.ask_enola_for_command_line(checkout, argv[0], arguments, ANSWER_SECONDS)
    if not answer.available:
        print(f"cognee-enola: the code index cannot be asked: {reason}", file=sys.stderr)
        return 3
    print(answer.text)
    if not index_is_current:
        # On stderr: the answer on stdout stays what enola gave, which may be JSON.
        print(MAY_BE_OLDER, file=sys.stderr)
    return 1 if answer.is_error else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
