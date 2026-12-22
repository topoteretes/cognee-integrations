"""Check scripts: throwaway scripts that test a change, run from ``.cognee/adhoc/``.

Cognee's subagents write them. The folder is kept out of git through
``info/exclude``, and out of the code index through a ``.gitignore`` of its own
(``ignore_adhoc_contents``). ``cognee-adhoc`` runs one script with a time limit, through a
launcher at a fixed path, so the subagents can type one command whatever the plugin's
version. Each run asks for permission as usual: the plugin writes no permission rules.
Earlier versions offered ``cognee-adhoc --allow``, which added allow rules to the
checkout's ``.claude/settings.local.json``; ``remove_allow_rules`` takes those back out.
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
#: The folder's own ``.gitignore``: everything in it, this file too.
IGNORE_FILE, IGNORE_ALL = ".gitignore", "*\n"


def state_dir() -> Path:
    return Path.home() / ".cognee-plugin" / "claude-code"


#: The plugin's commands that have a launcher at a fixed path.
ADHOC_COMMAND, ENOLA_COMMAND = "cognee-adhoc", "cognee-enola"


def launcher(command: str = ADHOC_COMMAND) -> Path:
    return state_dir() / "bin" / command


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


def ignore_adhoc_contents(root: str) -> None:
    """Write ``.cognee/adhoc/.gitignore`` naming everything, with the folder, once.

    For the code index: enola does not read ``info/exclude``, so it indexed check
    scripts as the repository's code (a reviewer's copy of a module answered an
    impact question in place of the module). From 0.5.8 it leaves out what a
    ``.gitignore`` names; an older enola reads none, and this changes nothing there.
    A ``.gitignore`` already in the folder is left as it is.
    """
    path = Path(root) / ADHOC / IGNORE_FILE
    if path.exists():
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(IGNORE_ALL, encoding="utf-8")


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


def typed_launcher(command: str = ADHOC_COMMAND) -> str:
    """The launcher as Cognee's subagents type it: ``~/.cognee-plugin/claude-code/bin/<command>``.

    Its folder is not on ``PATH``, so the skill ``cognee-subagent-rules`` gives this
    path.
    """
    return "~/" + launcher(command).relative_to(Path.home()).as_posix()


def legacy_allow_rules(root: str) -> list:
    """The allow rules that ``cognee-adhoc --allow`` wrote, before 1.8.17.

    The plugin no longer writes them: ``cognee-adhoc`` runs any script, so a rule
    that runs it without a prompt approves whatever a script does.
    """
    folder = Path(root, ADHOC).as_posix()
    return [
        f"Bash({launcher()} *)",
        f"Edit(/{folder}/**)",  # "//" = absolute path
        f"Bash({launcher(ENOLA_COMMAND)} *)",
        f"Bash({typed_launcher()} *)",
        f"Bash({typed_launcher(ENOLA_COMMAND)} *)",
    ]


def _decision_path(root: str) -> Path:
    digest = hashlib.sha256(os.path.realpath(root).encode("utf-8")).hexdigest()[:16]
    return state_dir() / "adhoc" / f"{digest}.json"


def remove_allow_rules(root: str) -> bool:
    """Take the rules an earlier ``cognee-adhoc --allow`` wrote out of the checkout's settings.

    Only a checkout whose recorded answer was "allowed" is touched, and only the
    exact rules the plugin wrote are removed: every other rule and setting stays.
    The recorded answer is deleted afterwards, so this runs once. True when the
    settings file changed.
    """
    decision = _decision_path(root)
    try:
        answer = str(json.loads(decision.read_text(encoding="utf-8"))["decision"])
    except (OSError, ValueError, KeyError, TypeError):
        return False
    changed = False
    if answer == "allowed":
        changed = _drop_rules(Path(root) / ".claude" / "settings.local.json", root)
    decision.unlink(missing_ok=True)
    return changed


def _drop_rules(path: Path, root: str) -> bool:
    try:
        settings = json.loads(path.read_text(encoding="utf-8") or "{}")
    except (OSError, ValueError):
        return False
    permissions = settings.get("permissions") if isinstance(settings, dict) else None
    allow = permissions.get("allow") if isinstance(permissions, dict) else None
    if not isinstance(allow, list):
        return False
    ours = set(legacy_allow_rules(root))
    kept = [rule for rule in allow if rule not in ours]
    if len(kept) == len(allow):
        return False
    permissions["allow"] = kept
    fd, temporary = tempfile.mkstemp(dir=path.parent, prefix=".settings.local-")
    with os.fdopen(fd, "w", encoding="utf-8") as stream:
        json.dump(settings, stream, indent=2)
        stream.write("\n")
    os.replace(temporary, path)
    return True


def _prompt_notice_path() -> Path:
    return state_dir() / "adhoc" / "prompt-notice-shown"


def prompt_notice() -> str:
    """The line that tells the user about the check-script prompt, once per machine.

    The first check script a reviewer runs in a project gets Claude Code's own
    permission prompt. Its "don't ask again" answer names the launcher, so it
    covers every later check script in that project. The plugin writes no rule:
    this line only says what the prompt is. "" after the first time, or when the
    marker cannot be written (the line is then not repeated each session).
    """
    import _messages

    path = _prompt_notice_path()
    if path.exists():
        return ""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(datetime.now(timezone.utc).isoformat(timespec="seconds"), encoding="utf-8")
    except OSError:
        return ""
    return _messages.line(
        "reviewers ask once per project to run their check scripts",
        reason='"don\'t ask again" in that prompt covers the later ones',
    )


# ---------------------------------------------------------------------------
# The manifest of a session's runs (SDK-2026a)
# ---------------------------------------------------------------------------


def manifest_path(session_id: str) -> Path:
    """The session's record of its ``cognee-adhoc`` runs, one JSON object per line."""
    from _injection_ledger import session_dir

    return session_dir(session_id) / "adhoc-runs.jsonl"


def hash_changed_files(whose: dict):
    """``{path: hash}`` of every file the session's kept turns changed, as they are now:
    the code a check script started now runs against. The review of the whole change
    compares them with the files as they are then, and calls the run stale when one
    differs (``_review``). None for a run of no session, or when the record of the
    session's edits cannot be read: the run is then kept without them.
    """
    if not whose:
        return None
    try:
        import _edit_record
        import _edits

        files = _edit_record.list_session_files(str(whose["session_id"]))
        return {path: _edits.hash_file(path) for path in files}
    except Exception:
        return None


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
