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
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path

from _file_lock import file_lock

MARKER = 'ApiKey error="api_key_rejected"'
MESSAGE = (
    "Cognee: this workspace refuses the configured API key. Requests with that key "
    "are paused and queued captures are retained. Check your workspace membership "
    "and configure a valid key, then restart the agent. The key may still work in "
    "another workspace."
)


def is_cognee_cloud_url(url: str) -> bool:
    host = (urllib.parse.urlsplit(url).hostname or "").lower()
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
    except FileNotFoundError:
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


def is_rejected(url: str, key: str) -> bool:
    path = _path(url, key)
    return bool(path and _read(path).get("rejected"))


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
        previous = _read(path)
        _write(path, {"rejected": True, "notified": previous.get("notified", False)})


def take_notice(url: str, key: str) -> str:
    """Claim the user-visible notice once across all hooks and host processes."""
    path = _path(url, key)
    if not path or not path.exists():
        return ""
    with file_lock(path.with_suffix(".lock"), timeout=2) as acquired:
        if not acquired:
            return ""
        state = _read(path)
        if not state.get("rejected") or state.get("notified"):
            return ""
        state["notified"] = True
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
            _record(url, key)
        raise


def urlopen(request, **kwargs):
    # Resolve urllib at call time so tests and callers can still inject transport.
    return guarded_open(request, urllib.request.urlopen, **kwargs)
