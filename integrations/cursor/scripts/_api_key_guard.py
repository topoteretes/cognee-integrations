"""Persist explicit workspace/key rejection across hooks without storing credentials.

A plain 401 is not this contract. Already in-flight requests cannot be recalled;
every new request checks the durable verdict before sending. State is shared by
the Python host family, but scoped to the exact origin and credential digest.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path

import _messages
from _file_lock import file_lock

MARKER = 'ApiKey error="api_key_rejected"'
MESSAGE = _messages.line(
    "this workspace refuses the configured API key. Requests with that key "
    "are paused for 24 hours and queued captures are kept. Check your workspace "
    "membership, or configure another key to resume at once. The key may still work "
    "in another workspace."
)
#: How long a refused key is not sent. The marker means "refused now": a member who
#: is added back gets a working key again, so the block ends and the key is tried
#: once more; another refusal starts a new block.
BLOCK_SECONDS = 24 * 3600
#: An ended verdict is removed after this long (the sweep at session start).
_VERDICT_KEEP_SECONDS = 7 * 86400


def is_cognee_cloud_url(url: str) -> bool:
    """True for a Cognee Cloud host (``*.cognee.ai``). The plugin's one copy of the rule."""
    try:
        host = (urllib.parse.urlsplit(str(url or "").strip()).hostname or "").lower()
    except ValueError:
        return False
    return host == "cognee.ai" or host.endswith(".cognee.ai")


def _path(url: str, key: str) -> Path | None:
    if not key:
        return None
    parsed = urllib.parse.urlsplit(url)
    origin = (
        parsed.scheme.lower(),
        (parsed.hostname or "").lower(),
        parsed.port or (443 if parsed.scheme.lower() == "https" else 80),
    )
    digest = hashlib.sha256((repr(origin) + "\0" + key).encode()).hexdigest()
    return Path.home() / ".cognee-plugin" / "rejected-api-keys" / (digest + ".json")


def _read(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        # A damaged or unreadable verdict is no verdict, like a missing one: if
        # the key is still refused, the next marked 401 writes it again.
        return {}


def _write(path: Path, data: dict) -> None:
    temporary = path.with_name(uuid.uuid4().hex + ".tmp")
    try:
        fd = os.open(temporary, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(data, stream)
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def _blocked(state: dict, now: float = None) -> bool:
    """Whether a verdict still blocks its key: refused less than 24 hours ago."""
    if not state.get("rejected"):
        return False
    try:
        rejected_at = float(state.get("rejected_at") or 0)
    except (TypeError, ValueError):
        return False
    now = time.time() if now is None else now
    return now - rejected_at < BLOCK_SECONDS


def _folder() -> Path:
    return Path.home() / ".cognee-plugin" / "rejected-api-keys"


def is_rejected(url: str, key: str) -> bool:
    path = _path(url, key)
    return bool(path and _blocked(_read(path)))


def any_rejected() -> bool:
    """Whether a server refuses any key on this machine now."""
    try:
        return any(_blocked(_read(path)) for path in _folder().glob("*.json"))
    except OSError:
        return False


def prune_expired(now: float = None) -> int:
    """Remove verdicts that ended a week ago or more. Returns how many."""
    now = time.time() if now is None else now
    removed = 0
    try:
        paths = list(_folder().glob("*.json"))
    except OSError:
        return 0
    for path in paths:
        state = _read(path)
        try:
            rejected_at = float(state.get("rejected_at") or 0)
        except (TypeError, ValueError):
            rejected_at = 0.0
        if now - rejected_at >= BLOCK_SECONDS + _VERDICT_KEEP_SECONDS:
            try:
                path.unlink()
                path.with_suffix(".lock").unlink(missing_ok=True)
                removed += 1
            except OSError:
                pass
    return removed


def is_rejection(error) -> bool:
    if getattr(error, "code", None) != 401:
        return False
    headers = getattr(error, "headers", None)
    value = headers.get("WWW-Authenticate", "") if headers else ""
    # Do not interpret arbitrary bodies, Bearer challenges or substring matches.
    return bool(
        re.fullmatch(r'\s*ApiKey\s+error\s*=\s*"api_key_rejected"\s*', value, flags=re.IGNORECASE)
    )


def _record(url: str, key: str) -> None:
    path = _path(url, key)
    if not path:
        return
    with file_lock(path.with_suffix(".lock"), timeout=2) as acquired:
        if not acquired:
            raise RuntimeError("Cannot persist the rejected API key verdict")
        _write(
            path,
            {"rejected": True, "rejected_at": time.time(), "notified": _notified(_read(path))},
        )


def _notified(state: dict) -> list:
    """The hosts that have shown the notice for this verdict."""
    hosts = state.get("notified")
    return [str(host) for host in hosts] if isinstance(hosts, list) else []


def take_notice(url: str, key: str, host: str = "") -> str:
    """Claim the user-visible notice once per host, across its hooks and processes.

    The verdict is shared by every host on this machine, the notice is not: a
    host that pauses on a verdict another host met first still says why.
    """
    path = _path(url, key)
    if not path or not path.exists():
        return ""
    with file_lock(path.with_suffix(".lock"), timeout=2) as acquired:
        if not acquired:
            return ""
        state = _read(path)
        shown = _notified(state)
        if not _blocked(state) or host in shown:
            return ""
        state["notified"] = shown + [host]
        _write(path, state)
        return MESSAGE


def reject_if_blocked(url: str, key: str) -> None:
    if is_rejected(url, key):
        raise urllib.error.HTTPError(
            url,
            401,
            "API key requests paused",
            {"WWW-Authenticate": MARKER},
            io.BytesIO(b"Unauthorized"),
        )


def guarded_open(request, opener, **kwargs):
    key = ""
    if isinstance(request, urllib.request.Request):
        key = next(
            (value for name, value in request.header_items() if name.lower() == "x-api-key"), ""
        )
        url = request.full_url
    else:
        url = str(request)
    reject_if_blocked(url, key)
    try:
        return opener(request, **kwargs)
    except urllib.error.HTTPError as error:
        if key and is_rejection(error):
            try:
                _record(url, key)
            except Exception:
                # The verdict is bookkeeping. A lock that is busy or a disk that
                # is full must not replace the 401 the caller is handling.
                pass
        raise


def urlopen(request, **kwargs):
    # Resolve urllib at call time so tests and callers can still inject transport.
    return guarded_open(request, urllib.request.urlopen, **kwargs)
