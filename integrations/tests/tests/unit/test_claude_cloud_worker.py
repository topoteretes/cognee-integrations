"""Durable cloud work: outage, recovery, retention, and truthful improve outcomes."""

from __future__ import annotations

import json

import pytest


@pytest.fixture
def worker(suite, isolated_modules, monkeypatch):
    if suite.name != "claude-code":
        pytest.skip("Cloud worker")
    worker = isolated_modules(suite, "_cloud_worker")
    monkeypatch.setenv("COGNEE_SESSION_KEY", "host-a")
    monkeypatch.setattr(
        worker, "target", lambda: {"base_url": "https://cloud.example", "principal": "key"}
    )
    monkeypatch.setattr(worker, "ensure_worker", lambda: None)
    monkeypatch.setattr(worker, "log", lambda *a, **kw: None)
    return worker


def test_capture_outage_retains_then_recovers_in_order(worker):
    paths = [
        worker.enqueue("ds", "sid", {"type": "qa", "answer": str(i)}, "answer") for i in range(3)
    ]
    created = worker.read(paths[0])["created_at"]

    def offline(item):
        raise OSError("offline")

    assert worker.drain(offline, now=created) == 0
    assert all(path.exists() for path in paths)
    assert worker.read(paths[0])["attempts"] == 1
    delivered = []

    def send(item):
        delivered.append(item["entry"]["answer"])
        return {"entry_id": "saved"}

    assert worker.drain(send, now=created + 6) == 3
    assert delivered == ["0", "1", "2"]
    assert not any(path.exists() for path in paths)


def test_rejected_key_pause_preserves_queue_past_retention(worker, monkeypatch):
    path = worker.enqueue("ds", "sid", {"type": "qa", "answer": "retain"}, "answer")
    before = worker.read(path)
    later = before["created_at"] + 20 * 86400  # past MAX_AGE, inside the 30-day limit
    monkeypatch.setattr(worker, "auth_paused", lambda: True)
    assert worker.drain(lambda _: pytest.fail("paused request"), now=later) == 0
    assert worker.read(path) == {**before, "auth_retained": True}
    monkeypatch.setattr(worker, "auth_paused", lambda: False)
    assert worker.drain(lambda _: {"entry_id": "saved"}, now=later) == 1
    assert not path.exists()


def test_a_kept_capture_waits_thirty_days_at_most(worker, monkeypatch):
    path = worker.enqueue("ds", "sid", {"type": "qa", "answer": "kept"}, "answer")
    created = worker.read(path)["created_at"]
    monkeypatch.setattr(worker, "auth_paused", lambda: True)
    worker.retain_auth_queue()
    monkeypatch.setattr(worker, "auth_paused", lambda: False)
    worker.drain(lambda _: pytest.fail("expired item sent"), now=created + 31 * 86400)
    assert not path.exists()
    assert (path.parent / "expired" / path.name).exists()


def test_kept_captures_of_a_replaced_key_are_dropped_after_seven_days(worker, monkeypatch):
    """They are never sent with another principal's key (it may be another
    account), so they get the normal limit and are archived, not kept for good."""
    path = worker.enqueue("ds", "sid", {"type": "qa", "answer": "old key"}, "answer")
    created = worker.read(path)["created_at"]
    monkeypatch.setattr(worker, "auth_paused", lambda: True)
    worker.retain_auth_queue()
    monkeypatch.setattr(worker, "auth_paused", lambda: False)
    monkeypatch.setattr(
        worker, "target", lambda: {"base_url": "https://cloud.example", "principal": "new-key"}
    )
    never = lambda _: pytest.fail("sent with another principal's key")  # noqa: E731
    worker.drain(never, now=created + 6 * 86400)
    assert path.exists()
    worker.drain(never, now=created + 8 * 86400)
    assert not path.exists()
    assert (path.parent / "expired" / path.name).exists()


def test_a_paused_queue_does_not_keep_the_worker_alive(worker, monkeypatch):
    """Nothing queued can be sent while the key is refused, so it must not stop
    the idle exit; once the key works, the queue counts again."""
    worker.enqueue("ds", "sid", {"type": "qa", "answer": "held"}, "answer")
    old = 0.0  # no session active
    monkeypatch.setattr(worker, "auth_paused", lambda: True)
    assert worker.has_pending_work(now=old + worker.IDLE_EXIT_SECONDS * 10) is False
    monkeypatch.setattr(worker, "auth_paused", lambda: False)
    assert worker.has_pending_work(now=old + worker.IDLE_EXIT_SECONDS * 10) is True


def test_retained_items_of_another_principal_do_not_keep_the_worker_alive(worker, monkeypatch):
    path = worker.enqueue("ds", "sid", {"type": "qa", "answer": "old key"}, "answer")
    monkeypatch.setattr(worker, "auth_paused", lambda: True)
    worker.retain_auth_queue()
    assert worker.read(path)["auth_retained"] is True
    monkeypatch.setattr(worker, "auth_paused", lambda: False)
    monkeypatch.setattr(
        worker, "target", lambda: {"base_url": "https://cloud.example", "principal": "new-key"}
    )
    assert worker.has_pending_work(now=10**12) is False
    assert path.exists()  # kept, not sent: it waits for its own key


def test_marking_skips_items_already_marked(worker, monkeypatch):
    """Already-retained items are read but take no lock and are not rewritten."""
    path = worker.enqueue("ds", "sid", {"type": "qa", "answer": "once"}, "answer")
    worker.retain_auth_queue()
    locks = []
    real_lock = worker.file_lock
    monkeypatch.setattr(worker, "file_lock", lambda *a, **k: locks.append(a) or real_lock(*a, **k))
    worker.retain_auth_queue()
    assert locks == [] and worker.read(path)["auth_retained"] is True


