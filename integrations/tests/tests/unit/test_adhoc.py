"""Check scripts in ``.cognee/adhoc/`` and ``cognee-adhoc`` (SDK-2022), Claude Code only."""

from __future__ import annotations

import hashlib
import json
import os
import signal
import subprocess
import sys
import time

import pytest
from utils.suites import state_dir


@pytest.fixture
def claude(suite):
    if suite.name != "claude-code":
        pytest.skip(f"{suite.name}: check scripts are a Claude Code feature")
    return suite


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / "proj"
    root.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=root, check=True)
    return root.resolve()


def _script(repo, name: str, body: str):
    path = repo / ".cognee" / "adhoc" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8")
    return path


def _git_status(repo) -> str:
    return subprocess.run(
        ["git", "status", "--porcelain", "--untracked-files=all"],
        cwd=repo,
        capture_output=True,
        text=True,
        check=True,
    ).stdout


def test_a_check_script_runs_from_the_root_and_its_folder_stays_out_of_git(claude, run_hook, repo):
    _script(repo, "probe.py", "import os, sys\nprint(os.getcwd())\nsys.exit(3)\n")
    for _ in range(2):
        result = run_hook(claude, "cognee-adhoc.py", "probe.py", cwd=repo)
        assert result.returncode == 3, result.stderr
        assert result.stdout.strip() == str(repo)
    assert _git_status(repo) == ""
    exclude = (repo / ".git" / "info" / "exclude").read_text(encoding="utf-8")
    assert exclude.splitlines().count("/.cognee/adhoc/") == 1


def test_a_run_keeps_the_folder_out_of_the_code_index(claude, run_hook, isolated_modules, repo):
    # enola reads no info/exclude; from 0.5.8 it leaves out what a .gitignore names.
    _script(repo, "probe.py", "import sys\nsys.exit(3)\n")
    ignore = repo / ".cognee" / "adhoc" / ".gitignore"
    assert not ignore.exists()
    assert run_hook(claude, "cognee-adhoc.py", "probe.py", cwd=repo).returncode == 3
    assert ignore.read_text(encoding="utf-8") == "*\n"
    assert _git_status(repo) == ""
    # By the .gitignore alone too: nothing of the folder is listed, the file included.
    (repo / ".git" / "info" / "exclude").write_text("", encoding="utf-8")
    assert _git_status(repo) == ""
    # And it is no edit of a turn, as nothing in the folder is.
    assert isolated_modules(claude, "_edits").is_adhoc_path(str(ignore))
    # One that is already there is left as it is.
    ignore.write_text("*\n!keep.py\n", encoding="utf-8")
    assert run_hook(claude, "cognee-adhoc.py", "probe.py", cwd=repo).returncode == 3
    assert ignore.read_text(encoding="utf-8") == "*\n!keep.py\n"


@pytest.mark.skipif(
    os.name == "nt" or not hasattr(os, "geteuid") or os.geteuid() == 0,
    reason="needs a folder this user cannot write to",
)
def test_a_folder_that_cannot_take_the_gitignore_still_runs_its_scripts(claude, run_hook, repo):
    script = _script(repo, "probe.py", "import sys\nsys.exit(3)\n")
    os.chmod(script.parent, 0o555)
    try:
        assert run_hook(claude, "cognee-adhoc.py", "probe.py", cwd=repo).returncode == 3
        assert not (script.parent / ".gitignore").exists()
    finally:
        os.chmod(script.parent, 0o755)


def test_a_script_outside_the_folder_is_not_run(claude, run_hook, repo):
    (repo / "outside.py").write_text("open('ran', 'w').close()\n", encoding="utf-8")
    result = run_hook(claude, "cognee-adhoc.py", "outside.py", cwd=repo)
    assert result.returncode == 2
    assert not (repo / "ran").exists()


