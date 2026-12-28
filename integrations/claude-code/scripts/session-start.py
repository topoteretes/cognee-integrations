#!/usr/bin/env python3
"""Initialize Cognee memory at session start.

Runs on the SessionStart hook. Responsibilities:
  1. Load config (file + env vars)
  2. Compute per-directory session ID
  3. Connect to Cognee Cloud if configured
  4. Configure local LLM if local mode
  5. Register the current Claude session as an active agent connection
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from contextlib import contextmanager
from pathlib import Path

# Add scripts dir to path for config import
sys.path.insert(0, os.path.dirname(__file__))
import _messages
import _windows_runtime
from _logfiles import console_capture_tail as _console_capture_tail
from _logfiles import rotate_if_oversized as _rotate_log_if_oversized
from _logfiles import start_console_capture as _start_console_capture
from _plugin_common import (
    _COGNEE_CACHE_DIR,
    _COGNEE_DATA_DIR,
    _COGNEE_HOME,
    _COGNEE_SYSTEM_DIR,
    _VENV_PYTHON,
    _VENV_READY_MARKER,
    PRESENCE_ABSENT,
    PRESENCE_READY,
    _https_context,
    _is_loopback_host,
    _local_api_url,
    _reexec_into_venv,
    apply_cognee_env,
    clear_server_pidfile,
    coding_server_env,
    ensure_launch_record,
    get_session_key,
    hook_log,
    is_observer_child,
    managed_endpoint_enabled,
    phase_begin,
    phase_end,
    phase_touch,
    pin_coding_memory,
    probe_health,
    quiet_hook_output,
    resolve_session_key_from_payload,
    server_presence,
    server_ready_hint,
    service_url_is_local,
    set_launch_base_url,
    set_session_key,
    touch_activity,
    write_connection_state,
    write_server_pidfile,
)
from _proc import find_host_ancestor_windows
from _proc import pid_alive as _pid_alive
from config import (
    _cloud_http_request,
    _user_id_via_api,
    coding_memory_enabled,
    ensure_cognee_ready,
    ensure_dataset_ready_via_api,
    get_dataset,
    is_cloud_mode,
    load_config,
)

_STATE_DIR = Path.home() / ".cognee-plugin" / "claude-code"
_GLOBAL_STATE_DIR = Path.home() / ".cognee-plugin"
_WATCHER_PID = _STATE_DIR / "watcher.pid"
_WATCHER_STOP = _STATE_DIR / "watcher.stop"
_WATCHER_SCRIPT = Path(__file__).with_name("idle-watcher.py")
_EXIT_WATCHER_SCRIPT = Path(__file__).with_name("exit-watcher.py")
_EXIT_WATCHERS_DIR = _STATE_DIR / "exit-watchers"
# The default local server; ``_local_service_url`` reads the override.
_LOCAL_SERVICE_URL = "http://localhost:8011"
_HEALTH_TIMEOUT_SECONDS = 30
_HEALTH_POLL_SECONDS = 1.0
_SERVER_BOOT_LOCK = _GLOBAL_STATE_DIR / "server-bootstrap.lock"
_SERVER_BOOT_LOCK_STALE_SECONDS = 2 * _HEALTH_TIMEOUT_SECONDS
_SERVER_BOOT_LOCK_WAIT_SECONDS = _HEALTH_TIMEOUT_SECONDS + 5.0
_SERVER_BOOT_LOCK_POLL_SECONDS = 0.2

# Lazy bootstrap: defer server boot + registration to a detached worker so the
# SessionStart hook returns fast and migrations never time out the 15s budget.
_BOOTSTRAP_ARG = "--bootstrap"
_BOOTSTRAP_LOCK = _GLOBAL_STATE_DIR / "server-bootstrap-worker.lock"
_SERVER_BOOT_DEADLINE_SECONDS = float(os.environ.get("COGNEE_SERVER_BOOT_DEADLINE", "") or 600.0)
_BOOTSTRAP_LOCK_STALE_SECONDS = _SERVER_BOOT_DEADLINE_SECONDS + 60.0
# How often the bootstrap worker refreshes the ``setting_up`` phase while it
# boots: well inside the 90 s after which the status surfaces call an active
# phase dead (``_plugin_common._PHASE_STALE_SECONDS``).
_SETTING_UP_HEARTBEAT_SECONDS = 15.0
_LAZY_BOOTSTRAP = os.environ.get("COGNEE_LAZY_BOOTSTRAP", "1").strip().lower() not in (
    "0",
    "false",
    "no",
)

# --- Self-managed cognee install ---------------------------------------------
# The runtime venv is built ONLY from tooling already on the machine. The plugin
# never downloads an installer script or an interpreter: the Claude Code plugin
# directory admits only code that is in the reviewed repository or a package
# pinned to an exact version, so the one thing fetched at setup is
# ``cognee==<_PINNED_COGNEE_VERSION>`` from PyPI. uv is used when the user
# already has it (fast resolver, and it can pick any suitable interpreter on
# the machine); otherwise the stdlib ``venv`` + pip build from a host Python
# 3.10+ (cognee requires 3.10-3.14). Nothing touches the user's PATH or shell
# profile. The hooks themselves need only a stdlib python3 of 3.9+ (SDK-617):
# the host interpreter never imports cognee, it only builds and talks to the venv.
_UV_DIR = _GLOBAL_STATE_DIR / "uv"
_UV_BIN = _UV_DIR / ("uv.exe" if os.name == "nt" else "uv")
# Where earlier plugin versions let uv store a downloaded interpreter. Still
# handed to uv as a *discovery* location so a machine that already has one keeps
# using it; downloads themselves are disabled (UV_PYTHON_DOWNLOADS=never).
_UV_PYTHON_DIR = _GLOBAL_STATE_DIR / "python"
# The interpreter range cognee itself supports (its ``requires-python``): both
# the uv request and the stdlib fallback are bounded by it, so a too-new Python
# (which cognee's wheels would refuse) is skipped the same as a too-old one.
_FALLBACK_VENV_MIN_PYTHON = (3, 10)
_FALLBACK_VENV_MAX_PYTHON = (3, 14)
# A version *range*, not a single minor: lets uv pick whichever cognee-compatible
# interpreter is already installed instead of insisting on one it would have to
# fetch. COGNEE_PLUGIN_PYTHON overrides it (a version, a name, or a path).
_PINNED_PYTHON = os.environ.get("COGNEE_PLUGIN_PYTHON", "") or ">={}.{},<{}.{}".format(
    *_FALLBACK_VENV_MIN_PYTHON, _FALLBACK_VENV_MAX_PYTHON[0], _FALLBACK_VENV_MAX_PYTHON[1] + 1
)
# Interpreter names probed on PATH for that fallback, newest first, when the
# python3 that launched the hook is itself too old: macOS ships 3.9 as
# /usr/bin/python3 while a Homebrew or python.org 3.12 sits beside it.
_HOST_PYTHON_CANDIDATES = (
    "python3.14",
    "python3.13",
    "python3.12",
    "python3.11",
    "python3.10",
    "python3",
    "python",
)
# Written when that fallback is refused; read by the next SessionStart so the
# refusal reaches the user as a systemMessage (the worker that hits it runs
# detached, with nothing it prints visible). Cleared once a venv is ready.
_HOST_PYTHON_MARKER = _GLOBAL_STATE_DIR / "host-python-unsupported.json"
_PINNED_COGNEE_VERSION = "1.6.19"
_INSTALL_TIMEOUT_SECONDS = float(os.environ.get("COGNEE_INSTALL_TIMEOUT", "") or 600.0)

# Maps a configured backend provider env var to the cognee package "extra" that
# provides its driver. A bare `cognee==<version>` install has none of these, so
# the server crashes on first use of any non-default backend (#232): Postgres
# needs psycopg2/asyncpg (via `postgres-binary`), Neo4j needs its driver, a
# local Ollama LLM needs the `ollama` extra, and `fastembed` embeddings need
# their own extra. The env var names are the ones cognee's own config classes
# read (verified against 1.5.3's infrastructure/*/config.py field names, which
# pydantic-settings matches case-insensitively; GRAPH_DATABASE_PROVIDER is even
# explicit there). Values already sit in os.environ by the time the install
# runs: ensure_cognee_installed() calls apply_cognee_env() first, and the
# ~/.cognee/.env file is injected at process start (_env_file.py), so both
# exported and file-configured providers are seen. `postgres`/`pgvector` share
# one driver set, so VECTOR_DB_PROVIDER=pgvector maps to the same extra as
# DB_PROVIDER=postgres rather than a separate one.
_PROVIDER_EXTRAS = (
    ("DB_PROVIDER", {"postgres": "postgres-binary", "postgresql": "postgres-binary"}),
    ("VECTOR_DB_PROVIDER", {"pgvector": "postgres-binary"}),
    ("GRAPH_DATABASE_PROVIDER", {"neo4j": "neo4j"}),
    ("EMBEDDING_PROVIDER", {"fastembed": "fastembed"}),
    ("LLM_PROVIDER", {"ollama": "ollama"}),
)


def _detect_required_extras() -> list:
    """Detect the cognee extras actually needed from the configured backend
    providers, so the install below brings in exactly what's needed instead of
    either a bare install (missing drivers, #232) or unconditionally installing
    every possible extra regardless of what's actually configured."""
    extras: list[str] = []
    for env_var, mapping in _PROVIDER_EXTRAS:
        value = os.environ.get(env_var, "").strip().lower()
        extra = mapping.get(value)
        if extra and extra not in extras:
            extras.append(extra)
    return extras


def _cognee_install_spec(version: str = "") -> str:
    """The pip requirement to install: cognee at ``version`` (the pin when not
    given), plus the extras the configured providers need."""
    version = version or _PINNED_COGNEE_VERSION
    extras = ",".join(_detect_required_extras())
    return f"cognee[{extras}]=={version}" if extras else f"cognee=={version}"


def _release(version: str) -> tuple[int, ...]:
    """The numeric release of a version string: "1.6.13.dev1" and "1.6.13+local"
    -> (1, 6, 13); () when it has none."""
    match = re.match(r"\s*v?(\d+(?:\.\d+)*)", str(version or ""))
    return tuple(int(part) for part in match.group(1).split(".")) if match else ()


def _newer_than_pin(version: str) -> bool:
    """True when ``version`` is a release above _PINNED_COGNEE_VERSION.

    The venv is shared with the other Cognee plugins, and another plugin's
    newer pin may already have migrated the database: an older cognee then
    finds a revision it does not know and its server does not start. So the
    venv is never moved down to this plugin's pin.
    """
    release = _release(version)
    return bool(release) and release > _release(_PINNED_COGNEE_VERSION)


# Install single-flight. Distinct from the server boot lock (which is short, on
# the assumption a boot completes in ~a minute): a cold cognee install can take
# minutes, so concurrent sessions must NOT install into the same venv at once.
_VENV_INSTALL_LOCK = _GLOBAL_STATE_DIR / "venv-install.lock"
_VENV_INSTALL_LOCK_STALE_SECONDS = _INSTALL_TIMEOUT_SECONDS + 60.0
_VENV_INSTALL_WAIT_SECONDS = _INSTALL_TIMEOUT_SECONDS + 60.0
_VENV_INSTALL_POLL_SECONDS = 0.5


def _find_uv() -> str:
    """Locate a uv that is already on the machine: the copy an earlier plugin
    version left under ~/.cognee-plugin, then anything on PATH. Never fetched."""
    if _UV_BIN.exists():
        return str(_UV_BIN)
    found = shutil.which("uv")
    return found or ""


def _host_python_version(python: str) -> tuple:
    """``(major, minor)`` of an interpreter on disk, or ``()`` if it cannot run."""
    try:
        out = subprocess.run(
            [python, "-c", "import sys; print('%d.%d' % sys.version_info[:2])"],
            capture_output=True,
            text=True,
            timeout=15,
            check=True,
        ).stdout.strip()
        major, minor = out.split(".")
        return (int(major), int(minor))
    except Exception:
        return ()


def _cognee_supports(version: tuple) -> bool:
    """Whether a ``(major, minor)`` falls inside cognee's supported range."""
    if not version:
        return False
    return _FALLBACK_VENV_MIN_PYTHON <= tuple(version[:2]) <= _FALLBACK_VENV_MAX_PYTHON


def _find_host_python() -> str:
    """A Python inside cognee's supported range (3.10-3.14) already installed on
    this machine, or '' when there is none.

    Used by the stdlib ``venv`` fallback. The interpreter running this hook is
    tried first (no subprocess), then the versioned names on PATH, newest first.
    Nothing is downloaded: a miss is reported by ``_refuse_fallback_venv``.
    """
    if _cognee_supports(tuple(sys.version_info[:2])):
        return sys.executable
    seen = {sys.executable}
    for name in _HOST_PYTHON_CANDIDATES:
        found = shutil.which(name)
        if not found or found in seen:
            continue
        seen.add(found)
        if _cognee_supports(_host_python_version(found)):
            return found
    return ""


def _host_python_label() -> str:
    """``<sys.executable> (Python X.Y.Z)`` — names the interpreter a user must replace."""
    return "{} (Python {}.{}.{})".format(sys.executable, *sys.version_info[:3])


def _refuse_fallback_venv() -> None:
    """Report the missing server interpreter through stderr, the log and SessionStart."""
    if _windows_runtime.WINDOWS:
        _record_python_refusal(_windows_runtime.requirement(), "3.14.11", _windows_runtime.REQUIRED)
        return
    message = _messages.line(
        "cannot start the local Cognee server. Cognee requires Python 3.10 or "
        "newer (up to 3.14), and no such interpreter is installed on this machine: the hook "
        "runs under {}, none of {} on PATH qualifies, and the plugin does not download "
        "interpreters. Install Python 3.10+ (python.org, Homebrew, or `uv python install "
        "3.12` if you use uv), then start a new session. Cloud mode (COGNEE_BASE_URL) has no "
        "such requirement.".format(_host_python_label(), "/".join(_HOST_PYTHON_CANDIDATES[:5]))
    )
    _record_python_refusal(
        message,
        "{}.{}".format(*_FALLBACK_VENV_MIN_PYTHON),
        "{}.{}-{}.{}".format(*_FALLBACK_VENV_MIN_PYTHON, *_FALLBACK_VENV_MAX_PYTHON),
    )


def _record_python_refusal(message: str, required: str, supported: str) -> None:
    detail = {
        "python": sys.executable,
        "version": "{}.{}.{}".format(*sys.version_info[:3]),
        "required": required,
        "supported": supported,
    }
    hook_log("host_python_too_old_for_venv", detail)
    print(message, file=sys.stderr)
    try:
        _HOST_PYTHON_MARKER.parent.mkdir(parents=True, exist_ok=True)
        _HOST_PYTHON_MARKER.write_text(
            json.dumps({"message": message, "updated_at": time.time(), **detail}),
            encoding="utf-8",
        )
    except Exception as exc:
        hook_log("host_python_marker_write_failed", {"error": str(exc)[:200]})


def _apply_telemetry_notice(output: dict) -> dict:
    """Tell the user once (systemMessage) what the usage telemetry sends and
    how to turn it off. ``_telemetry`` queues no event before this has been
    shown, and none for the session that shows it, so an install that updates
    is told first and can turn it off before anything is sent.

    With telemetry off, it says instead when the running local server was
    started with telemetry on and still sends the SDK's events
    (``_telemetry.server_note``)."""
    try:
        import _telemetry

        message = _telemetry.first_run_notice() or _telemetry.server_note()
    except Exception as exc:
        hook_log("telemetry_send_failed", {"error": str(exc)[:200]})
        return output
    if not message:
        return output
    result = dict(output or {})
    hso = dict(result.get("hookSpecificOutput") or {})
    hso.setdefault("hookEventName", "SessionStart")
    existing = str(hso.get("systemMessage") or "").strip()
    hso["systemMessage"] = f"{existing}\n\n{message}" if existing else message
    result["hookSpecificOutput"] = hso
    top = str(result.get("systemMessage") or "").strip()
    result["systemMessage"] = f"{top}\n\n{message}" if top else message
    return result


def _send_session_started(payload: dict) -> None:
    """``Plugin Session Started`` (``_telemetry``); after the hook's output, and
    it only queues, so the session never waits on it. A failure, the import of
    the module included, never reaches the hook."""
    try:
        import _telemetry

        _telemetry.session_started(str(payload.get("source") or ""))
    except Exception as exc:
        hook_log("telemetry_send_failed", {"error": str(exc)[:200]})


def _apply_key_limit_warning(output: dict) -> dict:
    """Warn (systemMessage) while this machine runs on the personal key because
    the server refused it a key of its own: the plugin's agent is full (409).

    Read from a marker so a detached bootstrap's verdict reaches the user too —
    on the next launch — and repeated every launch until a key is provisioned.
    """
    from _plugin_common import key_limit_message

    message = key_limit_message()
    if not message:
        return output
    result = dict(output or {})
    hso = dict(result.get("hookSpecificOutput") or {})
    hso.setdefault("hookEventName", "SessionStart")
    existing = str(hso.get("systemMessage") or "").strip()
    hso["systemMessage"] = f"{existing}\n\n{message}" if existing else message
    result["hookSpecificOutput"] = hso
    top = str(result.get("systemMessage") or "").strip()
    result["systemMessage"] = f"{top}\n\n{message}" if top else message
    return result


def _apply_host_python_warning(output: dict) -> dict:
    """Report the local server requirement only for plugin-managed sessions."""
    try:
        if not _HOST_PYTHON_MARKER.exists():
            return output
        config = load_config()
        url = config.get("base_url") or ""
        if (is_cloud_mode(config) and not (url and _is_local_url(url))) or managed_endpoint_enabled(
            config
        ):
            return output
        message = str(
            json.loads(_HOST_PYTHON_MARKER.read_text(encoding="utf-8")).get("message") or ""
        )
    except Exception as exc:
        hook_log("host_python_marker_read_failed", {"error": str(exc)[:200]})
        return output
    if not message:
        return output
    result = dict(output or {})
    hso = dict(result.get("hookSpecificOutput") or {})
    hso.setdefault("hookEventName", "SessionStart")
    existing = str(hso.get("systemMessage") or "").strip()
    hso["systemMessage"] = "{}\n\n{}".format(existing, message) if existing else message
    result["hookSpecificOutput"] = hso
    # Also at the top level: that is where Claude Code documents the universal
    # ``systemMessage`` field, and where the Antigravity adapter reads it.
    top = str(result.get("systemMessage") or "").strip()
    result["systemMessage"] = "{}\n\n{}".format(top, message) if top else message
    return result


def _install_failure(via: str, exc: BaseException) -> dict:
    """hook.log detail for a failed venv build: the exception and the tail of
    what uv / pip said. CalledProcessError's str() is just the command and exit
    status; the reason (no matching interpreter, disk quota, resolver error) is
    only in stderr, and without it a failed build on a new runner image or a
    new OS cannot be diagnosed from the log alone."""
    stderr = getattr(exc, "stderr", "") or ""
    if isinstance(stderr, bytes):
        stderr = stderr.decode("utf-8", "replace")
    return {"via": via, "error": str(exc)[:300], "stderr": str(stderr).strip()[-300:]}


def _server_python() -> Path:
    # Another plugin may have switched runtimes while this worker waited for a lock.
    if _windows_runtime.WINDOWS:
        return _windows_runtime.active_dir(_GLOBAL_STATE_DIR) / "Scripts" / "python.exe"
    return _VENV_PYTHON


def _venv_cognee_version() -> str:
    """Installed cognee version inside the plugin venv, or '' if unimportable."""
    python = _server_python()
    if not python.exists():
        return ""
    try:
        out = subprocess.run(
            [
                str(python),
                "-c",
                "import importlib.metadata as m; print(m.version('cognee'))",
            ],
            capture_output=True,
            text=True,
            timeout=30,
        )
        if out.returncode == 0:
            return out.stdout.strip()
    except Exception as exc:
        hook_log("cognee_version_probe_failed", {"error": str(exc)[:200]})
    return ""


# One distribution per extra whose presence in the venv proves that extra's
# drivers are installed (verified against cognee 1.6.19's optional-dependencies:
# fastembed and codegraph are empty extras there, their packages being core).
# Probing the venv is deliberately preferred over recording installed extras in
# venv-ready.json: that marker is shared with plugins that don't know about
# extras (codex/openclaw), whose rewrites would wipe the record and force a
# reinstall on every cold boot after theirs — the exact churn skip-at-pin
# exists to avoid. `asyncpg` is common to the `postgres` and `postgres-binary`
# extras, so either variant satisfies the postgres-binary requirement.
_EXTRA_SENTINEL_DISTS = {
    "postgres-binary": "asyncpg",
    "neo4j": "neo4j",
    "fastembed": "fastembed",
    "ollama": "transformers",
}


def _venv_missing_extras(extras: list) -> list:
    """Which of the required extras' driver packages are absent from the venv.

    Ground truth for the skip-at-pin gate: the venv being at the pinned cognee
    version says nothing about extras — a provider configured AFTER the venv
    was built (or a bare install done by an extras-unaware plugin sharing this
    venv) leaves the pin satisfied but the drivers missing, and #232 comes
    right back. Fails soft (reports nothing missing, logged) on probe errors:
    a venv broken enough to fail this probe also fails the version probe, and
    the install path handles that.
    """
    if not extras:
        return []
    python = _server_python()
    if not python.exists():
        return list(extras)
    dists = [_EXTRA_SENTINEL_DISTS[extra] for extra in extras]
    try:
        out = subprocess.run(
            [
                str(python),
                "-c",
                "import importlib.metadata as m, sys\n"
                "for d in sys.argv[1:]:\n"
                "    try:\n"
                "        m.version(d)\n"
                "    except Exception:\n"
                "        print(d)",
                *dists,
            ],
            capture_output=True,
            text=True,
            timeout=30,
        )
        if out.returncode != 0:
            hook_log("extras_probe_failed", {"stderr": out.stderr[:200]})
            return []
        missing_dists = set(out.stdout.split())
        return [extra for extra, dist in zip(extras, dists) if dist in missing_dists]
    except Exception as exc:
        hook_log("extras_probe_failed", {"error": str(exc)[:200]})
        return []


def _write_venv_ready(version: str, python: Path | None = None) -> None:
    python = python or _server_python()
    try:
        payload = {
            "cognee_version": version,
            "python": str(python),
            "updated_at": time.time(),
        }
        tmp = _VENV_READY_MARKER.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(payload), encoding="utf-8")
        os.replace(tmp, _VENV_READY_MARKER)
    except Exception as exc:
        hook_log("venv_ready_write_failed", {"error": str(exc)[:200]})
    try:
        # A usable venv exists, so the host-python refusal (if any) is moot.
        _HOST_PYTHON_MARKER.unlink(missing_ok=True)
    except Exception as exc:
        hook_log("host_python_marker_unlink_failed", {"error": str(exc)[:200]})


