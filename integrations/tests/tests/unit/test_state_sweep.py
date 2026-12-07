"""SessionStart's sweep of dead per-session state (``sweep_stale_state``).

Every launch leaves a file in half a dozen directories and nothing removed them
(1,200+ files after two months of daily use). The sweep deletes what belongs to
sessions that are provably over, and only that: age alone for the status
markers and per-session caches a live session keeps rewriting, pid death plus a
grace period for launch records the exit-watcher still reads after the host
exits, dead-pid for improve locks (suites that still have them), age for the
per-session improve state the cooldown reads. It also rotates oversized logs that
predate the cap or are only ever written by a child process, and removes
directories older versions left behind (on ``has_single_submit_improve`` suites
that includes the retired ``improve-locks/`` dir itself).
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time

import pytest

DAY = 24 * 3600


@pytest.fixture
def pc(suite, isolated_modules, monkeypatch):
    module = isolated_modules(suite, "_plugin_common")
    monkeypatch.setattr(module, "hook_log", lambda *a, **k: None)
    return module


def _write(path, payload, age_seconds):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload), encoding="utf-8")
    old = time.time() - age_seconds
    os.utime(path, (old, old))
    return path


def _dead_pid() -> int:
    proc = subprocess.Popen([sys.executable, "-c", "pass"])
    proc.wait()
    return proc.pid


# ── status markers and per-session caches: age only ────────────────────────


@pytest.mark.parametrize(
    "subdir", ["conn-state", "llm-state", "recall", "bridge", "pending", "phase", "band"]
)
def test_week_old_session_files_go_and_recent_ones_stay(pc, subdir):
    if subdir in ("phase", "band") and not hasattr(pc, "_PHASE_DIR"):
        pytest.skip("no live-activity marker on this suite")
    directory = pc._PLUGIN_DIR / subdir
    old = _write(directory / "old.json", {"x": 1}, 8 * DAY)
    fresh = _write(directory / "fresh.json", {"x": 1}, 6 * DAY)
    counts = pc.sweep_stale_state()
    assert not old.exists() and fresh.exists()
    assert counts[subdir.replace("-", "_")] == 1


def test_nothing_to_do_is_silent(pc):
    assert pc.sweep_stale_state() == {}


_UNSENT = {"session": {"pending_entries": [{"type": "qa", "answer": "keep"}]}}


def _refuse_a_key():
    import _api_key_guard as guard

    guard._record("https://tenant.example", "rejected-key")


def test_unsent_writes_outlive_the_week_while_a_key_is_refused(pc, suite):
    if suite.name == "antigravity":
        pytest.skip("Scoped rejected-key client family")
    _refuse_a_key()
    path = _write(pc._BRIDGE_DIR / "queued.json", _UNSENT, 20 * DAY)
    before = path.read_bytes()
    pc.sweep_stale_state()
    assert path.read_bytes() == before


def test_unsent_writes_go_after_the_week_when_no_key_is_refused(pc, suite):
    """The buffer of an ended session is never sent, so without a refused key it
    is swept as it was before."""
    if suite.name == "antigravity":
        pytest.skip("Scoped rejected-key client family")
    path = _write(pc._BRIDGE_DIR / "queued.json", _UNSENT, 20 * DAY)
    pc.sweep_stale_state()
    assert not path.exists()


def test_unsent_writes_are_not_kept_past_thirty_days(pc, suite):
    if suite.name == "antigravity":
        pytest.skip("Scoped rejected-key client family")
    _refuse_a_key()
    path = _write(pc._BRIDGE_DIR / "queued.json", _UNSENT, 31 * DAY)
    pc.sweep_stale_state()
    assert not path.exists()


def test_a_bridge_file_that_is_not_an_object_does_not_stop_the_sweep(pc, suite):
    if suite.name == "antigravity":
        pytest.skip("Scoped rejected-key client family")
    _refuse_a_key()
    odd = _write(pc._BRIDGE_DIR / "a-list.json", [1, 2], 20 * DAY)
    later = _write(pc._BRIDGE_DIR / "z-plain.json", {"session": {}}, 20 * DAY)
    counts = pc.sweep_stale_state()
    assert not odd.exists() and not later.exists()
    assert not counts.get("errors")


def test_cloud_quarantine_expires_but_pending_work_is_untouched(pc, suite):
    if suite.name != "claude-code":
        pytest.skip("Claude cloud worker")
    for directory in ("spool", "improve-wanted"):
        expired = pc._PLUGIN_DIR / directory / "expired"
        old = _write(expired / "old.json", {"entry": "private"}, 8 * DAY)
        recent = _write(expired / "recent.json", {"entry": "private"}, 6 * DAY)
        pending = _write(pc._PLUGIN_DIR / directory / "pending.json", {"entry": "retry"}, 8 * DAY)
        pc.sweep_stale_state()
        assert not old.exists() and recent.exists() and pending.exists()


# ── launch records: pid death + grace, or 30 days ─────────────────────────


def test_launch_record_of_dead_host_is_removed_after_the_grace_period(pc):
    dead = _dead_pid()
    gone = _write(
        pc._SESSIONS_MAP_DIR / "gone.json", {"session_id": "s", "host_pid": dead}, 8 * DAY
    )
    weekend = _write(
        pc._SESSIONS_MAP_DIR / "weekend.json", {"session_id": "s", "host_pid": dead}, 3 * DAY
    )
    just_died = _write(
        pc._SESSIONS_MAP_DIR / "just.json", {"session_id": "s", "host_pid": dead}, 3600
    )
    pc.sweep_stale_state()
    assert not gone.exists(), "dead for over a week: nobody needs it any more"
    assert weekend.exists(), "a Friday crash is still readable on Monday"
    assert just_died.exists(), "within the grace period the final sync may still read it"


def test_launch_record_of_live_host_survives_any_age_under_thirty_days(pc):
    live = _write(
        pc._SESSIONS_MAP_DIR / "live.json", {"session_id": "s", "host_pid": os.getpid()}, 20 * DAY
    )
    pc.sweep_stale_state()
    assert live.exists()


def test_launch_record_without_pid_is_kept_until_thirty_days(pc):
    young = _write(pc._SESSIONS_MAP_DIR / "young.json", {"session_id": "s"}, 20 * DAY)
    ancient = _write(pc._SESSIONS_MAP_DIR / "ancient.json", {"session_id": "s"}, 31 * DAY)
    pc.sweep_stale_state()
    assert young.exists() and not ancient.exists()


# ── improve locks ──────────────────────────────────────────────────────────


def test_dead_pid_and_overaged_improve_locks_are_cleared_live_ones_kept(pc, suite):
    if suite.has_single_submit_improve:
        pytest.skip("suite has no improve locks; the dir is swept as legacy instead")
    now = time.time()
    dead = _write(
        pc._IMPROVE_LOCK_DIR / "dead.lock",
        {"owner": "run_session_improve", "pid": _dead_pid(), "created_at": now - 60},
        60,
    )
    old = _write(
        pc._IMPROVE_LOCK_DIR / "old.lock",
        {
            "owner": "run_session_improve",
            "pid": os.getpid(),
            "created_at": now - 2 * pc.SYNC_LOCK_STALE_SECONDS,
        },
        60,
    )
    live = _write(
        pc._IMPROVE_LOCK_DIR / "live.lock",
        {"owner": "run_session_improve", "pid": os.getpid(), "created_at": now - 60},
        60,
    )
    garbage = pc._IMPROVE_LOCK_DIR / "garbage.lock"
    garbage.write_text("{not json", encoding="utf-8")
    counts = pc.sweep_stale_state()
    assert not dead.exists() and not old.exists() and not garbage.exists()
    assert live.exists()
    assert counts["improve_locks"] == 3


def test_retired_improve_locks_dir_is_removed_as_legacy(pc, suite):
    if not suite.has_single_submit_improve:
        pytest.skip("suite still uses improve-locks/")
    legacy = pc._PLUGIN_DIR / "improve-locks"
    _write(legacy / "leftover.lock", {"owner": "run_session_improve", "pid": 1}, 60)
    counts = pc.sweep_stale_state()
    assert not legacy.exists()
    assert counts["legacy_dirs"] >= 1
    assert "improve_locks" not in counts
    assert not hasattr(pc, "_sweep_improve_locks")


# ── per-session improve state (cooldown) ───────────────────────────────────


def test_stale_improve_state_is_removed_and_fresh_kept(pc):
    now = time.time()
    fresh = _write(
        pc._IMPROVE_STATE_DIR / "fresh.json",
        {"session_id": "a", "last_improved_at": now - 60, "turn_count_at_improve": 3},
        60,
    )
    stale = _write(
        pc._IMPROVE_STATE_DIR / "stale.json",
        {"session_id": "b", "last_improved_at": now - 9 * DAY, "turn_count_at_improve": 3},
        9 * DAY,
    )
    counts = pc.sweep_stale_state()
    assert fresh.exists() and not stale.exists()
    assert counts["improve_state"] == 1


def test_no_improve_unsupported_marker_exists_any_more(pc):
    # The 24h "server lacks improve" marker used to switch every sync to the
    # legacy full-document bridge. Both the marker and the bridge are gone.
    assert not hasattr(pc, "_IMPROVE_UNSUPPORTED_MARKER")
    assert not hasattr(pc, "_sweep_expired_improve_marker")
    assert "expired_markers" not in pc.sweep_stale_state()


# ── legacy dirs and oversized logs ─────────────────────────────────────────


def test_legacy_statusline_dir_is_removed(pc):
    legacy = pc._PLUGIN_DIR / "statusline"
    legacy.mkdir(parents=True)
    (legacy / "cognee-statusline.py").write_text("print()", encoding="utf-8")
    assert pc.sweep_stale_state()["legacy_dirs"] == 1
    assert not legacy.exists()


def test_legacy_per_plugin_breaker_file_is_removed(pc):
    """cognee-search.sh used to keep its own recall-breaker.json here."""
    stray = pc._PLUGIN_DIR / "recall-breaker.json"
    stray.parent.mkdir(parents=True, exist_ok=True)
    stray.write_text("{}", encoding="utf-8")
    assert pc.sweep_stale_state()["legacy_files"] == 1
    assert not stray.exists()


def test_oversized_logs_are_rotated_even_when_no_writer_touches_them(pc, monkeypatch):
    """A bootstrap.log from before the cap, or one only a child writes, still
    gets bounded at the next SessionStart."""
    monkeypatch.setenv("COGNEE_PLUGIN_LOG_MAX_BYTES", "100")
    big = pc._PLUGIN_DIR / "bootstrap.log"
    big.parent.mkdir(parents=True, exist_ok=True)
    big.write_bytes(b"x" * 500)
    small = pc._PLUGIN_DIR / "watcher.log"
    small.write_bytes(b"x" * 10)
    counts = pc.sweep_stale_state()
    assert counts["logs_rotated"] == 1
    assert not big.exists() and (pc._PLUGIN_DIR / "bootstrap.log.1").exists()
    assert small.exists()


def test_sweep_never_touches_other_plugins_state(pc, suite, temp_home):
    """Shared root: another plugin's subdir is not this sweep's to clean."""
    from utils.suites import plugin_root

    other = plugin_root(temp_home) / ("codex" if suite.name == "claude-code" else "claude-code")
    victim = _write(
        other / "sessions" / "x.json", {"session_id": "s", "host_pid": _dead_pid()}, 40 * DAY
    )
    pc.sweep_stale_state()
    assert victim.exists()


# ── it is wired into SessionStart ──────────────────────────────────────────


def test_session_start_runs_the_sweep(suite):
    source = (suite.scripts_dir / "session-start.py").read_text(encoding="utf-8")
    assert "sweep_stale_state()" in source


def test_an_unremovable_session_dir_does_not_stop_log_rotation(pc, monkeypatch, suite):
    if suite.name != "claude-code":
        pytest.skip("Claude cloud session directories")
    import shutil

    monkeypatch.setenv("COGNEE_PLUGIN_LOG_MAX_BYTES", "100")
    _write(pc._PLUGIN_DIR / "sessions" / "old-host" / "stats.json", {}, 30 * DAY)
    big = pc._PLUGIN_DIR / "cloud-worker.log"
    big.write_bytes(b"x" * 500)

    def denied(path, *a, **kw):
        raise PermissionError("not allowed")

    monkeypatch.setattr(shutil, "rmtree", denied)
    counts = pc.sweep_stale_state()
    assert any("sessions/old-host" in error for error in counts["errors"])
    assert counts["logs_rotated"] == 1 and not big.exists()


def test_idle_session_folders_are_swept(pc, suite):
    """Per-session folders (memory tags, credit state, the final-sync stored count;
    on Claude Code also the injection ledger) go after a week idle (SDK-1071)."""
    if suite.name == "antigravity":
        pytest.skip("no per-session folders")
    sessions = pc._PLUGIN_DIR / "sessions"
    _write(sessions / "idle-host" / "stored.log", {}, 8 * DAY)
    _write(sessions / "busy-host" / "stored.log", {}, 8 * DAY)
    _write(sessions / "busy-host" / "credit.json", {}, 60)
    counts = pc.sweep_stale_state()
    assert not (sessions / "idle-host").exists()
    assert (sessions / "busy-host" / "stored.log").is_file()  # one fresh file keeps it
    assert counts.get("sessions") == 1
