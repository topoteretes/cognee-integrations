"""The learning-value judge after each request (``_learning_judge.py``, Claude Code).

After a ``Stop``, a detached run asks ``POST /api/v1/improve/learning-judge``
whether the session's new turns are worth learning from and, with
``COGNEE_LEARNING_JUDGE=on``, submits ``improve`` on ``learn``. These tests pin
when a request is made (never by default, never before the request reached the
server, never on a server without ``learning_judge_v1``), what triggers an
improve, the gap between judge-triggered improves, and that the hook starts the
run without waiting for it.

The server is faked at ``_plugin_common._json_http_request`` (as in
test_coding_read.py) and the improve submit at ``improve_session_via_http`` (as
in test_improve_single_submit.py), so ``run_session_improve_detailed`` itself
runs. The last test runs the real hook against the mock server.
"""

from __future__ import annotations

import io
import json
import sys
import time
import types
import urllib.error

import pytest
from utils.coding_memory import SESSION_KEY, claude_transcript
from utils.hooklog import hook_events
from utils.suites import state_dir

ENDPOINT = "/api/v1/improve/learning-judge"
ANSWER = "Done."

SIGNALS = {
    "turns": 1,
    "tool_calls": 4,
    "tool_calls_failed": 1,
    "failed_calls_then_same_tool_success": 1,
    "failed_calls_then_same_file_success": 0,
    "error_groups": 1,
    "error_groups_fixed": 1,
    "files_edited": ["src/app.py", "src/old.py"],
    "verify_commands": 2,
    "verify_commands_failed": 1,
    "user_messages_starting_with_negation": 0,
    "request_chars": 14,
    "answer_chars": 5,
}


def judgement(decision: str = "learn", **fields) -> dict:
    """A judgement as the server returns it."""
    learn = decision == "learn"
    return {
        "session_id": "claude_s1",
        "dataset_id": "ds-1",
        "status": "judged",
        "decision": decision,
        "probability": 0.9 if learn else 0.1,
        "probability_source": "self_reported",
        "threshold": 0.5,
        "worth_learning": learn,
        "kinds": ["pitfall"] if learn else [],
        "reason": "Turn 1 fixed a failing test after one wrong attempt.",
        "signals": dict(SIGNALS),
        "turns_judged": 1,
        "turns_left_out": 0,
        "tool_calls_left_out": 0,
        "model": "small",
        "llm_called": True,
        "judged_through": "qa-1",
        "watermark_advanced": True,
        "dry_run": False,
        "started_at": "2026-11-30T10:00:00+00:00",
        "duration_ms": 3000,
        **fields,
    }


NO_NEW_TURNS = {
    "status": "no_new_turns",
    "decision": "skip",
    "threshold": 0.5,
    "kinds": [],
    "reason": "",
    "signals": None,
    "llm_called": False,
    "watermark_advanced": False,
    "duration_ms": 2,
}


class Server:
    """``_json_http_request`` of a server with (or without) the judge."""

    def __init__(self):
        self.capabilities = ["learning_judge_v1"]
        self.answer: dict = judgement("learn")
        self.status = 200
        self.requests: list = []

    def judged(self) -> list:
        return [body for path, body in self.requests if path == ENDPOINT]

    def __call__(self, path, body=None, **kwargs):
        self.requests.append((path, body))
        if path == "/health":
            return {"status": "ready", "capabilities": list(self.capabilities)}
        if path == ENDPOINT:
            if self.status != 200:
                raise urllib.error.HTTPError(path, self.status, "Server Error", {}, io.BytesIO())
            return dict(self.answer)
        raise AssertionError(path)


