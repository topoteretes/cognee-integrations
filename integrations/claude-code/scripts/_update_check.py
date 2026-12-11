"""The plugin update check, split out of _plugin_common.py to keep that file
under the plugin directory's per-file size limit.

Import it through _plugin_common, which re-exports every name here. Names
that live in _plugin_common are looked up there at call time (``_pc.<name>``),
so a monkeypatch on _plugin_common reaches this module too.
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

import _plugin_common as _pc

# --- Plugin update check (Phase 2) -------------------------------------------
# A background, hourly-guarded check comparing the installed plugin version against
# the version published on the marketplace's git ref. The network call runs only
# here (in the background idle watcher); the hot path (SessionStart message,
# status line) merely READS the marker file this writes — never the network.
# Talks only to raw.githubusercontent (CDN, no API rate limit) over the shared
# certifi TLS context. Opt out with COGNEE_UPDATE_CHECK=off.
_UPDATE_CHECK_FILE = _pc._PLUGIN_DIR / "update-check.json"
_UPDATE_CHECK_INTERVAL_DEFAULT = 3600.0
_UPDATE_DEFAULT_REPO = "topoteretes/cognee-integrations"
_UPDATE_DEFAULT_REF = "main"
_UPDATE_PLUGIN_ENTRY = "cognee-memory"
_KNOWN_MARKETPLACES = Path.home() / ".claude" / "plugins" / "known_marketplaces.json"
# Claude Code's install registry: rewritten the moment `/plugin update` (or a
# marketplace auto-update) installs a new version — unlike the version-pinned
# plugin dirs, it reflects an update in the same session it happened in.
_INSTALLED_PLUGINS_FILE = Path.home() / ".claude" / "plugins" / "installed_plugins.json"


def _update_check_enabled() -> bool:
    return os.environ.get("COGNEE_UPDATE_CHECK", "").strip().lower() not in (
        "0",
        "false",
        "no",
        "off",
    )


def auto_update_enabled() -> bool:
    """Automatic plugin updates: on unless ``COGNEE_AUTO_UPDATE`` is off."""
    return os.environ.get("COGNEE_AUTO_UPDATE", "").strip().lower() not in (
        "0",
        "false",
        "no",
        "off",
    )


def _parse_semver(value: str):
    """Parse the numeric X.Y.Z core (ignoring any -pre/+build suffix); None if not X.Y.Z."""
    core = str(value or "").strip().lstrip("vV").split("-", 1)[0].split("+", 1)[0]
    parts = core.split(".")
    if len(parts) != 3:
        return None
    try:
        return tuple(int(p) for p in parts)
    except ValueError:
        return None


def _semver_gt(a: str, b: str) -> bool:
    pa, pb = _parse_semver(a), _parse_semver(b)
    return bool(pa and pb and pa > pb)


def _installed_plugin_version() -> str:
    candidates = []
    root = os.environ.get("CLAUDE_PLUGIN_ROOT", "").strip()
    if root:
        candidates.append(Path(root) / ".claude-plugin" / "plugin.json")
    candidates.append(Path(__file__).resolve().parent.parent / ".claude-plugin" / "plugin.json")
    for path in candidates:
        try:
            version = str(json.loads(path.read_text(encoding="utf-8")).get("version") or "").strip()
            if version:
                return version
        except Exception:
            continue
    return ""


def _recorded_install_version() -> str:
    """Newest cognee-memory version recorded in Claude Code's install registry.

    ``installed_plugins.json`` maps ``<plugin>@<marketplace>`` to a list of
    installs. '' when the file is missing, unreadable, or has no parseable
    cognee-memory entry. Mirrored (not imported) by the status-line renderer,
    which stays free of this module.
    """
    try:
        data = json.loads(_INSTALLED_PLUGINS_FILE.read_text(encoding="utf-8"))
    except Exception:
        return ""
    plugins = data.get("plugins") if isinstance(data, dict) else None
    if not isinstance(plugins, dict):
        return ""
    best, best_str = (), ""
    for key, installs in plugins.items():
        if str(key).split("@", 1)[0] != _UPDATE_PLUGIN_ENTRY:
            continue
        for install in installs if isinstance(installs, list) else []:
            version = str(install.get("version") or "") if isinstance(install, dict) else ""
            parsed = _parse_semver(version)
            if parsed and parsed > best:
                best, best_str = parsed, version
    return best_str


_UPDATE_DEFAULT_PLUGIN_ID = _UPDATE_PLUGIN_ENTRY + "@cognee"


def installed_plugin_id() -> str:
    """The ``<plugin>@<marketplace>`` id this install is registered under.

    The marketplace half depends on where the user installed from
    (``cognee-memory@cognee`` from this repo's marketplace,
    ``cognee-memory@anthropic-plugin-directory`` from the official directory),
    and ``/plugin update`` only accepts the id the install is actually
    registered under. Reads Claude Code's install registry; when several
    marketplaces have an entry, prefers the one holding the newest version.
    Falls back to the repo marketplace id when the registry is missing or
    has no cognee-memory entry.
    """
    try:
        data = json.loads(_INSTALLED_PLUGINS_FILE.read_text(encoding="utf-8"))
    except Exception:
        return _UPDATE_DEFAULT_PLUGIN_ID
    plugins = data.get("plugins") if isinstance(data, dict) else None
    if not isinstance(plugins, dict):
        return _UPDATE_DEFAULT_PLUGIN_ID
    best_key, best = "", ()
    for key, installs in plugins.items():
        name, sep, marketplace = str(key).partition("@")
        if name != _UPDATE_PLUGIN_ENTRY or not sep or not marketplace:
            continue
        newest = ()
        for install in installs if isinstance(installs, list) else []:
            version = str(install.get("version") or "") if isinstance(install, dict) else ""
            parsed = _parse_semver(version)
            if parsed and parsed > newest:
                newest = parsed
        if not best_key or newest > best:
            best_key, best = str(key), newest
    return best_key or _UPDATE_DEFAULT_PLUGIN_ID


def _plugin_root() -> Path:
    root = os.environ.get("CLAUDE_PLUGIN_ROOT", "").strip()
    return Path(root) if root else Path(__file__).resolve().parent.parent


def _same_path(a: str, b: Path) -> bool:
    try:
        return bool(a) and Path(a).resolve() == b.resolve()
    except (OSError, ValueError):
        return False


def running_install() -> dict:
    """The registry entry of the install this copy of the plugin runs from.

    ``{"id", "marketplace", "scope", "project_path", "version"}``, or {} when the
    registry has no cognee-memory entry. One person can have several installs
    (user scope, and project or local ones), and the one to update is the one
    running, which is the outdated one. It is the entry whose ``installPath`` is
    this plugin's folder; failing that, the user-scope entry with the newest
    version, which is what a plain ``claude`` start runs.
    """
    try:
        data = json.loads(_INSTALLED_PLUGINS_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {}
    plugins = data.get("plugins") if isinstance(data, dict) else None
    if not isinstance(plugins, dict):
        return {}
    root = _plugin_root()
    fallback, fallback_version = {}, None
    for key, installs in plugins.items():
        name, sep, marketplace = str(key).partition("@")
        if name != _UPDATE_PLUGIN_ENTRY or not sep or not marketplace:
            continue
        for install in installs if isinstance(installs, list) else []:
            if not isinstance(install, dict):
                continue
            entry = {
                "id": str(key),
                "marketplace": marketplace,
                "scope": str(install.get("scope") or "user").strip() or "user",
                "project_path": str(install.get("projectPath") or "").strip(),
                "version": str(install.get("version") or ""),
            }
            if _same_path(str(install.get("installPath") or ""), root):
                return entry
            parsed = _parse_semver(entry["version"]) or ()
            if entry["scope"] == "user" and (fallback_version is None or parsed > fallback_version):
                fallback, fallback_version = entry, parsed
    return fallback


def _update_source() -> Optional[tuple]:
    """Return (repo, ref) to read the published version from, or None to skip.

    Reads the 'cognee' marketplace source from Claude's known_marketplaces.json.
    A non-github source (e.g. a local-path dev install) returns None so local
    checkouts never nag themselves; a missing/odd file falls back to the default
    repo (the normal published case).
    """
    try:
        data = json.loads(_KNOWN_MARKETPLACES.read_text(encoding="utf-8"))
        entry = data.get("cognee") if isinstance(data, dict) else None
        source = entry.get("source") if isinstance(entry, dict) else None
        if isinstance(source, dict):
            if source.get("source") == "github" and source.get("repo"):
                return str(source["repo"]), str(source.get("ref") or _UPDATE_DEFAULT_REF)
            return None  # non-github (local path / other): skip, don't self-nag
    except FileNotFoundError:
        pass
    except Exception as exc:
        _pc.hook_log("update_source_read_failed", {"error": str(exc)[:200]})
    return _UPDATE_DEFAULT_REPO, _UPDATE_DEFAULT_REF


def _fetch_published_version(repo: str, ref: str, etag: str) -> tuple:
    """GET the raw marketplace.json and read the plugin entry's version.

    Returns (version, new_etag, error). version is '' on 304/not-found/error so
    the caller keeps the previously-known latest.
    """
    url = f"https://raw.githubusercontent.com/{repo}/{ref}/.claude-plugin/marketplace.json"
    req = urllib.request.Request(url, method="GET")
    if etag:
        req.add_header("If-None-Match", etag)
    try:
        with urllib.request.urlopen(req, timeout=5.0, context=_pc._https_context()) as resp:
            body = resp.read().decode("utf-8")
            new_etag = resp.headers.get("ETag", "") or etag
            data = json.loads(body)
            plugins = data.get("plugins", []) if isinstance(data, dict) else []
            for plugin in plugins:
                if isinstance(plugin, dict) and plugin.get("name") == _UPDATE_PLUGIN_ENTRY:
                    return str(plugin.get("version") or ""), new_etag, ""
            return "", new_etag, "entry_not_found"
    except urllib.error.HTTPError as exc:
        if exc.code == 304:
            return "", etag, ""  # unchanged since last check
        return "", etag, f"http_{exc.code}"
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
        return "", etag, str(exc)[:120]


_UPDATE_MARKETPLACE = "cognee"
# Keys other writers own: the once-per-version notice and the automatic update's
# record. The check re-reads them just before writing, so a session that set one
# while the check was fetching keeps it.
_MARKER_KEPT_KEYS = ("notified_version", "auto_update")


def _write_marker(values: dict) -> None:
    current = _pc._load_json_file(_UPDATE_CHECK_FILE)
    for key in _MARKER_KEPT_KEYS:
        if key in current:
            values[key] = current[key]
    _pc._write_json_file(_UPDATE_CHECK_FILE, values)


def maybe_check_for_update() -> None:
    """Background, ≤hourly update check. Writes the marker. Never raises.

    Call from a background process (the idle watcher) — never a synchronous hook,
    since it may make a network call (bounded to 5s, ≤ once per interval).
    """
    try:
        if not _update_check_enabled():
            return
        marker = _pc._load_json_file(_UPDATE_CHECK_FILE)
        interval = _pc._float_env("COGNEE_UPDATE_CHECK_INTERVAL", _UPDATE_CHECK_INTERVAL_DEFAULT)
        now = datetime.now(timezone.utc).timestamp()
        if now - float(marker.get("last_checked_at", 0) or 0) < interval:
            return  # checked recently
        installed = _pc._installed_plugin_version()
        marketplace = running_install().get("marketplace") or _UPDATE_MARKETPLACE
        if marketplace != _UPDATE_MARKETPLACE:
            # Another marketplace (Anthropic's plugin directory) serves its own,
            # reviewed version, which can lag ours, and Claude Code updates it
            # itself. Comparing it with ours would offer versions it can't get.
            _write_marker(
                {
                    "last_checked_at": now,
                    "installed_version": installed,
                    "latest_version": "",
                    "update_available": False,
                    "source": f"marketplace:{marketplace}",
                    "error": "",
                }
            )
            return
        source = _update_source()
        if source is None:
            return  # local-dev / unknown source
        repo, ref = source
        latest, etag, error = _fetch_published_version(repo, ref, str(marker.get("etag") or ""))
        if not latest:
            latest = str(marker.get("latest_version") or "")  # 304/error: keep prior
        update_available = bool(installed and latest and _semver_gt(latest, installed))
        _write_marker(
            {
                "last_checked_at": now,
                "installed_version": installed,
                "latest_version": latest,
                "update_available": update_available,
                "etag": etag,
                "source": f"{repo}@{ref}",
                "error": error,
            }
        )
        _pc.hook_log(
            "update_check",
            {
                "installed": installed,
                "latest": latest,
                "available": update_available,
                "error": error,
            },
        )
    except Exception as exc:
        _pc.hook_log("update_check_failed", {"error": str(exc)[:200]})


def read_update_status() -> dict:
    """Zero-network read of the update marker for surfacing.

    Returns the marker dict only when an update is genuinely available; {} when
    disabled, absent, or already current (so callers can treat truthiness as
    "should nudge").

    The marker is a snapshot from the last background check, so it goes stale the
    moment the plugin is updated — it would keep claiming an update is available
    until the next check (≤ an hour later). Guard against that here, at read time:
    the snapshot is only trustworthy while its ``installed_version`` is still the
    version actually running. A mismatch means the update already landed, so the
    nudge is suppressed immediately rather than after the next network check.
    Two suppression signals, either one clears the nudge:
    - the running version moved past the marker's ``installed_version`` (the
      session restarted into the new copy), or
    - Claude Code's install registry (``installed_plugins.json``) already
      records a version at or past ``latest_version`` — `/plugin update`
      rewrites it immediately, so this clears the nudge in the very session
      the update happened in, even though that session still RUNS the old
      copy (installs are version-pinned dirs and only a restart re-points
      the hooks).
    """
    if not _update_check_enabled():
        return {}
    marker = _pc._load_json_file(_UPDATE_CHECK_FILE)
    if not (
        isinstance(marker, dict)
        and marker.get("update_available")
        and marker.get("installed_version")
        and marker.get("latest_version")
    ):
        return {}
    # An undeterminable running version falls back to trusting the marker, so a
    # missing/unreadable plugin.json degrades to the previous behaviour.
    running = _pc._installed_plugin_version()
    if running and running != marker.get("installed_version"):
        return {}
    recorded = _parse_semver(_recorded_install_version())
    published = _parse_semver(str(marker.get("latest_version") or ""))
    if recorded and published and recorded >= published:
        return {}
    return marker


def mark_update_notified(version: str) -> None:
    """Record that the one-time SessionStart message for `version` has been shown."""
    try:
        marker = _pc._load_json_file(_UPDATE_CHECK_FILE)
        if not marker:
            return
        marker["notified_version"] = str(version or "")
        _pc._write_json_file(_UPDATE_CHECK_FILE, marker)
    except Exception as exc:
        _pc.hook_log("update_notified_write_failed", {"error": str(exc)[:200]})


# --- Automatic update ---------------------------------------------------------
# When the check above has found a newer version of an install from this repo's
# marketplace, session start launches ``cognee-auto-update.py`` in the
# background, which updates the install through Claude Code's own commands. Claude
# Code keeps each version in its own folder, so a session still running the old
# one is not disturbed; the new version runs from the next start. The outcome is
# kept in the marker's ``auto_update`` record and reported once at a later start.
# Opt out with COGNEE_AUTO_UPDATE=false.
_AUTO_UPDATE_LOCK = _pc._PLUGIN_DIR / "auto-update.lock"
_AUTO_UPDATE_COMMAND_TIMEOUT = 300.0
# A run that has not finished by then died; a failed one is tried again after a day.
_AUTO_UPDATE_STALE_SECONDS = 3600.0
_AUTO_UPDATE_RETRY_SECONDS = 86400.0


def _now() -> float:
    return datetime.now(timezone.utc).timestamp()


def _auto_update_record() -> dict:
    record = _pc._load_json_file(_UPDATE_CHECK_FILE).get("auto_update")
    return record if isinstance(record, dict) else {}


def _set_auto_update_record(record: dict) -> None:
    marker = _pc._load_json_file(_UPDATE_CHECK_FILE)
    marker["auto_update"] = record
    _pc._write_json_file(_UPDATE_CHECK_FILE, marker)


def should_start_auto_update(latest: str) -> bool:
    """Whether a background update to ``latest`` should start now.

    Not while another run for it is under way, not again once it updated, and
    after a failure only once a day has passed.
    """
    record = _auto_update_record()
    if str(record.get("version") or "") != latest:
        return True
    age = _now() - float(record.get("at") or 0)
    status = record.get("status")
    if status == "running":
        return age > _AUTO_UPDATE_STALE_SECONDS
    if status == "failed":
        return age > _AUTO_UPDATE_RETRY_SECONDS
    return False


def mark_auto_update_started(latest: str) -> None:
    """Record, before the background run starts, that it is under way, so a
    session starting meanwhile does not start a second one."""
    _set_auto_update_record({"version": latest, "status": "running", "at": _now()})


def _finish(latest: str, status: str, error: str = "") -> dict:
    record = {
        "version": latest,
        "status": status,
        "error": error[:300],
        "at": _now(),
        "reported": False,
    }
    _set_auto_update_record(record)
    _pc.hook_log(
        "auto_update_done" if status == "updated" else "auto_update_failed",
        {"version": latest, "status": status, "error": error[:200]},
    )
    return record


def _last_line(text: str) -> str:
    lines = [line.strip() for line in str(text or "").splitlines() if line.strip()]
    return lines[-1] if lines else ""


def run_auto_update(latest: str) -> dict:
    """Update the running install to ``latest``. Runs in the background child.

    Refreshes the marketplace (its local clone can predate the published
    version, and ``plugin update`` reads the clone), then updates the install in
    the scope it was made in, from its project folder for a project or local
    install. Succeeds only when Claude Code's registry then records ``latest``
    or newer: ``plugin update`` also exits 0 when it finds nothing newer.
    Returns the record it wrote ({} when another run holds the lock).
    """
    import shutil
    import subprocess

    from _file_lock import file_lock

    with file_lock(_AUTO_UPDATE_LOCK) as acquired:
        if not acquired:
            _pc.hook_log("auto_update_skipped", {"version": latest, "reason": "busy"})
            return {}
        install = running_install()
        plugin_id = install.get("id") or installed_plugin_id()
        marketplace = plugin_id.partition("@")[2]
        scope = install.get("scope") or "user"
        if marketplace != _UPDATE_MARKETPLACE:
            return _finish(latest, "failed", f"installed from {marketplace}")
        if scope == "managed":
            return _finish(latest, "failed", "managed install")
        claude = shutil.which("claude")
        if not claude:
            return _finish(latest, "failed", "the claude command was not found")
        _pc.hook_log("auto_update_started", {"version": latest, "id": plugin_id})
        update = [claude, "plugin", "update", plugin_id]
        cwd = None
        if scope != "user":
            update += ["--scope", scope]
            # A project or local install is found only from its own folder.
            cwd = install.get("project_path") or None
        for command, folder in (
            ([claude, "plugin", "marketplace", "update", marketplace], None),
            (update, cwd),
        ):
            try:
                result = subprocess.run(
                    command,
                    cwd=folder,
                    stdin=subprocess.DEVNULL,
                    capture_output=True,
                    text=True,
                    timeout=_AUTO_UPDATE_COMMAND_TIMEOUT,
                )
            except (OSError, subprocess.SubprocessError) as exc:
                return _finish(latest, "failed", str(exc))
            if result.returncode != 0:
                detail = _last_line(result.stderr) or _last_line(result.stdout)
                return _finish(
                    latest, "failed", f"{' '.join(command[1:4])}: {detail or result.returncode}"
                )
        recorded = _parse_semver(_recorded_install_version())
        wanted = _parse_semver(latest)
        if not (recorded and wanted and recorded >= wanted):
            return _finish(latest, "failed", "the marketplace did not offer this version yet")
        return _finish(latest, "updated")


def take_auto_update_report() -> dict:
    """The finished automatic update not yet reported to the user, marked as
    reported; {} when there is none."""
    record = _auto_update_record()
    if record.get("status") not in ("updated", "failed") or record.get("reported", True):
        return {}
    _set_auto_update_record({**record, "reported": True})
    return record