def test_no_key_yet_is_not_a_paused_key(worker, monkeypatch):
    """Plugin identity is required and the agent key does not exist yet: asking
    for the key raises. The worker must go on to the pass that creates the key."""
    import _plugin_common as common

    def not_connected():
        raise RuntimeError("Plugin identity is enabled but not connected; run SessionStart")

    monkeypatch.setattr(common, "_api_key", not_connected)
    assert worker.auth_paused() is False
    path = worker.enqueue("ds", "sid", {"type": "qa", "answer": "sent"}, "answer")
    assert worker.drain(lambda _: {"entry_id": "saved"}) == 1
    assert not path.exists()


def test_refusal_does_not_forget_an_earlier_ambiguous_write(worker):
    import urllib.error

    from _api_key_guard import MARKER

    path = worker.enqueue("ds", "sid", {"type": "qa", "answer": "maybe stored"}, "answer")
    item = worker.read(path)
    item["ambiguous"] = True
    worker.atomic_json(path, item)

    def rejected(_):
        raise urllib.error.HTTPError(
            "https://tenant.example", 401, "Unauthorized", {"WWW-Authenticate": MARKER}, None
        )

    assert worker.drain(rejected) == 0
    assert worker.read(path)["ambiguous"] is True
    assert worker.drain(lambda _: pytest.fail("duplicate write"), verify=lambda _: True) == 1
    assert not path.exists()


def test_expiry_archives_and_logs_without_silent_deletion(worker, monkeypatch):
    events = []
    monkeypatch.setattr(worker, "log", lambda event, **kw: events.append(event))
    path = worker.enqueue("ds", "sid", {"type": "qa", "answer": "retain me"}, "answer")
    worker.drain(
        lambda _: pytest.fail("expired event was sent"),
        now=worker.read(path)["created_at"] + 7 * 86400 + 1,
    )
    archived = path.parent / "expired" / path.name
    assert worker.read(archived)["entry"]["answer"] == "retain me"
    assert "cloud_work_expired" in events


def test_ambiguous_success_is_verified_before_retry(worker):
    path = worker.enqueue("ds", "sid", {"type": "qa", "answer": "once"}, "answer")
    item = worker.read(path)
    item["ambiguous"] = True
    worker.atomic_json(path, item)
    assert worker.drain(lambda _: pytest.fail("duplicate POST"), verify=lambda _: True) == 1


def test_idempotent_retry_keeps_event_and_request_after_lost_ack(worker):
    paths = [
        worker.enqueue("ds", "sid", {"type": "qa", "answer": "same"}, "answer") for _ in range(2)
    ]
    ids = [worker.read(path)["client_event_id"] for path in paths]
    assert len(set(ids)) == 2
    requests = []
    receipts = {}

    def prepare(item):
        return {
            "idempotent": True,
            "request": {"entry": item["entry"], "client_event_id": item["client_event_id"]},
        }

    def send(item):
        requests.append(item["request"])
        event = item["client_event_id"]
        if event not in receipts:
            receipts[event] = {"entry_id": event, "client_event_id": event, "payload_hash": "hash"}
            raise TimeoutError("server committed before ACK")
        return receipts[event]

    def never_verify(_):
        pytest.fail("content matching must not suppress distinct events")

    assert worker.drain(send, prepare=prepare, verify=never_verify) == 0
    first = worker.read(paths[0])
    assert first["ambiguous"] and first["idempotent"]
    assert (
        worker.drain(send, now=first["next_attempt"] + 1, verify=never_verify, prepare=prepare) == 1
    )
    second = worker.read(paths[1])
    assert (
        worker.drain(send, now=second["next_attempt"] + 1, verify=never_verify, prepare=prepare)
        == 1
    )
    assert requests[0] == requests[1] and requests[2] == requests[3]
    assert len(receipts) == 2 and not any(p.exists() for p in paths)


def test_idempotent_capture_requires_matching_receipt(worker):
    path = worker.enqueue("ds", "sid", {"type": "qa", "answer": "saved?"}, "answer")
    item = worker.read(path)
    item["idempotent"] = True
    worker.atomic_json(path, item)
    assert worker.drain(lambda _: {"entry_id": "old-server-response"}) == 0
    assert path.exists()


def test_changed_payload_conflict_is_quarantined(worker):
    import io
    import urllib.error

    path = worker.enqueue("ds", "sid", {"type": "qa", "answer": "changed"}, "answer")
    item = worker.read(path)
    item["idempotent"] = True
    worker.atomic_json(path, item)

    def conflict(_):
        raise urllib.error.HTTPError(
            "https://example",
            409,
            "conflict",
            {},
            io.BytesIO(b'{"code":"capture_payload_conflict"}'),
        )

    assert worker.drain(conflict) == 0
    assert not path.exists() and (path.parent / "expired" / path.name).exists()


def test_wrong_tenant_or_principal_never_receives_spool(worker, monkeypatch):
    path = worker.enqueue("ds", "sid", {"type": "qa", "answer": "private"}, "answer")
    monkeypatch.setattr(
        worker, "target", lambda: {"base_url": "https://other.example", "principal": "other"}
    )
    assert worker.drain(lambda _: pytest.fail("wrong tenant")) == 0
    assert path.exists()


@pytest.mark.parametrize(
    "result,ok,reason",
    [
        ({}, False, "busy"),
        ({"ok": True}, False, "unsupported_result"),
        ({"stages": [{"status": "completed"}], "finished": False}, False, "running"),
        ({"stages": [{"status": "errored"}]}, False, "errored"),
        ({"stages": [{"status": "skipped", "reason": "lock_held"}]}, False, "busy"),
        ({"stages": [{"status": "skipped", "reason": "no_session_ids"}]}, False, "skipped"),
        (
            {
                "stages": [
                    {"status": "completed"},
                    {"status": "skipped", "reason": "disabled_by_config"},
                ]
            },
            True,
            "completed",
        ),
    ],
)
def test_improve_result_contract(worker, result, ok, reason):
    assert worker.improve_outcome(result)["ok"] is ok
    assert worker.improve_outcome(result)["reason"] == reason


