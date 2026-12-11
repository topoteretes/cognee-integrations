"""Check scripts: throwaway scripts that test a change, run from ``.cognee/adhoc/``.

No part of the plugin writes one yet. The folder is kept out of git through
``info/exclude``. ``cognee-adhoc`` runs one script with a time limit, through a
launcher at a fixed path: the plugin's own path changes with each version, and a
permission rule names the exact command. ``cognee-adhoc --allow`` adds the rules that
let check scripts run without a permission prompt, and the answer is remembered here.
"""

from __future__ import annotations

import hashlib
import json
import os
import shlex
import subprocess
import tempfile
from datetime import datetime, timezone
from pathlib import Path

ADHOC = Path(".cognee") / "adhoc"
EXCLUDE_LINE = "/.cognee/adhoc/"
SETTINGS_EXCLUDE_LINE = "/.claude/settings.local.json"


def _state_dir() -> Path:
    return Path.home() / ".cognee-plugin" / "claude-code"


#: The plugin's commands that have a launcher at a fixed path.
ADHOC_COMMAND, ENOLA_COMMAND = "cognee-adhoc", "cognee-enola"


def launcher(command: str = ADHOC_COMMAND) -> Path:
    return _state_dir() / "bin" / command


def _git(root: str, *args: str) -> str:
    result = subprocess.run(
        ["git", *args], cwd=root, capture_output=True, text=True, timeout=5, check=True
    )
    return result.stdout.strip()


def git_root(cwd: str) -> str:
    """The checkout containing ``cwd``, or "" outside git."""
    try:
        return os.path.normpath(_git(cwd, "rev-parse", "--show-toplevel"))
    except (OSError, subprocess.SubprocessError):
        return ""


def is_tracked(root: str, script):
    """Whether git tracks ``script``: it came with the repository, so nobody here wrote it.

    None when ``root`` is in a git checkout and git cannot say (a damaged index, a
    git that does not answer): the caller must not take that for "not tracked".
    """
    try:
        return bool(_git(root, "ls-files", "--", str(script)))
    except (OSError, subprocess.SubprocessError):
        pass
    folder = Path(root).resolve()
    if any((parent / ".git").exists() for parent in (folder, *folder.parents)):
        return None
    return False  # not a git checkout: nothing came with a repository


def exclude_adhoc_from_git(root: str, line: str = EXCLUDE_LINE) -> None:
    """Add ``line`` to the checkout's ``info/exclude`` once (worktrees too)."""
    path = Path(root) / _git(root, "rev-parse", "--git-path", "info/exclude")
    text = path.read_text(encoding="utf-8") if path.exists() else ""
    if line in text.splitlines():
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as stream:
        stream.write(("\n" if text and not text.endswith("\n") else "") + line + "\n")


def install_launcher(script: str, command: str = ADHOC_COMMAND) -> Path:
    """Point the fixed launcher of ``command`` at this plugin's script; rewrite only on change."""
    path = launcher(command)
    body = (
        "#!/bin/sh\n"
        f"# Written by the Cognee plugin at session start: runs this version's {command}.\n"
        f"S={shlex.quote(script)}\n"
        'command -v python3 >/dev/null 2>&1 && exec python3 "$S" "$@"\n'
        'exec python "$S" "$@"\n'
    )
    if not path.exists() or path.read_text(encoding="utf-8") != body:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body, encoding="utf-8")
        path.chmod(0o755)
    return path


def allow_rules(root: str) -> list:
    """Run the two launchers, and write files under the checkout's ``.cognee/adhoc/``."""
    folder = Path(root, ADHOC).as_posix()
    return [
        f"Bash({launcher()} *)",
        f"Edit(/{folder}/**)",  # "//" = absolute path
        f"Bash({launcher(ENOLA_COMMAND)} *)",
    ]


def add_allow_rules(root: str) -> Path:
    """Add the rules to ``<root>/.claude/settings.local.json``, keeping everything else."""
    path = Path(root) / ".claude" / "settings.local.json"
    created = not path.exists()
    settings = json.loads(path.read_text(encoding="utf-8") or "{}") if path.exists() else {}
    allow = settings.setdefault("permissions", {}).setdefault("allow", [])
    allow.extend(rule for rule in allow_rules(root) if rule not in allow)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(dir=path.parent, prefix=".settings.local-")
    with os.fdopen(fd, "w", encoding="utf-8") as stream:
        json.dump(settings, stream, indent=2)
        stream.write("\n")
    os.replace(temporary, path)
    if created:
        # A file this plugin made holds paths of this machine: it stays out of git, as
        # one that Claude Code makes does. A file that was there is the user's to decide.
        try:
            exclude_adhoc_from_git(root, SETTINGS_EXCLUDE_LINE)
        except (OSError, subprocess.SubprocessError):
            pass  # not a git checkout: nothing to keep it out of
    return path