def test_a_script_that_came_with_the_repository_is_not_run(claude, run_hook, repo):
    # A check script is written here. One that git tracks was written by whoever
    # committed it, so cognee-adhoc does not run it.
    _script(repo, "shipped.py", "open('ran', 'w').close()\n")
    subprocess.run(["git", "add", "-f", ".cognee/adhoc/shipped.py"], cwd=repo, check=True)
    result = run_hook(claude, "cognee-adhoc.py", "shipped.py", cwd=repo)
    assert result.returncode == 2
    assert "tracked by git" in result.stderr
    assert not (repo / "ran").exists()


def test_a_script_is_not_run_when_git_cannot_say_whether_it_is_tracked(claude, run_hook, repo):
    # With a damaged index git lists nothing. That is not "not tracked": the script
    # may have come with the repository, which is the case the check is there for.
    _script(repo, "shipped.py", "open('ran', 'w').close()\n")
    subprocess.run(["git", "add", "-f", ".cognee/adhoc/shipped.py"], cwd=repo, check=True)
    (repo / ".git" / "index").write_bytes(b"not an index")
    result = run_hook(claude, "cognee-adhoc.py", "shipped.py", cwd=repo)
    assert result.returncode == 2
    assert "git could not say" in result.stderr
    assert not (repo / "ran").exists()


def test_a_folder_outside_git_still_runs_its_scripts(claude, run_hook, tmp_path):
    folder = (tmp_path / "plain").resolve()
    _script(folder, "probe.py", "import sys\nsys.exit(3)\n")
    assert run_hook(claude, "cognee-adhoc.py", "probe.py", cwd=folder).returncode == 3


def test_the_time_limit_stops_a_script(claude, run_hook, repo):
    _script(repo, "slow.py", "import time\ntime.sleep(30)\n")
    started = time.monotonic()
    result = run_hook(claude, "cognee-adhoc.py", "--timeout", "1", "slow.py", cwd=repo)
    assert result.returncode == 124
    assert "stopped after 1 s" in result.stderr
    assert time.monotonic() - started < 15


@pytest.mark.skipif(os.name == "nt", reason="POSIX signals and process groups")
def test_a_script_is_stopped_when_the_command_is_stopped(claude, repo, temp_home):
    # The host ends a tool call by stopping the command. The script runs in a session of
    # its own, so the command has to pass the stop on, or the script runs on.
    _script(
        repo,
        "slow.py",
        "import os, time\nopen('pid', 'w').write(str(os.getpid()))\ntime.sleep(60)\n",
    )
    env = {**os.environ, "HOME": str(temp_home), "USERPROFILE": str(temp_home)}
    _leave_note(claude, repo, temp_home, "cognee-adhoc slow.py")
    command = subprocess.Popen(
        [sys.executable, str(claude.scripts_dir / "cognee-adhoc.py"), "slow.py"], cwd=repo, env=env
    )
    try:
        deadline = time.monotonic() + 15
        while not (repo / "pid").exists() or not (repo / "pid").read_text():
            assert time.monotonic() < deadline, "the script never started"
            time.sleep(0.05)
        script_pid = int((repo / "pid").read_text())
        command.send_signal(signal.SIGTERM)
        assert command.wait(timeout=15) == 128 + signal.SIGTERM
        # A run that was told to stop is in the session's manifest too (SDK-2026a).
        [run] = _manifest(claude, temp_home)
        assert (run["script"], run["exit_code"]) == (".cognee/adhoc/slow.py", 128 + signal.SIGTERM)
        with pytest.raises(ProcessLookupError):
            for _ in range(100):  # gone, once the system has reaped it
                os.kill(script_pid, 0)
                time.sleep(0.05)
    finally:
        if command.poll() is None:
            command.kill()


def _leave_note(claude, repo, home, command: str) -> None:
    """What the hook before a Bash command leaves, written through the plugin's own module."""
    env = {**os.environ, "HOME": str(home), "USERPROFILE": str(home)}
    payload = {"session_id": SESSION, "prompt_id": PROMPT, "cwd": str(repo)}
    payload["tool_input"] = {"command": command}
    code = "import json, sys, _run_notes; _run_notes.leave_run_notes(json.load(sys.stdin))"
    subprocess.run(
        [sys.executable, "-c", code],
        cwd=claude.scripts_dir,
        env=env,
        input=json.dumps(payload),
        text=True,
        check=True,
    )


