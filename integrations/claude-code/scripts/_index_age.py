"""Tell whether enola's index is older than the files of a checkout.

enola answers from its earlier index while it builds a new one. That index can
date from an earlier session. ``is_index_older_than_files`` compares its date with
the files on disk so the hook only answers from a current index.
"""

from __future__ import annotations

import calendar
import os
import re
import subprocess
import time

import _code_graph
import _server_wait

_GENERATED = re.compile(r"\*\*Generated:\*\* (\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ)")


def run_git_or_raise(folder: str, seconds: float, *args: str) -> str:
    """git's output for ``args`` in ``folder``, within ``seconds``.

    Raises OSError when git fails or does not answer in that time, so that "no
    output" is never taken for "no change". The helper in _code_graph returns an
    empty string for git errors.
    """
    try:
        done = subprocess.run(
            ["git", "-C", folder, *args],
            capture_output=True,
            text=True,
            timeout=max(seconds, _server_wait.MIN_REQUEST_SECONDS),
        )
    except subprocess.SubprocessError as exc:
        raise OSError(str(exc)[:200]) from exc
    if done.returncode:
        raise OSError(done.stderr.strip()[:200])
    return done.stdout


def parse_snapshot_time(text: str) -> float:
    """When enola first built an index with the content it answers from, in epoch
    seconds; 0 when unknown.

    Read from the answer of ``snapshot_receipt``, which dates the index to the second.
    enola keeps this date when a later build finds the same content, for example after
    ``git add``: the server's ``indexed_at`` says when the latest build started.
    """
    match = _GENERATED.search(text or "")
    if not match:
        return 0.0
    return float(calendar.timegm(time.strptime(match.group(1), "%Y-%m-%dT%H:%M:%SZ")))


def _find_git_index_file(checkout: str) -> str:
    """Find ``<git dir>/index`` without starting git, which can take much of the hook's limit.

    For a worktree, the index is in the folder named in the ``.git`` file. Git rewrites the
    index on add, restore, commit, checkout, stash, reset and when git status refreshes it.
    """
    git_dir = os.path.join(checkout, ".git")
    if os.path.isfile(git_dir):
        with open(git_dir, encoding="utf-8") as pointer:
            named = pointer.read().strip()
        if not named.startswith("gitdir:"):
            raise OSError("not a git checkout")
        git_dir = os.path.join(checkout, named[len("gitdir:") :].strip())
    return os.path.join(git_dir, "index")


def _list_paths_that_may_postdate_index(checkout: str, seconds: float) -> list:
    """What may differ from an index of ``checkout``: files git sees as changed, deleted
    or new, and the path of git's own index file."""
    # Leave out .enola/: `enola --generate` rewrites its snapshot there on each run, for
    # example when the code graph indexes the checkout (_code_graph). In a checkout that does
    # not ignore the folder, each run would make the code look newer than the index. The
    # enola process that the Cognee server runs for these answers writes outside the checkout.
    listed = run_git_or_raise(
        checkout,
        seconds,
        "ls-files",
        "--modified",
        "--others",
        "--exclude-standard",
        "-z",
        *_code_graph._FINGERPRINT_PATHSPEC,
    ).split("\0")
    changed = [os.path.join(checkout, name) for name in listed if name]
    return [*changed, _find_git_index_file(checkout)]


def _read_change_time_or_parent_time(path: str) -> int:
    """When ``path`` last changed, to the second. For a file that is gone, when its
    folder last changed: deleting a file changes the folder it was in."""
    while not os.path.lexists(path):
        parent = os.path.dirname(path)
        if parent == path:
            break
        path = parent
    return int(os.stat(path).st_mtime)


def is_index_older_than_files(indexed_at: float, checkout: str, path: str, deadline: float) -> bool:
    """Whether ``path``, or without it anything in ``checkout``, is newer than the index.

    Raises OSError when the age cannot be determined, for example when there is no
    index time or git fails to answer within the deadline.
    """
    if not indexed_at:
        raise OSError("index age unknown")
    seconds = _server_wait.seconds_left(deadline)
    paths = [path] if path else _list_paths_that_may_postdate_index(checkout, seconds)
    # enola dates its index to the second: a change in that second counts as later.
    return any(_read_change_time_or_parent_time(each) >= int(indexed_at) for each in paths)
