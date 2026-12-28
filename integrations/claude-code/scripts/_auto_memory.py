"""Claude Code's native auto-memory setting: changed only when the user asked (SDK-2227).

The plugin turns ``autoMemoryEnabled`` off in ``~/.claude/settings.json`` only in
cloud mode and only when the user asked for it: the button "only Cognee" of the
question on the status row (``should_ask``), the plugin option "Turn off Claude's
auto memory" (off by default), or ``COGNEE_DISABLE_AUTO_MEMORY=true``, which wins over
both when set. Without that the settings file is not written. A value an earlier
version turned off without asking is given back at the next session start. Where the
status row is not drawn, cloud mode says once that both memories are on. Every notice
about a change says how to undo it by hand, since a removed plugin runs no hook that
could.
"""

from __future__ import annotations

import json
import os
import re
import stat
import sys
import tempfile
from pathlib import Path

import _messages
from _file_lock import file_lock
from _injection_ledger import atomic_json

ENV = "COGNEE_DISABLE_AUTO_MEMORY"
#: The ``disable_claude_memory`` option of ``plugin.json``, as Claude Code gives it to hooks.
OPTION_ENV = "CLAUDE_PLUGIN_OPTION_DISABLE_CLAUDE_MEMORY"
_ON = {"1", "true", "yes", "on"}
#: The two answers to the question on the status row.
ONLY_COGNEE, BOTH = "cognee", "both"
CHOICES = (ONLY_COGNEE, BOTH)
#: How to undo the change by hand, with the plugin installed or removed.
TURN_BACK_ON = (
    "turn it back on with /memory, or delete the autoMemoryEnabled line from "
    "~/.claude/settings.json; that also works after this plugin is removed"
)


def is_asked_for() -> bool:
    """Whether the user asked the plugin to turn Claude's auto memory off.

    ``COGNEE_DISABLE_AUTO_MEMORY`` decides when it is set; otherwise the plugin option
    or the answer to the question on the status row. None of them means no: the plugin
    then leaves the setting alone.
    """
    raw = os.environ.get(ENV, "").strip().lower()
    if raw:
        return raw in _ON
    return _is_option_on() or _read_choice() == ONLY_COGNEE


def _is_option_on() -> bool:
    return os.environ.get(OPTION_ENV, "").strip().lower() in _ON


def _choice_path() -> Path:
    return Path.home() / ".cognee-plugin" / "claude-code" / "auto-memory-choice.json"


def _read_choice() -> str:
    """The answer to the question on the status row; "" before there is one."""
    try:
        choice = _read(_choice_path()).get("choice")
    except (OSError, ValueError):
        return ""
    return choice if choice in CHOICES else ""


def should_ask(cloud: bool) -> bool:
    """Whether the status row asks which memory to use: in cloud mode, while both are
    on and the user has not decided by an answer, the option or the variable."""
    if not cloud or os.environ.get(ENV, "").strip() or _is_option_on() or _read_choice():
        return False
    if os.environ.get("CLAUDE_CODE_DISABLE_AUTO_MEMORY", "").strip():
        return False
    return _read(_paths()[0]).get("autoMemoryEnabled") is not False


def choose(choice: str) -> str:
    """Carry out and keep the answer to the question on the status row; what to say."""
    if choice not in CHOICES:
        raise ValueError(f"unknown choice: {choice!r}")
    if choice == ONLY_COGNEE:
        configure(chosen=True)
        if _read(_paths()[0]).get("autoMemoryEnabled") is not False:
            raise OSError("~/.claude/settings.json is busy, try again")
    atomic_json(_choice_path(), {"choice": choice})
    if choice == ONLY_COGNEE:
        return "Claude's auto memory is off from the next session (/memory turns it back on)"
    return "both memories stay on (/memory turns Claude's off)"


def _paths():
    return (
        Path.home() / ".claude" / "settings.json",
        Path.home() / ".cognee-plugin" / "claude-code" / "auto-memory.json",
    )


def _read(path):
    data = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    if not isinstance(data, dict):
        raise ValueError("settings must be a JSON object")
    return data