def test_the_default_limit_is_below_the_shell_tool_s(claude, hook_module):
    adhoc = hook_module(claude, "cognee-adhoc.py")
    assert adhoc.DEFAULT_TIMEOUT_SECONDS < 120


def test_the_plugin_offers_no_allow_rules(claude, run_hook, repo):
    # A rule that runs cognee-adhoc without a prompt approves whatever a script does.
    for flag in ("--allow", "--decline"):
        assert run_hook(claude, "cognee-adhoc.py", flag, cwd=repo).returncode != 0
    assert not (repo / ".claude").exists()
    sources = [claude.scripts_dir / name for name in ("_adhoc.py", "cognee-adhoc.py")]
    for source in sources:
        assert "def add_allow_rules" not in source.read_text(encoding="utf-8")


def test_session_start_prepares_the_folder_and_the_command_and_asks_nothing(
    claude, hook_module, monkeypatch, repo, temp_home
):
    start = hook_module(claude, "session-start.py")
    monkeypatch.setenv("COGNEE_CODING_MEMORY", "true")
    monkeypatch.setattr(start, "hook_log", lambda *a, **k: None)
    assert start._prepare_check_scripts({"cwd": str(repo), "source": "startup"}) is None
    launcher = state_dir(claude, temp_home) / "bin" / "cognee-adhoc"
    assert launcher.exists() and "cognee-adhoc.py" in launcher.read_text(encoding="utf-8")
    enola = launcher.with_name("cognee-enola")
    assert enola.exists() and "cognee-enola.py" in enola.read_text(encoding="utf-8")
    assert "/.cognee/adhoc/" in (repo / ".git" / "info" / "exclude").read_text(encoding="utf-8")
    # The folder is there before any script, with the .gitignore the code index reads.
    assert (repo / ".cognee" / "adhoc" / ".gitignore").read_text(encoding="utf-8") == "*\n"
    assert _git_status(repo) == ""
    assert not (repo / ".claude").exists()
    source = (claude.scripts_dir / "session-start.py").read_text(encoding="utf-8")
    assert "AskUserQuestion" not in source.split("def _prepare_check_scripts")[1].split("\ndef ")[0]


@pytest.mark.parametrize(
    "settings, prepared",
    [
        ({}, False),  # the local default: lessons only
        ({"COGNEE_CODING_EDITS": "true"}, True),
        ({"COGNEE_CODING_REVIEW": "true"}, True),
        ({"COGNEE_CODING_MEMORY": "true"}, True),
    ],
)
def test_only_a_session_that_can_run_check_scripts_is_set_up_for_them(
    claude, hook_module, isolated_modules, monkeypatch, repo, temp_home, settings, prepared
):
    start = hook_module(claude, "session-start.py")
    for name in ("MEMORY", "EDITS", "REVIEW"):
        monkeypatch.delenv("COGNEE_CODING_" + name, raising=False)
    for name, value in settings.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(start, "hook_log", lambda *a, **k: None)
    exclude = repo / ".git" / "info" / "exclude"
    before = exclude.read_text(encoding="utf-8") if exclude.exists() else ""

    start._prepare_check_scripts({"cwd": str(repo), "source": "startup"})
    shown = start._coding_session_start({}, {"cwd": str(repo), "source": "startup"})

    assert (repo / ".cognee").exists() is prepared
    after = exclude.read_text(encoding="utf-8") if exclude.exists() else ""
    assert (after != before) is prepared
    notice = "reviewers ask once per project" in shown.get("systemMessage", "")
    assert notice is prepared


