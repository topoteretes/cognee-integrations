#!/usr/bin/env python3
"""Ask the server whether a finished request is worth learning from (Claude Code).

``improve`` turns a session into lessons with several LLM calls, so it runs at
session end and once a day. The server's learning-value judge answers a smaller
question with one small call: do the session's turns since its last judgement
hold something worth a lesson? With ``COGNEE_LEARNING_JUDGE=on`` a ``learn``
starts ``improve`` for the session right away, so the lessons exist later in the
same session; ``observe`` asks and logs, and never starts one. Off by default:
the judge's probability is the model's own estimate and is not validated.

``run`` is one detached process per ``Stop`` (started by ``learning-judge.py``):

1. Nothing happens unless the setting is ``on`` or ``observe``, coding memory is
   on and the server is not Cognee Cloud (``wanted``).
2. One run per session at a time (a lock in the session's state directory). A
   ``Stop`` that finds it held does nothing: the judge keeps its own position
   on the server, so the next run covers every turn since.
3. The server must list ``learning_judge_v1`` in ``/health`` (kept an hour with
   the other capabilities). Otherwise no judge request is made.
4. The judge reads the turns the server holds, so the run waits until this
   ``Stop``'s capture has sent the request (its final message is in the
   session's coding state) and the session's replay buffer is empty, for at
   most ``DELIVERY_WAIT_SECONDS``. Not delivered in time: nothing is asked.
5. ``POST /api/v1/improve/learning-judge`` with the dataset the lessons would
   land in and the session id. No session text is sent.
6. On ``learn`` with the setting ``on``: ``run_session_improve_detailed``, the
   path every other improve takes, unless a judge-triggered improve of this
   session was submitted less than ``COGNEE_LEARNING_JUDGE_IMPROVE_GAP``
   seconds ago. Such a ``learn`` is counted and logged as held back; the
   session-end improve still covers its turns.

State is ``learning-judge.json`` in the session's state directory: when the last
judge-triggered improve was submitted and how many were held back.
"""

from __future__ import annotations

import json
import os
import time
import urllib.error

import _coding_memory
import _coding_read
from _file_lock import file_lock
from _injection_ledger import atomic_json, session_dir
from _plugin_common import hook_log

CAPABILITY = "learning_judge_v1"
ENDPOINT = "/api/v1/improve/learning-judge"

MODE_ENV = "COGNEE_LEARNING_JUDGE"
THRESHOLD_ENV = "COGNEE_LEARNING_JUDGE_THRESHOLD"
GAP_ENV = "COGNEE_LEARNING_JUDGE_IMPROVE_GAP"
OFF, ON, OBSERVE = "off", "on", "observe"

#: How long a run waits for this Stop's entries to reach the server. The capture
#: hook (``send-unit.py``) has 60 seconds in hooks.json to queue and drain them.
DELIVERY_WAIT_SECONDS = 60.0
DELIVERY_POLL_SECONDS = 0.25
#: Read timeout of the judge request: one small model call, about three seconds
#: measured. A request that times out may still complete on the server and move
#: the judge's position; its decision is then not acted on.
JUDGE_TIMEOUT_SECONDS = 60.0
#: Minimum seconds between judge-triggered improves of one session. An improve
#: request is given 420 seconds (``COGNEE_IMPROVE_SUBMIT_TIMEOUT``) because
#: extraction and distillation run inside it, and its cognify goes on after it;
#: ten minutes lets one finish before the next and allows six an hour.
IMPROVE_GAP_DEFAULT_SECONDS = 600.0
#: The reason is one model-written sentence (at most 400 characters); a log line
#: holds 700, so the line keeps this many and counts the rest (``reason_cut``).
REASON_LOG_CHARS = 200

LOCK_FILE = "learning-judge.lock"
STATE_FILE = "learning-judge.json"
#: Improve outcomes that submitted nothing, so they do not start the gap.
_NOT_SUBMITTED = ("busy", "unreachable")


# -- Settings ----------------------------------------------------------------------


def mode() -> str:
    """``off`` (unset), ``on`` or ``observe``; any other value raises ValueError."""
    raw = os.environ.get(MODE_ENV, "").strip().lower()
    if raw in ("", OFF):
        return OFF
    if raw in (ON, OBSERVE):
        return raw
    raise ValueError("%s must be off, on or observe" % MODE_ENV)