@pytest.fixture
def env(suite, isolated_modules, monkeypatch):
    """The judge in coding mode against a fake server, the setting unset (off)."""
    if suite.name != "claude-code":
        pytest.skip("the learning-value judge ships with Claude Code")
    lj = isolated_modules(suite, "_learning_judge")
    # The isolated import turns both off (DETERMINISTIC_ENV): coding mode back on,
    # the judge's setting unset.
    monkeypatch.setenv("COGNEE_CODING_MEMORY", "true")
    monkeypatch.delenv(lj.MODE_ENV)
    common = sys.modules["_plugin_common"]
    cm = lj._coding_memory
    common.set_session_key(SESSION_KEY)
    server = Server()
    logged: list = []
    improves: list = []
    improve_answer = {"ok": True}

    def log(event, detail=None):
        logged.append((event, detail or {}))

    def improve(dataset, session_id, **kwargs):
        improves.append((dataset, session_id))
        return dict(improve_answer)

    for module in (lj, common):
        monkeypatch.setattr(module, "hook_log", log)
    monkeypatch.setattr(common, "_json_http_request", server)
    monkeypatch.setattr(common, "_backend_reachable", lambda url, **kw: True)
    monkeypatch.setattr(common, "ensure_dataset_via_http", lambda dataset: None)
    monkeypatch.setattr(common, "improve_session_via_http", improve)
    monkeypatch.setattr(common, "refresh_credits", lambda *a, **k: {})
    monkeypatch.setattr(cm, "_session", lambda: ("claude_s1", "agent_sessions"))
    monkeypatch.setattr(lj, "DELIVERY_WAIT_SECONDS", 0.2)
    monkeypatch.setattr(lj, "DELIVERY_POLL_SECONDS", 0.01)

    def deliver(answer: str = ANSWER) -> str:
        """Record, as the capture does, that the request ending with ``answer`` was sent."""
        key = cm._same_text(answer)
        with cm._SessionState(SESSION_KEY) as state:
            state.data["qa_answers"] = {"unit-1": {"answer_id": "a", "hash": key}}
            state.save()
        return key

    def events(name: str) -> list:
        return [detail for event, detail in logged if event == name]

    def stats() -> dict:
        import _session_stats

        return _session_stats.read(SESSION_KEY)

    return types.SimpleNamespace(
        lj=lj,
        cm=cm,
        common=common,
        server=server,
        improves=improves,
        improve_answer=improve_answer,
        deliver=deliver,
        events=events,
        stats=stats,
        setenv=monkeypatch.setenv,
        monkeypatch=monkeypatch,
    )


def run(env, mode: str = "on") -> None:
    env.setenv(env.lj.MODE_ENV, mode)
    env.lj.run(SESSION_KEY, env.deliver())


# -- Settings ----------------------------------------------------------------------


def test_off_by_default_makes_no_request(env):
    assert env.lj.mode() == "off" and not env.lj.wanted()
    env.lj.run(SESSION_KEY, env.deliver())
    assert env.server.requests == [] and env.improves == []
    assert env.events("learning_judge_skipped") == []


def test_the_test_suite_keeps_it_off():
    from utils.isolation import DETERMINISTIC_ENV

    assert DETERMINISTIC_ENV["COGNEE_LEARNING_JUDGE"] == "off"


def test_coding_mode_off_makes_no_request(env):
    env.setenv("COGNEE_CODING_MEMORY", "false")
    run(env, "on")
    assert env.server.requests == [] and env.improves == []


def test_an_unknown_setting_is_off_and_logged(env):
    run(env, "true")
    assert env.server.requests == []
    assert env.events("learning_judge_failed")[0]["step"] == "setting"


def test_cloud_mode_is_left_out_with_one_line(env):
    import _cloud_worker

    env.monkeypatch.setattr(_cloud_worker, "enabled", lambda *a: True)
    run(env, "on")
    assert env.server.requests == [] and env.improves == []
    assert env.events("learning_judge_skipped") == [{"reason": "cloud_mode"}]


def test_threshold_is_sent_only_when_set(env):
    run(env, "observe")
    assert env.server.judged() == [{"dataset_name": "agent_sessions", "session_id": "claude_s1"}]
    env.setenv(env.lj.THRESHOLD_ENV, "0.7")
    run(env, "observe")
    assert env.server.judged()[1]["threshold"] == 0.7


