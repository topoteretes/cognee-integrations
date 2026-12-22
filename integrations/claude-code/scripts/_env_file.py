"""One-time plugin configuration via ~/.cognee/.env.

Users historically had to `export COGNEE_BASE_URL=...`, `export LLM_API_KEY=...`
in every shell. This module makes that a one-time step: values placed in
``~/.cognee/.env`` (the durable, venv-rebuild-safe cognee home shared by the
Claude Code and Codex plugins) are injected into ``os.environ`` at process
start with **setdefault** semantics, so:

  real exported env vars  >  ~/.cognee/.env  >  defaults

Every existing ``os.environ.get(...)`` call site — and every child process the
hooks spawn (the local cognee server, idle/exit watchers) — picks the values up
unchanged.

Deliberately stdlib-only: hook scripts must run outside the plugin venv on the
cloud path, so python-dotenv is not an option. The parser accepts a leading
``export `` so users can paste their existing shell export lines verbatim.

The file may hold BOTH modes' variables at once (cloud connection + local LLM
key); with nothing exported, cloud wins because ``COGNEE_BASE_URL`` routes the
connection. One export flips a single terminal: ``COGNEE_BACKEND=local`` (or
``=cloud``), with the plugin-specific variable (``_PLUGIN_BACKEND_VAR``)
beating the shared name. A forced-local switch is applied to ``os.environ``
itself (see ``_apply_backend_switch``) so the HTTP hot paths and spawned
children — which read ``COGNEE_BASE_URL`` from the environment directly, not
via ``config.load_config`` — see the same mode.

Loading must never break a hook: any parse or IO problem results in the file
being (partially) ignored, never an exception.
"""

from __future__ import annotations

import os
import stat
import sys
import urllib.parse
from pathlib import Path

_COGNEE_HOME = Path.home() / ".cognee"
_DEFAULT_ENV_FILE = _COGNEE_HOME / ".env"

# Vars that could hijack process behavior if injected from a config file.
# Everything else (COGNEE_*, LLM_*, EMBEDDING_*, provider keys, ...) is allowed
# so the values also flow through to the spawned local cognee server.
_DENYLIST_EXACT = {"PATH", "HOME", "PYTHONPATH", "PYTHONHOME", "SHELL", "USER"}
_DENYLIST_PREFIXES = ("LD_", "DYLD_")

# Explicit per-terminal mode switch. The shared name flips every Cognee plugin
# in the terminal; the plugin-specific name beats it when both are set. The
# plugin var is the ONE line that differs between the Claude Code and Codex
# copies of this module.
_PLUGIN_BACKEND_VAR = "COGNEE_CLAUDE_BACKEND"
_SHARED_BACKEND_VAR = "COGNEE_BACKEND"
_LOCAL_BACKEND_VALUES = ("local", "native", "sdk")
_CLOUD_BACKEND_VALUES = ("cloud", "http", "api", "server")