def test_improve_waits_for_capture_and_retries_unconfirmed(worker):
    capture = worker.enqueue("ds", "sid", {"type": "qa", "answer": "fact"}, "answer")
    worker.request_improve("ds", "sid", "final")
    assert worker.process_improves(lambda _: pytest.fail("capture is still pending")) == 0
    capture.unlink()
    assert worker.process_improves(lambda _: {"ok": True}) == 0
    marker = next((worker.root() / "improve-wanted").glob("*.json"))
    due = worker.read(marker)["next_attempt"]
    assert (
        worker.process_improves(lambda _: {"stages": [{"status": "completed"}]}, now=due + 1) == 1
    )
    assert not marker.exists()
    data = json.loads((worker.session_dir("host-a") / "stats.json").read_text())
    assert data["improves_landed"] == 1


def test_concurrent_request_survives_inflight_completion(worker):
    worker.request_improve("ds", "sid", "final")

    def improve(item):
        worker.request_improve("ds", "sid", "final")
        return {"stages": [{"status": "completed"}]}

    worker.process_improves(improve)
    assert list((worker.root() / "improve-wanted").glob("*.json"))


def test_idle_does_not_downgrade_final_request(worker):
    worker.request_improve("ds", "sid", "final")
    worker.request_improve("ds", "sid", "idle")
    marker = next((worker.root() / "improve-wanted").glob("*.json"))
    assert worker.read(marker)["reason"] == "final"


@pytest.mark.parametrize("reason", ["final", "precompact", "manual", "switch"])
def test_explicit_improve_resets_an_old_backoff(worker, reason):
    path = worker.request_improve("ds", "sid", "idle")
    item = worker.read(path)
    item.update(attempts=10, next_attempt=worker.time.time() + 3600)
    worker.atomic_json(path, item)
    assert worker.request_improve("ds", "sid", reason) == path
    refreshed = worker.read(path)
    assert refreshed["attempts"] == refreshed["next_attempt"] == 0
    assert refreshed["reason"] == reason
    assert worker.process_improves(lambda _: {"stages": [{"status": "completed"}]}) == 1


def test_busy_retries_stay_short_and_expose_status(worker):
    path = worker.request_improve("ds", "sid", "manual")
    now = worker.time.time()
    for _ in range(12):
        assert worker.process_improves(lambda _: {}, now=now) == 0
        item = worker.read(path)
        assert item["next_attempt"] == now + 5 and item["attempts"] == 0
        assert worker.improve_wait_detail(path, now=now) == "Last result: busy; next retry in 5s."
        now += 5


def test_worker_rotates_and_reopens_both_inherited_log_handles(worker, monkeypatch):
    path = worker.root() / "cloud-worker.log"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("old log beyond the cap")
    monkeypatch.setenv("COGNEE_PLUGIN_LOG_MAX_BYTES", "10")
    handles = []
    monkeypatch.setattr(worker.os, "dup2", lambda source, target: handles.append(target))
    worker._refresh_console_log()
    assert handles == [1, 2]
    assert path.read_text() == "" and path.with_name(path.name + ".1").exists()


class _HTTPFailure(Exception):
    def __init__(self, code):
        super().__init__(f"HTTP {code}")
        self.code = code


def test_permanently_rejected_capture_never_blocks_the_queue(worker):
    bad = worker.enqueue("ds", "sid-a", {"type": "qa", "answer": "too big"}, "answer")
    good = worker.enqueue("ds", "sid-b", {"type": "qa", "answer": "fine"}, "answer")
    sent = []

    def send(item):
        if item["entry"]["answer"] == "too big":
            raise _HTTPFailure(413)
        sent.append(item["entry"]["answer"])
        return {"entry_id": "saved"}

    assert worker.drain(send) == 1
    assert sent == ["fine"]
    assert not bad.exists() and (bad.parent / "expired" / bad.name).exists()
    assert not good.exists()


def test_a_session_waiting_on_retry_holds_only_its_own_events(worker):
    first = worker.enqueue("ds", "sid-a", {"type": "qa", "answer": "a1"}, "answer")
    later = worker.enqueue("ds", "sid-a", {"type": "qa", "answer": "a2"}, "answer")
    other = worker.enqueue("ds", "sid-b", {"type": "qa", "answer": "b1"}, "answer")
    sent = []

    def send(item):
        if item["entry"]["answer"] == "a1":
            raise _HTTPFailure(404)
        sent.append(item["entry"]["answer"])
        return {"entry_id": "saved"}

    now = worker.read(first)["created_at"]
    assert worker.drain(send, now=now) == 1
    assert sent == ["b1"]  # a2 stays behind a1, b1 is not held up
    assert first.exists() and later.exists() and not other.exists()
    # While a1 waits for its retry, the rest of sid-a waits with it.
    assert worker.drain(lambda _: pytest.fail("sent out of order"), now=now + 1) == 0
    assert worker.drain(lambda _: {"entry_id": "saved"}, now=now + 3600) == 2


def test_server_wide_failure_ends_the_pass(worker):
    worker.enqueue("ds", "sid-a", {"type": "qa", "answer": "a"}, "answer")
    worker.enqueue("ds", "sid-b", {"type": "qa", "answer": "b"}, "answer")
    calls = []

    def send(item):
        calls.append(item["session_id"])
        raise _HTTPFailure(503)

    assert worker.drain(send) == 0
    assert calls == ["sid-a"]