def test_an_invalid_threshold_makes_no_request(env):
    env.setenv(env.lj.THRESHOLD_ENV, "7")
    run(env, "on")
    assert env.server.judged() == [] and env.improves == []
    assert env.events("learning_judge_failed")[0]["step"] == "judge"


# -- What a judgement does -----------------------------------------------------------


def test_observe_asks_and_never_triggers_improve(env):
    run(env, "observe")
    assert len(env.server.judged()) == 1
    assert env.improves == [] and env.events("learning_judge_improve") == []
    decided = env.events("learning_judge_decided")[0]
    assert decided["mode"] == "observe" and decided["decision"] == "learn"
    assert env.stats()["judge_learn"] == 1 and env.stats()["judge_improves"] == 0


def test_on_triggers_improve_on_learn_through_the_existing_path(env):
    run(env, "on")
    assert env.improves == [("agent_sessions", "claude_s1")]
    fired = env.events("improve_fired")
    assert len(fired) == 1 and fired[0]["trigger"] == "judge" and fired[0]["ok"] is True
    assert env.events("learning_judge_improve")[0]["outcome"] == "landed"
    assert env.common.read_improve_state("claude_s1")["trigger"] == "judge"
    stats = env.stats()
    assert (stats["judge_learn"], stats["judge_skip"], stats["judge_improves"]) == (1, 0, 1)
    assert stats["improves_landed"] == 1


def test_on_does_not_trigger_improve_on_skip(env):
    env.server.answer = judgement("skip")
    run(env, "on")
    assert len(env.server.judged()) == 1 and env.improves == []
    assert env.stats()["judge_skip"] == 1 and env.stats()["judge_learn"] == 0


def test_no_new_turns_triggers_nothing_and_counts_nothing(env):
    env.server.answer = dict(NO_NEW_TURNS)
    run(env, "on")
    assert env.improves == []
    assert env.events("learning_judge_decided")[0]["status"] == "no_new_turns"
    assert env.events("learning_judge_signals") == []
    assert env.stats().get("judge_skip", 0) == 0


def test_the_decision_and_the_signal_counts_are_logged(env):
    run(env, "observe")
    decided = env.events("learning_judge_decided")[0]
    assert decided == {
        "mode": "observe",
        "status": "judged",
        "decision": "learn",
        "probability": 0.9,
        "threshold": 0.5,
        "kinds": ["pitfall"],
        "turns_judged": 1,
        "turns_left_out": 0,
        "duration_ms": 3000,
        "reason": "Turn 1 fixed a failing test after one wrong attempt.",
    }
    # Counts only: the edited files are counted, never named.
    assert env.events("learning_judge_signals") == [{**SIGNALS, "files_edited": 2}]


def test_a_long_reason_is_cut_and_the_cut_is_counted(env):
    env.server.answer = judgement("skip", reason="é" * 400)
    run(env, "observe")
    decided = env.events("learning_judge_decided")[0]
    kept = decided["reason"]
    assert len(json.dumps(kept)) - 2 <= env.lj.REASON_LOG_CHARS
    assert kept and decided["reason_cut"] == 400 - len(kept)
    # The line fits the log's line cap, so it stays valid JSON.
    line = json.dumps({"ts": "2026-11-30T10:00:00+00:00", "pid": 99999, "detail": decided})
    assert len(line) + 100 < env.common._LOG_LINE_CAP


def test_a_500_from_the_judge_is_logged_and_triggers_nothing(env):
    env.server.status = 500
    run(env, "on")
    assert len(env.server.judged()) == 1 and env.improves == []
    failed = env.events("learning_judge_failed")[0]
    assert failed["step"] == "judge" and failed["status"] == 500
    assert env.events("learning_judge_decided") == []
    assert env.stats().get("judge_learn", 0) == 0


def test_a_server_without_the_capability_gets_no_judge_request(env):
    env.server.capabilities = ["coding_memory_v1"]
    run(env, "on")
    assert [path for path, _ in env.server.requests] == ["/health"]
    assert env.improves == []
    assert env.events("learning_judge_skipped") == [{"reason": "server_unsupported"}]
    # The answer is kept with the other capabilities: the next Stop asks nothing.
    run(env, "on")
    assert [path for path, _ in env.server.requests] == ["/health"]