_TEMPLATE = """\
# Cognee plugin configuration — shared by the Claude Code and Codex plugins.
# Values here are loaded at session start and act like shell exports, except
# you only set them once. A real `export` in your shell still wins over this
# file. Lines starting with `#` are comments; a leading `export ` is allowed.
#
# You can fill in BOTH modes below. When both are configured, cloud wins.
# To pick a mode for a single terminal, export the switch before launching:
#   export COGNEE_BACKEND=local    # this terminal: local mode
#   export COGNEE_BACKEND=cloud    # this terminal: cloud mode
# (COGNEE_CLAUDE_BACKEND / COGNEE_CODEX_BACKEND target one plugin only.)

## Cloud / remote mode — point the plugins at a Cognee instance:
# COGNEE_BASE_URL="https://your-instance.cognee.ai"
# COGNEE_API_KEY="ck_..."

## Local mode (default when COGNEE_BASE_URL is unset) — the plugin runs a
## local Cognee API. Give it an LLM key of your own:
# LLM_API_KEY="sk-..."
# LLM_MODEL="openai/gpt-4o-mini"
## ...or leave LLM_API_KEY unset: with the `claude` CLI on PATH the Claude Code
## plugin runs the server's LLM calls on your Claude subscription instead (the
## "observer"; embeddings then run locally on fastembed). Claude Code only.
## It spends your Claude usage limits, and a dataset built on fastembed cannot
## be searched after switching to a key's embedder: switch datasets then.
# COGNEE_LLM_OBSERVER="auto"     # auto | true | false
# COGNEE_OBSERVER_MODEL="haiku"  # haiku | sonnet | opus | full model id

## Local mode backends (optional) — the defaults (sqlite/lancedb/openai) need
## nothing here. Configuring a provider below makes session start install the
## matching cognee driver extra into the plugin venv automatically:
# DB_PROVIDER="postgres"
# VECTOR_DB_PROVIDER="pgvector"
# GRAPH_DATABASE_PROVIDER="neo4j"
# EMBEDDING_PROVIDER="fastembed"
# LLM_PROVIDER="ollama"

## Optional:
# COGNEE_PLUGIN_DATASET="agent_sessions"
# COGNEE_PLUGIN_RECALL_MODE="auto"   # auto | pinned (recall only from the dataset above)
## The plugins send usage telemetry (see the README, "Telemetry").
## Uncomment to turn it off, for the plugins and, from its next start, the local server:
# TELEMETRY_DISABLED=1
"""


def env_file_path() -> Path:
    """The env file location (COGNEE_ENV_FILE overrides the default)."""
    override = os.environ.get("COGNEE_ENV_FILE", "").strip()
    if override:
        return Path(override).expanduser()
    return _DEFAULT_ENV_FILE


def _unquote(value: str) -> str:
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
        return value[1:-1]
    return value


def _blocked(key: str) -> bool:
    return key in _DENYLIST_EXACT or key.startswith(_DENYLIST_PREFIXES)


def parse_env_file(path: Path) -> dict:
    """Parse a dotenv-style file into a dict. Malformed lines are skipped.

    Supported: ``KEY=VALUE``, blank lines, ``#`` comments, an optional leading
    ``export ``, and single/double quotes around the value. No interpolation,
    no multi-line values.
    """
    result: dict[str, str] = {}
    try:
        # utf-8-sig strips a UTF-8 BOM when present (Windows PowerShell 5.1
        # writes one) and is a no-op otherwise. A PS5 `>` redirect produces
        # UTF-16 instead — retry with that before giving up.
        try:
            text = path.read_text(encoding="utf-8-sig")
        except UnicodeDecodeError:
            text = path.read_text(encoding="utf-16")
    except Exception:
        return result

    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        if line.startswith("export "):
            line = line[len("export ") :].lstrip()
        key, _, value = line.partition("=")
        key = key.strip()
        if not key or not all(c.isalnum() or c == "_" for c in key):
            continue
        result[key] = _unquote(value)
    return result


_loaded = False
# What this loader put into the environment (from the file, or the backend
# switch), key to value: what a refresh may change again. A real export is
# never among them, and a value changed by anything else since is left alone.
_injected: dict = {}
# The file as last parsed by a refresh (path, mtime, size): unchanged, it is not parsed again.
_seen: tuple = ()


def load_env_file() -> None:
    """Inject env-file values into os.environ (setdefault). Never raises.

    Idempotent per process: repeated calls (this module is imported from
    several entry-point modules) parse the file at most once. The backend
    switch is applied afterwards — and also when there is no file at all, so
    ``COGNEE_BACKEND=local`` beats a ``COGNEE_BASE_URL`` exported in the shell
    the same way it beats one defined in the file.
    """
    global _loaded
    if _loaded:
        return
    _loaded = True

    try:
        path = env_file_path()
        if path.is_file():
            _tighten_permissions(path)
            for key, value in parse_env_file(path).items():
                if _blocked(key):
                    continue
                if key not in os.environ:
                    os.environ[key] = value
                    _injected[key] = value
    except Exception:
        pass
    _apply_backend_switch()


