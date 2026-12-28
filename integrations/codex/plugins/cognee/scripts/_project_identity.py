"""Which project a session works on, and which checkout it is in (SDK-2022).

A project is a repository, named by its git remote, so every worktree and clone
of it is the same project and shares one set of lessons. A checkout is one
working copy on this disk, with its own code index, record of reads, and
branch. ``identify_project_and_checkout`` gives both:

- ``key``: the remote without scheme, credentials, port or ``.git``, lowercased
  (``github.com/topoteretes/cognee-integrations``); the checkout's path when the
  remote is missing or local. The remote is ``origin``, or the only remote when
  there is exactly one (the rule of the code index, ``_code_graph._remote_name``),
  unless ``COGNEE_PROJECT_REMOTE`` names one.
- ``name``: what lines show (``cognee-integrations``).
- ``tag``: the node set a session's memory is written with.
- ``read_tags``: every tag the project's lessons may carry: ``tag``, then the
  tag the checkout had before SDK-2022 (by its path), so earlier lessons count.
- ``checkout``: the root of the working copy.

Without a usable remote, ``tag`` is the path tag, the same as before. Stdlib only
and free of plugin imports; the Claude Code and Codex plugins carry identical
copies, since both read the same lessons.
"""

from __future__ import annotations

import hashlib
import os
import re
import subprocess
from pathlib import Path

#: The remote a project is named by, unless ``COGNEE_PROJECT_REMOTE`` says otherwise.
DEFAULT_REMOTE = "origin"
ENV_REMOTE = "COGNEE_PROJECT_REMOTE"
_GIT_TIMEOUT_SECONDS = 2.0
_SCP_LIKE = re.compile(r"^(?:[^@/\s]+@)?([^:/\s]+):(?!//)(.+)$")


def _build_project_tag(label: str, key: str) -> str:
    label = re.sub(r"[^a-zA-Z0-9_-]", "-", label)[:60] or "project"
    return "project-" + label + "-" + hashlib.sha256(key.encode()).hexdigest()[:16]


def path_tag(path: str) -> str:
    """The tag of a folder by its path: every tag before SDK-2022, and the fallback."""
    canonical = str(Path(path).resolve())
    return _build_project_tag(Path(canonical).name, canonical)


def project_key_from_remote_url(url: str) -> str:
    """A remote URL as one string all its spellings share, or "" for a local remote.

    ``git@github.com:acme/app.git``, ``ssh://git@github.com:22/acme/app``
    and ``https://user:token@GitHub.com/acme/app.git/`` all give
    ``github.com/acme/app``; credentials never reach the result.
    """
    url = str(url or "").strip()
    if not url or url.startswith("file:"):
        return ""
    if "://" in url:
        rest = url.split("://", 1)[1]
        host, _, path = rest.partition("/")
        host = host.rsplit("@", 1)[-1]
        if host.startswith("["):  # an IPv6 address: its colons are not a port
            host = host[: host.find("]") + 1]
        else:
            host = host.split(":", 1)[0]
    else:
        match = _SCP_LIKE.match(url)
        if not match:
            return ""  # a path on this disk: not a name other clones share
        host, path = match.group(1), match.group(2)
        if len(host) == 1:
            return ""  # a Windows drive (C:\\repo): a path on this disk
    path = path.strip("/")
    if path.endswith(".git"):
        path = path[: -len(".git")]
    if not host or not path:
        return ""
    return (host + "/" + path.strip("/")).lower()


def _git(cwd: str, *args: str) -> str:
    try:
        done = subprocess.run(
            ["git", "-C", cwd, *args],
            capture_output=True,
            text=True,
            timeout=_GIT_TIMEOUT_SECONDS,
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    return done.stdout.strip() if done.returncode == 0 else ""


def _find_project_remote(checkout: str) -> tuple:
    """``(name, url)`` of the remote that names the project, or ("", "").

    ``COGNEE_PROJECT_REMOTE`` when it is set, and nothing else then. Without it,
    ``origin``, or the only remote when there is exactly one.
    """
    named = os.environ.get(ENV_REMOTE, "").strip()
    name = named or DEFAULT_REMOTE
    url = _git(checkout, "remote", "get-url", name)
    if not url and not named:
        remotes = _git(checkout, "remote").split()
        if len(remotes) == 1:
            name = remotes[0]
            url = _git(checkout, "remote", "get-url", name)
    return (name, url) if url else ("", "")


def identify_project_and_checkout(cwd: str) -> dict:
    """The project and the checkout of ``cwd``: see the module docstring."""
    root = _git(cwd, "rev-parse", "--show-toplevel")
    checkout = os.path.normpath(root) if root else str(Path(cwd).resolve())
    remote, url = _find_project_remote(checkout) if root else ("", "")
    key = project_key_from_remote_url(url)
    legacy = path_tag(checkout)
    if not key:
        name = Path(checkout).name
        return {
            "key": checkout,
            "name": name,
            "tag": legacy,
            "read_tags": [legacy],
            "checkout": checkout,
            "source": "path",
        }
    name = key.rsplit("/", 1)[-1]
    tag = _build_project_tag(name, key)
    return {
        "key": key,
        "name": name,
        "tag": tag,
        "read_tags": [tag, legacy],
        "checkout": checkout,
        "source": "remote:" + remote,
    }