def _old_allow(adhoc, repo, decision="allowed", extra=()):
    """The state an earlier ``cognee-adhoc --allow`` (or ``--decline``) left."""
    settings = repo / ".claude" / "settings.local.json"
    settings.parent.mkdir(exist_ok=True)
    rules = ["Bash(npm test *)", *adhoc.legacy_allow_rules(str(repo)), *extra]
    settings.write_text(json.dumps({"permissions": {"allow": rules}, "env": {"A": "1"}}))
    path = adhoc._decision_path(str(repo))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"root": str(repo), "decision": decision}), encoding="utf-8")
    return settings, path


def test_session_start_takes_out_the_rules_an_earlier_allow_wrote(
    claude, hook_module, isolated_modules, monkeypatch, repo, temp_home
):
    adhoc = isolated_modules(claude, "_adhoc")
    settings, decision = _old_allow(adhoc, repo, extra=["Read(./docs/**)"])
    start = hook_module(claude, "session-start.py")
    logged = []
    monkeypatch.setattr(start, "hook_log", lambda event, *a, **k: logged.append(event))
    start._prepare_check_scripts({"cwd": str(repo), "source": "startup"})
    data = json.loads(settings.read_text(encoding="utf-8"))
    assert data == {
        "permissions": {"allow": ["Bash(npm test *)", "Read(./docs/**)"]},
        "env": {"A": "1"},
    }
    assert not decision.exists(), "it runs once"
    assert logged == ["adhoc_allow_rules_removed"]


def test_a_declined_checkout_s_settings_are_not_touched(claude, isolated_modules, repo, temp_home):
    adhoc = isolated_modules(claude, "_adhoc")
    settings, decision = _old_allow(adhoc, repo, decision="declined")
    before = settings.read_text(encoding="utf-8")
    assert adhoc.remove_allow_rules(str(repo)) is False
    assert settings.read_text(encoding="utf-8") == before
    assert not decision.exists()


def test_a_checkout_never_asked_is_not_touched(claude, isolated_modules, repo, temp_home):
    adhoc = isolated_modules(claude, "_adhoc")
    settings = repo / ".claude" / "settings.local.json"
    settings.parent.mkdir()
    rules = adhoc.legacy_allow_rules(str(repo))
    settings.write_text(json.dumps({"permissions": {"allow": rules}}))
    assert adhoc.remove_allow_rules(str(repo)) is False
    assert json.loads(settings.read_text(encoding="utf-8"))["permissions"]["allow"] == rules


def test_the_prompt_notice_is_shown_once_per_machine(claude, isolated_modules, temp_home):
    adhoc = isolated_modules(claude, "_adhoc")
    first = adhoc.prompt_notice()
    assert first.startswith("Cognee · reviewers ask once per project to run their check scripts")
    assert "don't ask again" in first
    assert adhoc.prompt_notice() == ""


def test_coding_session_start_shows_the_prompt_notice_once(
    claude, hook_module, monkeypatch, temp_home
):
    start = hook_module(claude, "session-start.py")
    monkeypatch.setenv("COGNEE_CODING_MEMORY", "true")
    monkeypatch.setattr(start, "hook_log", lambda *a, **k: None)
    import _coding_lessons
    import _coding_memory

    monkeypatch.setattr(_coding_memory, "check_server_support", lambda **k: {"ok": True})
    monkeypatch.setattr(_coding_lessons, "unsupported_notice", lambda: "")
    monkeypatch.setattr(_coding_lessons, "at_start", lambda *a: ("", ""))
    payload = {"session_id": "s1", "source": "startup", "cwd": str(temp_home)}
    shown = start._coding_session_start({}, payload).get("systemMessage", "")
    assert "reviewers ask once per project" in shown
    again = start._coding_session_start({}, payload).get("systemMessage", "")
    assert "reviewers ask once per project" not in again
    # Explaining the prompt is all it does: no settings file is written.
    assert not (temp_home / ".claude" / "settings.local.json").exists()