def refresh_env_file() -> None:
    """Re-read the file in a long-lived process. Never raises.

    Hooks are short processes and load the file at start, so an edit reaches
    the next hook. The cloud worker lives for hours: without this it kept the
    tenant it started with and never served a session pointed elsewhere.
    Values the file put in the environment follow the file (changed or gone);
    a real export still wins, as at load.
    """
    global _seen
    if not _loaded:
        load_env_file()
        return
    try:
        path = env_file_path()
        # One stat per call; the file is parsed again only when it changed.
        stamp = (
            (str(path), path.stat().st_mtime_ns, path.stat().st_size)
            if path.is_file()
            else (str(path), 0, 0)
        )
        if stamp == _seen:
            return
        fresh = parse_env_file(path) if path.is_file() else {}
        _seen = stamp
    except Exception:
        return
    for key, last in list(_injected.items()):
        if os.environ.get(key) != last:
            # Set by something else since (an export, a test): theirs now.
            _injected.pop(key)
        elif key not in fresh:
            os.environ.pop(key, None)
            _injected.pop(key)
    for key, value in fresh.items():
        if _blocked(key):
            continue
        if key in _injected or key not in os.environ:
            os.environ[key] = value
            _injected[key] = value
    _apply_backend_switch()


def forced_backend_with_source() -> tuple[str, str]:
    """The exported backend switch: ("local"|"cloud", var name), or ("", "").

    The plugin-specific variable beats the shared ``COGNEE_BACKEND``; a
    variable holding an unrecognized value is skipped rather than honored.
    """
    for var in (_PLUGIN_BACKEND_VAR, _SHARED_BACKEND_VAR):
        value = os.environ.get(var, "").strip().lower()
        if value in _LOCAL_BACKEND_VALUES:
            return "local", var
        if value in _CLOUD_BACKEND_VALUES:
            return "cloud", var
    return "", ""


def forced_backend() -> str:
    """ "local", "cloud", or "" — the exported backend switch, if any."""
    return forced_backend_with_source()[0]


_ON_VALUES = ("1", "true", "yes", "on")
_OFF_VALUES = ("0", "false", "no", "off")


#: The local-mode default as this process (or the plugin process that started it)
#: saw it before plugin code wrote ``COGNEE_BASE_URL``. "true" or "false";
#: children inherit it. Set by ``pin_coding_memory``.
_PINNED_CODING_VAR = "COGNEE_PLUGIN_CODING_MEMORY"

#: Hosts of a ``COGNEE_BASE_URL`` on this machine, as session start decides
#: whether it may boot a server there (``session-start._is_local_url``).
_LOCAL_HOSTS = ("localhost", "127.0.0.1", "0.0.0.0", "::1")


def _is_local_url(url: str) -> bool:
    """True when ``url`` points at this machine (a scheme is optional)."""
    try:
        host = urllib.parse.urlparse(url if "://" in url else f"http://{url}").hostname
    except ValueError:
        return False
    return (host or "localhost").lower() in _LOCAL_HOSTS


def _switch(name: str) -> bool | None:
    """An on/off setting: True, False, or None when unset or not an on/off value."""
    value = os.environ.get(name, "").strip().lower()
    if value in _ON_VALUES:
        return True
    return False if value in _OFF_VALUES else None


def _is_local_mode() -> bool:
    """Local is a backend switch forcing local, or else the address the hooks resolve
    (``COGNEE_BASE_URL``, then ``COGNEE_LOCAL_API_URL``) being unset or on this machine."""
    backend = forced_backend()
    if backend:
        return backend == "local"
    url = os.environ.get("COGNEE_BASE_URL", "").strip()
    url = url or os.environ.get("COGNEE_LOCAL_API_URL", "").strip()
    return not url or _is_local_url(url)