# -- Delivery first ------------------------------------------------------------------


def test_a_queue_not_drained_within_the_bound_means_no_request(env):
    env.common.append_warmup_entry("agent_sessions", "claude_s1", {"type": "qa", "answer": "x"})
    env.common.append_warmup_entry("agent_sessions", "claude_s1", {"type": "trace"})
    started = time.monotonic()
    run(env, "on")
    assert time.monotonic() - started >= env.lj.DELIVERY_WAIT_SECONDS
    assert env.server.judged() == [] and env.improves == []
    assert env.events("learning_judge_skipped") == [
        {"reason": "queue_not_drained", "left": 2, "waited_seconds": env.lj.DELIVERY_WAIT_SECONDS}
    ]


def test_a_request_the_capture_has_not_sent_means_no_request(env):
    env.setenv(env.lj.MODE_ENV, "on")
    env.deliver("An earlier answer.")
    env.lj.run(SESSION_KEY, env.cm._same_text(ANSWER))
    assert env.server.judged() == []
    assert env.events("learning_judge_skipped")[0]["reason"] == "capture_not_seen"


def test_the_run_goes_on_once_the_queue_is_drained(env):
    env.common.append_warmup_entry("agent_sessions", "claude_s1", {"type": "trace"})
    env.monkeypatch.setattr(env.lj, "DELIVERY_WAIT_SECONDS", 5.0)
    polls: list = []

    def drain_on_third_poll(seconds):
        polls.append(seconds)
        if len(polls) == 3:
            env.common._bridge_file().unlink()

    env.monkeypatch.setattr(env.lj.time, "sleep", drain_on_third_poll)
    run(env, "observe")
    assert len(polls) == 3 and len(env.server.judged()) == 1


def test_the_capture_records_the_key_the_run_waits_for(env, tmp_path, repo):
    """The real capture: its state holds the Stop's final message under ``answer_key``."""
    env.monkeypatch.setattr(env.cm, "server_supported", lambda: True)
    env.monkeypatch.setattr(env.cm, "_stamps", lambda: None)
    env.monkeypatch.setattr(env.cm, "_deliver", lambda *a: None)
    env.monkeypatch.setattr(env.cm, "_drain", lambda *a: None)
    env.monkeypatch.setattr(env.cm, "_maybe_cooldown_improve", lambda *a: None)
    payload = {
        "transcript_path": str(claude_transcript(tmp_path / "t.jsonl", [], answer="All  fixed.")),
        "cwd": str(repo),
        "last_assistant_message": "All fixed.",
    }
    key = env.lj.answer_key(payload)
    assert env.lj._delivery(SESSION_KEY, key) == (False, 0)
    env.cm.capture(payload)
    assert env.lj._delivery(SESSION_KEY, key) == (True, 0)
    assert env.lj.answer_key({"last_assistant_message": ""}) == ""


# -- One run at a time, and the gap --------------------------------------------------


def test_a_second_run_of_the_session_does_not_start(env):
    lock = env.lj.session_dir(SESSION_KEY) / env.lj.LOCK_FILE
    with env.lj.file_lock(lock) as held:
        assert held
        run(env, "on")
    assert env.server.requests == [] and env.improves == []
    assert env.events("learning_judge_skipped") == [{"reason": "running"}]
    # Released: the next Stop's run covers everything new.
    run(env, "on")
    assert len(env.server.judged()) == 1 and len(env.improves) == 1