def test_worker_delivers_spooled_captures_whatever_its_own_capture_switch_says(worker, monkeypatch):
    old = worker.enqueue("ds", "sid", {"type": "qa", "answer": "old"}, "answer")
    fresh = worker.enqueue("ds", "sid", {"type": "qa", "answer": "fresh"}, "answer")
    trace = worker.enqueue(
        "ds",
        "sid",
        {
            "type": "trace",
            "origin_function": "Read",
            "method_params": {"file_path": "/project/main.py"},
        },
        "trace",
    )
    item = worker.read(old)
    item["created_at"] -= 7 * 86400 + 1
    worker.atomic_json(old, item)
    monkeypatch.setenv("COGNEE_CAPTURE", "false")
    sent = []
    assert worker.drain(lambda entry: sent.append(entry) or {"entry_id": "saved"}) == 2
    assert not old.exists() and (old.parent / "expired" / old.name).exists()
    assert not fresh.exists() and not trace.exists()
    assert len(sent) == 2
    assert not (trace.parent / "expired" / trace.name).exists()


def test_worker_idles_out_only_without_work_or_recent_sessions(worker):
    assert not worker.has_pending_work()
    path = worker.enqueue("ds", "sid", {"type": "qa", "answer": "x"}, "answer")
    assert worker.has_pending_work()
    path.unlink()
    launch = worker.session_dir("host-a") / "worker.json"
    worker.atomic_json(launch, {"activity_at": 1_000})
    assert worker.has_pending_work(now=1_000 + 60)
    assert not worker.has_pending_work(now=1_000 + worker.IDLE_EXIT_SECONDS + 1)


COMPLETED = {"stages": [{"status": "completed"}]}


def test_automatic_improves_share_the_local_cooldown_and_new_entry_gate(worker, monkeypatch):
    import _plugin_common as common

    calls = []

    def improve(item):
        calls.append(item["reason"])
        return COMPLETED

    common.bump_turn_counter("sid")
    worker.request_improve("ds", "sid", "idle")
    assert worker.process_improves(improve) == 1
    # Another turn lands inside the 90-minute cooldown: no second billed improve.
    common.bump_turn_counter("sid")
    path = worker.request_improve("ds", "sid", "idle")
    assert worker.process_improves(improve) == 0
    assert worker.read(path)["next_attempt"] > worker.time.time() + 3600
    # Explicit requests (session end, manual sync, switch) are never throttled.
    worker.request_improve("ds", "sid", "final")
    assert worker.process_improves(improve) == 1
    # After the cooldown, nothing new since the last improve: drop the request.
    monkeypatch.setenv("COGNEE_IMPROVE_COOLDOWN", "0")
    path = worker.request_improve("ds", "sid", "idle")
    assert worker.process_improves(improve) == 0 and not path.exists()
    common.bump_turn_counter("sid")
    worker.request_improve("ds", "sid", "idle")
    assert worker.process_improves(improve) == 1
    assert calls == ["idle", "final", "idle"]


def test_timed_out_improve_is_not_resubmitted_soon_and_is_capped(worker, monkeypatch):
    monkeypatch.delenv("COGNEE_IMPROVE_SUBMIT_TIMEOUT", raising=False)
    assert worker.improve_submit_timeout() == 420.0
    path = worker.request_improve("ds", "sid", "manual")
    calls = []

    def slow(item):
        calls.append(item)
        raise TimeoutError("The read operation timed out")

    now = worker.time.time()
    for attempt in range(1, worker.MAX_IMPROVE_FAILURES):
        assert worker.process_improves(slow, now=now) == 0
        due = worker.read(path)["next_attempt"]
        assert due >= now + 5400
        assert worker.process_improves(slow, now=due - 1) == 0  # nothing resubmitted early
        now = due
    assert worker.process_improves(slow, now=now) == 0
    assert len(calls) == worker.MAX_IMPROVE_FAILURES
    assert not path.exists() and (path.parent / "expired" / path.name).exists()


def test_delivered_capture_is_never_written_back_when_bookkeeping_fails(worker, monkeypatch):
    path = worker.enqueue("ds", "sid", {"type": "qa", "answer": "once"}, "answer")

    def busy(*a, **kw):
        raise OSError("improve request busy")

    monkeypatch.setattr(worker, "request_improve", busy)
    sent = []
    assert worker.drain(lambda item: sent.append(item) or {"entry_id": "saved"}) == 1
    assert not path.exists() and not list((worker.root() / "spool").glob("*.json"))
    assert worker.drain(lambda item: sent.append(item) or {"entry_id": "saved"}) == 0
    assert len(sent) == 1
    stats = json.loads((worker.session_dir("host-a") / "stats.json").read_text())
    assert stats["saves"] == 1


def test_one_improve_per_pass_with_explicit_requests_first(worker):
    worker.request_improve("ds", "idle-session", "idle")
    worker.request_improve("ds", "switching", "switch")
    seen = []

    def improve(item):
        seen.append(item["session_id"])
        return COMPLETED

    assert worker.process_improves(improve) == 1
    assert seen == ["switching"]
    assert worker.process_improves(improve) == 1
    assert seen == ["switching", "idle-session"]


def test_cloud_improve_triggers_every_n_delivered_entries_like_local(worker, monkeypatch):
    # SDK-1072/1074: no improve after every turn or quiet pause; one every
    # COGNEE_AUTO_IMPROVE_EVERY stored entries, within the cooldown.
    monkeypatch.setenv("COGNEE_AUTO_IMPROVE_EVERY", "3")
    wanted = worker.root() / "improve-wanted"
    for i in range(2):
        worker.enqueue("ds", "sid", {"type": "qa", "answer": str(i)}, "answer")
    worker.drain(lambda item: {"entry_id": "saved"})
    assert not list(wanted.glob("*.json"))
    worker.enqueue("ds", "sid", {"type": "qa", "answer": "third"}, "answer")
    worker.drain(lambda item: {"entry_id": "saved"})
    (marker,) = wanted.glob("*.json")
    assert worker.read(marker)["reason"] == "turn_3"
    # Not explicit, and nothing is queued for the session: it runs without a quiet wait.
    assert worker.process_improves(lambda _: COMPLETED) == 1


