"""The coding-mode notes about the local server, split out of _plugin_common.py
to keep that file under the plugin directory's per-file size limit.

Import it through _plugin_common, which re-exports every name here. Names
that live in _plugin_common, and the names here that tests replace, are looked
up there at call time (``_pc.<name>``), so a monkeypatch on _plugin_common
reaches this module too.
"""

from __future__ import annotations

import json
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from typing import Optional

import _messages
import _plugin_common as _pc

#: How to end a mismatch for good. The server keeps the mode of the session that
#: started it, and the plugins differ when COGNEE_CODING_MEMORY is unset, so only
#: one setting for every plugin makes the next server's mode predictable.
_CODING_RESTART_ADVICE = (
    "The server keeps the mode of the session that started it: Claude Code starts it in "
    "coding mode by default, and the other plugins in normal mode. To fix it for good, "
    "choose one mode in ~/.cognee/.env: COGNEE_CODING_MEMORY=true for coding mode, or "
    "COGNEE_CODING_MEMORY=false for normal mode (Hermes does not read this setting and "
    "always starts the server in normal mode). Then close every session that uses "
    "Cognee; the server stops on its own, and the next session starts it in that mode."
)

#: Marks that this plugin told the user once that coding memory became the default.
_CODING_DEFAULT_NOTICE_MARKER = _pc._PLUGIN_DIR / "coding-memory-default-notice"


def coding_default_notice(text: str) -> str:
    """``text`` the first time it is asked for on this machine, '' afterwards.

    The marker is written before the text is returned, so a failed write shows
    nothing rather than the same notice at every session start.
    """
    if _CODING_DEFAULT_NOTICE_MARKER.exists():
        return ""
    try:
        _CODING_DEFAULT_NOTICE_MARKER.parent.mkdir(parents=True, exist_ok=True)
        _CODING_DEFAULT_NOTICE_MARKER.write_text(
            datetime.now(timezone.utc).isoformat(), encoding="utf-8"
        )
    except OSError as exc:
        _pc.hook_log("coding_default_notice_failed", {"error": str(exc)[:200]})
        return ""
    return text


def choose_default_mode(
    url: str, session_key: str, *, source: str = "", managed: bool = False
) -> None:
    """Choose lessons or recall for a session that has no setting of its own.

    Coding lessons are made only by a server in coding mode. So the session follows
    the server that is running: lessons when it runs coding mode or when there is none
    (this session then starts it in coding mode), else the recall on every prompt, also
    when its mode is unknown. The choice is kept for the session, across a resume or a
    compaction. A resumed session without one began before this default and used the
    recall: it keeps that, since a switch would send its whole transcript again.
    """
    from _env_file import (
        _is_local_mode,
        _switch,
        coding_memory_requested,
        save_session_choice,
        session_choice,
    )

    if _switch("COGNEE_CODING_MEMORY") is False or coding_memory_requested():
        return
    if not _is_local_mode():
        return
    chosen = session_choice(session_key)
    if chosen is None:
        try:
            chosen = source not in ("resume", "compact") and _makes_lessons(url, managed)
        except Exception as exc:
            _pc.hook_log("coding_default_choice_failed", {"error": str(exc)[:200]})
            chosen = False
    try:
        save_session_choice(chosen, session_key)
    except OSError as exc:
        _pc.hook_log("coding_default_choice_failed", {"error": str(exc)[:200]})
    _pc.drop_coding_env()
    _pc.hook_log("coding_default_chosen", {"lessons": chosen, "source": source})


def _makes_lessons(url: str, managed: bool) -> bool:
    """Whether the server at ``url`` makes coding lessons, or this session will start it."""
    port = urllib.parse.urlparse(url if "://" in url else f"http://{url}").port or 80
    verdict, _evidence = _pc.server_presence(url, confirm_absent=False)
    if verdict == _pc.PRESENCE_ABSENT:
        return not managed  # nothing runs: this session starts the server, unless it may not
    reported = _pc.server_coding_mode(port)
    if reported is not None:
        return reported
    record = _pc.live_server_record(port)
    if record:
        return record.get("coding_memory") is True
    return _pc.unowned_server_coding_mode(port) is True


def server_modes(port: int, timeout: float = 1.0) -> dict:
    """The ``modes`` that the local server on ``port`` reports on ``/health``:
    ``distillation`` (``coding`` or ``default``) and ``auto_feedback``.

    A server keeps both for its lifetime and applies them to every client. {}
    from a server that predates the field (cognee PR #7204) or on any failure.
    """
    try:
        with urllib.request.urlopen(
            f"http://localhost:{int(port)}/health", timeout=timeout
        ) as resp:
            body = json.loads(resp.read().decode("utf-8") or "{}")
    except Exception:
        return {}
    modes = body.get("modes") if isinstance(body, dict) else None
    return modes if isinstance(modes, dict) else {}


