"""Stand-in for SDK-2026a's ``_hold``: hold once per turn and key."""

import json

from _fake import record
from _injection_ledger import atomic_json, session_dir


def _path(session_id):
    return session_dir(session_id) / "hold.json"


def _read(session_id) -> dict:
    try:
        return json.loads(_path(session_id).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def hold(session_id, prompt_id, key) -> bool:
    data = _read(session_id)
    name = "{}:{}".format(prompt_id, key)
    if name in data:
        return False
    data[name] = {"outcome": None}
    _path(session_id).parent.mkdir(parents=True, exist_ok=True)
    atomic_json(_path(session_id), data)
    record("hold", prompt_id=prompt_id, key=key)
    return True


def release(session_id, prompt_id, key, outcome) -> None:
    data = _read(session_id)
    data["{}:{}".format(prompt_id, key)] = {"outcome": outcome}
    atomic_json(_path(session_id), data)
    record("release", prompt_id=prompt_id, key=key, outcome=outcome)


def held(session_id, prompt_id, key) -> bool:
    return "{}:{}".format(prompt_id, key) in _read(session_id)