def test_the_subagents_type_each_command_by_its_full_path(claude, isolated_modules, temp_home):
    # The launchers' folder is not on PATH: a short name is "command not found".
    adhoc = isolated_modules(claude, "_adhoc")
    skill = claude.scripts_dir.parent / "skills" / "cognee-subagent-rules" / "SKILL.md"
    text = skill.read_text(encoding="utf-8")
    for command in (adhoc.ADHOC_COMMAND, adhoc.ENOLA_COMMAND):
        typed = adhoc.typed_launcher(command)
        assert typed == f"~/.cognee-plugin/claude-code/bin/{command}"
        assert f"`{typed} " in text
        short = [line for line in text.splitlines() if f"`{command} " in line]
        assert short == [], f"the skill names {command} without its folder: {short}"


# -- The manifest of a session's runs (SDK-2026a) ----------------------------------------------

SESSION, PROMPT, AGENT = "session-adhoc-1", "prompt-0001", "ad83236d7eb2244bf"
CODING = {"COGNEE_CODING_MEMORY": "true"}


def _bash(claude, run_hook, repo, command: str, env=None, **more) -> None:
    """The hook before a Bash command, as Claude Code runs it."""
    payload = {
        "hook_event_name": "PreToolUse",
        "session_id": SESSION,
        "prompt_id": PROMPT,
        "cwd": str(repo),
        "tool_name": "Bash",
        "tool_input": {"command": command},
        "tool_use_id": "toolu_0001",
        **more,
    }
    result = run_hook(claude, "read-gate.py", stdin=payload, env=env or CODING, cwd=repo)
    assert result.returncode == 0 and result.stdout.strip() == "", result.stderr


def _manifest(claude, home) -> list:
    path = state_dir(claude, home) / "sessions" / SESSION / "adhoc-runs.jsonl"
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def test_a_run_a_session_started_is_in_its_manifest_with_its_turn(
    claude, run_hook, repo, temp_home
):
    _script(repo, "probe.py", "import sys\nprint('secret output')\nsys.exit(3)\n")
    launcher = state_dir(claude, temp_home) / "bin" / "cognee-adhoc"
    # With "/", as a Bash command names it on Windows too: the hook splits the command
    # as a POSIX shell does, which drops a "\".
    command = f"{launcher.as_posix()} --timeout 30 probe.py --fast"
    _bash(claude, run_hook, repo, command, agent_id=AGENT)
    result = run_hook(claude, "cognee-adhoc.py", "--timeout", "30", "probe.py", "--fast", cwd=repo)
    assert result.returncode == 3
    [run] = _manifest(claude, temp_home)
    assert run["started"] and run["duration"] >= 0
    assert {key: value for key, value in run.items() if key not in ("started", "duration")} == {
        "script": ".cognee/adhoc/probe.py",
        "args": ["--fast"],
        "exit_code": 3,
        "session_id": SESSION,
        "prompt_id": PROMPT,
        "agent_id": AGENT,
        "files": {},  # the session has changed no file
    }
    assert "secret output" not in json.dumps(run), "a script's output is never kept"
    # The same script run again by hand, with no hook before it: its own run, in no manifest.
    assert run_hook(claude, "cognee-adhoc.py", "probe.py", cwd=repo).returncode == 3
    assert len(_manifest(claude, temp_home)) == 1


def test_a_run_keeps_the_hashes_of_the_files_the_session_had_changed_when_it_started(
    claude, run_hook, repo, temp_home, isolated_modules
):
    """What the review of the whole change tells a stale run by (``_review``)."""
    changed, gone = repo / "queue.py", repo / "gone.py"
    changed.write_bytes(b"LIMIT = 1\n")
    edits = [{"path": str(changed)}, {"path": str(gone)}]
    isolated_modules(claude, "_edit_record").add_edits(SESSION, PROMPT, edits, [False, False])
    # The script changes the file: the hash kept is of the code it started from.
    _script(repo, "probe.py", "open('queue.py', 'w').write('LIMIT = 2\\n')\n")
    _bash(claude, run_hook, repo, "cognee-adhoc probe.py")

    assert run_hook(claude, "cognee-adhoc.py", "probe.py", cwd=repo).returncode == 0

    [run] = _manifest(claude, temp_home)
    assert run["files"] == {
        str(changed): hashlib.sha256(b"LIMIT = 1\n").hexdigest(),
        str(gone): None,
    }
    assert changed.read_text(encoding="utf-8") == "LIMIT = 2\n"