def _write_settings(path: Path, data: dict) -> None:
    """Rewrite the user's settings in place: follow a symlink to its target and keep
    the file's permissions, indentation and trailing newline."""
    target = path.resolve() if path.is_symlink() else path
    try:
        original = target.read_text(encoding="utf-8")
        mode = stat.S_IMODE(os.stat(target).st_mode)
    except OSError:
        original, mode = "", None
    match = re.search(r"\n([ \t]+)\S", original)
    indent = (match.group(1) if match else 2) if "\n" in original.strip() or not original else None
    text = json.dumps(data, indent=indent)
    if not original or original.endswith("\n"):
        text += "\n"
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(dir=target.parent, prefix="." + target.name + "-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        if mode is not None:
            os.chmod(temporary, mode)
        os.replace(temporary, target)
    finally:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass


def restore() -> bool:
    settings_path, marker_path = _paths()
    if not marker_path.exists():
        return False  # Nothing of ours to give back; leave ~/.claude untouched.
    with file_lock(settings_path.with_name(".cognee-settings.lock"), timeout=0.2) as acquired:
        if not acquired:
            return False
        marker = _read(marker_path)
        if not marker.get("owned"):
            return False
        settings = _read(settings_path)
        # A later explicit user choice wins, even when our marker remains.
        if settings.get("autoMemoryEnabled") is False:
            if marker.get("previous_present"):
                settings["autoMemoryEnabled"] = marker.get("previous_value")
            else:
                settings.pop("autoMemoryEnabled", None)
            _write_settings(settings_path, settings)
        marker_path.unlink(missing_ok=True)
        return True


def configure(chosen: bool = False) -> str:
    """Turn auto memory off because the user asked; a notice once, or "".

    Invalid settings are left alone, and so is an explicit choice in the settings file,
    except when the user has just ``chosen`` Cognee alone: that is the later choice.
    """
    settings_path, marker_path = _paths()
    with file_lock(settings_path.with_name(".cognee-settings.lock"), timeout=0.2) as acquired:
        if not acquired:
            return ""
        settings, marker = _read(settings_path), _read(marker_path)
        if settings.get("autoMemoryEnabled") is True and not chosen:
            if marker.get("user_choice_reported"):
                return ""
            marker["user_choice_reported"] = True
            atomic_json(marker_path, marker)
            return _messages.line(
                "left Claude's auto memory on",
                reason="settings.json says autoMemoryEnabled: true; turn it off with /memory",
            )
        if settings.get("autoMemoryEnabled") is False:
            return ""
        if marker.get("owned") and not chosen:
            # We set it and the user has since removed it: that is their choice.
            atomic_json(marker_path, {"owned": False, "user_choice_reported": True})
            return ""
        if marker.get("user_choice_reported") and not chosen:
            return ""
        # Persist the old value before editing settings so an interrupted write is recoverable.
        marker = {
            "owned": True,
            "previous_present": "autoMemoryEnabled" in settings,
            "previous_value": settings.get("autoMemoryEnabled"),
        }
        atomic_json(marker_path, marker)
        settings["autoMemoryEnabled"] = False
        _write_settings(settings_path, settings)
        return _messages.line(
            "turned Claude's auto memory off from the next session, as you asked",
            reason=TURN_BACK_ON,
        )


def _forget_earlier_choice() -> None:
    """Nothing is asked for: drop the note that the user decided against an earlier
    request, so that asking again counts as a new request."""
    _, marker_path = _paths()
    marker = _read(marker_path)
    if marker.pop("user_choice_reported", None) is None:
        return
    marker.pop("owned", None)  # only ever False here: ``restore`` handled a True one
    if marker:
        atomic_json(marker_path, marker)
    else:
        marker_path.unlink(missing_ok=True)


def _advise_once() -> str:
    """Cloud mode, nothing asked: say once that both memories are on, and write no setting."""
    settings_path, marker_path = _paths()
    settings, marker = _read(settings_path), _read(marker_path)
    if marker.get("advised") or marker.get("owned"):
        return ""
    marker["advised"] = True
    atomic_json(marker_path, marker)
    if (
        settings.get("autoMemoryEnabled") is False
        or os.environ.get("CLAUDE_CODE_DISABLE_AUTO_MEMORY", "").strip()
    ):
        return ""
    return _messages.line(
        "Claude's auto memory is on alongside Cognee, and the plugin does not change it",
        reason="to use Cognee alone, turn it off with /memory or with the plugin option "
        "Turn off Claude's auto memory",
    )


def sync(cloud: bool, row_drawn: bool = False) -> str:
    """Turn native memory off in cloud mode when asked; otherwise give back what we changed.

    With ``row_drawn`` the status row above the prompt asks the question, so the line
    that both memories are on is left out.
    """
    if cloud and is_asked_for():
        return configure()
    if restore():
        if cloud:
            _, marker_path = _paths()
            atomic_json(marker_path, {"advised": True})
        return _messages.line(
            "gave back your auto-memory setting, which this plugin had turned off",
            reason="it is on again from the next session; /memory turns it off",
        )
    if not is_asked_for() and not state().get("plugin_owned"):
        _forget_earlier_choice()
    return _advise_once() if cloud and not row_drawn and not _read_choice() else ""


def state() -> dict:
    settings_path, marker_path = _paths()
    try:
        settings, marker = _read(settings_path), _read(marker_path)
        return {
            "enabled": settings.get("autoMemoryEnabled", "default"),
            "plugin_owned": bool(marker.get("owned")),
            "asked_for": is_asked_for(),
            "environment_override": os.environ.get("CLAUDE_CODE_DISABLE_AUTO_MEMORY", ""),
        }
    except (OSError, ValueError) as exc:
        return {"error": str(exc)}


def main(argv: list) -> int:
    """``--choose cognee|both``: the press of a button on the status row."""
    if len(argv) != 2 or argv[0] != "--choose":
        print("usage: _auto_memory.py --choose cognee|both", file=sys.stderr)
        return 2
    try:
        print(choose(argv[1]))
    except (OSError, ValueError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
