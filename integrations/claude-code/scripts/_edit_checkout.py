"""Which checkout an edit belongs to (SDK-2026a).

Two folders matter, and they can differ:

- the **scope**: the folder the user had indexed on the server in use, from this
  disk. Only changes to files under it are recorded. It may be one subfolder of a
  repository.
- the **root**: the git checkout that holds it. This is what enola is asked about,
  and what paths are relative to in a diff, in git's listings and in the log: the
  same folder the reads area, the session's warm-up and ``cognee-enola`` name
  (``_enola.find_checkout``), so that all of them speak of one index.

Looking the scope up loads the plugin's largest modules, which is too much before
every Bash command. With a ``session_id`` the answer for a folder is remembered in
the session: for ``FOUND_SECONDS`` when there is one, and for ``NOT_FOUND_SECONDS``
when there is none, so that a checkout indexed during a session is seen at once.
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import NamedTuple

from _injection_ledger import atomic_json, session_dir

FOUND_SECONDS = 300
NOT_FOUND_SECONDS = 10


class TrackedCheckout(NamedTuple):
    scope: str
    root: str


def _look_up_checkout(cwd: str):
    # Both are heavy, and needed only here: loaded when the session has no answer yet.
    import _enola
    import _plugin_loader
    from _code_graph import find_indexed_repo

    common = _plugin_loader.load_plugin_common_without_reexec()
    state = find_indexed_repo(cwd, service_url=common._local_api_url())
    scope = str(state.get("repo_root") or "")
    if state.get("spec_kind") != "path" or not scope:
        return None  # a graph a remote server built from its own clone is not this disk
    root = _enola.find_checkout(scope)
    return TrackedCheckout(scope, root) if root else None  # outside git: nothing to compare


def _read_remembered_checkout(path: Path, cwd: str):
    """``(found, checkout)``: whether the session still has an answer for ``cwd``."""
    try:
        scope, root, at = json.loads(path.read_text(encoding="utf-8"))[cwd]
        age = time.time() - float(at)
    except (OSError, ValueError, KeyError, TypeError):
        return False, None
    if scope and root and age < FOUND_SECONDS:
        return True, TrackedCheckout(str(scope), str(root))
    return not scope and age < NOT_FOUND_SECONDS, None


def find_tracked_checkout(cwd: str, session_id: str = ""):
    """The ``TrackedCheckout`` that holds ``cwd``, or None when its edits are not tracked."""
    if not session_id:
        return _look_up_checkout(cwd)
    path = session_dir(session_id) / "edits-checkout.json"
    found, checkout = _read_remembered_checkout(path, cwd)
    if found:
        return checkout
    checkout = _look_up_checkout(cwd)
    try:
        known = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        known = {}
    scope, root = checkout or ("", "")
    atomic_json(
        path, {**(known if isinstance(known, dict) else {}), cwd: [scope, root, time.time()]}
    )
    return checkout


def is_under(folder: str, path: str) -> bool:
    """Whether ``path`` is ``folder`` or inside it (not a sibling whose name starts alike)."""
    try:
        return os.path.commonpath([folder, path]) == os.path.normpath(folder)
    except ValueError:  # another drive on Windows
        return False


def name_file_in_checkout(root: str, path: str) -> str:
    """``path`` relative to ``root`` with forward slashes, as enola and git name a file."""
    return Path(os.path.relpath(path, root)).as_posix()