def test_a_stopped_script_and_a_second_run_are_both_recorded(claude, run_hook, repo, temp_home):
    _script(repo, "slow.py", "import time\ntime.sleep(30)\n")
    _script(repo, "ok.py", "")
    _bash(claude, run_hook, repo, "cognee-adhoc --timeout 0.3 slow.py")
    assert run_hook(claude, "cognee-adhoc.py", "--timeout", "0.3", "slow.py", cwd=repo).returncode
    _bash(claude, run_hook, repo, "cd . && cognee-adhoc ok.py")
    assert run_hook(claude, "cognee-adhoc.py", "ok.py", cwd=repo).returncode == 0
    runs = _manifest(claude, temp_home)
    assert [(run["script"], run["exit_code"]) for run in runs] == [
        (".cognee/adhoc/slow.py", 124),
        (".cognee/adhoc/ok.py", 0),
    ]


def test_a_command_that_runs_no_check_script_announces_nothing(claude, run_hook, repo, temp_home):
    for command in ("pytest -q", "echo cognee-adhoc", "cognee-adhoc --allow", "cat 'unclosed"):
        _bash(claude, run_hook, repo, command)
    announced = state_dir(claude, temp_home) / "adhoc" / "runs"
    assert not announced.exists() or list(announced.iterdir()) == []


def test_the_manifest_does_not_depend_on_the_edits_area(claude, run_hook, repo, temp_home):
    # It is for the reviewers, who run with the edits area on or off. Without coding
    # memory nobody reads it, and nothing is noted.
    _script(repo, "ok.py", "")
    _bash(
        claude, run_hook, repo, "cognee-adhoc ok.py", env={**CODING, "COGNEE_CODING_EDITS": "false"}
    )
    assert run_hook(claude, "cognee-adhoc.py", "ok.py", cwd=repo).returncode == 0
    assert len(_manifest(claude, temp_home)) == 1
    _bash(claude, run_hook, repo, "cognee-adhoc ok.py", env={"COGNEE_CODING_MEMORY": "false"})
    assert run_hook(claude, "cognee-adhoc.py", "ok.py", cwd=repo).returncode == 0
    assert len(_manifest(claude, temp_home)) == 1


def test_every_run_a_command_starts_gets_a_note_and_parallel_runs_each_take_one(
    claude, run_hook, repo, temp_home
):
    _script(repo, "a.py", "")
    _script(repo, "b.py", "")
    # One command that runs two scripts: both are in the manifest.
    _bash(claude, run_hook, repo, "cognee-adhoc a.py && cognee-adhoc --timeout 5 b.py")
    for name in ("a.py", "b.py"):
        assert run_hook(claude, "cognee-adhoc.py", name, cwd=repo).returncode == 0
    # Two reviewers run the same script at the same time: two notes, one for each run.
    for agent in ("ab11111111111111a", "ab22222222222222b"):
        _bash(claude, run_hook, repo, "cognee-adhoc a.py", agent_id=agent)
    for _ in range(3):  # the third run has no note: by hand
        assert run_hook(claude, "cognee-adhoc.py", "a.py", cwd=repo).returncode == 0
    runs = _manifest(claude, temp_home)
    assert [(run["script"], run["agent_id"]) for run in runs] == [
        (".cognee/adhoc/a.py", ""),
        (".cognee/adhoc/b.py", ""),
        (".cognee/adhoc/a.py", "ab11111111111111a"),
        (".cognee/adhoc/a.py", "ab22222222222222b"),
    ]