def test_the_gap_holds_back_a_second_trigger_and_logs_it(env):
    run(env, "on")
    run(env, "on")
    run(env, "on")
    assert len(env.server.judged()) == 3
    assert len(env.improves) == 1
    held = [e for e in env.events("learning_judge_improve") if e["outcome"] == "held_back"]
    assert [e["held_back"] for e in held] == [1, 2]
    assert held[0]["gap_seconds"] == env.lj.IMPROVE_GAP_DEFAULT_SECONDS == 600.0
    assert 0 < held[0]["retry_in"] <= 600
    stats = env.stats()
    assert (stats["judge_learn"], stats["judge_improves"], stats["judge_held_back"]) == (3, 1, 2)
    # Once the gap has passed the next learn triggers again.
    env.setenv(env.lj.GAP_ENV, "0")
    run(env, "on")
    assert len(env.improves) == 2


def test_the_daily_cooldown_does_not_block_a_judge_triggered_improve(env):
    env.setenv("COGNEE_IMPROVE_COOLDOWN", "86400")
    env.common.record_improve_success("claude_s1", "agent_sessions", "auto")
    assert env.common.improve_throttle_reason("claude_s1") == "cooldown"
    run(env, "on")
    assert len(env.improves) == 1


def test_an_improve_already_running_is_logged_and_does_not_start_the_gap(env):
    env.improve_answer.clear()
    env.improve_answer.update({"ok": False, "busy": True})
    run(env, "on")
    assert len(env.improves) == 1, "one submit, never retried"
    assert env.events("learning_judge_improve")[0]["outcome"] == "busy"
    assert env.stats()["judge_improves"] == 0
    # Nothing was submitted for this session, so the next learn may try again.
    env.improve_answer.clear()
    env.improve_answer.update({"ok": True})
    run(env, "on")
    assert len(env.improves) == 2
    assert env.events("learning_judge_improve")[1]["outcome"] == "landed"


def test_a_failed_improve_starts_the_gap(env):
    env.improve_answer.clear()
    env.improve_answer.update({"ok": False, "status": 0, "error": "timed out"})
    run(env, "on")
    run(env, "on")
    assert len(env.improves) == 1
    outcomes = [e["outcome"] for e in env.events("learning_judge_improve")]
    assert outcomes == ["failed", "held_back"]


# -- The next prompt -----------------------------------------------------------------


def test_the_next_prompt_reads_the_lessons_an_improve_added(env):
    """The kept coding-memory answer is refreshed by revision at every prompt."""
    cr = env.lj._coding_read
    revision = {"value": "rev-1", "lessons": []}
    reads: list = []

    def server(path, body=None, **kwargs):
        reads.append(body)
        if body.get("if_revision") == revision["value"]:
            return {"revision": revision["value"], "unchanged": True}
        return {
            "dataset_id": "ds-1",
            "revision": revision["value"],
            "lessons": list(revision["lessons"]),
            "worklist": [],
        }

    env.monkeypatch.setattr(env.common, "_json_http_request", server)
    env.monkeypatch.setattr(cr, "hook_log", lambda *a: None)
    deadline = time.monotonic() + 5.0
    assert cr.read("agent_sessions", [], deadline)["lessons"] == []
    # A judge-triggered improve stores a lesson: the server's revision changes.
    revision.update(value="rev-2", lessons=[{"data_id": "id-1", "statement": "New lesson."}])
    cr._asked.clear()  # the next prompt is a new hook process
    lessons = cr.read("agent_sessions", [], deadline)["lessons"]
    assert reads[1]["if_revision"] == "rev-1"
    assert [lesson["body"] for lesson in lessons] == ["New lesson."]


# -- The hook ------------------------------------------------------------------------


@pytest.fixture
def hook(suite, hook_module, monkeypatch):
    if suite.name != "claude-code":
        pytest.skip("the learning-value judge ships with Claude Code")
    module = hook_module(suite, "learning-judge.py")
    monkeypatch.setenv("COGNEE_CODING_MEMORY", "true")
    spawned: list = []
    monkeypatch.setattr(module.subprocess, "Popen", lambda argv, **kw: spawned.append((argv, kw)))
    monkeypatch.setattr(module._learning_judge, "run", lambda *a: pytest.fail("ran in the hook"))
    monkeypatch.setattr("sys.argv", ["learning-judge.py"])
    module.spawned = spawned

    def stop(mode: str, **payload) -> None:
        monkeypatch.setenv("COGNEE_LEARNING_JUDGE", mode)
        body = {"session_id": SESSION_KEY, "last_assistant_message": ANSWER, **payload}
        monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(body)))
        module.main()

    module.stop = stop
    return module