@pytest.mark.parametrize("reason", ["final", "precompact"])
def test_final_and_precompact_skip_when_nothing_new_was_stored(worker, reason):
    import _plugin_common as common

    common.bump_turn_counter("sid")
    worker.request_improve("ds", "sid", "precompact")
    assert worker.process_improves(lambda _: COMPLETED) == 1
    # Compacted, then ended with nothing stored in between: no second improve.
    path = worker.request_improve("ds", "sid", reason)
    assert worker.process_improves(lambda _: pytest.fail("nothing new to improve")) == 0
    assert not path.exists()
    common.bump_turn_counter("sid")
    worker.request_improve("ds", "sid", reason)
    assert worker.process_improves(lambda _: COMPLETED) == 1


@pytest.mark.parametrize("reason", ["manual", "switch"])
def test_manual_and_switch_always_run(worker, reason):
    import _plugin_common as common

    common.bump_turn_counter("sid")
    worker.request_improve("ds", "sid", "final")
    assert worker.process_improves(lambda _: COMPLETED) == 1
    worker.request_improve("ds", "sid", reason)
    assert worker.process_improves(lambda _: COMPLETED) == 1


def test_improve_runs_in_its_own_pass_so_the_main_loop_never_blocks(worker):
    started = []
    # Nothing due: no child process is started.
    assert not worker.start_improve_pass(spawn=lambda: started.append(1))
    worker.request_improve("ds", "sid", "manual")
    assert worker.start_improve_pass(spawn=lambda: started.append(1)) and started == [1]
    # While a pass holds the lock, the loop starts no second one and a second
    # pass process exits without submitting.
    with worker.file_lock(worker.root() / "improve-pass.lock") as held:
        assert held
        assert not worker.start_improve_pass(spawn=lambda: started.append(2))
        assert worker.improve_pass(lambda _: pytest.fail("pass already running")) == 0
    assert started == [1]
    assert worker.improve_pass(lambda _: COMPLETED) == 1


def test_main_loop_never_submits_an_improve_itself():
    from pathlib import Path

    source = (
        Path(__file__).resolve().parents[3] / "claude-code/scripts/_cloud_worker.py"
    ).read_text()
    loop = source[source.index("def run() -> None:") :]
    assert "process_improves(" not in loop and "start_improve_pass()" in loop


def test_request_arriving_during_an_improve_is_throttled_not_resubmitted(worker):
    import _plugin_common as common

    common.bump_turn_counter("sid")
    worker.request_improve("ds", "sid", "turn_150")
    calls = []

    def improve(item):
        calls.append(item["reason"])
        # The session keeps working while the improve blocks for minutes.
        common.bump_turn_counter("sid")
        worker.request_improve("ds", "sid", "turn_300")
        return COMPLETED

    assert worker.process_improves(improve) == 1
    assert common.read_improve_state("sid")["last_improved_at"] > 0
    # The newer automatic request waits for the cooldown instead of paying again.
    assert worker.process_improves(improve) == 0
    assert calls == ["turn_150"]
    # Entries stored during the improve are still new for the session-end one.
    worker.request_improve("ds", "sid", "final")
    assert worker.process_improves(lambda _: COMPLETED) == 1


@pytest.mark.parametrize(
    "result",
    [
        {"stages": [{"status": "errored"}]},
        {"stages": [{"status": "mystery"}, {"status": "completed"}]},
        {"ok": True},
    ],
)
def test_billable_failures_are_capped(worker, result):
    path = worker.request_improve("ds", "sid", "manual")
    now = worker.time.time()
    calls = []
    for _ in range(worker.MAX_IMPROVE_FAILURES):
        worker.process_improves(lambda _: calls.append(1) or result, now=now)
        if path.exists():
            now = worker.read(path)["next_attempt"] + 1
    assert len(calls) == worker.MAX_IMPROVE_FAILURES
    assert not path.exists() and (path.parent / "expired" / path.name).exists()
    assert worker.process_improves(lambda _: pytest.fail("archived")) == 0


def test_skipped_improve_is_terminal(worker):
    path = worker.request_improve("ds", "sid", "manual")
    skipped = {"stages": [{"status": "skipped", "reason": "nothing_to_do"}]}
    assert worker.process_improves(lambda _: skipped) == 0
    assert not path.exists() and (path.parent / "expired" / path.name).exists()


def test_unreachable_server_is_retried_without_using_up_attempts(worker):
    import urllib.error

    path = worker.request_improve("ds", "sid", "final")
    now = worker.time.time()

    def offline(_):
        raise urllib.error.URLError(ConnectionRefusedError("refused"))

    for _ in range(worker.MAX_IMPROVE_FAILURES + 2):
        worker.process_improves(offline, now=now)
        item = worker.read(path)
        assert item["last_error"] == "unreachable" and item.get("failures", 0) == 0
        now = item["next_attempt"] + 1
    assert worker.process_improves(lambda _: COMPLETED, now=now) == 1


# ── the status row hears about spooled captures ────────────────────────────


def _saved(host_key: str) -> dict:
    pc = __import__("_plugin_common")
    return pc.phase_snapshot(session_key=host_key).get("results", {}).get("saved", {})