def _decision_path(root: str) -> Path:
    digest = hashlib.sha256(os.path.realpath(root).encode("utf-8")).hexdigest()[:16]
    return _state_dir() / "adhoc" / f"{digest}.json"


def read_allow_decision(root: str) -> str:
    """``allowed``, ``declined``, or "" when the user was not asked yet."""
    try:
        return str(json.loads(_decision_path(root).read_text(encoding="utf-8"))["decision"])
    except (OSError, ValueError, KeyError, TypeError):
        return ""


def record_allow_decision(root: str, value: str) -> None:
    path = _decision_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
    path.write_text(json.dumps({"root": root, "decision": value, "at": stamp}), encoding="utf-8")


# ---------------------------------------------------------------------------
# The manifest of a session's runs (SDK-2026a)
# ---------------------------------------------------------------------------

#: How long after a hook announced a run ``cognee-adhoc`` takes it for its own.
_ANNOUNCED_SECONDS = 120


def manifest_path(session_id: str) -> Path:
    """The session's record of its ``cognee-adhoc`` runs, one JSON object per line."""
    from _injection_ledger import session_dir

    return session_dir(session_id) / "adhoc-runs.jsonl"


def _name_announced_run(command: str) -> str:
    """What a Bash command runs that wants to know its session: the check script
    ``cognee-adhoc`` runs, or ``cognee-enola`` itself; "" when it runs neither."""
    try:
        words = shlex.split(command)
    except ValueError:
        return ""
    for index, word in enumerate(words):
        if os.path.basename(word) == ENOLA_COMMAND:
            return ENOLA_COMMAND
        if os.path.basename(word) != ADHOC_COMMAND:
            continue
        rest = words[index + 1 :]
        if rest[:1] == ["--timeout"]:
            rest = rest[2:]
        return os.path.basename(rest[0]) if rest and not rest[0].startswith("-") else ""
    return ""


def _find_announcement(root: str, script: str) -> Path:
    digest = hashlib.sha256(os.path.realpath(root).encode("utf-8")).hexdigest()[:16]
    name = "".join(c for c in script if c.isalnum() or c in "._-")
    return _state_dir() / "adhoc" / "runs" / f"{digest}-{name}.json"


def announce_run(payload: dict) -> None:
    """PreToolUse ``Bash``: note whose run of a check script, or of ``cognee-enola``,
    is about to start.

    Both are started by a shell and cannot know the session, the turn or the
    subagent that ran them. The hook before the command knows, and leaves them where
    the command looks: by checkout and by script name (``cognee-enola`` by its own).
    Never raises.
    """
    try:
        tool_input = payload.get("tool_input")
        command = str(tool_input.get("command") or "") if isinstance(tool_input, dict) else ""
        script = _name_announced_run(command) if "cognee-" in command else ""
        session_id = str(payload.get("session_id") or "")
        if not script or not session_id:
            return
        cwd = str(payload.get("cwd") or "")
        whose = {
            "session_id": session_id,
            "prompt_id": str(payload.get("prompt_id") or ""),
            "agent_id": str(payload.get("agent_id") or ""),
            "at": datetime.now(timezone.utc).timestamp(),
        }
        path = _find_announcement(git_root(cwd) or cwd, script)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(whose), encoding="utf-8")
    except Exception:
        pass  # without the note the run is not in a manifest: it still runs


def take_announcement(root: str, script: str) -> dict:
    """Whose run this is, as a hook announced it a moment ago; {} when nobody did."""
    path = _find_announcement(root, script)
    try:
        whose = json.loads(path.read_text(encoding="utf-8"))
        path.unlink()
        age = datetime.now(timezone.utc).timestamp() - float(whose["at"])
    except (OSError, ValueError, KeyError, TypeError):
        return {}
    return whose if 0 <= age <= _ANNOUNCED_SECONDS and whose.get("session_id") else {}


def record_run(whose: dict, run: dict) -> None:
    """Append one run to its session's manifest. The script's output is never kept."""
    from _file_lock import file_lock

    if not whose:
        return  # run by hand, or with the plugin's hooks off: no session to record it in
    try:
        path = manifest_path(str(whose["session_id"]))
        ids = {key: whose.get(key, "") for key in ("session_id", "prompt_id", "agent_id")}
        with file_lock(path.with_name(path.name + ".lock"), timeout=2.0) as acquired:
            if acquired:
                with path.open("a", encoding="utf-8") as stream:
                    stream.write(json.dumps({**run, **ids}) + "\n")
    except Exception:
        pass  # the manifest is a record: it never costs a run its exit code