def test_the_hook_spawns_nothing_when_off_or_outside_coding_mode(hook, monkeypatch):
    hook.stop("off")
    monkeypatch.setenv("COGNEE_CODING_MEMORY", "false")
    hook.stop("on")
    assert hook.spawned == []


def test_the_hook_hands_the_stop_to_a_detached_process(hook):
    hook.stop("on")
    assert len(hook.spawned) == 1
    argv, options = hook.spawned[0]
    assert argv[1].endswith("learning-judge.py")
    assert argv[2:] == ["--run", hook._learning_judge._coding_memory._same_text(ANSWER)]
    assert options["start_new_session"] is True
    assert options["stdin"] == options["stdout"] == options["stderr"] == hook.subprocess.DEVNULL
    assert options["env"]["COGNEE_SESSION_KEY"] == SESSION_KEY


def test_the_hook_does_nothing_without_the_final_message(hook, monkeypatch):
    logged: list = []
    monkeypatch.setattr(hook, "hook_log", lambda *a: logged.append(a))
    hook.stop("on", last_assistant_message="")
    assert hook.spawned == []
    assert logged == [("learning_judge_skipped", {"reason": "no_final_message"})]


def test_the_hook_returns_while_the_detached_run_is_still_waiting(
    suite, run_hook, private_mock_server, isolated_modules, temp_home, monkeypatch
):
    """The real hook and its real detached run, against the mock server.

    The run holds the session's judge lock while it waits for the capture, so
    a held lock after the hook returned is the run outliving the hook.
    """
    if suite.name != "claude-code":
        pytest.skip("the learning-value judge ships with Claude Code")
    server = private_mock_server
    server.force_response(
        "GET", "/health", 200, {"status": "ok", "capabilities": ["learning_judge_v1"]}
    )
    server.force_response("POST", ENDPOINT, 200, judgement("skip"))
    settings = {"COGNEE_LEARNING_JUDGE": "observe", "COGNEE_CODING_MEMORY": "true"}
    result = run_hook(
        suite,
        "learning-judge.py",
        stdin={"session_id": SESSION_KEY, "last_assistant_message": ANSWER},
        service_url=server.url,
        env=settings,
        timeout=20.0,
    )
    assert result.returncode == 0 and result.stdout == "" and result.stderr == ""
    server.assert_not_called("POST", ENDPOINT)

    lj = isolated_modules(suite, "_learning_judge")
    lock = lj.session_dir(SESSION_KEY) / lj.LOCK_FILE

    def lock_is_held() -> bool:
        with lj.file_lock(lock) as acquired:
            return not acquired

    def wait_for(condition) -> bool:
        deadline = time.monotonic() + 20.0
        while time.monotonic() < deadline:
            if condition():
                return True
            time.sleep(0.05)
        return False

    assert wait_for(lock_is_held), "the detached run never started"
    server.assert_not_called("POST", ENDPOINT)
    # The capture delivers the request: the run asks the judge and ends.
    with lj._coding_memory._SessionState(SESSION_KEY) as state:
        state.data["qa_answers"] = {"u": {"hash": lj._coding_memory._same_text(ANSWER)}}
        state.save()
    assert wait_for(lambda: not lock_is_held()), "the detached run never ended"
    asked = server.assert_called("POST", ENDPOINT)["json"]
    assert asked["session_id"] and ("dataset_name" in asked) != ("dataset_id" in asked)
    assert "dry_run" not in asked and "threshold" not in asked
    events = hook_events(suite, temp_home)
    decided = [detail for event, detail in events if event == "learning_judge_decided"]
    assert decided and decided[0]["mode"] == "observe" and decided[0]["decision"] == "skip"
    assert not (state_dir(suite, temp_home) / "improve-state").exists()