def test_a_delivered_capture_is_reported_as_saved(worker):
    """The Stop hook only spools in cloud mode, so the band's saving… had no
    end until the worker said so."""
    path = worker.enqueue("ds", "sid", {"type": "qa", "answer": "a"}, "answer")
    worker.drain(lambda item: {"entry_id": "e1"}, now=worker.read(path)["created_at"])
    saved = _saved("host-a")
    assert saved.get("ok") is True and saved.get("count") == 1


def test_a_capture_held_for_retry_is_reported_as_queued(worker):
    path = worker.enqueue("ds", "sid", {"type": "qa", "answer": "a"}, "answer")

    def offline(item):
        raise ConnectionError("down")

    worker.drain(offline, now=worker.read(path)["created_at"])
    saved = _saved("host-a")
    assert saved.get("ok") is False and saved.get("buffered") is True


def test_a_rejected_capture_is_reported_as_failed(worker, monkeypatch):
    import urllib.error

    path = worker.enqueue("ds", "sid", {"type": "qa", "answer": "a"}, "answer")

    def rejected(item):
        raise urllib.error.HTTPError("u", 422, "Unprocessable", {}, None)

    monkeypatch.setattr(worker, "PERMANENT_REJECTIONS", {422})
    worker.drain(rejected, now=worker.read(path)["created_at"])
    saved = _saved("host-a")
    assert saved.get("ok") is False and "buffered" not in saved


# ── the worker follows ~/.cognee/.env ──────────────────────────────────────


def test_target_follows_an_edit_of_the_env_file(suite, isolated_modules, monkeypatch, tmp_path):
    """The worker lives for hours. Pinned to the tenant it started with, it
    never served a session pointed at another, whose captures and improves
    then starved (a dataset switch waited its full 14 minutes on one)."""
    if suite.name != "claude-code":
        pytest.skip("Cloud worker")
    # The loader scrubs COGNEE_* before the import, so the file is named
    # afterwards: exactly a worker that started before the file was edited.
    worker = isolated_modules(suite, "_cloud_worker")
    monkeypatch.setattr(worker, "ensure_worker", lambda: None)
    env_file = tmp_path / "cognee.env"
    monkeypatch.setenv("COGNEE_ENV_FILE", str(env_file))
    env_file.write_text('COGNEE_BASE_URL="https://tenant-a.aws.cognee.ai"\n', encoding="utf-8")
    assert worker.target()["base_url"] == "https://tenant-a.aws.cognee.ai"

    env_file.write_text('COGNEE_BASE_URL="https://tenant-b.stg-aws.cognee.ai"\n', encoding="utf-8")
    assert worker.target()["base_url"] == "https://tenant-b.stg-aws.cognee.ai"

    # A real export still wins over the file, as at load.
    monkeypatch.setenv("COGNEE_BASE_URL", "https://exported.example")
    env_file.write_text('COGNEE_BASE_URL="https://tenant-c.aws.cognee.ai"\n', encoding="utf-8")
    assert worker.target()["base_url"] == "https://exported.example"


def test_changed_principal_does_not_inherit_the_previous_queue_target(
    suite, isolated_modules, monkeypatch
):
    if suite.name != "claude-code":
        pytest.skip("Cloud worker")
    worker = isolated_modules(suite, "_cloud_worker")
    monkeypatch.setenv("COGNEE_BASE_URL", "https://tenant.example")
    monkeypatch.setenv("COGNEE_PRINCIPAL_API_KEY", "old-owner")
    monkeypatch.setenv("COGNEE_API_KEY", "old-owner")
    old = worker.target()
    monkeypatch.setenv("COGNEE_API_KEY", "new-owner")
    assert worker.target()["principal"] != old["principal"]


# --- CLO-1811: the worker does not check a server it knows is up ---------------

CLOUD = {"base_url": "https://cloud.example", "principal": "key"}
LOCAL = {"base_url": "http://127.0.0.1:8011", "principal": "none"}


def _session(worker, key="host-a", target=CLOUD):
    launch = worker.session_dir(key) / "worker.json"
    worker.atomic_json(launch, {"session_key": key, "target": target, "activity_at": 0})


def _record(common, monkeypatch, state, key="host-a", url=CLOUD["base_url"]):
    monkeypatch.setenv("COGNEE_SESSION_KEY", key)
    common.write_connection_state(state, url)
    monkeypatch.setenv("COGNEE_SESSION_KEY", "host-a")


def _state(common, key="host-a"):
    return common.session_connection_state(key).get("state")


def test_a_server_known_to_be_up_is_not_checked_again(worker, monkeypatch):
    import _plugin_common as common

    _session(worker)
    _record(common, monkeypatch, "ready")
    assert not worker.server_check_due(CLOUD, CLOUD, "ready")


@pytest.mark.parametrize("health", ["", "slow", "unknown", "unreachable", "auth_failed"])
def test_a_check_without_a_ready_answer_is_repeated(worker, monkeypatch, health):
    import _plugin_common as common

    _session(worker)
    _record(common, monkeypatch, "ready")
    assert worker.server_check_due(CLOUD, CLOUD, health)


def test_a_changed_server_or_key_is_checked_at_once(worker, monkeypatch):
    import _plugin_common as common

    _session(worker)
    _record(common, monkeypatch, "ready")
    assert worker.server_check_due(CLOUD, None, "")
    assert worker.server_check_due(CLOUD, {**CLOUD, "principal": "old"}, "ready")
    assert worker.server_check_due(CLOUD, {**CLOUD, "base_url": "https://other.example"}, "ready")


@pytest.mark.parametrize("state", ["unreachable", "server_error", "auth_failed"])
def test_a_failure_recorded_by_a_hook_is_checked_until_it_clears(worker, monkeypatch, state):
    """Cloud recall skips on a recorded failure, so only the worker can lift it."""
    import _plugin_common as common

    _session(worker)
    _record(common, monkeypatch, "ready")
    assert not worker.server_check_due(CLOUD, CLOUD, "ready")
    _record(common, monkeypatch, state)
    assert worker.server_check_due(CLOUD, CLOUD, "ready")
    _record(common, monkeypatch, "ready")
    assert not worker.server_check_due(CLOUD, CLOUD, "ready")