def coding_memory_requested() -> bool:
    """Whether the user asked for coding memory, rather than getting it by default.

    ``COGNEE_CODING_MEMORY=true`` asks for all of it. With that unset, in local mode,
    ``COGNEE_CODING_EDITS=true`` or ``COGNEE_CODING_REVIEW=true`` asks for it too, since
    neither area runs without it.
    """
    memory = _switch("COGNEE_CODING_MEMORY")
    if memory is not None:
        return memory
    asked = _switch("COGNEE_CODING_EDITS") or _switch("COGNEE_CODING_REVIEW")
    return bool(asked) and _is_local_mode()


def coding_area_requested(area: str) -> bool:
    """The switch of the ``edits`` or ``review`` area. Both can hold up Claude's work, so
    the default (lessons only) leaves them off: they need their own switch or
    ``COGNEE_CODING_MEMORY=true``. The review reads the record of the edits area, so
    asking for the review asks for that as well."""
    own = _switch("COGNEE_CODING_" + area.upper())
    if own is not None:
        return own
    if area == "edits" and _switch("COGNEE_CODING_REVIEW"):
        return True
    return _switch("COGNEE_CODING_MEMORY") is True


def coding_memory_on() -> bool:
    """Whether coding memory runs, from the settings and the session's own record.

    ``COGNEE_CODING_MEMORY`` decides when it is ``true`` or ``false``, in either mode.
    Unset (or any other value) means off in cloud mode, and in local mode what session
    start chose for this session (``save_session_choice``): on, unless the session
    joined a server that does not run coding mode. ``pin_coding_memory`` hands the
    answer to child processes. Call ``load_env_file`` first, so the env file counts.
    """
    memory = _switch("COGNEE_CODING_MEMORY")
    if memory is not None:
        return memory
    if coding_memory_requested():
        return True
    local = _is_local_mode()
    chosen = session_choice()
    if chosen is not None:
        return chosen and local
    pinned = os.environ.get(_PINNED_CODING_VAR, "")
    if pinned in ("true", "false"):
        return pinned == "true"
    return local


def pin_coding_memory() -> None:
    """Record the local-mode default before plugin code writes ``COGNEE_BASE_URL``.

    Call it right before every such write. A value already pinned (by this
    process or a parent) stays.
    """
    if os.environ.get(_PINNED_CODING_VAR, "") not in ("true", "false"):
        os.environ[_PINNED_CODING_VAR] = "true" if coding_memory_on() else "false"


def coding_memory_is_default() -> bool:
    """True when coding memory runs only because it is the local-mode default, which
    gives lessons and nothing else. Call ``load_env_file`` first."""
    return not coding_memory_requested() and coding_memory_on()


def _session_choice_file(session_key: str = "") -> Path | None:
    """``sessions/<id>/coding-default`` of this session, or None without a usable id."""
    key = session_key or os.environ.get("COGNEE_SESSION_KEY", "")
    key = (key or os.environ.get("CLAUDE_CODE_SESSION_ID", "")).strip()
    if not key.strip(".") or not all(c.isalnum() or c in "._-" for c in key):
        return None
    root = Path.home() / ".cognee-plugin" / "claude-code" / "sessions"
    return root / key / "coding-default"


def session_choice(session_key: str = "") -> bool | None:
    """What session start chose while nothing was set: True for lessons, False for the
    recall on every prompt, None when it chose nothing (or the file is unreadable)."""
    path = _session_choice_file(session_key)
    try:
        text = path.read_text(encoding="utf-8").strip() if path else ""
    except (OSError, ValueError):
        return None
    return {"lessons": True, "recall": False}.get(text)


def save_session_choice(on: bool, session_key: str = "") -> None:
    """Keep the choice for the session's other hooks, each a process of its own, and pin
    it for this process and its children. Raises OSError when it cannot be written."""
    os.environ[_PINNED_CODING_VAR] = "true" if on else "false"
    path = _session_choice_file(session_key)
    if path is None:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("lessons" if on else "recall", encoding="utf-8")