def threshold():
    """The threshold sent to the judge, or None for the server's own."""
    raw = os.environ.get(THRESHOLD_ENV, "").strip()
    if not raw:
        return None
    value = float(raw)
    if not 0 <= value <= 1:
        raise ValueError("%s must be between 0 and 1" % THRESHOLD_ENV)
    return value


def improve_gap_seconds() -> float:
    from _plugin_common import _float_env

    return max(0.0, _float_env(GAP_ENV, IMPROVE_GAP_DEFAULT_SECONDS))


def wanted() -> bool:
    """Whether a ``Stop`` starts a run. Reads settings only; makes no request."""
    from _cloud_worker import enabled as cloud_enabled

    try:
        if mode() == OFF or not _coding_memory.enabled():
            return False
    except ValueError as exc:
        hook_log("learning_judge_failed", {"step": "setting", "error": str(exc)[:200]})
        return False
    if cloud_enabled():
        # The cloud worker owns every improve there, with its own queue and
        # throttle; the judge is not wired through it.
        hook_log("learning_judge_skipped", {"reason": "cloud_mode"})
        return False
    return True


# -- Delivery ----------------------------------------------------------------------


def answer_key(payload: dict) -> str:
    """How the capture records the ``Stop``'s final message, or "" without one."""
    answer = _coding_memory._stop_answer(payload)
    return _coding_memory._same_text(answer) if answer else ""


def _delivery(session_key: str, key: str) -> tuple:
    """``(the capture sent the request that ended with ``key``, entries still queued)``."""
    from _plugin_common import _bridge_file, queued_entries

    answers = _coding_memory.read_state(session_key).get("qa_answers")
    captured = isinstance(answers, dict) and any(
        isinstance(answer, dict) and answer.get("hash") == key for answer in answers.values()
    )
    return captured, queued_entries(_bridge_file())[0]


def await_delivery(session_key: str, key: str) -> tuple:
    """Wait until this ``Stop``'s request is on the server: ``("", 0)``, or after
    ``DELIVERY_WAIT_SECONDS`` why it is not and how many entries are still queued."""
    deadline = time.monotonic() + DELIVERY_WAIT_SECONDS
    while True:
        captured, left = _delivery(session_key, key)
        if captured and not left:
            return "", 0
        if time.monotonic() >= deadline:
            return ("queue_not_drained" if captured else "capture_not_seen"), left
        time.sleep(DELIVERY_POLL_SECONDS)


# -- The judge ---------------------------------------------------------------------


def server_has_judge() -> bool:
    """Whether the server advertises the judge. Raises when ``/health`` does not answer."""
    return _coding_read._probe(_coding_read._base_url(), CAPABILITY)


def ask(dataset: str, session_id: str) -> dict:
    """One judgement of the session's new turns, for the dataset improve writes to."""
    from _plugin_common import _json_http_request, dataset_id_for, write_fields
    from _project_memory import route

    dataset = route(dataset, session_id)["write"]
    body = {**write_fields(dataset_id_for(dataset) or dataset), "session_id": session_id}
    limit = threshold()
    if limit is not None:
        body["threshold"] = limit
    answer = _json_http_request(ENDPOINT, body, timeout=JUDGE_TIMEOUT_SECONDS)
    if (
        not isinstance(answer, dict)
        or answer.get("status") not in ("judged", "no_new_turns")
        or answer.get("decision") not in ("learn", "skip")
    ):
        raise ValueError("the server's answer is not a judgement")
    return answer


def _log_text(text: str) -> tuple:
    """``(text cut so its JSON form holds REASON_LOG_CHARS, characters left out)``."""
    kept = text
    while len(json.dumps(kept)) - 2 > REASON_LOG_CHARS:
        kept = kept[:-1]
    return kept, len(text) - len(kept)


def _log_judgement(judgement: dict, judge_mode: str) -> None:
    reason, cut = _log_text(str(judgement.get("reason") or ""))
    detail = {
        "mode": judge_mode,
        "status": judgement["status"],
        "decision": judgement["decision"],
        "probability": judgement.get("probability"),
        "threshold": judgement.get("threshold"),
        "kinds": judgement.get("kinds") or [],
        "turns_judged": judgement.get("turns_judged"),
        "turns_left_out": judgement.get("turns_left_out"),
        "duration_ms": judgement.get("duration_ms"),
        # One sentence the model wrote about this session; it stays in this log.
        "reason": reason,
    }
    if cut:
        detail["reason_cut"] = cut
    hook_log("learning_judge_decided", detail)
    signals = judgement.get("signals")
    if isinstance(signals, dict):
        # Counts only: the edited files are counted, not named.
        hook_log(
            "learning_judge_signals",
            {
                name: len(value) if isinstance(value, list) else value
                for name, value in signals.items()
            },
        )