def test_a_new_session_without_a_record_gets_one_check(worker, monkeypatch):
    import _plugin_common as common

    _session(worker)
    _record(common, monkeypatch, "ready")
    _session(worker, "host-b")
    assert worker.server_check_due(CLOUD, CLOUD, "ready")
    _record(common, monkeypatch, "ready", key="host-b")
    assert not worker.server_check_due(CLOUD, CLOUD, "ready")


def test_a_session_whose_key_changed_is_still_a_session_of_this_server(worker, monkeypatch):
    """Its ``worker.json`` keeps the old key's hash; its hooks use the new key."""
    import _plugin_common as common

    _session(worker, target={**CLOUD, "principal": "old"})
    _record(common, monkeypatch, "auth_failed")
    monkeypatch.delenv("COGNEE_SESSION_KEY")
    common.write_connection_state("ready", CLOUD["base_url"])  # the shared marker alone
    assert common.read_connection_state()["state"] == "ready"
    assert _state(common) == "auth_failed"
    assert worker.server_check_due(CLOUD, CLOUD, "ready")


def test_a_shared_failure_with_no_registered_session_is_checked(worker, monkeypatch):
    import _plugin_common as common

    _record(common, monkeypatch, "unreachable", key="gone")
    assert worker.server_check_due(CLOUD, CLOUD, "ready")


def test_a_shared_failure_without_an_address_counts_as_this_server(worker, monkeypatch):
    """The recall hook skips on it (``same_connection_target``), so it must be cleared."""
    import _plugin_common as common

    _session(worker)
    _record(common, monkeypatch, "ready")
    _record(common, monkeypatch, "unreachable", key="host-local", url="")
    assert worker.server_check_due(CLOUD, CLOUD, "ready")


def test_a_session_file_without_a_key_does_not_cause_checks(worker, monkeypatch):
    import _plugin_common as common

    _session(worker)
    _record(common, monkeypatch, "ready")
    worker.atomic_json(
        worker.session_dir("broken") / "worker.json", {"session_key": "", "target": CLOUD}
    )
    worker.atomic_json(worker.session_dir("keyless") / "worker.json", {"target": CLOUD})
    assert not worker.server_check_due(CLOUD, CLOUD, "ready")


def test_ready_for_another_server_is_not_ready_for_this_one(worker, monkeypatch):
    import _plugin_common as common

    _session(worker)
    _record(common, monkeypatch, "ready", url="https://old-tenant.example")
    assert worker.server_check_due(CLOUD, CLOUD, "ready")


def test_another_server_on_this_machine_neither_causes_checks_nor_hides_ours(worker, monkeypatch):
    """Codex, Cursor or a local session write the same shared marker."""
    import _plugin_common as common

    monkeypatch.setattr(worker, "enabled", lambda *a, **kw: True)
    _session(worker)
    _record(common, monkeypatch, "ready")
    _session(worker, "host-local", target=LOCAL)
    for state in ("unreachable", "ready"):
        # The shared marker now belongs to the local server.
        _record(common, monkeypatch, state, key="host-local", url=LOCAL["base_url"])
        assert not worker.server_check_due(CLOUD, CLOUD, "ready")
        assert common.server_usable(CLOUD["base_url"]) is True


def test_a_failed_send_makes_the_next_check_due(worker, monkeypatch):
    import _plugin_common as common

    _session(worker)
    _record(common, monkeypatch, "ready")
    path = worker.enqueue("ds", "sid", {"type": "qa", "answer": "x"}, "answer")

    def offline(item):
        raise OSError("offline")

    worker.drain(offline, now=worker.read(path)["created_at"])
    assert worker.server_check_due(CLOUD, CLOUD, "ready")


def test_auth_failed_is_recorded_only_for_sessions_of_that_key(worker, monkeypatch):
    """It describes the key the worker sent, not the server."""
    import _plugin_common as common

    _session(worker)
    _session(worker, "host-b", target={**CLOUD, "principal": "another key"})
    worker.record_server_verdict(CLOUD, "auth_failed")
    assert _state(common, "host-a") == "auth_failed"
    assert _state(common, "host-b") is None
    worker.record_server_verdict(CLOUD, "unreachable")
    assert _state(common, "host-b") == "unreachable"


def test_a_verdict_with_no_session_goes_to_the_shared_marker_alone(worker, monkeypatch):
    import _plugin_common as common

    monkeypatch.setenv("COGNEE_SESSION_KEY", "inherited")
    worker.record_server_verdict(CLOUD, "ready")
    assert common.read_connection_state()["state"] == "ready"
    assert _state(common, "inherited") is None
    assert common.get_session_key() == "inherited"