def _apply_backend_switch() -> None:
    """Make a forced-local terminal actually local, everywhere.

    ``config.load_config`` clears base_url/api_key on the backend switch, but
    the HTTP hot paths (``_plugin_common``) and every child process read
    ``COGNEE_BASE_URL`` from the environment directly — so the switch must land
    in the environment itself. Overwrite with EMPTY strings rather than
    deleting: a child re-running this loader must not re-inject the file's
    cloud values (setdefault skips keys that are present, even when empty).

    Forced cloud scrubs nothing: the cloud connection variables are exactly
    what that mode needs, and missing ones are surfaced by the status line
    rather than silently falling back to local.
    """
    if forced_backend() != "local":
        return
    os.environ["COGNEE_BASE_URL"] = ""
    os.environ["COGNEE_API_KEY"] = ""
    # The loader's doing, so a refresh may undo it when the switch is lifted.
    _injected["COGNEE_BASE_URL"] = ""
    _injected["COGNEE_API_KEY"] = ""


def _tighten_permissions(path: Path) -> None:
    """Best-effort chmod 0600: the file may hold API keys."""
    if os.name == "nt":
        return
    try:
        mode = stat.S_IMODE(path.stat().st_mode)
        if mode & 0o077:
            path.chmod(0o600)
    except Exception:
        pass


def ensure_env_file_template() -> bool:
    """Write a commented template to ~/.cognee/.env if no file exists yet.

    Returns True when the template was created. Called from SessionStart so
    users find a documented file to fill in instead of an empty folder. Only
    the default location gets a template — an explicit COGNEE_ENV_FILE
    pointing elsewhere is the user's own file to manage.
    """
    if os.environ.get("COGNEE_ENV_FILE", "").strip():
        return False
    try:
        if _DEFAULT_ENV_FILE.exists():
            return False
        _COGNEE_HOME.mkdir(parents=True, exist_ok=True)
        _DEFAULT_ENV_FILE.write_text(_TEMPLATE, encoding="utf-8")
        if os.name != "nt":
            _DEFAULT_ENV_FILE.chmod(0o600)
        return True
    except Exception:
        return False


def env_file_status() -> dict:
    """Diagnostics for doctor: existence, perms, and key *names* (no values)."""
    path = env_file_path()
    info: dict = {"path": str(path), "exists": path.is_file()}
    mode, var = forced_backend_with_source()
    if mode:
        info["forced_backend"] = {"mode": mode, "var": var}
    if not info["exists"]:
        return info
    try:
        info["mode"] = oct(stat.S_IMODE(path.stat().st_mode))
    except Exception:
        pass
    values = parse_env_file(path)
    info["keys"] = sorted(values)
    info["blocked"] = sorted(k for k in values if _blocked(k))
    # A shell export (or another source) that set a different value wins over
    # the file; surface those so mode-selection surprises are debuggable.
    info["overridden"] = sorted(
        k for k in values if not _blocked(k) and os.environ.get(k, values[k]) != values[k]
    )
    return info


def append_env_value(name: str, value: str) -> Path:
    """Append ``NAME="value"`` to the env file (``COGNEE_ENV_FILE`` honoured),
    creating it owner-only. One line; the value may not hold a newline."""
    if not name or not all(c.isalnum() or c == "_" for c in name):
        raise ValueError("not a variable name")
    if "\n" in value or "\r" in value:
        raise ValueError("one line only")
    path = env_file_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    existing = path.read_text(encoding="utf-8") if path.is_file() else ""
    head = existing if not existing or existing.endswith("\n") else existing + "\n"
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC
    with os.fdopen(os.open(path, flags, 0o600), "w", encoding="utf-8") as handle:
        handle.write(f'{head}{name}="{value}"\n')
    _tighten_permissions(path)
    return path


if __name__ == "__main__":
    import json

    if len(sys.argv) >= 3 and sys.argv[1] == "--append":
        # The value comes on stdin, never on the command line (ps would show it).
        try:
            written = append_env_value(sys.argv[2], sys.stdin.read().strip())
        except Exception as exc:
            print(str(exc), file=sys.stderr)
            sys.exit(1)
        print(written)
        sys.exit(0)
    load_env_file()
    json.dump(env_file_status(), sys.stdout, indent=2)
    print()