def ensure_cognee_installed(timeout: float = _INSTALL_TIMEOUT_SECONDS) -> bool:
    """Ensure the plugin venv exists and holds the pinned cognee version.

    Called from the server-boot critical section (so it is already
    single-flighted) and only at boot points where the server is POSITIVELY
    absent (see server_presence) — a merely unresponsive server may be busy and
    still holding the graph store's file lock, and upgrading the venv under it
    corrupts the databases. Installs the exact pinned version
    (_PINNED_COGNEE_VERSION) so the server's FastAPI lifespan migrations run on
    a known-good release, plus the extras the configured backend providers
    need (_cognee_install_spec, #232). A venv already NEWER than the pin is
    kept, never downgraded (_newer_than_pin): the database may be migrated past
    what the pin knows.

    An offline install can reuse a working Cognee release. Windows always
    requires a patched interpreter, even for an existing Cognee installation.
    """
    apply_cognee_env()
    for directory in (_COGNEE_SYSTEM_DIR, _COGNEE_DATA_DIR, _COGNEE_CACHE_DIR):
        try:
            directory.mkdir(parents=True, exist_ok=True)
        except Exception as exc:
            hook_log(
                "cognee_data_dir_mkdir_failed", {"dir": str(directory), "error": str(exc)[:200]}
            )

    owner = f"install:{os.getpid()}"
    acquired = False
    deadline = time.monotonic() + _VENV_INSTALL_WAIT_SECONDS
    try:
        _VENV_INSTALL_LOCK.parent.mkdir(parents=True, exist_ok=True)
        while True:
            now = time.time()
            if _VENV_INSTALL_LOCK.exists():
                stale = False
                try:
                    raw = json.loads(_VENV_INSTALL_LOCK.read_text(encoding="utf-8"))
                    pid = int(raw.get("pid", 0) or 0)
                    created_at = float(raw.get("created_at", 0) or 0)
                    stale = (not _pid_alive(pid)) or (
                        now - created_at > _VENV_INSTALL_LOCK_STALE_SECONDS
                    )
                except Exception:
                    stale = True
                if stale:
                    try:
                        _VENV_INSTALL_LOCK.unlink()
                    except Exception as exc:
                        hook_log("venv_install_lock_unlink_failed", {"error": str(exc)[:200]})

            try:
                fd = os.open(str(_VENV_INSTALL_LOCK), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                with os.fdopen(fd, "w", encoding="utf-8") as fh:
                    json.dump({"owner": owner, "pid": os.getpid(), "created_at": now}, fh)
                acquired = True
                break
            except FileExistsError:
                # While a Windows upgrade is staged the old venv can still satisfy
                # the package pin. Wait for the installer to publish its choice.
                if _windows_runtime.WINDOWS:
                    if time.monotonic() >= deadline:
                        return False
                    time.sleep(_VENV_INSTALL_POLL_SECONDS)
                    continue
                # Another process owns the install. Don't install concurrently —
                # wait for it to produce a usable venv, then reuse it. The venv
                # must satisfy our extras too: the other installer may be an
                # extras-unaware plugin doing a bare install, in which case we
                # keep waiting for the lock and add the drivers ourselves.
                waited = _venv_cognee_version()
                if (
                    waited == _PINNED_COGNEE_VERSION or _newer_than_pin(waited)
                ) and not _venv_missing_extras(_detect_required_extras()):
                    return True
                if time.monotonic() >= deadline:
                    return bool(_venv_cognee_version())
                time.sleep(_VENV_INSTALL_POLL_SECONDS)

        # Already at the pin AND holding the configured providers' drivers:
        # there is nothing to install, so do not touch the venv. The install
        # used to run unconditionally at every cold boot; on a machine where
        # two plugins with different pins share this venv that made each boot
        # flip the version back and forth — and a `pip install` is a mutation
        # window the shared runtime is better off without. The version alone
        # is not enough, though: a provider configured after the venv was
        # built leaves the pin satisfied with its drivers missing (#232), so
        # extras are probed too and a miss falls through to the install.
        # The marker is (re)written so every plugin reading it sees the truth.
        current = _venv_cognee_version()
        required_extras = _detect_required_extras()
        missing_extras = _venv_missing_extras(required_extras)
        python = _server_python()
        # Check the actual server interpreter before reusing a pinned or newer
        # Cognee. The hook can run on a different Python from the server.
        setup_python = ""
        if _windows_runtime.WINDOWS and not _windows_runtime.compatible(python):
            setup_python = _windows_runtime.find_installed(_find_uv())
            if not setup_python:
                _refuse_fallback_venv()
                return False
            # A hook may still be using the original venv. Build beside it and
            # publish the replacement only after verifying its packages.
            if python.is_file():
                python = _GLOBAL_STATE_DIR / _windows_runtime.UPGRADE_DIR / "Scripts" / "python.exe"

        if current == _PINNED_COGNEE_VERSION and not setup_python:
            if not missing_extras:
                _write_venv_ready(current)
                hook_log(
                    "cognee_install_skipped_at_pin",
                    {"version": current, "extras": required_extras},
                )
                return True
            hook_log("cognee_extras_missing_at_pin", {"missing": missing_extras})

        # Newer than the pin: another Cognee plugin installed it, and its server
        # may already have migrated the database past what the pin knows. Keep
        # it (adding only missing drivers, at that version) rather than going
        # back to the pin, which would leave the server unable to start.
        install_version = _PINNED_COGNEE_VERSION
        if _newer_than_pin(current):
            if not missing_extras and not setup_python:
                _write_venv_ready(current)
                hook_log(
                    "cognee_install_skipped_newer",
                    {"version": current, "pin": _PINNED_COGNEE_VERSION, "extras": required_extras},
                )
                return True
            install_version = current
            if missing_extras:
                hook_log(
                    "cognee_extras_missing_at_newer",
                    {"version": current, "pin": _PINNED_COGNEE_VERSION, "missing": missing_extras},
                )

        uv = _find_uv()
        venv_dir = python.parent.parent
        venv_present = python.exists()
        installed = False

        def check_target() -> None:
            # Validate the actual venv before adding Cognee, including on a retry.
            if setup_python and not _windows_runtime.compatible(python):
                raise RuntimeError("Windows server environment requires Python >=3.14.11,<3.15")

        if uv:
            env = os.environ.copy()
            # uv must never fetch an interpreter: the runtime is built from what
            # is already installed (no binaries downloaded at setup). The install
            # dir is passed only so an interpreter an earlier plugin version put
            # there is still discovered.
            env["UV_PYTHON_DOWNLOADS"] = "never"
            env.setdefault("UV_PYTHON_INSTALL_DIR", str(_UV_PYTHON_DIR))
            try:
                if not venv_present:
                    subprocess.run(
                        [
                            uv,
                            "venv",
                            str(venv_dir),
                            "--python",
                            setup_python or _PINNED_PYTHON,
                        ],
                        env=env,
                        cwd=str(_GLOBAL_STATE_DIR),
                        check=True,
                        capture_output=True,
                        text=True,
                        timeout=timeout,
                    )
                check_target()
                subprocess.run(
                    [
                        uv,
                        "pip",
                        "install",
                        "--upgrade",
                        "--python",
                        str(python),
                        _cognee_install_spec(install_version),
                    ],
                    env=env,
                    cwd=str(_GLOBAL_STATE_DIR),
                    check=True,
                    capture_output=True,
                    text=True,
                    timeout=timeout,
                )
                installed = True
            except Exception as exc:
                hook_log("cognee_install_failed", _install_failure("uv", exc))

        if not installed and (
            not python.exists()
            or (_windows_runtime.WINDOWS and not uv and (setup_python or not current))
        ):
            # Fallback: stdlib venv + pip, from a Python 3.10+ already on the
            # machine. Reached when there is no uv, or when uv could not find a
            # suitable interpreter (it is not allowed to download one). The venv
            # inherits the host interpreter, so cognee's floor (3.10-3.14) must
            # hold for it; the hooks run on any 3.9+, so probe explicitly rather
            # than build a venv cognee could never install into.
            host_python = setup_python or _find_host_python()
            if not host_python:
                _refuse_fallback_venv()
                return False
            try:
                if not python.exists():
                    subprocess.run(
                        [host_python, "-m", "venv", str(venv_dir)],
                        check=True,
                        capture_output=True,
                        text=True,
                        timeout=timeout,
                    )
                check_target()
                subprocess.run(
                    [
                        str(python),
                        "-m",
                        "pip",
                        "install",
                        "--upgrade",
                        _cognee_install_spec(install_version),
                    ],
                    check=True,
                    capture_output=True,
                    text=True,
                    timeout=timeout,
                )
                installed = True
            except Exception as exc:
                hook_log("cognee_install_failed", _install_failure("venv_pip", exc))

        if setup_python:
            # Never start the old Windows interpreter if staging or publication fails.
            if not installed:
                return False
            drivers = [_EXTRA_SENTINEL_DISTS[extra] for extra in required_extras]
            if not _windows_runtime.verified(python, install_version, drivers):
                hook_log("cognee_venv_unusable", {"venv_python": str(python)})
                return False
            _write_venv_ready(install_version, python)
            if _server_python() != python:
                return False
            hook_log(
                "cognee_install_ready",
                {"version": install_version, "extras": required_extras, "python": str(python)},
            )
            return True

        version = _venv_cognee_version()
        if not version:
            hook_log("cognee_venv_unusable", {"venv_python": str(python)})
            return False
        _write_venv_ready(version)
        hook_log("cognee_install_ready", {"version": version, "extras": required_extras})
        return True
    finally:
        if acquired:
            try:
                _VENV_INSTALL_LOCK.unlink()
            except Exception as exc:
                hook_log("venv_install_lock_release_failed", {"error": str(exc)[:200]})


def _parse_host_port(url: str) -> tuple[str, int]:
    parsed = urllib.parse.urlparse(url if "://" in url else f"http://{url}")
    return (parsed.hostname or "localhost"), (parsed.port or 8011)


def _is_local_url(url: str) -> bool:
    """True if the URL points at this machine (so we may boot a server on it)."""
    host, _ = _parse_host_port(url)
    return host in ("localhost", "127.0.0.1", "0.0.0.0", "::1")


def _with_scheme(url: str) -> str:
    """Ensure the URL has a scheme so urllib + downstream HTTP helpers accept it."""
    url = str(url or "").strip()
    if url and "://" not in url:
        url = f"http://{url}"
    return url.rstrip("/")


def _local_service_url() -> str:
    """The local server this session boots and registers on.

    ``COGNEE_LOCAL_API_URL`` (``COGNEE_BASE_URL`` is ``config["base_url"]`` and is
    read before this), else the default: the order every hook resolves it in
    (``_plugin_common._local_api_url``). A session that points the hooks at another
    local port must register there too, or the hooks talk to one server and the
    session identity lives on another.
    """
    return _with_scheme(_local_api_url() or _LOCAL_SERVICE_URL)


def _health_url(service_url: str) -> str:
    return f"{_with_scheme(service_url or _local_service_url())}/health"


def _health_ok(url: str = "", timeout: float = 2.0) -> bool:
    url = url or _health_url("")
    try:
        with urllib.request.urlopen(url, timeout=timeout, context=_https_context()) as response:
            return response.status == 200
    except (urllib.error.URLError, TimeoutError, OSError):
        return False


def _wait_for_health(deadline_seconds: float, health_url: str = "") -> bool:
    """Poll /health until the server is serving or the deadline elapses.

    Used by bootstrap workers that did not win the boot single-flight: they
    don't spawn uvicorn, they just wait for whichever worker did to finish
    booting (including migrations) before registering.
    """
    health_url = health_url or _health_url("")
    deadline = time.monotonic() + deadline_seconds
    while True:
        if _health_ok(health_url):
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(_HEALTH_POLL_SECONDS)


class ServerPresentError(RuntimeError):
    """A server exists but does not serve, so none was installed or started over it."""


def _wait_or_boot_once_absent(config: dict, service_url: str, deadline_seconds: float) -> bool:
    """``_wait_for_health`` for a worker whose boot was refused over a live server.

    That server may be shutting down. Nobody else starts one when it is gone, so
    this does. A boot that fails for another reason is not repeated.
    """
    health_url = _health_url(service_url)
    deadline = time.monotonic() + deadline_seconds
    while not _health_ok(health_url):
        if time.monotonic() >= deadline:
            return False
        if server_presence(service_url, confirm_absent=False)[0] == PRESENCE_ABSENT:
            with _bootstrap_singleflight() as acquired:
                if acquired:
                    try:
                        # The full time: a server given up on while it starts stays idle.
                        _ensure_local_server_running(
                            config, health_timeout=_SERVER_BOOT_DEADLINE_SECONDS
                        )
                    except ServerPresentError:
                        pass  # another one appeared: keep waiting
                    except Exception as exc:
                        hook_log("server_bootstrap_warning", {"error": str(exc)[:200]})
                        return _wait_for_health(deadline - time.monotonic(), health_url)
        time.sleep(_HEALTH_POLL_SECONDS)
    return True


def _ensure_local_server_running(
    config: dict, health_timeout: float = _HEALTH_TIMEOUT_SECONDS
) -> None:
    # Target the configured local URL (any port) or the default; boot uvicorn on
    # that URL's port if it's not already serving.
    service_url = _with_scheme(config.get("base_url", "") or _local_service_url())
    health_url = _health_url(service_url)
    _, port = _parse_host_port(service_url)

    def _ready() -> None:
        config["base_url"] = service_url
        pin_coding_memory()
        os.environ["COGNEE_BASE_URL"] = service_url

    if _health_ok(health_url):
        _ready()
        return

    # A missed probe is NOT absence: a server that is busy (cognifying, event
    # loop saturated) misses the health deadline exactly like a dead one, but
    # only a dead one may be installed/booted over — a busy server still holds
    # the graph store's file lock, and upgrading + migrating under it corrupts
    # the databases (2026-08-13 incident). Only a positively-absent verdict
    # from the full-evidence presence check licenses going further.
    def _require_absent(stage: str) -> bool:
        """True when the server turned out to be serving (caller returns);
        raises unless it is positively absent."""
        verdict, evidence = server_presence(service_url, confirm_absent=(stage == "pre_install"))
        if verdict == PRESENCE_READY:
            return True
        if verdict != PRESENCE_ABSENT:
            hook_log(
                "boot_refused_server_present",
                {"stage": stage, "verdict": verdict, **evidence},
            )
            raise ServerPresentError(
                f"server at {service_url} is present but not serving "
                f"(verdict={verdict}, stage={stage}); refusing to install or boot over it"
            )
        return False

    if _require_absent("pre_install"):
        _ready()
        return

    if managed_endpoint_enabled(config):
        # Hard stop at the single spawn/install choke point so no call path —
        # present or future — can boot a shadow server over a managed endpoint.
        hook_log("managed_endpoint_boot_refused", {"base_url": service_url})
        raise RuntimeError(
            f"managed Cognee endpoint {service_url} is unreachable and "
            "COGNEE_MANAGED_ENDPOINT forbids booting a local fallback server"
        )

    # The server is positively absent and we're at a boot point: ensure the
    # venv holds the latest cognee BEFORE booting, so the server's lifespan
    # migrations run on the upgraded code. Single-flighted on its own (long)
    # lock, separate from the short boot lock below, since a cold install can
    # take minutes.
    if not ensure_cognee_installed():
        raise RuntimeError("cognee runtime unavailable (install/upgrade failed)")

    # A cold install can take minutes — long enough for the world to change.
    # Re-verify the premise before proceeding to the boot lock.
    if _require_absent("post_install"):
        _ready()
        return

    owner = f"session-start:{os.getpid()}"
    acquired = False
    deadline = time.monotonic() + _SERVER_BOOT_LOCK_WAIT_SECONDS
    try:
        _SERVER_BOOT_LOCK.parent.mkdir(parents=True, exist_ok=True)
        while True:
            now = time.time()
            if _SERVER_BOOT_LOCK.exists():
                stale = False
                try:
                    raw = json.loads(_SERVER_BOOT_LOCK.read_text(encoding="utf-8"))
                    pid = int(raw.get("pid", 0) or 0)
                    created_at = float(raw.get("created_at", 0) or 0)
                    stale = (not _pid_alive(pid)) or (
                        now - created_at > _SERVER_BOOT_LOCK_STALE_SECONDS
                    )
                except Exception:
                    stale = True
                if stale:
                    try:
                        _SERVER_BOOT_LOCK.unlink()
                        hook_log("server_bootstrap_lock_stale_reaped", {"owner": owner})
                    except Exception as exc:
                        hook_log("server_bootstrap_lock_unlink_failed", {"error": str(exc)[:200]})

            try:
                fd = os.open(str(_SERVER_BOOT_LOCK), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                with os.fdopen(fd, "w", encoding="utf-8") as fh:
                    json.dump({"owner": owner, "pid": os.getpid(), "created_at": now}, fh)
                acquired = True
                hook_log("server_bootstrap_lock_acquired", {"owner": owner})
                break
            except FileExistsError:
                if _health_ok(health_url):
                    _ready()
                    return
                if time.monotonic() >= deadline:
                    raise RuntimeError("server bootstrap lock timeout")
                time.sleep(_SERVER_BOOT_LOCK_POLL_SECONDS)

        # Final re-check under the lock: waiting for it may have taken a while,
        # and only a still-absent server may be spawned over the port.
        if _require_absent("in_lock"):
            _ready()
            return

        # An older plugin can change the shared ready marker while we wait for
        # the boot lock. Validate and launch the same executable under the lock.
        server_python = _server_python()
        if (
            _windows_runtime.WINDOWS
            and server_python.is_file()
            and not _windows_runtime.compatible(server_python)
        ):
            _refuse_fallback_venv()
            raise RuntimeError("The selected Windows server Python changed during startup")

        server_env = os.environ.copy()
        # Data-dir pins + CACHING are already in os.environ via apply_cognee_env(),
        # so the copy carries them to the server process.
        # Run in agent mode: the server tears itself down once all registered
        # agents disconnect.
        server_env["COGNEE_AGENT_MODE"] = "true"
        coding_server_env(server_env)
        # cognee >= 1.6.0 creates the default user at startup only when
        # DEFAULT_USER_PASSWORD is set, and never rewrites a stored password. Hand
        # the server the well-known local credentials so a fresh install gets the
        # same default user it always had and the owner-key bootstrap below can log
        # in. The server binds localhost only. setdefault: an operator's own
        # DEFAULT_USER_* export wins. COGNEE_USER_EMAIL/COGNEE_USER_PASSWORD still
        # pick the user the plugin logs in as; a non-default user must already exist.
        server_env.setdefault("DEFAULT_USER_EMAIL", _LOCAL_DEFAULT_USER_EMAIL)
        server_env.setdefault("DEFAULT_USER_PASSWORD", _LOCAL_DEFAULT_USER_PASSWORD)
        # The server's console output must not inherit this worker's stdio
        # (bootstrap.log — that is how it reached gigabytes: every line the
        # server printed for as long as it ran), but it must not vanish either:
        # a boot that dies before cognee opens its own log (import error,
        # broken venv, port bind) explains itself only on stderr. So it goes to
        # a capture pump that keeps the first megabyte of each boot in
        # server-console.log (previous boot in .1) and discards the rest.
        console_log = _STATE_DIR / "server-console.log"
        pump = _start_console_capture(console_log)
        if pump is None:
            hook_log("server_console_capture_unavailable", {"path": str(console_log)})
        server_proc = subprocess.Popen(
            [
                str(server_python),
                "-m",
                "uvicorn",
                "cognee.api.client:app",
                "--port",
                str(port),
                # A shutdown waits this long for running requests, then cancels them.
                # Without a limit, one that never ends keeps the server alive with no
                # port, and no other server is started beside it (#812).
                "--timeout-graceful-shutdown",
                "300",
            ],
            # Import the installed runtime even when the host opened a Cognee checkout.
            cwd=str(server_python.parent.parent),
            env=server_env,
            stdin=subprocess.DEVNULL,
            stdout=pump.stdin if pump else subprocess.DEVNULL,
            stderr=subprocess.STDOUT if pump else subprocess.DEVNULL,
            start_new_session=True,
        )
        if pump is not None and pump.stdin is not None:
            pump.stdin.close()  # the server holds the write end now
        # Presence evidence for future boot points: covers the spawn-to-bind
        # window where neither the health probe nor the TCP listener sees it.
        write_server_pidfile(
            port,
            server_proc.pid,
            version=_PINNED_COGNEE_VERSION,
            llm_observer=server_env.get("COGNEE_LLM_OBSERVER_ACTIVE", "") == "1",
            coding_memory=server_env.get("DISTILLATION_MODE", "").strip().lower() == "coding",
            telemetry=not server_env.get("TELEMETRY_DISABLED")
            and server_env.get("ENV") not in ("test", "dev"),
        )

        health_deadline = time.monotonic() + health_timeout
        while time.monotonic() < health_deadline:
            if _health_ok(health_url):
                _ready()
                return
            exit_code = server_proc.poll()
            if exit_code is not None:
                clear_server_pidfile(port)
                # An immediate exit is usually a failed port bind — something
                # claimed the port between our absence check and the spawn. If
                # that something is serving, connect to it instead of failing.
                if _health_ok(health_url):
                    _ready()
                    return
                tail = _console_capture_tail(console_log)
                hook_log(
                    "server_exited_before_healthy", {"rc": exit_code, "console_tail": tail[-600:]}
                )
                raise RuntimeError(
                    f"server process exited (rc={exit_code}) before becoming "
                    f"healthy at {health_url}; console: {console_log}"
                    + (f"\n{tail}" if tail else "")
                )
            time.sleep(_HEALTH_POLL_SECONDS)

        raise RuntimeError(
            f"Cognee server did not become healthy at {health_url} within {health_timeout}s; "
            f"console: {console_log}; server log: newest file in {_COGNEE_HOME / 'logs'}"
        )
    finally:
        if acquired:
            try:
                _SERVER_BOOT_LOCK.unlink()
                hook_log("server_bootstrap_lock_released", {"owner": owner})
            except Exception as exc:
                hook_log("server_bootstrap_lock_release_failed", {"error": str(exc)[:200]})


def _normalize_service_url(service_url: str) -> str:
    return str(service_url or "").strip().rstrip("/")


# The credentials a server booted by this plugin is given (DEFAULT_USER_EMAIL /
# DEFAULT_USER_PASSWORD) and the ones config.py logs in with by default. They
# must agree, or a fresh install cannot mint its owner API key.
_LOCAL_DEFAULT_USER_EMAIL = "default_user@example.com"
_LOCAL_DEFAULT_USER_PASSWORD = "default_password"
_NO_PASSWORD_MARKER = "does not have a password"
_BAD_CREDENTIALS_MARKER = "LOGIN_BAD_CREDENTIALS"


def _login_failure_message(status: int, body: str) -> str:
    """One actionable sentence for a failed default-user login.

    cognee >= 1.6.0 creates the default user without a password unless the server
    was started with DEFAULT_USER_PASSWORD, and logging into such a user answers
    400 "does not have a password". A server this plugin boots gets the variable
    itself, so that answer means an externally managed server, whose environment
    the plugin cannot set.
    """
    head = f"default-user login failed ({status}: {body[:200]})."
    if status == 400 and _NO_PASSWORD_MARKER in body:
        return (
            f"{head} The server's default user has no password: cognee >= 1.6.0 "
            "creates none unless the server is started with DEFAULT_USER_PASSWORD set. "
            "Start the server with DEFAULT_USER_PASSWORD set to the same value as "
            "COGNEE_USER_PASSWORD, or set COGNEE_API_KEY to skip the login."
        )
    if status == 400 and _BAD_CREDENTIALS_MARKER in body:
        return (
            f"{head} The server rejected COGNEE_USER_EMAIL/COGNEE_USER_PASSWORD; point "
            "them at a user that exists on that server, or set COGNEE_API_KEY."
        )
    return f"{head} Set COGNEE_USER_EMAIL/COGNEE_USER_PASSWORD correctly, or set COGNEE_API_KEY."


async def _login_default_user_for_owner_api_key(service_url: str, config: dict) -> str:
    from _api_key_guard import is_cognee_cloud_url

    if is_cognee_cloud_url(service_url):
        raise RuntimeError("Cognee Cloud requires COGNEE_API_KEY (password login is not supported)")
    base = _normalize_service_url(service_url)
    email = config.get("user_email", "")
    password = config.get("user_password", "")

    status, body = _cloud_http_request(
        f"{base}/api/v1/auth/login",
        method="POST",
        form_body={"username": email, "password": password},
        timeout=30.0,
    )
    if status != 200:
        raise RuntimeError(_login_failure_message(status, body))
    login_data = json.loads(body) if body else {}
    jwt = str(login_data.get("access_token", "") or "")
    if not jwt:
        raise RuntimeError("default-user login returned no access token")

    status, body = _cloud_http_request(
        f"{base}/api/v1/auth/api-keys",
        method="GET",
        cookies={"auth_token": jwt},
        timeout=30.0,
    )
    if status == 200:
        keys = json.loads(body) if body else []
        if isinstance(keys, list) and keys:
            key = str(keys[0].get("key", "") or "")
            if key:
                return key

    status, body = _cloud_http_request(
        f"{base}/api/v1/auth/api-keys",
        method="POST",
        json_body={"name": "claude-owner-bootstrap"},
        cookies={"auth_token": jwt},
        timeout=30.0,
    )
    if status != 200:
        raise RuntimeError(f"default-user API key creation failed ({status}: {body[:200]})")
    payload = json.loads(body) if body else {}
    key = str(payload.get("key", "") or "")
    if not key:
        raise RuntimeError("default-user API key creation returned empty key")
    return key


def _resolve_agent_name(config: dict, cwd: str) -> str:
    def _normalize(name: str) -> str:
        raw = str(name or "").strip()
        if raw.endswith("@cognee.agent"):
            raw = raw[: -len("@cognee.agent")]
        suffix = "_claude"
        if raw.endswith(suffix):
            return raw
        return f"{raw}{suffix}"

    configured = str(config.get("agent_name", "") or "").strip()
    if configured:
        return _normalize(configured)
    return _normalize(f"claude-{Path(cwd).name}")


async def _resolve_single_principal_key(service_url: str, config: dict) -> str:
    """Resolve the PRINCIPAL key for this deployment.

    Order: env ``COGNEE_API_KEY`` -> single cached key -> mint once from the
    default user (and cache it).

    The provisioned plugin-agent key is explicitly NOT a principal: earlier
    steps in this same process may have stamped it into the env / config (see
    ``_api_key_with_source``), and provisioning authenticated as the agent
    would nest a new agent under the agent. Skip it wherever it leaked in.
    """
    from _plugin_common import (
        load_cached_agent_key,
        load_cached_api_key,
        save_cached_api_key,
    )

    agent_key = load_cached_agent_key(service_url)
    api_key = str(config.get("api_key", "") or os.environ.get("COGNEE_API_KEY", "")).strip()
    if agent_key and api_key == agent_key:
        api_key = ""
    if not api_key:
        api_key = os.environ.get("COGNEE_PRINCIPAL_API_KEY", "") or load_cached_api_key(service_url)
    if not api_key:
        api_key = await _login_default_user_for_owner_api_key(service_url, config)
        if api_key:
            save_cached_api_key(service_url, api_key)
    return api_key


# Shared-memory outcomes that no retry within this deployment can change: the
# server predates the permissions API or cannot store session entries by
# dataset UUID, the user is not the owner of its tenant, or a tenant-less user
# already owns data (activating a tenant would hide it). Under identity mode
# ``auto`` an install that hit one of these stays on the principal instead of
# probing and provisioning again every launch.
_STRUCTURAL_SHARED_MEMORY_FAILURES = frozenset(
    {"unsupported", "typed_dataset_unsupported", "not_tenant_owner", "tenantless_with_data"}
)


async def _ensure_plugin_identity(service_url: str, config: dict, principal_key: str) -> str:
    """Resolve the plugin's dedicated agent key, provisioning when the mode allows.

    ``plugin_identity`` / ``COGNEE_PLUGIN_IDENTITY`` selects the policy:
      - ``false``: principal only; a cached identity is ignored.
      - ``true``: explicit identity. Provision when none is cached. Anything
        that prevents that — a server that does not add keys (cognee#6113), an
        agent at its key limit, a cached key bound to another principal — is an
        error, never a silent fall back to the owner's authority.
      - ``auto`` (default): identity in service of shared agent memory. With
        shared memory on, provision when none is cached; the caller then wires
        the shared role and reverts to the principal if that fails, so nothing
        the principal owns is ever stranded. With shared memory off, or after a
        structural shared-memory failure, stay on the principal. A blocked or
        foreign cached key is not used: the launch runs as the principal and
        says so in the log.

    A cached key that passes its checks always wins. A cached key the server
    rejected (``blocked``) is replaced through the same provisioning, which
    adds one more key and touches no other machine's.
    """
    from _plugin_common import (
        _AGENT_KEY_CACHE,
        PLUGIN_KEY,
        _installed_plugin_version,
        _load_json_file,
        _principal_fingerprint,
        clear_key_limit,
        load_cached_agent_key,
        load_cached_api_key,
        load_shared_memory_marker,
        plugin_identity_lock,
        plugin_identity_mode,
        provision_plugin_agent_via_http,
        record_key_limit,
        save_cached_agent_key,
        save_cached_api_key,
        shared_memory_enabled,
    )

    mode = plugin_identity_mode(config)
    # Re-decided every launch: only a 409 below writes it back.
    clear_key_limit()
    if mode == "disabled":
        return ""
    strict = mode == "enabled"
    with plugin_identity_lock():
        key = load_cached_agent_key(service_url)
        record = _load_json_file(_AGENT_KEY_CACHE)
        if key and record.get("blocked"):
            # Revoked out-of-band (or pruned server-side). Never reused;
            # provisioning below decides whether it is replaced.
            hook_log("plugin_identity_blocked", {"reprovision": "by_server"})
            key = ""
        if key:
            if record.get("principal_fingerprint") != _principal_fingerprint(principal_key):
                if strict:
                    raise RuntimeError(
                        "Cached plugin identity does not match this principal; reconnect explicitly"
                    )
                hook_log("plugin_identity_skipped", {"reason": "principal_mismatch"})
                return ""
            return key
        if not strict:
            if not shared_memory_enabled(config):
                return ""
            marker = load_shared_memory_marker(service_url)
            prior = str(marker.get("reason") or "")
            if prior in _STRUCTURAL_SHARED_MEMORY_FAILURES:
                # Structural for the plugin version that recorded it. After an
                # update the limitation may be gone (server-side fixes ship
                # with plugin bumps), so try once more instead of never again.
                if marker.get("plugin_version") == _installed_plugin_version():
                    hook_log("plugin_provision_skipped", {"status": "shared_memory_" + prior})
                    return ""
                hook_log("plugin_provision_retry_after_update", {"prior_reason": prior})
        status, body = provision_plugin_agent_via_http(
            principal_key=principal_key, service_url=service_url
        )
        if status != "provisioned":
            if status == "limit":
                # Surfaced to the user by SessionStart (``_apply_key_limit_warning``)
                # and the doctor until this machine gets its own key again.
                record_key_limit(service_url)
            if strict:
                if status == "limit":
                    raise RuntimeError(
                        "Plugin identity holds the maximum number of keys; revoke an old "
                        f"machine's key (GET/DELETE /api/v1/integrations/plugins/"
                        f"{PLUGIN_KEY}/keys) and start a new session"
                    )
                raise RuntimeError(
                    f"Plugin provisioning {status}; owner fallback is disabled. "
                    "A cognee server that adds plugin keys per machine is required."
                )
            # ``auto``: no identity on this server (one that rotates keys, or an
            # agent at its key limit) — the principal sees everything anyway,
            # so shared memory has nothing to add.
            hook_log("plugin_provision_skipped", {"status": status})
            return ""
        key = str(body.get("api_key") or "").strip()
        save_cached_agent_key(
            service_url,
            key,
            str(body.get("agent_id") or ""),
            principal_key=principal_key,
            key_id=str(body.get("key_id") or ""),
        )
        # Keep the PRINCIPAL reachable for later control-plane work (grant
        # backfills from the idle watcher): an env-provided key only lives in
        # this process's environment.
        if not load_cached_api_key(service_url):
            save_cached_api_key(service_url, principal_key)
        config["_provisioned_now"] = True
        hook_log(
            "plugin_agent_provisioned",
            {
                "agent_id": str(body.get("agent_id") or ""),
                "created": bool(body.get("created")),
                "reason": "explicit" if strict else "shared_memory",
            },
        )
        return key


def _wire_shared_memory(
    service_url: str, config: dict, principal_key: str, agent_key: str, session_key: str
) -> dict:
    """Run the shared-memory wiring for the active agent and pin the launch's
    canonical dataset ids. Returns ``ensure_shared_memory``'s outcome."""
    from _plugin_common import (
        ensure_shared_memory,
        hook_log,
        load_cached_agent_id,
        set_launch_dataset_ids,
    )

    shared = ensure_shared_memory(
        service_url=service_url,
        principal_key=principal_key,
        agent_key=agent_key,
        agent_id=load_cached_agent_id(service_url),
        dataset=str(config.get("dataset", "") or "").strip(),
        allow_setup=True,
        config=config,
    )
    set_launch_dataset_ids(session_key, shared["dataset_id"], shared["dataset_ids"])
    hook_log(
        "shared_memory_resolved",
        {
            "mode": shared["mode"],
            "reason": shared["reason"],
            "dataset_id": shared["dataset_id"],
            "read_ids": len(shared["dataset_ids"]),
        },
    )
    return shared


async def _ensure_agent_credentials_and_register(
    config: dict, cwd: str, session_id: str, agent_session_name: str, session_key: str
) -> tuple[str, str, str, bool]:
    service_url = _normalize_service_url(str(config.get("base_url", "") or ""))
    if not service_url:
        return "", "", "", False

    from _plugin_common import (
        block_cached_agent_key,
        clear_cached_agent_key,
        plugin_identity_mode,
        register_agent_via_http,
        set_launch_dataset_ids,
    )

    principal_key = await _resolve_single_principal_key(service_url, config)
    if not principal_key:
        return "", "", "", False

    os.environ["COGNEE_PRINCIPAL_API_KEY"] = principal_key
    agent_key = await _ensure_plugin_identity(service_url, config, principal_key)

    # Shared agent memory: wire the agent into the user's shared role and pin
    # the canonical dataset ids on the launch record. Under identity mode
    # ``auto`` the agent was provisioned only on the promise that shared memory
    # keeps the principal's datasets reachable — if that wiring did not happen,
    # honour the promise by staying on the principal (the agent key is dropped
    # and its server-side key revoked; a structural reason also stops the next
    # launch from provisioning again). An explicit identity (``true``) is kept
    # regardless: the user asked for it.
    shared = {
        "mode": "separated",
        "reason": "no_agent_identity",
        "dataset_id": "",
        "dataset_ids": [],
    }

    def _wire(key: str) -> tuple[str, dict]:
        """Wire ``key``'s agent into shared memory; revert a fresh, unwired key.

        Returns the key to run as ("" when reverted) and the wiring outcome.
        """
        wired = _wire_shared_memory(service_url, config, principal_key, key, session_key)
        from _api_key_guard import reject_if_blocked

        # Only a refused principal key ends the launch here. A refused agent key
        # is replaced after registration, below.
        reject_if_blocked(service_url, principal_key)
        if (
            wired["mode"] != "shared"
            and config.get("_provisioned_now")
            and plugin_identity_mode(config) != "enabled"
        ):
            hook_log(
                "plugin_identity_reverted",
                {"reason": wired["reason"], "detail": "shared memory unavailable"},
            )
            from _plugin_common import (
                _AGENT_KEY_CACHE,
                _load_json_file,
                revoke_minted_agent_key,
            )

            # Nobody will hold the key just minted: revoke it — only it, by id;
            # other machines hold keys for the same agent (the agent user stays
            # for a later, successful migration).
            revoke_minted_agent_key(
                principal_key=principal_key,
                key_id=str(_load_json_file(_AGENT_KEY_CACHE).get("key_id") or ""),
            )
            clear_cached_agent_key()
            set_launch_dataset_ids(session_key, "", [])
            return "", wired
        return key, wired

    if agent_key:
        agent_key, shared = _wire(agent_key)
    api_key = agent_key or principal_key

    os.environ["COGNEE_API_KEY"] = api_key
    config["api_key"] = api_key

    # The effective identity's user id (best-effort) — used for dataset
    # readiness + watchers. Under a plugin identity this is the agent
    # sub-user, which is exactly the user the data plane operates as.
    user_id = await _user_id_via_api(service_url, api_key)

    async def _register() -> tuple[bool, dict]:
        # Registration is a lifecycle counter + connection registry under the
        # effective identity. The connection handle IS the Cognee session id.
        # Under shared memory the binding is the canonical dataset's UUID.
        if not shared.get("dataset_id"):
            # Without a canonical id the dataset goes by NAME, which the server
            # resolves only among the caller's existing datasets (cognee >=
            # 1.6.3): a name that does not exist yet is refused with 403, and on
            # a new account that is the default dataset. Create it first, as
            # the identity that registers. Best-effort: when it fails, the
            # registration reports the real error.
            try:
                await ensure_dataset_ready_via_api(
                    service_url, api_key, str(config.get("dataset", "") or "").strip()
                )
            except Exception as exc:
                hook_log("dataset_ensure_before_register_failed", {"error": str(exc)[:200]})
        return register_agent_via_http(
            agent_session_name=agent_session_name,
            session_id=session_id,
            dataset_names=[str(config.get("dataset", "") or "").strip()],
            dataset_ids=[shared["dataset_id"]] if shared.get("dataset_id") else None,
        )

    def _refused(reg: dict) -> bool:
        # A refused key (401/403) and a refused dataset (a 403 naming it) take
        # the same path: the principal can still create the dataset and
        # register. ``dataset_refused`` only changes what the user is told.
        return bool(reg.get("auth_failed") or reg.get("dataset_refused"))

    registered, registration = await _register()
    # A workspace that refuses the principal key ends the launch: there is no
    # other credential to recover with, and none is tried. A refused agent key
    # takes the path below: it is blocked, so nothing sends it again, and one
    # new key is created with the principal key, which the workspace accepts.
    from _api_key_guard import reject_if_blocked

    reject_if_blocked(service_url, principal_key)
    if not registered and _refused(registration) and agent_key:
        # 401: the key itself is dead — revoked out-of-band (dashboard
        # disconnect or revoke) or pruned server-side. It is blocked so no
        # later hook reuses it, and replaced.
        # 403: the key works but the server refused this registration (the key
        # or the dataset); the key is kept — blocking it would make every
        # launch mint another one.
        key_rejected = registration.get("status_code") == 401
        replacement = ""
        if key_rejected:
            # One more key for this machine revokes nothing: replace it now
            # (once) instead of running this launch degraded. The cache is
            # re-read under the identity lock, so a key another session of this
            # machine already replaced is reused rather than minted again.
            block_cached_agent_key(agent_key)
            config.pop("_provisioned_now", None)
            replacement = await _ensure_plugin_identity(service_url, config, principal_key)
            if replacement:
                replacement, shared = _wire(replacement)
        if replacement:
            hook_log("plugin_identity_reprovisioned", {"after": "auth_rejected"})
            agent_key = api_key = replacement
            os.environ["COGNEE_API_KEY"] = api_key
            config["api_key"] = api_key
            user_id = await _user_id_via_api(service_url, api_key)
            registered, registration = await _register()
            reject_if_blocked(service_url, principal_key)
            if not registered and registration.get("status_code") == 401:
                block_cached_agent_key(agent_key)
        if not registered and _refused(registration):
            if plugin_identity_mode(config) == "enabled":
                # Raised without an HTTP status, so the status line does not
                # report an auth failure for a refused dataset.
                raise RuntimeError(
                    "Plugin identity rejected and could not be replaced; owner fallback is disabled"
                    if key_rejected
                    else "The server refused the dataset; owner fallback is disabled"
                    if registration.get("dataset_refused")
                    else "Plugin identity was refused registration (403); owner fallback "
                    "is disabled"
                )
            # ``auto``: this launch runs as the principal; shared memory is off
            # until the identity is replaced (401) or the server accepts it (403).
            hook_log(
                "plugin_identity_rejected_fallback",
                {
                    "agent_key_blocked": key_rejected,
                    "status": registration.get("status_code"),
                },
            )
            agent_key = ""
            api_key = principal_key
            shared = {
                "mode": "separated",
                "reason": "identity_rejected",
                "dataset_id": "",
                "dataset_ids": [],
            }
            set_launch_dataset_ids(session_key, "", [])
            os.environ["COGNEE_API_KEY"] = api_key
            config["api_key"] = api_key
            user_id = await _user_id_via_api(service_url, api_key)
            registered, registration = await _register()
    # Optional lifecycle routes (older / minimal servers, lifecycle_supported is
    # False): the session runs unregistered rather than failing. Anything else
    # is a real failure on a server that has the route — raise with the HTTP
    # status so the caller can classify it (auth vs server error).
    if not registered and registration.get("lifecycle_supported") is not False:
        status = registration.get("status_code")
        message = f"Failed to register session '{session_id}' on {service_url}."
        if registration.get("dataset_refused"):
            # The key works; the server refused the dataset. Raised without an
            # HTTP status so the status line does not report an auth failure.
            raise RuntimeError(f"{message} The server refused the dataset.")
        if status:
            raise urllib.error.HTTPError(service_url, status, message, None, None)
        raise RuntimeError(message)

    hook_log(
        "agent_register_result",
        {
            "agent_session_name": agent_session_name,
            "registered": registered,
            "connection_id": str(registration.get("id", "")),
            "session_id": session_id,
            "user_id": user_id,
        },
    )

    return user_id, api_key, agent_session_name, registered


def _watcher_alive() -> bool:
    if not _WATCHER_PID.exists():
        return False
    try:
        pid = int(_WATCHER_PID.read_text(encoding="utf-8").strip())
    except Exception:
        return False
    return _pid_alive(pid)


def _spawn_idle_watcher(
    session_id: str, dataset: str, user_id: str, config: dict, session_key: str
) -> None:
    """Launch the idle watcher as a detached background process.

    Idempotent: if a watcher is already alive (from an earlier session
    on the same machine), we kill it so the new one picks up the new
    session. Launched with its own session via ``start_new_session=True``
    so it survives the parent shell closing.
    """
    if _watcher_alive():
        try:
            pid = int(_WATCHER_PID.read_text(encoding="utf-8").strip())
            os.kill(pid, signal.SIGTERM)
        except Exception as exc:
            hook_log("idle_watcher_kill_failed", {"error": str(exc)[:200]})

    # Clear any stale stop sentinel from a previous run.
    try:
        if _WATCHER_STOP.exists():
            _WATCHER_STOP.unlink()
    except Exception as exc:
        hook_log("watcher_stop_unlink_failed", {"error": str(exc)[:200]})

    # Only the non-secret surface of config needs to travel — the
    # watcher re-runs ``ensure_cognee_ready`` on its own.
    bootstrap = {
        "session_id": session_id,
        "dataset": dataset,
        "user_id": user_id,
        "session_key": session_key,
        "config": {
            "base_url": config.get("base_url", ""),
            "llm_model": config.get("llm_model", ""),
            "dataset": dataset,
        },
    }

    log_path = _STATE_DIR / "watcher.log"
    try:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        _rotate_log_if_oversized(log_path)  # the child writes it; cap it at handover
        log_fh = log_path.open("a", encoding="utf-8")
    except Exception as exc:
        hook_log("watcher_log_open_failed", {"error": str(exc)[:200]})
        log_fh = subprocess.DEVNULL

    try:
        env = os.environ.copy()
        if session_key:
            env["COGNEE_SESSION_KEY"] = session_key
        subprocess.Popen(
            [sys.executable, str(_WATCHER_SCRIPT), json.dumps(bootstrap)],
            stdin=subprocess.DEVNULL,
            stdout=log_fh,
            stderr=log_fh,
            env=env,
            start_new_session=True,
            close_fds=True,
        )
        print(_messages.line("idle watcher started"), file=sys.stderr)
    except Exception as e:
        print(_messages.line(f"idle watcher launch failed ({e})"), file=sys.stderr)


def _find_claude_parent_pid() -> int:
    """Find the live Claude host process for this hook.

    Claude Code exports its own pid as ``CLAUDE_PID`` to every subprocess; when
    that pid is alive it IS the host, so use it before walking the process tree.
    The walk below stops at the *nearest* ``claude`` ancestor, which on the
    Windows desktop app is the short-lived hook-runner rather than the session
    runtime: the exit watcher then sees ``parent_exited`` within a second of
    session start, runs the final sync early and unregisters the live connection
    (topoteretes/cognee-integrations#391).
    """
    try:
        host_pid = int(str(os.environ.get("CLAUDE_PID", "") or "0").strip() or 0)
    except ValueError:
        host_pid = 0
    if host_pid > 1 and _pid_alive(host_pid):
        return host_pid
    fallback = os.getppid()
    if sys.platform == "win32":
        return find_host_ancestor_windows(fallback, "claude")
    try:
        raw = subprocess.check_output(
            ["ps", "-axo", "pid=,ppid=,command="],
            text=True,
            stderr=subprocess.DEVNULL,
        )
    except Exception as exc:
        hook_log("find_claude_parent_failed", {"error": str(exc)[:200]})
        return fallback

    table: dict[int, tuple[int, str]] = {}
    for line in raw.splitlines():
        parts = line.strip().split(None, 2)
        if len(parts) < 3:
            continue
        try:
            pid = int(parts[0])
            ppid = int(parts[1])
        except ValueError:
            continue
        table[pid] = (ppid, parts[2])

    import re

    # Match "claude" as an executable basename anywhere in the command line,
    # tolerant of spaces in the executable path (a naive split()[0] mis-tokenizes
    # paths like "/…/Application Support/…/claude").
    host_re = re.compile(r"(?:^|/)claude(?:-[\w.]+)?(?:\s|$)")
    pid = fallback
    seen: set[int] = set()
    while pid > 1 and pid not in seen:
        seen.add(pid)
        ppid, command = table.get(pid, (0, ""))
        if command and host_re.search(command):
            return pid
        pid = ppid
    return fallback


def _spawn_exit_watcher(
    session_id: str,
    dataset: str,
    *,
    session_key: str = "",
    agent_session_name: str = "",
    api_key: str = "",
    service_url: str = "",
) -> None:
    """Launch a detached watcher that syncs only after Claude exits."""

    # Cleanup stale watcher pidfiles so the directory does not grow forever.
    try:
        if _EXIT_WATCHERS_DIR.exists():
            for pidfile in _EXIT_WATCHERS_DIR.glob("*.pid"):
                try:
                    pid = int(pidfile.read_text(encoding="utf-8").strip())
                    if not _pid_alive(pid):
                        pidfile.unlink()
                        pidfile.with_suffix(".session").unlink(missing_ok=True)
                except Exception:
                    continue
    except Exception as exc:
        hook_log("exit_watcher_prune_failed", {"error": str(exc)[:200]})

    parent_pid = _find_claude_parent_pid()
    watcher_pidfile = _EXIT_WATCHERS_DIR / f"{parent_pid}.pid"
    # One watcher serves every session of a host process and keeps the session
    # it was started with. Its end event (telemetry) must name the session that
    # is open when the host exits, so every session start leaves its key here.
    if session_key:
        try:
            _EXIT_WATCHERS_DIR.mkdir(parents=True, exist_ok=True)
            watcher_pidfile.with_suffix(".session").write_text(session_key, encoding="utf-8")
        except OSError as exc:
            hook_log("exit_watcher_session_write_failed", {"error": str(exc)[:200]})
    try:
        if watcher_pidfile.exists():
            existing = int(watcher_pidfile.read_text(encoding="utf-8").strip())
            if _pid_alive(existing):
                hook_log(
                    "exit_watcher_already_running",
                    {"parent_pid": parent_pid, "pidfile": str(watcher_pidfile)},
                )
                return
    except Exception:
        pass

    bootstrap = {
        "parent_pid": parent_pid,
        "session_id": session_id,
        "dataset": dataset,
        "session_key": session_key,
        "agent_session_name": agent_session_name,
        "base_url": service_url,
        "pidfile": str(watcher_pidfile),
    }
    log_path = _STATE_DIR / "exit-watcher.log"
    try:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        _EXIT_WATCHERS_DIR.mkdir(parents=True, exist_ok=True)
        _rotate_log_if_oversized(log_path)  # the child writes it; cap it at handover
        log_fh = log_path.open("a", encoding="utf-8")
    except Exception as exc:
        hook_log("exit_watcher_log_open_failed", {"error": str(exc)[:200]})
        log_fh = subprocess.DEVNULL

    try:
        env = os.environ.copy()
        # Credentials must not be serialized into process arguments.
        if api_key:
            env["COGNEE_API_KEY"] = api_key
        if session_key:
            env["COGNEE_SESSION_KEY"] = session_key
        subprocess.Popen(
            [sys.executable, str(_EXIT_WATCHER_SCRIPT), json.dumps(bootstrap)],
            stdin=subprocess.DEVNULL,
            stdout=log_fh,
            stderr=log_fh,
            env=env,
            start_new_session=True,
            close_fds=True,
        )
        hook_log(
            "exit_watcher_started",
            {
                "parent_pid": parent_pid,
                "session_id": session_id,
                "dataset": dataset,
                "pidfile": str(watcher_pidfile),
            },
        )
    except Exception as e:
        hook_log("exit_watcher_launch_failed", {"error": str(e)[:300]})


def _purge_legacy_resolved_files() -> None:
    legacy = _STATE_DIR / "resolved.json"
    scoped_dir = _STATE_DIR / "resolved"
    # config.json: an older config layer that SessionStart read but the per-turn
    # hooks never did, so a stale base_url in it split the plugin across two
    # servers (SDK-466). Nothing reads it any more; remove it so it cannot be
    # mistaken for live configuration. ~/.cognee/.env is the one setup file.
    legacy_config = _STATE_DIR / "config.json"
    try:
        if legacy_config.exists():
            legacy_config.unlink()
            hook_log("legacy_config_json_removed", {"path": str(legacy_config)})
    except Exception as exc:
        hook_log("legacy_config_json_unlink_failed", {"error": str(exc)[:200]})
    try:
        if legacy.exists():
            legacy.unlink()
    except Exception as exc:
        hook_log("legacy_resolved_unlink_failed", {"error": str(exc)[:200]})
    try:
        if scoped_dir.exists():
            shutil.rmtree(scoped_dir)
    except Exception as exc:
        hook_log("legacy_resolved_dir_remove_failed", {"error": str(exc)[:200]})


@contextmanager
def _bootstrap_singleflight():
    """Allow exactly one detached bootstrap worker at a time (machine-wide).

    The marker is global because Claude and Codex share one local server, so
    only one of them should drive the boot + migration at any moment.
    """
    acquired = False
    try:
        _BOOTSTRAP_LOCK.parent.mkdir(parents=True, exist_ok=True)
        now = time.time()
        if _BOOTSTRAP_LOCK.exists():
            stale = False
            try:
                raw = json.loads(_BOOTSTRAP_LOCK.read_text(encoding="utf-8"))
                pid = int(raw.get("pid", 0) or 0)
                created_at = float(raw.get("created_at", 0) or 0)
                stale = (not _pid_alive(pid)) or (now - created_at > _BOOTSTRAP_LOCK_STALE_SECONDS)
            except Exception:
                stale = True
            if stale:
                try:
                    _BOOTSTRAP_LOCK.unlink()
                except Exception as exc:
                    hook_log("bootstrap_lock_unlink_failed", {"error": str(exc)[:200]})
        try:
            fd = os.open(str(_BOOTSTRAP_LOCK), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump({"pid": os.getpid(), "created_at": now}, fh)
            acquired = True
        except FileExistsError:
            acquired = False
        yield acquired
    finally:
        if acquired:
            try:
                _BOOTSTRAP_LOCK.unlink()
            except Exception as exc:
                hook_log("bootstrap_lock_release_failed", {"error": str(exc)[:200]})


def _spawn_bootstrap(
    config: dict,
    cwd: str,
    session_id: str,
    agent_session_name: str,
    session_key: str,
    dataset: str,
) -> bool:
    """Launch the detached server-bootstrap worker (this script, --bootstrap)."""
    bootstrap = {
        "cwd": cwd,
        "session_id": session_id,
        "session_key": session_key,
        "dataset": dataset,
        "agent_session_name": agent_session_name,
        "base_url": str(config.get("base_url", "") or _local_service_url()),
    }
    log_path = _STATE_DIR / "bootstrap.log"
    try:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        _rotate_log_if_oversized(log_path)  # the child writes it; cap it at handover
        log_fh = log_path.open("a", encoding="utf-8")
    except Exception as exc:
        hook_log("bootstrap_log_open_failed", {"error": str(exc)[:200]})
        log_fh = subprocess.DEVNULL
    try:
        env = os.environ.copy()
        if session_key:
            env["COGNEE_SESSION_KEY"] = session_key
        subprocess.Popen(
            [sys.executable, str(Path(__file__).resolve()), _BOOTSTRAP_ARG, json.dumps(bootstrap)],
            stdin=subprocess.DEVNULL,
            stdout=log_fh,
            stderr=log_fh,
            env=env,
            start_new_session=True,
            close_fds=True,
        )
        hook_log("bootstrap_spawned", {"session_id": session_id})
        return True
    except Exception as exc:
        hook_log("bootstrap_spawn_failed", {"error": str(exc)[:300]})
        return False


def _status_from_error(message: str) -> int:
    """Extract an HTTP status embedded as ``(<status>: ...)`` in an error string.

    ``ensure_cognee_ready`` and ``ensure_dataset_ready_via_api`` both format their
    RuntimeError as ``... (<status>: <body>)``; return 0 when none is present
    (e.g. a connection error carries no HTTP status).
    """
    import re

    if isinstance(message, urllib.error.HTTPError):
        return message.code
    m = re.search(r"\((\d{3})[:\s)]", str(message or ""))
    return int(m.group(1)) if m else 0


def _classify_conn_status(status: int) -> str:
    """Map an HTTP status to a connection-failure state."""
    if status in (401, 403):
        return "auth_failed"
    if status >= 500:
        return "server_error"
    return "unreachable"


async def _run_heavy(
    config: dict,
    cwd: str,
    session_id: str,
    agent_session_name: str,
    session_key: str,
    dataset: str,
    *,
    managed_endpoint: bool,
    boot_timeout: float,
    on_registered: Callable[[], None] | None = None,
    code_settings: dict | None = None,
) -> tuple[str, str, bool]:
    """Slow session bootstrap shared by the inline (legacy) path and the
    detached worker: server boot wait, cognee init, agent registration, dataset
    creation, and the server-ready marker.

    ``on_registered`` runs once the session is registered and the connection
    state recorded, before the code-graph pass: memory is usable from then on,
    and the worker uses it to say so without waiting for the index.

    ``code_settings`` are the code-graph settings as the session's own
    SessionStart read them (``_code_graph_settings``). The long-lived cloud
    worker passes them from the session's record: its own environment is the
    one it started with.

    Returns ``(user_id, agent_api_key, ok)``. ``ok`` is False only on a hard
    cloud-registration failure (mirrors the legacy early-abort).
    """
    if not managed_endpoint:
        try:
            _ensure_local_server_running(config, health_timeout=boot_timeout)
        except Exception as exc:
            hook_log("server_bootstrap_warning", {"error": str(exc)[:200]})

    # On a cold start this worker began under the host python3, so the
    # _plugin_common import-time guard could not re-exec us. The boot above
    # (via ensure_cognee_installed) has now built the venv, so flip into it so
    # the rest of this bootstrap runs under the plugin-owned interpreter. No-op
    # when the venv is absent (connect/managed mode never builds one) or when
    # we are already inside it (warm start).
    _reexec_into_venv()

    # Track the cloud connection outcome so the status line can show a precise
    # "✕ (<reason>)". Stays None in local mode (handled by the health probe at
    # the tail).
    _conn_state = None
    _conn_detail = ""

    # Configure cognee (cloud or local)
    try:
        await ensure_cognee_ready(config)
    except Exception as e:
        print(_messages.line(f"init warning ({e})"), file=sys.stderr)
        if is_cloud_mode(config):
            status = _status_from_error(e)
            _conn_state = _classify_conn_status(status) if status else "unreachable"
            _conn_detail = str(e)[:200]

    # Register agent identity.
    user_id = ""
    agent_api_key = ""
    agent_id = ""
    agent_name = _resolve_agent_name(config, cwd)
    os.environ["COGNEE_AGENT_NAME"] = agent_name

    # HTTP path: resolve the single principal key (env / cache / mint from the
    # default user) and register this session as an agent-mode connection.
    if is_cloud_mode(config):
        try:
            (
                agent_id,
                agent_api_key,
                agent_name,
                _registered,
            ) = await _ensure_agent_credentials_and_register(
                config, cwd, session_id, agent_session_name, session_key
            )
            if agent_id:
                user_id = agent_id
        except Exception as exc:
            message = str(exc)[:300]
            hook_log("agent_lifecycle_error", {"error": message})
            print(_messages.line(f"agent lifecycle failed ({message})"), file=sys.stderr)
            # Classify for the status line. Preserve an earlier health-derived
            # state; otherwise a reachable server rejecting registration is almost
            # always auth, while a positively-absent one is a connection failure.
            # A timed-out probe is NO verdict (busy != down): keep the prior
            # recorded state rather than stamp a false "unreachable".
            status = _status_from_error(exc)
            if _conn_state is None and status:
                _conn_state, _conn_detail = _classify_conn_status(status), message
            if _conn_state is None:
                try:
                    health = probe_health(
                        _normalize_service_url(str(config.get("base_url", "") or "")), timeout=1.5
                    )
                except Exception:
                    health = "unknown"
                if health == "down":
                    _conn_state, _conn_detail = "unreachable", message
            if _conn_state:
                write_connection_state(
                    _conn_state, str(config.get("base_url", "") or ""), detail=_conn_detail
                )
            else:
                hook_log(
                    "conn_state_unverified",
                    {"reason": "probe returned no verdict after registration failure"},
                )
            return "", "", False

    try:
        # Cloud: the API key IS the identity (the server derives the principal
        # from X-Api-Key), so dataset creation must NOT be gated on user_id —
        # servers without /users/me (e.g. cloud tenants) leave user_id empty
        # while auth works fine.
        # Under shared memory the canonical dataset was already resolved (and
        # created as the parent when absent) by the credential step; creating
        # it here as the agent would fork an agent-owned copy of the same name.
        from _plugin_common import resolve_active_dataset_ids

        if is_cloud_mode(config) and not resolve_active_dataset_ids(session_key)[0]:
            await ensure_dataset_ready_via_api(
                config.get("base_url", ""),
                agent_api_key or config.get("api_key", ""),
                dataset,
            )
    except Exception as e:
        print(_messages.line(f"dataset warning ({e})"), file=sys.stderr)
        if is_cloud_mode(config):
            status = _status_from_error(e)
            # An authed 401/403 here is a definitive auth failure — let it win.
            if status in (401, 403):
                _conn_state, _conn_detail = "auth_failed", str(e)[:200]
            elif status >= 500 and _conn_state is None:
                _conn_state, _conn_detail = "server_error", str(e)[:200]
    from _project_memory import prepare as prepare_project_memory

    project_state = prepare_project_memory(dataset, session_id)
    if project_state:
        hook_log("project_memory_prepared", project_state)
    if user_id:
        os.environ["COGNEE_USER_ID"] = user_id

    # Record the connection outcome so the status line shows "● " (ready) or
    # "✕ (<reason>)". Cloud: use the classified state gathered above, else confirm
    # ready. Local/managed: a health probe decides ready-vs-unreachable.
    service_url = _normalize_service_url(str(config.get("base_url", "") or ""))
    if not service_url and not managed_endpoint:
        service_url = _local_service_url()
    if is_cloud_mode(config):
        if _conn_state and _conn_state != "ready":
            write_connection_state(
                _conn_state, str(config.get("base_url", "") or ""), detail=_conn_detail
            )
        elif service_url:
            health = probe_health(service_url, timeout=1.5)
            if health == "ready":
                write_connection_state("ready", service_url)
            elif health == "down":
                write_connection_state(
                    "unreachable", str(config.get("base_url", "") or service_url)
                )
            else:
                # "slow"/"unknown": no verdict — keep whatever state is already
                # recorded instead of branding a busy server unreachable.
                hook_log("conn_state_unverified", {"base_url": service_url, "health": health})
    elif service_url and probe_health(service_url, timeout=1.5) == "ready":
        write_connection_state("ready", service_url)

    if on_registered is not None:
        try:
            on_registered()
        except Exception as exc:
            hook_log("phase_end_failed", {"phase": "setting_up", "error": str(exc)[:200]})

    # Code graph: index the repository this session opened in, or refresh it if
    # the tree moved while the agent was away. Deliberately last and inside the
    # detached worker — it must never delay the first prompt — and best-effort:
    # a failure here costs code facts, not the session.
    try:
        code_outcome = _startup_code_graph_pass(
            cwd, service_url, os.environ.get("COGNEE_API_KEY", ""), code_settings
        )
        if code_outcome:
            hook_log("code_autoindex", code_outcome)
    except Exception as exc:
        hook_log("code_autoindex_error", {"error": str(exc)[:200]})

    return user_id, agent_api_key, True


async def _run_bootstrap(bootstrap: dict) -> None:
    """Detached worker: set the session up (:func:`_bootstrap_session`).

    The worker is the last owner of the session's setup, so however it ends
    (refused, unhealthy server, an exception), a session ``prepare()`` never
    ran for is handed to a later ``route()``. A prepared or backed-off state
    is left alone (:func:`_project_memory_gave_up`).
    """
    try:
        await _bootstrap_session(bootstrap)
    finally:
        _project_memory_gave_up(
            str(bootstrap.get("dataset", "") or get_dataset(load_config())),
            str(bootstrap.get("session_id", "") or ""),
        )


async def _bootstrap_session(bootstrap: dict) -> None:
    """Detached worker body.

    Two distinct concerns, deliberately decoupled:
      1. Boot the local server EXACTLY ONCE — single-flighted on _BOOTSTRAP_LOCK
         so concurrent agents don't each spawn uvicorn. Workers that don't win
         the lock just wait for /health instead of returning.
      2. Register THIS agent/session — runs for EVERY agent, regardless of who
         booted, because registration is per-session (the connection handle is
         the Cognee session id) under the single principal.
    """
    config = load_config()
    cwd = str(bootstrap.get("cwd") or os.getcwd())
    session_id = str(bootstrap.get("session_id", "") or "")
    session_key = str(bootstrap.get("session_key", "") or "")
    dataset = str(bootstrap.get("dataset", "") or get_dataset(config))
    agent_session_name = str(bootstrap.get("agent_session_name", "") or session_id)
    if session_key:
        os.environ["COGNEE_SESSION_KEY"] = session_key
    if session_id:
        os.environ["COGNEE_SESSION_ID"] = session_id
    service_url = _with_scheme(bootstrap.get("base_url", "") or _local_service_url())
    health_url = _health_url(service_url)
    config["base_url"] = service_url
    pin_coding_memory()
    os.environ["COGNEE_BASE_URL"] = service_url

    # The hook began ``setting_up`` and handed the verdict to this worker. A
    # boot (an install on a cold start) runs for minutes, past the stale window
    # the status surfaces give an active phase; a heartbeat keeps the phase
    # fresh until the session is registered, so the row keeps saying "setting
    # up memory" instead of falling back to an old result.
    heartbeat_stop = threading.Event()

    def _heartbeat() -> None:
        while not heartbeat_stop.wait(_SETTING_UP_HEARTBEAT_SECONDS):
            phase_touch("setting_up", session_key=session_key)

    heartbeat = threading.Thread(target=_heartbeat, name="cognee-setting-up", daemon=True)
    heartbeat.start()

    def _stop_heartbeat() -> None:
        # ``set()`` wakes the thread but does not interrupt a touch already
        # past its read: that touch would write ``active: setting_up`` back
        # over the result ``phase_end`` records next, and the row would say
        # "setting up memory" until the phase went stale. The thread leaves
        # its wait at once, so the join returns as soon as any touch lands.
        heartbeat_stop.set()
        heartbeat.join(timeout=1.0)

    def _registered() -> None:
        # Memory is usable from here: the code-graph pass that follows is
        # best-effort and must not hold the verdict back.
        _stop_heartbeat()
        hook_log("bootstrap_registered", {"session_id": session_id})
        phase_end("setting_up", session_key=session_key)

    try:
        # 1. Ensure the server is up. Only the single-flight winner spawns uvicorn;
        #    everyone else waits for /health (the winner may still be migrating).
        if not _health_ok(health_url):
            refused = False
            with _bootstrap_singleflight() as acquired:
                if acquired:
                    try:
                        _ensure_local_server_running(
                            config, health_timeout=_SERVER_BOOT_DEADLINE_SECONDS
                        )
                    except Exception as exc:
                        hook_log("server_bootstrap_warning", {"error": str(exc)[:200]})
                        refused = isinstance(exc, ServerPresentError)
                else:
                    hook_log("bootstrap_waiting_for_peer", {"session_id": session_id})
            if refused:
                healthy = _wait_or_boot_once_absent(
                    config, service_url, _SERVER_BOOT_DEADLINE_SECONDS
                )
            else:
                healthy = _wait_for_health(_SERVER_BOOT_DEADLINE_SECONDS, health_url)
            if not healthy:
                hook_log("bootstrap_server_unhealthy", {"session_id": session_id})
                _stop_heartbeat()
                phase_end("setting_up", session_key=session_key, ok=False)
                return

        # 2. Register this agent/session. Runs for every agent — NOT gated by the
        #    boot single-flight. _run_heavy's _ensure_local_server_running is a
        #    no-op now that the server is healthy.
        try:
            _, _, registered = await _run_heavy(
                config,
                cwd,
                session_id,
                agent_session_name,
                session_key,
                dataset,
                managed_endpoint=False,
                boot_timeout=_SERVER_BOOT_DEADLINE_SECONDS,
                on_registered=_registered,
            )
            hook_log(
                "bootstrap_complete", {"session_id": session_id, "registered": bool(registered)}
            )
            if not heartbeat_stop.is_set():
                if registered:
                    # The heavy path came back ready without calling back.
                    _registered()
                else:
                    # A refused registration is a False return, not an
                    # exception: _run_heavy reports it and records the
                    # connection state itself. Nothing is registered, so
                    # memory is not ready.
                    hook_log("bootstrap_registration_failed", {"session_id": session_id})
                    _stop_heartbeat()
                    phase_end("setting_up", session_key=session_key, ok=False)
        except Exception as exc:
            hook_log("bootstrap_failed", {"error": str(exc)[:300]})
            _stop_heartbeat()
            phase_end("setting_up", session_key=session_key, ok=False)
    finally:
        _stop_heartbeat()


def _running_server_observer(target_url: str) -> tuple[bool, bool | None]:
    """(a local server is already up, whether it was spawned with the observer).

    The second value is None when that is unknown: a server booted by another
    integration or an older build, or one this plugin did not spawn at all.
    """
    if not target_url or not _is_local_url(target_url):
        return False, None
    try:
        from _plugin_common import live_server_record

        port = urllib.parse.urlparse(target_url).port or 80
        record = live_server_record(port)
    except Exception:
        record = {}
    if record:
        stamp = record.get("llm_observer")
        return True, (bool(stamp) if isinstance(stamp, bool) else None)
    return _health_ok(_health_url(target_url), timeout=1.0), None


def _apply_observer(config: dict, target_url: str) -> dict:
    """Decide the Claude observer for this launch, apply its env, start the shim.

    Returns the decision (``_observer.resolve_observer``) extended with
    ``shim_running``, ``server_running`` and ``server_observer``. Never raises:
    the observer is a convenience over the regular local mode, and a failure
    here must leave that mode intact — except under ``COGNEE_LLM_OBSERVER=true``,
    whose refusal is recorded so the user learns why the server has no LLM.

    The environment only reaches a server this launch spawns. When one is
    already running, its own boot-time config is what serves cognify, so that —
    not this launch's decision — sets ``active``: a server booted on the
    observer keeps needing the shim even after the user adds a key, and one
    booted with a key ignores the observer until it restarts.
    """
    try:
        from _observer import apply_observer_env, ensure_observer_running, resolve_observer

        decision = resolve_observer(config)
        server_running, server_observer = _running_server_observer(target_url)
        decision["wanted"] = bool(decision.get("active"))
        decision["server_running"] = server_running
        decision["server_observer"] = server_observer
        if server_running and server_observer is not None:
            decision["active"] = server_observer
        if decision.get("error"):
            hook_log("observer_refused", {"error": decision["error"]})
        if not decision.get("active"):
            hook_log(
                "observer_skipped",
                {
                    "reason": decision.get("reason", ""),
                    "setting": decision.get("setting", ""),
                    "server_running": server_running,
                    "server_observer": server_observer,
                },
            )
            decision["shim_running"] = False
            return decision
        if not decision.get("claude"):
            # A running observer server this launch would not have chosen (the
            # CLI is gone): nothing to start, but say what the server expects.
            decision["shim_running"] = False
            return decision
        applied = apply_observer_env(decision)
        running = ensure_observer_running(decision, cognee_url=target_url, wait=2.0)
        decision["shim_running"] = running
        hook_log(
            "observer_applied",
            {
                "claude": decision.get("claude", ""),
                "model": decision.get("model", ""),
                "model_warning": decision.get("model_warning", ""),
                "endpoint": decision.get("endpoint", ""),
                "embedding": os.environ.get("EMBEDDING_PROVIDER", ""),
                "applied": sorted(applied),
                "shim_running": running,
                "server_running": server_running,
                "server_observer": server_observer,
            },
        )
        if not running:
            hook_log("observer_shim_start_failed", {"endpoint": decision.get("endpoint", "")})
        return decision
    except Exception as exc:
        hook_log("observer_error", {"error": str(exc)[:200]})
        return {"active": False, "reason": "error", "shim_running": False}


def _record_observer(decision: dict) -> None:
    """Note the observer on this launch's record (read by the status line + doctor)."""
    try:
        from _plugin_common import _read_map_record, _write_map_record, get_session_key

        host_key = get_session_key()
        if not host_key:
            return
        record = _read_map_record(host_key)
        if not record:
            return
        record["llm_observer"] = {
            "active": bool(decision.get("active")),
            "model": str(decision.get("model") or ""),
            "endpoint": str(decision.get("endpoint") or ""),
        }
        _write_map_record(host_key, record)
    except Exception as exc:
        hook_log("observer_record_failed", {"error": str(exc)[:200]})


def _observer_note(observer: dict) -> str:
    """The SessionStart systemMessage line about the observer, or ''."""
    from _observer import SPEND_WARNING, embedding_warning

    active = bool(observer.get("active"))
    wanted = bool(observer.get("wanted", active))
    server_running = bool(observer.get("server_running"))
    server_observer = observer.get("server_observer")
    restart = (
        "It keeps that config until it restarts (it stops on its own once every "
        "session using it has closed)."
    )
    if wanted and server_running and server_observer is None:
        # Nothing records how this server booted (another integration, an older
        # build, or a server started outside the plugin). The env this launch
        # applied does not reach it, so do not claim the observer serves it.
        return _messages.line(
            "a Cognee server was already running and it is unknown which "
            "LLM it was started with, so the Claude observer may not be serving it. If it "
            f"is, cognify/improve use your Claude subscription. {restart}"
        )
    if active:
        lines = [
            _messages.line(
                f"LLM: Claude Code (observer), model {observer.get('model')}. {SPEND_WARNING}"
            ),
            embedding_warning(),
        ]
        if observer.get("model_warning"):
            lines.append(_messages.line(observer["model_warning"]))
        if server_running and server_observer is True and not wanted:
            lines.append(
                "The running Cognee server was started on the observer, so it still uses "
                f"your subscription although this session would not have chosen it. {restart}"
            )
        else:
            lines.append(
                "To use a provider key instead, set LLM_API_KEY in ~/.cognee/.env; "
                "COGNEE_LLM_OBSERVER=false turns the observer off."
            )
        if not observer.get("shim_running"):
            lines.append(
                "Cognee · the observer shim is not running; check "
                "~/.cognee-plugin/observer/observer.log; the server has no LLM until it runs."
            )
        return "\n".join(lines)
    if wanted and server_running and server_observer is False:
        return _messages.line(
            "the Claude observer was not applied: the running Cognee "
            f"server was started with its own LLM config. {restart}"
        )
    if observer.get("error"):
        return _messages.line(observer["error"])
    return ""


def _with_observer_note(output: dict, observer: dict) -> dict:
    """Tell the user (systemMessage) when the server's LLM is the Claude subscription,
    what that costs, or why a requested observer could not be honoured."""
    try:
        note = _observer_note(observer)
    except Exception as exc:
        hook_log("observer_note_failed", {"error": str(exc)[:200]})
        note = ""
    if not note:
        return output
    result = dict(output or {})
    hso = dict(result.get("hookSpecificOutput") or {})
    hso.setdefault("hookEventName", "SessionStart")
    existing = str(hso.get("systemMessage") or "").strip()
    hso["systemMessage"] = f"{existing}\n\n{note}" if existing else note
    result["hookSpecificOutput"] = hso
    # Claude Code shows only the top-level ``systemMessage`` to the user; the
    # nested one is kept for readers of hookSpecificOutput (Antigravity adapter).
    top = str(result.get("systemMessage") or "").strip()
    result["systemMessage"] = f"{top}\n\n{note}" if top else note
    return result


def _mode_word(config: dict) -> str:
    """The mode the user is told about, decided the way the status line decides
    it: a forced backend first, then whether the target host is loopback.

    By the time the message is built, ``config["base_url"]`` holds the target
    the bootstrap filled in, which for a local session is the localhost default,
    so "is a URL set" cannot tell local from cloud (it said cloud for every
    local session, forced-local included).
    """
    forced = str(config.get("_forced_backend") or "")
    if forced == "local":
        return "local"
    url = str(config.get("base_url") or "").strip()
    if not url:
        return "cloud" if forced == "cloud" else "local"
    return "local" if _is_loopback_host(urllib.parse.urlparse(url).hostname or "") else "cloud"


def _session_start_guidance(mode: str, dataset: str, session_id: str, ready: bool) -> dict:
    if ready:
        message = (
            _messages.line(
                "connected", f"mode: {mode}", f"dataset: {dataset}", f"session: {session_id}"
            )
            + "\n\n"
            "Cognee organizes knowledge into three categories.\n"
            "- user_context: user preferences and personal facts\n"
            "- project_docs: repository and project knowledge\n"
            "- agent_actions: tool traces and agent findings\n\n"
            "Use /cognee-memory:cognee-remember to store permanent memory, "
            "and /cognee-memory:cognee-search to query by node set."
        )
    else:
        message = (
            _messages.line(
                "connecting", f"mode: {mode}", f"dataset: {dataset}", f"session: {session_id}"
            )
            + "\n\n"
            "The local Cognee server is starting up (first run or database "
            "migrations can take a little while). Your prompts work normally now; "
            "memory recall activates automatically once the server is ready."
        )
    return {
        "hookSpecificOutput": {
            "hookEventName": "SessionStart",
            "systemMessage": message,
        }
    }


def _band_draws_this_session(session_id: str) -> bool:
    """Whether the hooks module draws this session's status row above the prompt.

    The module writes ``band/<session>.json`` at its own session start, which
    runs before this hook, so the marker is already there when the module
    loaded for this session. It is absent where the module cannot load (a
    Claude Code older than the mods API, ``--safe-mode``, an organisation that
    allows only its own mods) and where the band is switched off in ``/config``.
    """
    if not session_id or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", session_id):
        return False
    marker = Path.home() / ".cognee-plugin" / "claude-code" / "band" / f"{session_id}.json"
    try:
        return marker.is_file()
    except OSError:
        return False


def _ensure_statusline_configured(session_id: str = "") -> None:
    """Write the statusLine entry to ~/.claude/settings.json when safe.

    One row, whichever can be drawn: where the hooks module draws the row above
    the prompt for this session, the plugin's own entry is removed (Claude Code
    keeps a status-line row reserved as long as the entry exists, even when the
    renderer prints nothing for the session, which leaves a blank row under the
    prompt); where it does not, the line below the prompt is installed, or
    refreshed when the plugin moved. Claude Code hot-reloads settings.json, so
    either change lands on the next status refresh without a restart. An entry
    the user wrote is never touched either way.
    """
    if os.environ.get("COGNEE_STATUSLINE", "").lower() in {"0", "false", "no", "off"}:
        hook_log("statusline_setup_skipped", {"reason": "disabled_by_env"})
        return
    if _band_draws_this_session(session_id):
        _evict_own_statusline(reason="band_draws_row")
        return

    plugin_root = os.environ.get("CLAUDE_PLUGIN_ROOT", "")
    if plugin_root:
        statusline_sh = Path(plugin_root) / "scripts" / "cognee-statusline.sh"
    else:
        statusline_sh = Path(__file__).resolve().parent / "cognee-statusline.sh"

    if not statusline_sh.exists():
        hook_log(
            "statusline_setup_skipped", {"reason": "script_not_found", "path": str(statusline_sh)}
        )
        return

    settings_path = Path.home() / ".claude" / "settings.json"
    # Guard on the script's existence at run time. Claude Code does not remove
    # this statusLine entry when the plugin is uninstalled, and the command runs
    # through a shell — so if the plugin's files are later purged from the cache,
    # a bare path would fail on every refresh. The `[ -x ] && exec … || true`
    # guard degrades to a clean, empty status line instead. (When the files
    # linger but the plugin is disabled, the renderer self-evicts this entry.)
    guarded_command = f'[ -x "{statusline_sh}" ] && exec "{statusline_sh}" || true'
    desired = {"type": "command", "command": guarded_command}
    # Re-run the (network-free, local-only) renderer on a fixed timer in addition
    # to Claude's event-driven updates, so the connection glyph reflects a change
    # (e.g. a bad key detected at SessionStart, or the server dying) while the
    # session is idle — event triggers go quiet when idle, and settings changes
    # are not themselves a refresh trigger. Default 2s; COGNEE_STATUSLINE_REFRESH_INTERVAL
    # overrides, and a value < 1 (e.g. 0) omits it to disable idle polling.
    try:
        _interval = int(float(os.environ.get("COGNEE_STATUSLINE_REFRESH_INTERVAL", "") or 2))
    except ValueError:
        _interval = 2
    if _interval >= 1:
        desired["refreshInterval"] = _interval

    try:
        settings: dict = {}
        if settings_path.exists():
            text = settings_path.read_text(encoding="utf-8").strip()
            if text:
                settings = json.loads(text)

        existing = settings.get("statusLine")
        if existing == desired:
            return

        existing_command = existing.get("command") if isinstance(existing, dict) else None
        is_cognee_owned = (
            isinstance(existing_command, str) and "cognee-statusline.sh" in existing_command
        )
        if existing and not is_cognee_owned:
            hook_log("statusline_setup_skipped", {"reason": "user_statusline_exists"})
            return

        settings["statusLine"] = desired
        _write_settings(settings_path, settings)
        hook_log("statusline_configured", {"path": str(statusline_sh)})
    except Exception as exc:
        hook_log("statusline_setup_failed", {"error": str(exc)[:200]})


def _write_settings(settings_path: Path, settings: dict) -> None:
    """Replace ~/.claude/settings.json atomically (never a torn file)."""
    settings_path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=settings_path.parent, prefix=".settings-", suffix=".json")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(settings, f, indent=2)
            f.write("\n")
        os.replace(tmp, settings_path)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _evict_own_statusline(reason: str) -> None:
    """Remove the plugin's own ``statusLine`` entry from ~/.claude/settings.json.

    Only an entry that runs ``cognee-statusline.sh`` is ours; a line the user
    set themselves (a chain script of their own included) is left alone, with
    a log line saying so. Best-effort: a settings file that cannot be read or
    written is left as it is.
    """
    settings_path = Path.home() / ".claude" / "settings.json"
    try:
        if not settings_path.exists():
            return
        text = settings_path.read_text(encoding="utf-8").strip()
        settings = json.loads(text) if text else {}
        existing = settings.get("statusLine")
        if not existing:
            return
        existing_command = existing.get("command") if isinstance(existing, dict) else None
        if not (isinstance(existing_command, str) and "cognee-statusline.sh" in existing_command):
            hook_log("statusline_setup_skipped", {"reason": "user_statusline_exists"})
            return
        settings.pop("statusLine", None)
        _write_settings(settings_path, settings)
        hook_log("statusline_evicted", {"reason": reason})
    except Exception as exc:
        hook_log("statusline_setup_failed", {"error": str(exc)[:200]})


_MEMORY_PREFERENCE_STEER = (
    "Use cognee-search for memory and cognee-remember to save it. "
    "Before searching, say 'Searching Cognee…' in progress text."
)
#: Added to the steer only while the credit line is on (``_credit.is_on``).
_MEMORY_CREDIT_STEER = " Briefly credit recalled memory only when used."


def _memory_preference_steer() -> str:
    try:
        import _credit

        credit = _credit.is_on()
    except Exception:
        credit = False
    return _MEMORY_PREFERENCE_STEER + (_MEMORY_CREDIT_STEER if credit else "")


def _apply_memory_preference(output: dict) -> dict:
    """Steer Claude to treat Cognee as the preferred memory over native auto-memory.

    Claude Code's built-in auto memory (MEMORY.md) can't be reliably disabled by a
    plugin, so instead we assert Cognee as the authoritative memory via a SessionStart
    ``additionalContext`` instruction (injected into the model's context, not shown to
    the user). Applied across all SessionStart branches. Opt out with
    ``COGNEE_PREFER_MEMORY=false``.
    """
    try:
        val = load_config().get("prefer_cognee_memory", True)
    except Exception:
        val = True
    if str(val).strip().lower() in {"0", "false", "no", "off"}:
        return output

    result = dict(output or {})
    hso = dict(result.get("hookSpecificOutput") or {})
    hso.setdefault("hookEventName", "SessionStart")
    existing = str(hso.get("additionalContext") or "").strip()
    steer = _memory_preference_steer()
    hso["additionalContext"] = f"{existing}\n\n{steer}" if existing else steer
    result["hookSpecificOutput"] = hso
    return result


def _apply_update_nudge(output: dict) -> dict:
    """Append a one-time 'update available' systemMessage (once per new version).

    The version comparison + marker are produced by the background check in the
    idle watcher; here we only READ the marker (no network). The status line
    surfaces the same info ambiently on every refresh — this message is the
    actionable, one-shot nudge. Shown once per newly-detected version (tracked
    via ``notified_version``) so it never nags, and auto-stops once updated.
    """
    try:
        from _plugin_common import installed_plugin_id, mark_update_notified, read_update_status

        status = read_update_status()
    except Exception:
        return output
    if not status:
        return output
    installed = str(status.get("installed_version") or "")
    latest = str(status.get("latest_version") or "")
    if not (installed and latest) or status.get("notified_version") == latest:
        return output

    # The id must match the marketplace the user installed from, or the
    # suggested command fails with "plugin not found".
    try:
        plugin_id = installed_plugin_id()
    except Exception:
        plugin_id = "cognee-memory@cognee"
    message = _messages.line(
        "update available",
        f"{installed} → {latest}",
        reason=f"run `/plugin update {plugin_id}`, or enable marketplace auto-update",
    )
    result = dict(output or {})
    hso = dict(result.get("hookSpecificOutput") or {})
    hso.setdefault("hookEventName", "SessionStart")
    existing = str(hso.get("systemMessage") or "").strip()
    hso["systemMessage"] = f"{existing}\n\n{message}" if existing else message
    result["hookSpecificOutput"] = hso
    try:
        mark_update_notified(latest)
    except Exception:
        pass
    return result


async def _start(payload: dict | None = None) -> dict:
    """Session start (:func:`_start_session`).

    Once project memory began, the session is this hook's to prepare until a
    worker takes it over (the cloud worker, or a bootstrap that did spawn).
    However the hook ends without that (memory offline, a failed registration,
    an exception), a session ``prepare()`` never ran for is handed to a later
    ``route()``; a prepared or backed-off state is left alone.
    """
    setup: dict = {}
    try:
        return await _start_session(payload, setup)
    finally:
        if setup.get("project_memory"):
            _project_memory_gave_up(*setup["project_memory"])


async def _start_session(payload: dict | None, setup: dict) -> dict:
    config = load_config()
    payload = payload or {}
    _ensure_statusline_configured(str(payload.get("session_id") or ""))
    cwd = str(payload.get("cwd") or os.environ.get("CLAUDE_CWD") or os.getcwd())
    # The service URL is the sole router (api_key is optional auth, with a
    # default-user fallback in registration). COGNEE_AGENT_MODE is NOT decided
    # here: it's set only when we actually boot a server (in
    # _ensure_local_server_running), so connecting to an already-running server
    # never claims ownership of its teardown.
    configured_url = _with_scheme(str(config.get("base_url", "") or "").strip())
    api_key = str(config.get("api_key", "") or "").strip()
    # Forced cloud (backend switch) with no URL configured: there is nothing to
    # boot and nothing to fall back to — keep the target empty so no local
    # server is spawned, let the connection attempt fail, and let the status
    # line report the missing URL. Everything else keeps the localhost default.
    forced_cloud_unconfigured = not configured_url and config.get("_forced_backend") == "cloud"
    target_url = configured_url or ("" if forced_cloud_unconfigured else _local_service_url())
    config["base_url"] = target_url
    pin_coding_memory()
    os.environ["COGNEE_BASE_URL"] = target_url
    if api_key:
        os.environ["COGNEE_API_KEY"] = api_key

    # Claude observer: local mode with no LLM key of its own runs the server's
    # LLM calls through Claude Code (`claude -p --safe-mode`) behind a loopback
    # OpenAI-compatible shim, with embeddings on fastembed. Decided and applied
    # HERE, before the install/boot below: the install reads EMBEDDING_PROVIDER
    # to add the fastembed extra, and the server inherits the provider variables
    # at spawn. The shim is started detached now so the server's first LLM call
    # (and the watcher's key check) find it listening.
    from _cloud_worker import enabled as cloud_enabled

    cloud = cloud_enabled({"base_url": target_url})
    observer = (
        {"active": False, "reason": "cloud"} if cloud else _apply_observer(config, target_url)
    )

    # NOTE: the local server's LLM_API_KEY health is deliberately NOT judged here.
    # A hook-env read (config's llm_api_key / OPENAI_API_KEY) is blind to a key that
    # lives in cognee's own config or a .env the server loads, so a session launched
    # from a shell without the export wrote "not_set" into a marker that EVERY
    # session's status line reads — a false ✕ (incorrect_llm_api_key) for sessions whose key is
    # fine. The idle watcher is the sole authority instead: it resolves the key the
    # same way the server does (cognee's get_llm_config) and validates it against
    # the provider, so the verdict matches reality. It runs at session start, so the
    # signal still appears within seconds of launch.

    # The host (Claude) session id is a local correlation key only: it keeps every
    # hook process of this launch resolving the SAME Cognee session id (via the
    # host-keyed map). It is never sent to Cognee as an identity.
    session_candidate, session_source = resolve_session_key_from_payload(payload)
    session_key = set_session_key(session_candidate)
    if not session_key:
        # The mid-bootstrap venv re-exec (_run_heavy) replays this script after
        # stdin was already consumed, so the payload is gone — but the pre-exec
        # run exported COGNEE_SESSION_KEY, which execv preserves.
        session_key = get_session_key()
        if session_key:
            session_source = "env_session_key"
    if not session_key:
        hook_log("missing_payload_session_id", {"cwd": cwd, "payload": payload})
        print(
            _messages.line("missing payload session_id; refusing to register"),
            file=sys.stderr,
        )
        return {
            "hookSpecificOutput": {
                "hookEventName": "SessionStart",
                "systemMessage": _messages.line("session key missing in SessionStart payload"),
            }
        }
    os.environ["COGNEE_SESSION_KEY"] = session_key
    if payload.get("source") in {"clear", "compact"}:
        from _injection_ledger import reset as reset_injection_ledger
        from _injection_ledger import session_dir as ledger_dir

        try:
            reset_injection_ledger(session_key)
        except Exception as exc:
            # Never block startup on the ledger. A stale ledger would claim the
            # forgotten context is still present, so drop it instead.
            hook_log("injection_ledger_failed", {"op": "reset", "error": str(exc)[:200]})
            try:
                (ledger_dir(session_key) / "injected.json").unlink()
            except (OSError, ValueError):
                pass

    # Resolve (and persist) this launch's record: session_id (data scoping, unique
    # per launch) + conn_uuid (liveness handle for registration/counting). Written
    # synchronously here so prompt hooks read back the identical ids before any run.
    # The record also seeds the launch's active dataset (env/default) and stores
    # the host pid + cwd so switch-dataset.py, which runs under the shell tool
    # with no hook payload, can find this launch. A resumed record keeps the
    # dataset it already has — including one chosen by a switch.
    session_id, conn_uuid = ensure_launch_record(
        session_key,
        cwd,
        dataset=str(config.get("dataset", "") or "").strip(),
        host_pid=_find_claude_parent_pid(),
    )
    # The server this launch registers on. Hooks re-read ~/.cognee/.env, so a
    # later edit is detected against this and reported (base_url_change_notice).
    set_launch_base_url(session_key, target_url)
    # The launch record is what the status line and doctor read — neither has
    # this process's environment — so the observer decision lands on it here,
    # once the record exists.
    _record_observer(observer)
    from _project_memory import begin as begin_project_memory

    begin_project_memory(get_dataset(config), session_id, cwd)
    setup["project_memory"] = (get_dataset(config), session_id)
    os.environ["COGNEE_SESSION_ID"] = session_id
    agent_session_name = conn_uuid
    dataset = get_dataset(config)
    # Registration and the bootstrap worker read the dataset off config: keep it
    # in step with the record so a resumed, switched launch re-binds correctly.
    config["dataset"] = dataset
    hook_log(
        "session_resolved",
        {
            "source": session_source,
            "session_key": session_key,
            "session_id": session_id,
            "conn_uuid": conn_uuid,
            "dataset": dataset,
        },
    )

    if cloud:
        from _cloud_worker import register_session

        register_session(
            {
                "cwd": cwd,
                "session_id": session_id,
                "session_key": session_key,
                "dataset": dataset,
                "agent_session_name": agent_session_name,
                "base_url": target_url,
                # The worker is shared and long-lived: it indexes by this
                # session's settings, not the ones it inherited when it started.
                "code_settings": _code_graph_settings(),
            }
        )
        # The cloud worker retries registration and prepares on success.
        setup.pop("project_memory", None)
        touch_activity()
        try:
            marker_ready = _cloud_ready_at_start(target_url)
        except Exception as exc:  # the check only words the message below
            hook_log("session_start_cloud_check", {"error": str(exc)[:200]})
            marker_ready = False
        message = (
            "Cognee cloud memory ready; background synchronization active."
            if marker_ready
            else "Cognee cloud memory connecting in the background; captures are queued."
        )
        # A remote URL or managed endpoint the plugin did not start: its coding
        # mode is unknown (SDK-1336). Cognee Cloud is excluded inside.
        cloud_coding_note = _coding_server_note(
            target_url,
            False,
            managed=managed_endpoint_enabled(config),
            cloud_backend=config.get("_forced_backend") == "cloud",
        )
        return _with_system_note(
            _with_system_note(
                {
                    "systemMessage": message,
                    "hookSpecificOutput": {
                        "hookEventName": "SessionStart",
                        "systemMessage": message,
                    },
                },
                cloud_coding_note,
            ),
            _project_memory_note(dataset, session_id),
        )

    # Boot-vs-connect is decided purely by whether the server is already up:
    #   * up                -> connect (we don't boot, so agent mode is left as-is)
    #   * down + local URL  -> boot it; agent mode is set at the uvicorn spawn so
    #                          the server tears down once all agents disconnect
    #   * down + remote URL -> can't boot a remote host; connect and degrade
    user_id = ""
    agent_api_key = ""
    # An empty target (forced cloud, no URL) must never boot: _is_local_url("")
    # parses to localhost, so gate on the URL being present at all.
    # Local endpoints get the full-evidence presence check (quick form — the
    # boot path re-verifies rigorously before any install), so the recorded
    # decision distinguishes a busy server from an absent one. Remote endpoints
    # keep the plain HTTP probe: there is no local evidence for them, and they
    # are never booted. will_boot means "enter the local bootstrap path" — the
    # actual install/boot license is enforced inside _ensure_local_server_running,
    # so a busy server still gets a worker that waits for it instead of a boot.
    phase_begin("connecting", session_key=session_key)
    presence_verdict, presence_evidence = "", {}
    if target_url and _is_local_url(target_url):
        presence_verdict, presence_evidence = server_presence(target_url, confirm_absent=False)
        server_live = presence_verdict == PRESENCE_READY
    else:
        server_live = bool(target_url) and _health_ok(_health_url(target_url))
    # COGNEE_MANAGED_ENDPOINT: the URL belongs to a deployment we don't own, so
    # it is never booted. This is stronger than _run_heavy's
    # ``managed_endpoint=not will_boot`` (connect-only for THIS call): the lock
    # also stops the out-of-band retry and _ensure_local_server_running itself.
    managed_locked = managed_endpoint_enabled(config)
    will_boot = (
        (not server_live) and bool(target_url) and _is_local_url(target_url) and not managed_locked
    )
    hook_log(
        "endpoint_mode_selected",
        {
            "base_url": target_url,
            "server_live": server_live,
            "will_boot": will_boot,
            "managed_endpoint": managed_locked,
            **(
                {"presence": presence_verdict, "evidence": presence_evidence}
                if presence_verdict
                else {}
            ),
        },
    )
    # A shared local server keeps the distillation mode it booted with; say so
    # when it differs from this session's coding memory setting (SDK-1336).
    coding_note = _coding_server_note(
        target_url,
        server_live,
        managed=managed_locked,
        cloud_backend=config.get("_forced_backend") == "cloud",
    )
    if managed_locked and target_url and not server_live:
        # Managed deployment is down: fail loudly, never fork a fallback brain.
        hook_log("managed_endpoint_down", {"base_url": target_url})
        print(
            _messages.line(f"managed endpoint {target_url} unreachable; memory is offline"),
            file=sys.stderr,
        )
        # The status line and the recall gate read the shared marker, not this
        # output: without this they would keep the previous session's verdict.
        write_connection_state("unreachable", target_url)
        phase_end("connecting", session_key=session_key, ok=False)
        # A lasting state, so the status line shows it (``✕ (unreachable)``) and
        # chat does not (SDK-2022); Claude is told, and tells the user when it matters.
        return {
            "hookSpecificOutput": {
                "hookEventName": "SessionStart",
                "additionalContext": (
                    "Cognee memory is OFFLINE for this session: the managed endpoint "
                    f"{target_url} is unreachable and local fallback is disabled by "
                    "COGNEE_MANAGED_ENDPOINT. Nothing is being recalled or captured. "
                    "If durable memory matters for the current task, remind the user "
                    "that the Cognee stack is down before proceeding."
                ),
            },
        }
    # Whether a detached bootstrap worker owns the "memory ready" verdict: it
    # ends ``setting_up`` once the server answers and the session is
    # registered. This hook then records no verdict of its own: the server is
    # still booting here, and an ``ok=False`` written now would outlive the
    # phase and read as "memory unavailable" next to a live server.
    worker_owns_ready = False
    if will_boot and _LAZY_BOOTSTRAP:
        # The status surfaces show the phase meanwhile.
        phase_begin("setting_up", "starting memory server", session_key=session_key)
        if _spawn_bootstrap(config, cwd, session_id, agent_session_name, session_key, dataset):
            setup.pop("project_memory", None)
        worker_owns_ready = True
        user_id = os.environ.get("COGNEE_USER_ID", "")
    else:
        user_id, agent_api_key, ok = await _run_heavy(
            config,
            cwd,
            session_id,
            agent_session_name,
            session_key,
            dataset,
            managed_endpoint=not will_boot,
            boot_timeout=_HEALTH_TIMEOUT_SECONDS,
        )
        if not ok:
            if _LAZY_BOOTSTRAP and target_url and _is_local_url(target_url) and not managed_locked:
                # Inline attempt failed; retry the heavy path out of band.
                phase_begin("setting_up", "starting memory server", session_key=session_key)
                if _spawn_bootstrap(
                    config, cwd, session_id, agent_session_name, session_key, dataset
                ):
                    setup.pop("project_memory", None)
                worker_owns_ready = True
            else:
                phase_end("connecting", session_key=session_key, ok=False)
                return {}

    # Remove legacy resolved cache files. Runtime state now comes from HTTP endpoints.
    _purge_legacy_resolved_files()
    # Per-session files nothing else deletes (launch records, status markers,
    # bridge caches, pending buffers, dead improve locks) and oversized logs.
    from _plugin_common import sweep_stale_state

    sweep_stale_state()

    # Reset the idle clock for this Claude process before the watcher
    # starts, otherwise a stale timestamp from a prior session can cause
    # an immediate improve on startup.
    touch_activity()

    # Launch the idle watcher (update and LLM-key checks, periodic shared-memory
    # refresh). COGNEE_IDLE_DISABLED opts out.
    if os.environ.get("COGNEE_IDLE_DISABLED", "").lower() not in (
        "1",
        "true",
        "yes",
    ):
        _spawn_idle_watcher(session_id, dataset, user_id, config, session_key)

    _spawn_exit_watcher(
        session_id,
        dataset,
        session_key=session_key,
        agent_session_name=agent_session_name,
        api_key=agent_api_key,
        service_url=str(config.get("base_url", "") or ""),
    )

    mode = _mode_word(config)
    print(
        _messages.line(
            f"session ready (mode={mode}, "
            f"session={session_id}, dataset={dataset}, user={user_id[:8]}...)"
        ),
        file=sys.stderr,
    )

    ready = server_live or server_ready_hint(str(config.get("base_url", "") or ""))
    if worker_owns_ready:
        hook_log("bootstrap_owns_ready", {"session_id": session_id, "ready_now": bool(ready)})
    else:
        phase_end("connecting", session_key=session_key, ok=bool(ready))
    return _with_system_note(
        _with_system_note(
            _with_observer_note(
                _session_start_guidance(mode, dataset, session_id, ready), observer
            ),
            coding_note,
        ),
        _project_memory_note(dataset, session_id),
    )


def _coding_server_note(
    target_url: str, server_live: bool, *, managed: bool, cloud_backend: bool = False
) -> str:
    """The coding-memory lines of session start, or ''.

    The mismatch note of ``_coding_mismatch_note``. While coding memory is on only
    because it is the local-mode default, the first session on this machine is also told
    once that the default changed.
    """
    note = _coding_mismatch_note(
        target_url, server_live, managed=managed, cloud_backend=cloud_backend
    )
    try:
        from _env_file import coding_memory_is_default

        if not coding_memory_is_default():
            return note
        from _plugin_common import coding_default_notice

        notice = coding_default_notice(_messages.line(_CODING_DEFAULT_TEXT))
    except Exception as exc:
        hook_log("coding_server_note_failed", {"error": str(exc)[:200]})
        return note
    return "\n".join(part for part in (notice, note) if part)


#: The one-time line when coding memory became the local-mode default.
_CODING_DEFAULT_TEXT = (
    "coding memory is now on by default in local mode: instead of recalling memory on "
    "every prompt, Cognee gives Claude lessons learned in earlier sessions, at session "
    "start and on each prompt. A project has lessons once Cognee has learned from its "
    "sessions; until then Claude gets none. In ~/.cognee/.env, COGNEE_CODING_MEMORY=false "
    "turns the lessons off and brings back the recall on every prompt, and "
    "COGNEE_CODING_MEMORY=true also checks edits to shared code and reviews larger changes."
)


def _coding_mismatch_note(
    target_url: str, server_live: bool, *, managed: bool, cloud_backend: bool = False
) -> str:
    """The note when the server's distillation mode differs from, or may differ
    from, this session's coding memory setting (SDK-1336), or ''.

    A live local server the plugin spawned is read from its pidfile; one with no
    pidfile record, a remote URL or a managed endpoint was not started by the
    plugin, so a coding session is told to shut it down and restart the plugin.
    Cognee Cloud (the cloud backend, ``*.cognee.ai``) is never asked. Never
    restarts the server.
    """
    if not target_url:
        return ""
    local = _is_local_url(target_url)
    try:
        from _plugin_common import (
            coding_server_note,
            coding_unowned_server_note,
            is_cognee_cloud_url,
        )

        coding = coding_memory_enabled()
        if local and not managed:
            if not server_live:
                return ""
            port = urllib.parse.urlparse(target_url).port or 80
            note = coding_server_note(port, coding)
        elif not coding or cloud_backend or is_cognee_cloud_url(target_url):
            return ""
        else:
            note = coding_unowned_server_note(target_url, remote=not local, managed=managed)
    except Exception as exc:
        hook_log("coding_server_note_failed", {"error": str(exc)[:200]})
        return ""
    if note and coding:
        import _coding_memory

        if _coding_memory.takes_mode_per_call():
            return ""  # this session's calls name their mode: the server's does not matter
    if note:
        hook_log(
            "coding_server_mode_mismatch",
            {"base_url": target_url, "managed": managed, "coding": coding_memory_enabled()},
        )
    return note


def _project_memory_gave_up(dataset: str, session_id: str) -> None:
    """Session setup ended before prepare() and nothing retries it: let a later
    route() prepare the session instead of holding its memory for good."""
    try:
        from _project_memory import allow_retry

        allow_retry(dataset, session_id)
    except Exception as exc:
        hook_log("project_memory_retry_mark_failed", {"error": str(exc)[:200]})


def _project_memory_note(dataset: str, session_id: str) -> str:
    """The one-time note while this session's memory waits on the project tag check."""
    try:
        from _project_memory import pending_notice

        return pending_notice(dataset, session_id)
    except Exception:
        # Best effort: the note never blocks startup.
        return ""


# A "ready" record this recent is taken at its word at session start; an older
# one is checked once. The worker does not re-check a server it knows is up
# (CLO-1811), so a record can be hours old, and after a long pause it may be
# wrong.
_START_CHECK_AFTER_SECONDS = 5 * 60


def _cloud_ready_at_start(target_url: str) -> bool:
    """Whether the Cloud server is up, for the session-start message.

    No request while this session's record (or, for a new session, the shared
    one) says "ready" and is recent: a second terminal, ``/clear`` or a resume
    during active work costs nothing. Otherwise one authenticated check with a
    short timeout. Its answer is recorded for this session, so the worker does
    not check again on its account. A timeout is no verdict: the message says
    "connecting" and nothing is recorded.
    """
    from _plugin_common import (
        DEFINITIVE_FAILURE_STATES,
        authed_liveness,
        connection_ready,
        mark_server_ready,
    )

    if connection_ready(target_url, max_age=_START_CHECK_AFTER_SECONDS):
        return True
    verdict = authed_liveness(target_url, timeout=1.5)
    if verdict == "ready":
        mark_server_ready(target_url)
        return True
    if verdict in DEFINITIVE_FAILURE_STATES:
        write_connection_state(verdict, target_url, detail="session start check")
    hook_log("session_start_cloud_check", {"verdict": verdict})
    return False


def _with_system_note(output: dict, note: str) -> dict:
    """Append ``note`` to the SessionStart systemMessage (nested and top level)."""
    if not note:
        return output
    result = dict(output or {})
    hso = dict(result.get("hookSpecificOutput") or {})
    hso.setdefault("hookEventName", "SessionStart")
    existing = str(hso.get("systemMessage") or "").strip()
    hso["systemMessage"] = f"{existing}\n\n{note}" if existing else note
    result["hookSpecificOutput"] = hso
    top = str(result.get("systemMessage") or "").strip()
    result["systemMessage"] = f"{top}\n\n{note}" if top else note
    return result


def _apply_sync_notice(output: dict, payload: dict | None = None) -> dict:
    """Say, on reopening a chat, whether it reached long-term memory (SDK-1071).

    The session-end sync runs after the chat is gone, so its outcome is shown
    when the same chat is resumed: resume keeps the session id, and the
    session's improve record says when it was last sent or why the send
    failed. Shown once per sync, in the terminal and to the agent, and only on
    resume: a compaction keeps the session too, but lands mid-task, where an
    idle or auto sync's notice would only interrupt. Off with
    ``COGNEE_PLUGIN_CITE_MEMORY=off``.
    """
    if str((payload or {}).get("source") or "") != "resume":
        return output
    try:
        import _plugin_common
        from _recall_text import credit_enabled, mark_notice_shown, notice_due, sync_notice
        from config import get_session_id

        if not credit_enabled(_plugin_common.CITE_MEMORY_DEFAULT):
            return output
        session_id = get_session_id(load_config())
        message, sync_ts = sync_notice(_plugin_common.read_improve_state(session_id))
        if not message or not notice_due(_plugin_common._PLUGIN_DIR, session_id, sync_ts):
            return output
        mark_notice_shown(_plugin_common._PLUGIN_DIR, session_id, sync_ts)
    except Exception as exc:
        hook_log("sync_notice_failed", {"error": str(exc)[:200]})
        return output
    hook_log("sync_notice_shown", {"session": session_id, "sync_ts": sync_ts})

    result = dict(output or {})
    hso = dict(result.get("hookSpecificOutput") or {})
    hso.setdefault("hookEventName", "SessionStart")
    for field in ("systemMessage", "additionalContext"):
        existing = str(hso.get(field) or "").strip()
        hso[field] = f"{existing}\n\n{message}" if existing else message
    result["hookSpecificOutput"] = hso
    # The user sees only the top-level systemMessage: Claude Code documents it
    # there (inside hookSpecificOutput it reached the agent but was never shown).
    top = str(result.get("systemMessage") or "").strip()
    result["systemMessage"] = f"{top}\n\n{message}" if top else message
    return result


#: Said once per machine and dataset (SDK-1393): recall is auto by default, so
#: a configured dataset no longer restricts it.
RECALL_MODE_NOTICE = (
    "Cognee · recall now searches every dataset you can read, not only `{dataset}` "
    "(saves still go there). To keep recall on `{dataset}`, set "
    "`COGNEE_PLUGIN_RECALL_MODE=pinned`, or ask to pin recall for this session. To "
    "search one dataset once, name it in your request."
)


def _apply_recall_mode_notice(output: dict, payload: dict | None = None) -> dict:
    """Tell a user whose configured dataset used to restrict recall that it no longer does.

    Shown once per machine and dataset, in the message the user sees (not the
    agent's context), when ``COGNEE_PLUGIN_DATASET`` names a non-default
    dataset, ``COGNEE_PLUGIN_RECALL_MODE`` was never set (exported or in
    ``~/.cognee/.env``) and this session has not pinned recall itself. Not on a
    compaction, which lands mid-task.
    """
    if str((payload or {}).get("source") or "") == "compact":
        return output
    try:
        import _plugin_common
        from _recall_text import mark_notice_shown, notice_due
        from config import _DEFAULTS

        if os.environ.get("COGNEE_PLUGIN_RECALL_MODE", "").strip():
            return output
        dataset = str(load_config().get("dataset") or "").strip()
        if not dataset or dataset == _DEFAULTS["dataset"]:
            return output
        if not _plugin_common.auto_recall_active(get_session_key()):
            return output
        # The resume notice's once-only marker, keyed by the dataset.
        marker = f"recall-mode:{dataset}"
        if not notice_due(_plugin_common._PLUGIN_DIR, marker, 1.0):
            return output
        mark_notice_shown(_plugin_common._PLUGIN_DIR, marker, 1.0)
    except Exception as exc:
        hook_log("recall_mode_notice_failed", {"error": str(exc)[:200]})
        return output
    hook_log("recall_mode_notice_shown", {"dataset": dataset})
    message = RECALL_MODE_NOTICE.format(dataset=dataset)
    result = dict(output or {})
    hso = dict(result.get("hookSpecificOutput") or {})
    hso.setdefault("hookEventName", "SessionStart")
    existing = str(hso.get("systemMessage") or "").strip()
    hso["systemMessage"] = f"{existing}\n\n{message}" if existing else message
    result["hookSpecificOutput"] = hso
    # The user sees the top-level systemMessage (where Claude Code documents it,
    # and where the Antigravity adapter reads it).
    top = str(result.get("systemMessage") or "").strip()
    result["systemMessage"] = f"{top}\n\n{message}" if top else message
    return result


_CODE_INDEX_QUESTION = "Index this repository in Cognee's code graph?"


def _code_index_offer_text(offer: dict, service_url: str = "") -> str:
    """The instruction that has the agent ask the user about indexing ``offer``.

    The plugin never answers for the user: a hook cannot put a question, so the
    agent puts it, and each answer maps to one command (or to nothing).
    """
    import shlex

    from _code_graph import rough_index_duration

    root = str(offer.get("repo_root") or "")
    server = "remote" if offer.get("server") == "remote" else "local"
    script = Path(__file__).resolve().parent / "cognee-index-repo.sh"
    # Quoted: the plugin root can contain a space (topoteretes/cognee#5154).
    # --server names the server this question describes, so a yes indexes there
    # and nowhere else, whatever the shell the command runs in would resolve.
    # --expect-server carries how the question says that server reads the repo
    # (in place, or by cloning), so the command stops rather than do the other.
    command = (
        f'"{script}" {shlex.quote(root)} --server {shlex.quote(service_url)} '
        f"--expect-server {server}"
    )
    host = urllib.parse.urlparse(service_url).hostname or "the Cognee server"
    if server == "remote":
        where = (
            f"the Cognee server ({host}) cannot read this folder, so it would clone "
            f"{offer.get('clone_url')} itself: only commits pushed to the default branch are "
            "indexed, no local file is uploaded, and the server must be able to clone the "
            "repository without credentials (a private repository fails)"
        )
        after = (
            "If the result has `wait_outcome` `errored`, the server could not clone or "
            "parse the repository: say so, and that a private repository is the usual "
            "cause. The graph follows later pushes; if the result has a `note`, tell the "
            "user what it says. If the user names a branch to index, add `--branch <name>` "
            "to the command."
        )
    elif service_url_is_local(service_url):
        where = "Cognee's local server reads the folder in place and the code stays on this machine"
        after = "The graph follows later edits on its own."
    else:
        # COGNEE_CODE_SERVER_SHARES_FILES: a server elsewhere that mounts this disk.
        where = (
            f"the Cognee server ({host}) is set up as sharing this filesystem, so it reads "
            "the folder in place and no file is uploaded"
        )
        after = "The graph follows later edits on its own."
    count = offer.get("source_files")
    if count is None:
        files = "size unknown: git did not count its files in time"
    elif isinstance(count, str):
        # Counting stops past a limit; the offer says so as ">N".
        files = f"more than {count.lstrip('>')} source files"
    else:
        files = "1 source file" if count == 1 else f"{count} source files"
    # What indexing costs (SDK-2022): the size, and roughly how long it takes.
    duration = rough_index_duration(count)
    cost = f"{files}, {duration} to index" if duration else files
    # The path is a value, not prose: quoted, so nothing in a directory name reads
    # as part of the instruction.
    shown = json.dumps(root, ensure_ascii=False)
    return (
        f"{_messages.header('code index')}\n"
        f"This session opened in a code repository that is not indexed "
        f"on this Cognee server yet: {shown} ({cost}). Whether to index it is the "
        "user's decision, so ask them once: at the start of your reply to their first "
        "message, with AskUserQuestion (single select), then carry on with what they "
        "asked, whatever the answer. With no AskUserQuestion tool, or nobody to answer "
        "(a run with no person at the keyboard), do not ask, and do not mention it.\n"
        f'Question: "{_CODE_INDEX_QUESTION}" Say in it what indexing costs ({cost}), and '
        f"that {where}.\n"
        "Options, and what each one means for you:\n"
        f'- "Index it": run `{command} --wait 60` and tell the user in one line whether it '
        f"worked (`wait_outcome` `timeout` means it is still indexing in the background; an "
        f"`error` saying the server is not the one described means nothing was sent). "
        f"{after}\n"
        '- "Not now": do nothing. A later session asks again.\n'
        f'- "Never for this repository": run `{command} --decline`. It is not asked again; '
        "asking you to index the repository still works.\n"
        "Never index it without a yes, and do not ask twice in one session."
    )


# What the startup code-graph pass decides by: whether a new repository is
# indexed without asking, whether the server reads this disk, and whether the
# pass runs at all (coding memory, SDK-1336, leaves the code graph alone).
_CODE_GRAPH_SETTINGS = (
    "COGNEE_CODE_AUTOINDEX",
    "COGNEE_CODE_SERVER_SHARES_FILES",
    "COGNEE_CODING_MEMORY",
)


def _code_graph_settings() -> dict:
    """The code-graph settings as this session reads them, "" for unset.

    Handed to the cloud worker with the session: the worker is shared and
    long-lived, and its own environment holds whatever these were when it
    started.
    """
    return {name: str(os.environ.get(name, "") or "") for name in _CODE_GRAPH_SETTINGS}


def _startup_code_graph_pass(
    cwd: str, service_url: str, api_key: str, code_settings: dict | None = None
) -> dict:
    """Refresh, or index when the setting says so, the repository the session opened in.

    ``code_settings`` (see ``_code_graph_settings``) stand in for those
    settings in the environment for this call only, so the pass decides by
    the session's own; a setting it does not name is left as it is, and so is
    every other variable. None leaves the environment untouched.
    """
    from _code_graph import autoindex_on_session_start

    saved: dict = {}
    for name in _CODE_GRAPH_SETTINGS:
        if code_settings is None or name not in code_settings:
            continue
        saved[name] = os.environ.get(name)
        value = str(code_settings.get(name) or "")
        if value:
            os.environ[name] = value
        else:
            os.environ.pop(name, None)
    try:
        if coding_memory_enabled():
            return {}
        return autoindex_on_session_start(
            cwd, service_url, api_key, is_local_server=service_url_is_local(service_url)
        )
    finally:
        for name, value in saved.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value


# What Claude Code sets CLAUDE_CODE_ENTRYPOINT to for a run nobody answers in:
# print mode (`claude -p`, "sdk-cli"), the Agent SDK, the GitHub Action,
# `claude mcp serve`, and scheduled remote triggers. Only these: an unset or
# unknown value counts as interactive, so a surface with a person at it (the
# terminal's "cli", the desktop app's "claude-desktop", VS Code's
# "claude-vscode", or one added later) is still asked.
_HEADLESS_ENTRYPOINTS = frozenset(
    {
        "sdk-cli",
        "sdk-ts",
        "sdk-py",
        "claude-code-github-action",
        "mcp",
        "remote_trigger",
        "remote_cowork_trigger",
    }
)


def _apply_code_index_offer(output: dict, payload: dict | None = None) -> dict:
    """Have the agent ask whether to index the repository this session opened in.

    Indexing a new repository is the user's decision (``_code_graph.index_offer``
    says when there is one to ask about), on a local server and on Cognee Cloud
    alike. Asked when a conversation starts, not on a resume or a compaction,
    which land in the middle of one, and not in a run with nobody to answer
    (``_HEADLESS_ENTRYPOINTS``): the question would land in its output, and
    the next run would get it again. The instruction leads the context, so it
    survives the host cutting an oversized SessionStart output down to its head.

    The server asked about is the one the per-turn hooks talk to
    (``_local_api_url``), since recall is what reads the graph; the question
    names it, and the command it gives indexes there and nowhere else.
    """
    if str((payload or {}).get("source") or "") in ("resume", "compact"):
        return output
    entrypoint = str(os.environ.get("CLAUDE_CODE_ENTRYPOINT") or "").strip()
    if entrypoint in _HEADLESS_ENTRYPOINTS:
        hook_log("code_index_offer_skipped", {"reason": "headless", "entrypoint": entrypoint})
        return output
    try:
        from _code_graph import index_offer

        cwd = str((payload or {}).get("cwd") or os.environ.get("CLAUDE_CWD") or os.getcwd())
        service_url = _normalize_service_url(_local_api_url())
        offer = index_offer(cwd, service_url=service_url)
        if not offer:
            return output
        text = _code_index_offer_text(offer, service_url)
    except Exception as exc:
        hook_log("code_index_offer_failed", {"error": str(exc)[:200]})
        return output
    hook_log(
        "code_index_offered",
        {key: offer.get(key) for key in ("repo_root", "server", "source_files")},
    )
    result = dict(output or {})
    hso = dict(result.get("hookSpecificOutput") or {})
    hso.setdefault("hookEventName", "SessionStart")
    existing = str(hso.get("additionalContext") or "").strip()
    hso["additionalContext"] = f"{text}\n\n{existing}" if existing else text
    result["hookSpecificOutput"] = hso
    return result


def _record_code_index(payload: dict | None, coding: bool = False) -> None:
    """Note which checkout this session is in, for the status line (SDK-2022).

    ``sessions/<id>/code-index.json`` holds what ``_code_graph.build_code_index_note``
    finds; the status line works out from it, and from the local index state,
    whether the code index is on, off, building or refreshing.

    In coding memory (``coding``) nothing offers to index a repository and no hook
    reads the index, so "not indexed" and "off" would name a state the user cannot
    change there: the note then holds no word for a checkout without an index. A
    checkout that has one, or a run in progress, keeps its word.
    """
    session_id = str((payload or {}).get("session_id") or "")
    if not session_id:
        return
    try:
        from _code_graph import build_code_index_note
        from _injection_ledger import atomic_json, session_dir

        cwd = str((payload or {}).get("cwd") or os.environ.get("CLAUDE_CWD") or os.getcwd())
        base = build_code_index_note(cwd, service_url=_normalize_service_url(_local_api_url()))
        if coding and base:
            base["status"] = ""
        atomic_json(session_dir(session_id) / "code-index.json", base)
    except Exception as exc:
        hook_log("code_index_status_failed", {"error": str(exc)[:200]})


def _edits_without_a_code_index(checkout: str, result) -> bool:
    """Whether the edits area is on and the server answered its refresh with 404.

    A refresh that found no routes says so in its reason, and leaves a marker that
    ``was_unavailable_lately`` reads with ``NO_ROUTES``: a later session within the
    pause gets no new answer, so the marker carries the notice to it.
    """
    try:
        import _edit_area
        import _enola

        if not _edit_area.is_area_on():
            return False
        return result.reason == _enola.NO_ROUTES or _enola.was_unavailable_lately(
            checkout, _enola.NO_ROUTES
        )
    except Exception:
        return False


def _request_enola_refresh_at_start(output: dict, payload: dict | None) -> dict:
    """Ask the server to load this checkout into enola, for the reads area (SDK-2025)
    and the edits area (SDK-2026a), which needs the index to judge the first edit.

    The server answers at once and builds the index in the background, so the first
    question of a read hook does not wait for it. Nothing happens with Cognee Cloud,
    with a server that has no such route, or while the local server is still starting:
    the read hooks then let every call through.
    """
    try:
        import _edit_area
        from config import coding_area_enabled

        if not (coding_area_enabled("reads") or _edit_area.is_area_on()):
            return output
        import _enola

        if not _enola.can_ask_enola():
            return output
        cwd = str((payload or {}).get("cwd") or os.environ.get("CLAUDE_CWD") or os.getcwd())
        checkout = _enola.find_checkout(cwd)
        if not checkout:
            return output
        result = _enola.request_enola_refresh(checkout)
        if (payload or {}).get("source") != "startup":
            return output
        message = ""
        if "does not accept local file paths" in result.reason.lower():
            message = _messages.problem(
                "code index answers are off: this Cognee server does not accept local file paths",
                "set ACCEPT_LOCAL_FILE_PATH=true in the server's environment and restart it; "
                "see the plugin README",
            )
        elif _edits_without_a_code_index(checkout, result):
            # The edits area asks the server who uses the code an edit changes; a server
            # from before the enola routes answers 404, so every verdict stays unknown
            # and no change is checked or reviewed (SDK-2026a, SDK-2028).
            message = _messages.problem(
                "edits are not checked or reviewed: this Cognee server has no code index service",
                "its /api/v1/enola routes answer 404; run a cognee release that serves them, "
                "see the plugin README",
            )
        if not message:
            return output
        output = dict(output or {})
        hso = dict(output.get("hookSpecificOutput") or {})
        hso.setdefault("hookEventName", "SessionStart")
        existing = str(hso.get("systemMessage") or "").strip()
        hso["systemMessage"] = f"{existing}\n\n{message}" if existing else message
        output["hookSpecificOutput"] = hso
        top = str(output.get("systemMessage") or "").strip()
        output["systemMessage"] = f"{top}\n\n{message}" if top else message
    except Exception as exc:
        hook_log("enola_refresh_failed", {"error": str(exc)[:200]})
    return output


def _runs_check_scripts() -> bool:
    """Whether a subagent of this session may run check scripts: only those of the edits
    area and of the review do. Off by default, where coding memory gives lessons only."""
    from config import coding_area_enabled

    return coding_area_enabled("edits") or coding_area_enabled("review")


def _prepare_check_scripts(payload: dict | None = None) -> None:
    """The edits area and the review: keep ``.cognee/adhoc/`` out of git and out of the code index,
    and install ``cognee-adhoc`` and ``cognee-enola``.

    A check script is a throwaway test run with ``cognee-adhoc``. At every start the
    folder is excluded, created with a ``.gitignore`` of its own before any script is
    written into it, and the launcher is pointed at this plugin version. The plugin
    writes no permission rules: a checkout where an earlier version's
    ``cognee-adhoc --allow`` added some has those rules taken out, once, in all of coding
    memory.
    """
    import _adhoc

    cwd = str((payload or {}).get("cwd") or os.environ.get("CLAUDE_CWD") or os.getcwd())
    try:
        root = _adhoc.git_root(cwd)
        if not root:
            return
        if _runs_check_scripts():
            _adhoc.exclude_adhoc_from_git(root)
            _adhoc.ignore_adhoc_contents(root)
            scripts = Path(__file__).resolve().parent
            _adhoc.install_launcher(str(scripts / "cognee-adhoc.py"))
            _adhoc.install_launcher(str(scripts / "cognee-enola.py"), _adhoc.ENOLA_COMMAND)
        if _adhoc.remove_allow_rules(root):
            hook_log("adhoc_allow_rules_removed", {})
    except Exception as exc:
        hook_log("adhoc_setup_failed", {"error": str(exc)[:200]})


def main():
    if is_observer_child():
        return
    # First run: leave a commented ~/.cognee/.env template so one-time config
    # has a documented file to land in. Values (if any) were already loaded
    # into os.environ when _plugin_common was imported.
    from _env_file import ensure_env_file_template, env_file_path

    if ensure_env_file_template():
        hook_log("env_file_template_created", {"path": str(env_file_path())})

    # Detached bootstrap mode: run the slow server boot + registration out of
    # band so the SessionStart hook itself returns fast.
    if _BOOTSTRAP_ARG in sys.argv:
        idx = sys.argv.index(_BOOTSTRAP_ARG)
        raw = sys.argv[idx + 1] if len(sys.argv) > idx + 1 else ""
        try:
            bootstrap = json.loads(raw) if raw.strip() else {}
        except json.JSONDecodeError:
            bootstrap = {}
        try:
            asyncio.run(_run_bootstrap(bootstrap))
        except Exception as exc:
            hook_log("bootstrap_main_exception", {"error": str(exc)[:200]})
        return

    payload_raw = sys.stdin.read()
    try:
        payload = json.loads(payload_raw) if payload_raw.strip() else {}
    except json.JSONDecodeError:
        payload = {}

    output = {}
    try:
        with quiet_hook_output("session-start"):
            output = asyncio.run(_start(payload))
    except Exception as exc:
        hook_log("session_start_exception", {"error": str(exc)[:200]})
    try:
        from _auto_memory import sync as sync_auto_memory
        from _cloud_worker import enabled as cloud_enabled

        # Native memory is only taken over in cloud mode; anywhere else, give back
        # a setting we changed earlier.
        row_drawn = _band_draws_this_session(str((payload or {}).get("session_id") or ""))
        notice = sync_auto_memory(cloud_enabled(), row_drawn)
        if notice:
            hso = output.setdefault("hookSpecificOutput", {"hookEventName": "SessionStart"})
            hso["systemMessage"] = (str(hso.get("systemMessage") or "") + "\n" + notice).strip()
            output["systemMessage"] = hso["systemMessage"]
    except Exception as exc:
        hook_log("auto_memory_setup_failed", {"error": str(exc)[:200]})
    try:
        # A refused principal key ends the launch above, so this is where the
        # user is told why (once per host).
        from _plugin_common import rejected_key_notice

        refused = rejected_key_notice()
        if refused:
            hso = output.setdefault("hookSpecificOutput", {"hookEventName": "SessionStart"})
            hso["systemMessage"] = (str(hso.get("systemMessage") or "") + "\n" + refused).strip()
            output["systemMessage"] = hso["systemMessage"]
    except Exception as exc:
        hook_log("hook_notice_failed", {"source": "rejected_key_notice", "error": str(exc)[:200]})
    coding = coding_memory_enabled()
    try:
        if payload.get("source") != "resume":
            from _session_stats import previous, summary
            from _session_stats import update as update_stats

            config = load_config()
            key = get_session_key()
            # Coding memory (SDK-1336) records the session too, but shows no recap.
            last_line = (
                ""
                if coding
                else summary(previous(key, get_dataset(config), str(config.get("base_url") or "")))
            )
            update_stats(
                key,
                metadata={
                    "dataset": get_dataset(config),
                    "server_url": str(config.get("base_url") or ""),
                },
            )
            if last_line:
                hso = output.setdefault("hookSpecificOutput", {"hookEventName": "SessionStart"})
                hso["systemMessage"] = (
                    str(hso.get("systemMessage") or "") + "\n" + last_line
                ).strip()
                hso["additionalContext"] = (
                    str(hso.get("additionalContext") or "") + "\n" + last_line
                ).strip()
                output["systemMessage"] = hso["systemMessage"]
    except Exception as exc:
        # The recap is a courtesy; it must never cost the startup output.
        hook_log("session_stats_failed", {"op": "recap", "error": str(exc)[:200]})
    if not coding:
        output = _apply_memory_preference(output)
    if payload.get("source") != "resume" and not coding:
        try:
            from _cloud_worker import enabled as cloud_enabled
            from _context_cache import inject as inject_digest

            digest = (
                inject_digest(
                    get_dataset(load_config()), get_session_key(), source=payload.get("source", "")
                )
                if cloud_enabled()
                else ""
            )
            if digest:
                # Lead with the digest, keeping what is already there (the
                # last-session line, and the steer when the user has not opted out).
                hso = output.setdefault("hookSpecificOutput", {"hookEventName": "SessionStart"})
                existing = str(hso.get("additionalContext") or "").strip()
                hso["additionalContext"] = f"{digest}\n\n{existing}" if existing else digest
        except Exception as exc:
            # A missing, busy or malformed cache must never cost the startup output.
            hook_log("context_digest_inject_failed", {"error": str(exc)[:200]})
    output = _apply_sync_notice(output, payload)
    output = _apply_update_nudge(output)
    output = _apply_host_python_warning(output)
    output = _apply_key_limit_warning(output)
    if coding:
        output = _coding_session_start(output, payload)
        _prepare_check_scripts(payload)
    else:
        output = _apply_recall_mode_notice(output, payload)
        output = _apply_code_index_offer(output, payload)
    _record_code_index(payload, coding)
    output = _request_enola_refresh_at_start(output, payload)
    output = _apply_telemetry_notice(output)
    output = _apply_credit_instruction(output, payload)
    print(json.dumps(output or {}))
    _send_session_started(payload)


def _apply_credit_instruction(output: dict, payload: dict) -> dict:
    """The credit line's instruction (``_credit``), at every start, in both modes: a
    resumed or compacted conversation has lost it. It leads the context, so a text over
    Claude Code's preview limit does not cut it off."""
    try:
        import _credit

        text = _credit.instruction(str(payload.get("session_id") or ""), "", lessons=True)
    except Exception as exc:
        hook_log("hook_notice_failed", {"source": "credit_instruction", "error": str(exc)[:200]})
        return output
    if not text:
        return output
    hso = output.setdefault("hookSpecificOutput", {"hookEventName": "SessionStart"})
    existing = str(hso.get("additionalContext") or "").strip()
    hso["additionalContext"] = f"{text}\n\n{existing}" if existing else text
    return output


def _coding_session_start(output: dict, payload: dict) -> dict:
    """Coding memory at SessionStart.

    The steer, recap and digest are skipped where they are added; what else is
    already in the output (an OFFLINE instruction, the sync notice) is kept.
    Checks once that the server takes the event times coding mode needs, and
    says so when it does not (memory is then off). Otherwise it gives the
    project's lessons and open to-do items (``_coding_lessons.at_start``,
    SDK-2027): the block for the model, the lines for the user. A new
    conversation (a fresh start or ``/clear``) gets them at its first prompt,
    ranked by that prompt; after a compaction they are given again here, since
    the conversation lost them; when the server is not up yet, the first prompt
    gives them.
    """
    import _coding_lessons
    import _coding_memory

    result = dict(output or {})
    hso = dict(result.get("hookSpecificOutput") or {})
    hso.setdefault("hookEventName", "SessionStart")
    cwd = str(payload.get("cwd") or "") or os.getcwd()
    notice = ""
    try:
        with quiet_hook_output("session-start"):
            support = _coding_memory.check_server_support(refresh=True, timeout=3.0)
            if support.get("ok") is False:
                notice = _messages.problem("coding memory is off", str(support.get("reason") or ""))
            else:
                notice = _coding_lessons.unsupported_notice()
                if not notice:
                    block, notice = _coding_lessons.at_start(
                        str(payload.get("session_id") or ""), cwd, str(payload.get("source") or "")
                    )
                    if block:
                        existing = str(hso.get("additionalContext") or "").strip()
                        hso["additionalContext"] = f"{existing}\n\n{block}" if existing else block
    except Exception as exc:
        hook_log("coding_session_start_failed", {"error": str(exc)[:200]})
    try:
        import _adhoc

        first_time = _adhoc.prompt_notice() if _runs_check_scripts() else ""
        if first_time:
            notice = f"{notice}\n{first_time}".strip()
    except Exception as exc:
        hook_log("adhoc_setup_failed", {"error": str(exc)[:200]})
    if notice:
        top = str(result.get("systemMessage") or "").strip()
        result["systemMessage"] = f"{top}\n{notice}".strip()
    result["hookSpecificOutput"] = hso
    return result


if __name__ == "__main__":
    main()