def _run_loop(worker, monkeypatch, verdicts, *, blocks, on_pass=None):
    """Drive run() through ``blocks`` 20-second health blocks of 2-second passes.

    Only the clock, the server check and the work unrelated to it are replaced:
    ``server_check_due`` and the marker writes are the real ones. Returns the
    number of checks sent and the number of connection records written.
    """
    import _context_cache
    import _plugin_common as common

    clock = {"now": 1_000_000.0, "passes": 0}
    monkeypatch.setattr(worker.time, "time", lambda: clock["now"])
    monkeypatch.setattr(worker.time, "sleep", lambda s: clock.__setitem__("now", clock["now"] + s))
    monkeypatch.setattr(worker.os, "execv", lambda *a: pytest.fail("worker re-executed itself"))

    def pending(**kw):
        clock["passes"] += 1
        if on_pass:
            on_pass(clock["passes"])
        return clock["passes"] <= blocks * 10

    checks, writes, errors = [], [], []
    real_write = common.write_connection_state

    def liveness(url, **kw):
        checks.append(url)
        return verdicts[min(len(checks), len(verdicts)) - 1]

    def write(state, *a, **kw):
        writes.append(state)
        return real_write(state, *a, **kw)

    monkeypatch.setattr(worker, "has_pending_work", pending)
    monkeypatch.setattr(worker, "log", lambda event, **kw: errors.append((event, kw)))
    monkeypatch.setattr(common, "authed_liveness", liveness)
    monkeypatch.setattr(common, "write_connection_state", write)
    monkeypatch.setattr(common, "refresh_credits", lambda *a, **kw: None)
    monkeypatch.setattr(common, "sweep_stale_state", lambda *a, **kw: None)
    for name in ("_bootstrap_sessions", "_refresh_console_log", "maintain_sessions"):
        monkeypatch.setattr(worker, name, lambda *a, **kw: None)
    monkeypatch.setattr(worker, "start_improve_pass", lambda *a, **kw: False)
    monkeypatch.setattr(_context_cache, "schedule_active_refreshes", lambda *a, **kw: None)
    monkeypatch.setattr(_context_cache, "refresh_pending", lambda *a, **kw: None)
    worker.run()
    assert not [e for e in errors if e[0] == "cloud_worker_error"], errors
    return len(checks), len(writes)


def test_an_idle_worker_checks_a_healthy_server_once(worker, monkeypatch):
    """Ten idle health blocks (200 s) cost one check and one record, not ten."""
    import _plugin_common as common

    _session(worker)
    assert _run_loop(worker, monkeypatch, ["ready"], blocks=10) == (1, 1)
    assert _state(common) == "ready"


def test_a_server_that_is_down_is_checked_once_per_block_until_it_answers(worker, monkeypatch):
    import _plugin_common as common

    _session(worker)
    verdicts = ["unreachable", "unreachable", "unreachable", "ready"]
    assert _run_loop(worker, monkeypatch, verdicts, blocks=10) == (4, 4)
    assert _state(common) == "ready"


def test_a_server_that_stays_down_is_checked_every_20_seconds_not_every_pass(worker, monkeypatch):
    import _plugin_common as common

    _session(worker)
    checks, _ = _run_loop(worker, monkeypatch, ["server_error"], blocks=10)
    assert checks == 10  # 100 two-second passes
    assert _state(common) == "server_error"
    assert common.read_connection_state()["state"] == "server_error"


def test_no_verdict_leaves_the_records_as_they_are(worker, monkeypatch):
    """A timeout or an unclassifiable answer is not a failure."""
    import _plugin_common as common

    _session(worker)
    _record(common, monkeypatch, "auth_failed")
    assert _run_loop(worker, monkeypatch, ["slow", "unknown", "slow"], blocks=3) == (3, 0)
    assert _state(common) == "auth_failed"


def test_a_failure_a_hook_records_mid_run_is_checked_once_and_cleared(worker, monkeypatch):
    """And between checks the worker does not write over what hooks record."""
    import _plugin_common as common

    _session(worker)
    seen = {}

    def hook(n):
        if n == 45:
            _record(common, monkeypatch, "unreachable")
        if n == 46:
            seen["after one more pass"] = _state(common)

    assert _run_loop(worker, monkeypatch, ["ready"], blocks=10, on_pass=hook)[0] == 2
    assert seen == {"after one more pass": "unreachable"}
    assert _state(common) == "ready"


def test_a_failed_send_costs_one_check_not_one_per_block(worker, monkeypatch):
    _session(worker)
    worker._send_failures.append(1.0)
    assert _run_loop(worker, monkeypatch, ["ready"], blocks=10)[0] == 1
    assert worker._send_failures == []


def test_a_refused_key_clears_once_the_key_is_corrected(worker, monkeypatch):
    """The open session keeps the old key's hash in worker.json (finding of CLO-1811
    review): the answer must still reach its record and the shared marker."""
    import _plugin_common as common

    _session(worker, target={**CLOUD, "principal": "refused key"})
    _record(common, monkeypatch, "auth_failed")
    assert _run_loop(worker, monkeypatch, ["ready"], blocks=10)[0] == 1
    assert _state(common) == "ready"
    assert common.read_connection_state()["state"] == "ready"


def test_a_shared_failure_clears_when_no_session_is_registered(worker, monkeypatch):
    import _plugin_common as common

    _record(common, monkeypatch, "unreachable", key="gone")
    assert _run_loop(worker, monkeypatch, ["ready"], blocks=10)[0] == 1
    assert common.read_connection_state()["state"] == "ready"


def test_another_servers_marker_mid_run_does_not_hide_a_healthy_cloud_server(worker, monkeypatch):
    import _plugin_common as common

    monkeypatch.setattr(worker, "enabled", lambda *a, **kw: True)
    _session(worker)

    def other_host(n):
        if n == 25:
            _record(common, monkeypatch, "unreachable", key="host-local", url=LOCAL["base_url"])

    assert _run_loop(worker, monkeypatch, ["ready"], blocks=10, on_pass=other_host)[0] == 1
    assert common.read_connection_state()["base_url"] == LOCAL["base_url"]
    assert common.server_usable(CLOUD["base_url"]) is True


def test_a_replaced_agent_key_is_checked_once(worker, monkeypatch):
    """The check is sent with the agent key, which can change under one principal."""
    import _plugin_common as common

    _session(worker)
    key = {"value": "agent-key"}
    monkeypatch.setattr(common, "_api_key", lambda: key["value"])

    def replace(n):
        if n == 45:
            key["value"] = "replacement-agent-key"

    assert _run_loop(worker, monkeypatch, ["ready"], blocks=10, on_pass=replace)[0] == 2