# -- Improve -----------------------------------------------------------------------


def trigger_improve(session_key: str, dataset: str, session_id: str) -> None:
    """Submit ``improve`` for the session through the one existing path, unless
    the gap since the last judge-triggered submit has not passed.

    Not gated by ``COGNEE_IMPROVE_COOLDOWN`` (the judge is the condition), and
    like every improve it is one submit: a server already improving this
    session answers busy, which is logged and never retried.
    """
    from _plugin_common import phase_begin, phase_end, run_session_improve_detailed
    from _session_stats import update as update_stats

    state_file = session_dir(session_key) / STATE_FILE
    state = _coding_memory._read_json(state_file)
    gap = improve_gap_seconds()
    since = time.time() - float(state.get("improve_at") or 0)
    if since < gap:
        state["held_back"] = int(state.get("held_back") or 0) + 1
        atomic_json(state_file, state)
        update_stats(session_key, judge_held_back=1)
        hook_log(
            "learning_judge_improve",
            {
                "outcome": "held_back",
                "gap_seconds": gap,
                "retry_in": round(gap - since),
                "held_back": state["held_back"],
            },
        )
        return
    submitted_at = time.time()
    started = time.monotonic()
    outcome: dict = {}
    phase_begin("consolidating")
    try:
        outcome = run_session_improve_detailed(dataset, session_id, trigger="judge")
    finally:
        phase_end("consolidating", ok=bool(outcome.get("ok")))
    result = "landed" if outcome.get("ok") else str(outcome.get("reason") or "failed")
    if result not in _NOT_SUBMITTED:
        state["improve_at"] = submitted_at
        atomic_json(state_file, state)
    if outcome.get("ok"):
        update_stats(session_key, judge_improves=1)
    hook_log(
        "learning_judge_improve",
        {
            "outcome": result,
            "seconds": round(time.monotonic() - started, 1),
            "error": str(outcome.get("error") or "")[:120],
        },
    )


# -- One run -----------------------------------------------------------------------


def _run(session_key: str, key: str) -> None:
    from _session_stats import update as update_stats

    if not wanted():
        return
    judge_mode = mode()
    session_id, dataset = _coding_memory._session()
    if not session_id or not dataset:
        hook_log("learning_judge_skipped", {"reason": "no_session"})
        return
    with file_lock(session_dir(session_key) / LOCK_FILE) as acquired:
        if not acquired:
            hook_log("learning_judge_skipped", {"reason": "running"})
            return
        try:
            supported = server_has_judge()
        except Exception as exc:
            hook_log("learning_judge_failed", {"step": "capability", "error": str(exc)[:200]})
            return
        if not supported:
            hook_log("learning_judge_skipped", {"reason": "server_unsupported"})
            return
        why, left = await_delivery(session_key, key)
        if why:
            hook_log(
                "learning_judge_skipped",
                {"reason": why, "left": left, "waited_seconds": DELIVERY_WAIT_SECONDS},
            )
            return
        try:
            judgement = ask(dataset, session_id)
        except Exception as exc:
            # A judgement that failed on the server left the judge's position
            # where it was: the next run judges these turns.
            status = exc.code if isinstance(exc, urllib.error.HTTPError) else 0
            hook_log(
                "learning_judge_failed",
                {"step": "judge", "status": status, "error": str(exc)[:200]},
            )
            return
        _log_judgement(judgement, judge_mode)
        if judgement["status"] != "judged":
            return
        learn = judgement["decision"] == "learn"
        update_stats(session_key, judge_learn=int(learn), judge_skip=int(not learn))
        if learn and judge_mode == ON:
            trigger_improve(session_key, dataset, session_id)


def run(session_key: str, key: str) -> None:
    """One judge run for the ``Stop`` whose final message has ``key``. Never raises."""
    try:
        _run(session_key, key)
    except Exception as exc:
        hook_log("learning_judge_failed", {"step": "run", "error": str(exc)[:200]})
