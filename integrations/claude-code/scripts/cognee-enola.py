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
yet: the command asks for a new index and waits for it, up to 20 s
(COGNEE_ENOLA_INDEX_WAIT), before it asks. If the index still does not have them, it
answers anyway and says so in its last line.
"""

from __future__ import annotations

import json
import os
import sys
import time

import _adhoc
import _enola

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


def _list_files_out_of_index(checkout: str, files: list):
    """The session's files the index does not hold as they are on disk, and its state."""
    import _edits

    state = _enola.index_state(checkout, files)
    behind = []
    for path in files:
        content = _edits.read_file(path)
        on_disk = None if content is None else _edits.hash_content(content)
        if state["hashes"].get(path) != on_disk:
            behind.append(path)
    return behind, state


def wait_for_index(checkout: str, session_id: str, limit: float) -> bool:
    """Wait until the index holds the files this session edited; False when it does not."""
    import _edits

    files = [path for path in _edits.list_session_files(session_id) if path.startswith(checkout)]
    started = time.monotonic()
    while files:
        behind, state = _list_files_out_of_index(checkout, files)
        if not behind:
            return True
        if state.get("last_error") or time.monotonic() - started >= limit:
            return False
        if not state.get("refreshing"):
            _enola.request_enola_refresh(checkout)
        time.sleep(0.5)
    return True


def main(argv: list) -> int:
    try:
        arguments = json.loads(argv[1]) if len(argv) > 1 else {}
    except ValueError:
        arguments = None
    if not argv or argv[0].startswith("-") or not isinstance(arguments, dict) or len(argv) > 2:
        print(__doc__, file=sys.stderr)
        return 2
    checkout = _enola.find_checkout(os.getcwd())
    whose = _adhoc.take_announcement(checkout, _adhoc.ENOLA_COMMAND)
    limit = _read_seconds("COGNEE_ENOLA_INDEX_WAIT", DEFAULT_INDEX_WAIT_SECONDS)
    current = not whose or wait_for_index(checkout, str(whose["session_id"]), limit)
    answer, reason = _enola.ask_enola_from_a_command(checkout, argv[0], arguments, ANSWER_SECONDS)
    if not answer.available:
        print(f"cognee-enola: the code index cannot be asked: {reason}", file=sys.stderr)
        return 3
    print(answer.text)
    if not current:
        print(MAY_BE_OLDER)
    return 1 if answer.is_error else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