def server_coding_mode(port: int) -> Optional[bool]:
    """Whether the server on ``port`` says it runs coding mode; None when it doesn't say."""
    mode = _pc.server_modes(port).get("distillation")
    if mode in ("coding", "default"):
        return mode == "coding"
    return None


_CODING_UNOWNED_ADVICE = (
    "Shut it down and restart the plugin (start a new session); the plugin then starts "
    "its own server in coding mode."
)


def coding_server_note(port: int, coding: bool) -> str:
    """The SessionStart note when the running local server's distillation mode
    differs from this session's coding memory setting (SDK-1336), or ''.

    The coding env (DISTILLATION_MODE=coding, AUTO_FEEDBACK=false) reaches only a
    server this plugin spawns, and a shared server keeps the mode it booted
    with, so a session joining one learns it from the server's ``/health``
    (``server_coding_mode``), else from the pidfile. A server with no pidfile
    record and no mode on ``/health`` is asked through its process instead
    (``unowned_server_coding_mode``). Never restarts the server: other sessions
    are using it.
    """
    record = _pc.live_server_record(port)
    stamp = record.get("coding_memory") if record else None
    pid = int(record.get("pid", 0) or 0) if record else 0
    reported = _pc.server_coding_mode(port)
    if reported is not None:
        stamp = reported
    if not pid:
        # No pidfile record: the plugin did not start this server, so it never
        # stops on its own when the sessions close.
        if not coding:
            return ""
        mode = reported if reported is not None else _pc.unowned_server_coding_mode(port)
        if mode is True:
            return ""
        if mode is False:
            return _messages.line(
                "coding memory: this Cognee server wasn't started by the plugin and runs "
                'without coding mode (DISTILLATION_MODE is not "coding" in its environment '
                "or .env), so it won't make coding lessons. Restart it with "
                "DISTILLATION_MODE=coding and AUTO_FEEDBACK=false, or "
                + _CODING_UNOWNED_ADVICE[0].lower()
                + _CODING_UNOWNED_ADVICE[1:]
            )
        return _pc.coding_unowned_server_note()
    if not isinstance(stamp, bool):
        if not coding:
            return ""
        return _messages.line(
            "coding memory: a Cognee server was already running and it is unknown "
            "whether it runs coding mode (it was started by another integration or an "
            "older plugin version), so it may not make coding lessons until it restarts. "
            + _CODING_RESTART_ADVICE
        )
    if stamp == coding:
        return ""
    kill_now = (
        f"To restart it now, run `kill {pid}` and start a new session (an improve in "
        "progress is cut short, and other open sessions have no memory until they restart)."
    )
    if coding:
        return _messages.line(
            "coding memory: this session expects a Cognee server in coding mode, but the "
            f"running server (pid {pid}) was started in normal mode, so it won't make "
            "coding lessons until it restarts. " + _CODING_RESTART_ADVICE + " " + kill_now
        )
    return _messages.line(
        "this session expects a Cognee server in normal mode, but the running server "
        f"(pid {pid}) was started in coding memory mode, so it runs coding distillation "
        "without per-call feedback, and this session's normal distillation and feedback "
        "won't apply until it restarts. " + _CODING_RESTART_ADVICE + " " + kill_now
    )


def coding_unowned_server_note(
    url: str = "", *, remote: bool = False, managed: bool = False
) -> str:
    """The coding-mode SessionStart note for a server the plugin did not start.

    Its mode is unknown: a local server with no pidfile record, a remote URL or a
    managed endpoint (``COGNEE_MANAGED_ENDPOINT``). Cognee Cloud is not asked
    here. A remote URL or managed endpoint also has to be unset before the
    restart, or the plugin connects to the same server again.
    """
    where = f"the Cognee server at {url}" if url and (remote or managed) else "this Cognee server"
    note = _messages.line(
        f"coding memory: {where} wasn't started by the plugin, so it's unknown "
        "whether it runs coding mode, and it may not make coding lessons. " + _CODING_UNOWNED_ADVICE
    )
    settings = [
        name
        for name, on in (("COGNEE_BASE_URL", remote), ("COGNEE_MANAGED_ENDPOINT", managed))
        if on
    ]
    if settings:
        note += (
            f" Remove {' and '.join(settings)} (from your environment or ~/.cognee/.env) "
            "before restarting, or the plugin reconnects to the same server."
        )
    return note
