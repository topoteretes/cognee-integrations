"""CLO-1938: real HTTP refusal stops later hooks; only an explicit marker latches."""

import asyncio
import json
import subprocess
import sys
import urllib.error
import urllib.request

import pytest


@pytest.fixture
def guard(suite, isolated_modules):
    if suite.name not in {"claude-code", "codex", "cursor"}:
        pytest.skip("Scoped rejected-key client family")
    return isolated_modules(suite, "_api_key_guard")


def request(url, key="rejected-key"):
    return urllib.request.Request(url, headers={"X-Api-Key": key})


def test_rejection_latches_across_paths_and_notice_only_once(guard, httpserver):
    httpserver.expect_request("/first").respond_with_data(
        "Unauthorized", status=401, headers={"WWW-Authenticate": guard.MARKER}
    )
    url = httpserver.url_for("/first")
    with pytest.raises(urllib.error.HTTPError):
        guard.urlopen(request(url), timeout=1)
    for path in ("/first", "/recall", "/remember/entry"):
        with pytest.raises(urllib.error.HTTPError):
            guard.urlopen(request(httpserver.url_for(path)), timeout=1)
    assert len(httpserver.log) == 1
    assert guard.take_notice(url, "rejected-key") == guard.MESSAGE
    assert guard.take_notice(url, "rejected-key") == ""
    state = guard._path(url, "rejected-key").read_text()
    assert "rejected-key" not in state
    verdict = json.loads(state)
    assert verdict["rejected"] is True and verdict["notified"] == [""]
    assert isinstance(verdict["rejected_at"], float)


def test_the_block_lasts_twenty_four_hours(guard, httpserver, monkeypatch):
    """The marker means "refused now": after a day the key is tried once more, and
    a second refusal blocks it for another day without a second notice."""
    httpserver.expect_request("/api").respond_with_data(
        "Unauthorized", status=401, headers={"WWW-Authenticate": guard.MARKER}
    )
    url = httpserver.url_for("/api")
    clock = {"now": 1_000_000.0}
    monkeypatch.setattr(guard.time, "time", lambda: clock["now"])
    with pytest.raises(urllib.error.HTTPError):
        guard.urlopen(request(url), timeout=1)
    assert guard.take_notice(url, "rejected-key") == guard.MESSAGE
    clock["now"] += guard.BLOCK_SECONDS - 60
    assert guard.is_rejected(url, "rejected-key")
    clock["now"] += 120
    assert not guard.is_rejected(url, "rejected-key")
    with pytest.raises(urllib.error.HTTPError):
        guard.urlopen(request(url), timeout=1)  # one more try, refused again
    assert len(httpserver.log) == 2
    assert guard.is_rejected(url, "rejected-key")
    assert guard.take_notice(url, "rejected-key") == ""


def test_a_key_accepted_after_the_block_is_used_again(guard, httpserver, monkeypatch):
    url = httpserver.url_for("/api")
    clock = {"now": 1_000_000.0}
    monkeypatch.setattr(guard.time, "time", lambda: clock["now"])
    guard._record(url, "rejected-key")
    clock["now"] += guard.BLOCK_SECONDS + 1
    httpserver.expect_request("/api").respond_with_json({"ok": True})
    with guard.urlopen(request(url), timeout=1) as response:
        assert response.status == 200
    assert not guard.any_rejected()


def test_ended_verdicts_are_pruned_after_a_week(guard, monkeypatch):
    url = "https://tenant.example"
    clock = {"now": 1_000_000.0}
    monkeypatch.setattr(guard.time, "time", lambda: clock["now"])
    guard._record(url, "rejected-key")
    path = guard._path(url, "rejected-key")
    assert guard.prune_expired(clock["now"] + guard.BLOCK_SECONDS + 86400) == 0
    assert path.exists()
    assert guard.prune_expired(clock["now"] + guard.BLOCK_SECONDS + 8 * 86400) == 1
    assert not path.exists()


def test_each_host_shows_the_notice_once(guard):
    """The verdict is shared by the hosts on a machine; the notice is not."""
    url = "https://tenant.example"
    guard._record(url, "rejected-key")
    assert guard.take_notice(url, "rejected-key", "claude-code") == guard.MESSAGE
    assert guard.take_notice(url, "rejected-key", "claude-code") == ""
    assert guard.take_notice(url, "rejected-key", "codex") == guard.MESSAGE
    guard._record(url, "rejected-key")  # a later refusal keeps who was told
    assert guard.take_notice(url, "rejected-key", "codex") == ""


@pytest.mark.parametrize("damage", ["", "{", "[]"])
def test_a_damaged_verdict_reads_as_no_verdict(guard, httpserver, damage):
    httpserver.expect_request("/api").respond_with_json({"ok": True})
    url = httpserver.url_for("/api")
    path = guard._path(url, "rejected-key")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(damage)
    assert not guard.is_rejected(url, "rejected-key")
    assert guard.take_notice(url, "rejected-key") == ""
    with guard.urlopen(request(url), timeout=1) as response:
        assert response.status == 200
    guard._record(url, "rejected-key")  # a refusal repairs the file
    assert guard.is_rejected(url, "rejected-key")


def test_a_verdict_that_cannot_be_saved_leaves_the_401_to_the_caller(
    guard, httpserver, monkeypatch
):
    import contextlib

    @contextlib.contextmanager
    def busy(*args, **kwargs):
        yield False

    monkeypatch.setattr(guard, "file_lock", busy)
    httpserver.expect_request("/first").respond_with_data(
        "Unauthorized", status=401, headers={"WWW-Authenticate": guard.MARKER}
    )
    with pytest.raises(urllib.error.HTTPError) as caught:
        guard.urlopen(request(httpserver.url_for("/first")), timeout=1)
    assert caught.value.code == 401


def test_the_notice_is_for_the_principal_key_not_the_agent_key(
    guard, suite, isolated_modules, monkeypatch
):
    pc = isolated_modules(suite, "_plugin_common")
    url = "https://tenant.example"
    monkeypatch.setenv("COGNEE_BASE_URL", url)
    monkeypatch.setenv("COGNEE_API_KEY", "agent-key")
    monkeypatch.setenv("COGNEE_PRINCIPAL_API_KEY", "principal-key")
    monkeypatch.setattr(pc, "load_cached_agent_key", lambda *a: "agent-key")
    monkeypatch.setattr(pc, "load_cached_api_key", lambda *a: "")
    # A refused agent key is replaced at session start: nothing for the user to do.
    guard._record(url, "agent-key")
    assert pc.rejected_key_notice() == ""
    # The principal key is refused while the hooks send a working agent key.
    guard._record(url, "principal-key")
    assert pc.rejected_key_notice() == guard.MESSAGE
    assert pc.rejected_key_notice() == ""


def test_liveness_without_a_usable_key_is_no_verdict(guard, suite, isolated_modules, monkeypatch):
    """Plugin identity required and not connected yet: ``_api_key`` raises."""
    pc = isolated_modules(suite, "_plugin_common")

    def not_connected():
        raise RuntimeError("Plugin identity is enabled but not connected; run SessionStart")

    monkeypatch.setattr(pc, "_api_key", not_connected)
    assert pc.authed_liveness("https://tenant.example", timeout=1) == "unknown"


@pytest.mark.parametrize(
    "url,path",
    [
        ("https://tenant-x.aws.cognee.ai", "/api/v1/datasets/"),
        ("https://cognee.ai", "/api/v1/datasets/"),
        ("http://localhost:8011", "/api/v1/datasets"),
        ("https://memory.example.com", "/api/v1/datasets"),
        ("https://notcognee.ai", "/api/v1/datasets"),
    ],
)
def test_the_dataset_collection_is_spelled_as_the_server_routes_it(
    guard, suite, isolated_modules, url, path
):
    pc = isolated_modules(suite, "_plugin_common")
    assert pc.datasets_path(url) == path


@pytest.mark.parametrize(
    "status,header",
    [
        (401, ""),
        (403, 'ApiKey error="api_key_rejected"'),
        (401, 'Bearer error="api_key_rejected"'),
        (401, 'ApiKey error="api_key_rejected_other"'),
    ],
)
def test_other_auth_errors_do_not_latch(guard, httpserver, status, header):
    httpserver.expect_request("/first").respond_with_data(
        "api_key_rejected", status=status, headers={"WWW-Authenticate": header}
    )
    url = httpserver.url_for("/first")
    for _ in range(2):
        with pytest.raises(urllib.error.HTTPError):
            guard.urlopen(request(url), timeout=1)
    assert len(httpserver.log) == 2
    assert not guard.is_rejected(url, "rejected-key")
    assert guard.take_notice(url, "rejected-key") == ""


def test_new_key_and_other_origin_are_not_blocked(guard, httpserver):
    url = httpserver.url_for("/api")
    guard._record(url, "rejected-key")
    httpserver.expect_request("/api").respond_with_json({"ok": True})
    with guard.urlopen(request(url, "replacement"), timeout=1) as response:
        assert response.status == 200
    assert not guard.is_rejected("https://other.example/api", "rejected-key")
    assert guard.is_rejected(url, "rejected-key")


def test_rejection_and_once_only_notice_survive_process_restart(guard, suite):
    url = "https://tenant.example"
    guard._record(url, "rejected-key")
    assert guard.take_notice(url, "rejected-key")
    code = (
        "import sys; sys.path.insert(0, sys.argv[1]); import _api_key_guard as g; "
        "assert g.is_rejected(sys.argv[2], 'rejected-key'); "
        "assert g.take_notice(sys.argv[2], 'rejected-key') == ''"
    )
    subprocess.run([sys.executable, "-c", code, str(suite.scripts_dir), url], check=True, timeout=5)


def test_common_read_write_and_liveness_share_guard(
    guard, suite, isolated_modules, httpserver, monkeypatch
):
    pc = isolated_modules(suite, "_plugin_common")
    monkeypatch.setenv("COGNEE_API_KEY", "rejected-key")
    monkeypatch.setenv("COGNEE_BASE_URL", httpserver.url_for(""))
    httpserver.expect_request(_probe_path(suite)).respond_with_data(
        "Unauthorized", status=401, headers={"WWW-Authenticate": guard.MARKER}
    )
    assert pc.authed_liveness(timeout=1) == "auth_failed"
    for path in ("/api/v1/recall", "/api/v1/remember/entry"):
        with pytest.raises(urllib.error.HTTPError):
            pc._json_http_request(path, {"entry": "queued"}, timeout=1)
    assert pc.authed_liveness(timeout=1) == "auth_failed"
    assert len(httpserver.log) == 1
    assert pc.with_base_url_notice(None, "UserPromptSubmit")["systemMessage"] == guard.MESSAGE
    assert pc.with_base_url_notice(None, "UserPromptSubmit") is None


def test_cloud_password_login_makes_no_request(guard, suite, hook_module, monkeypatch):
    start = hook_module(suite, "session-start.py")
    monkeypatch.setattr(start, "_cloud_http_request", lambda *a, **k: pytest.fail("password login"))
    with pytest.raises(RuntimeError, match="requires COGNEE_API_KEY"):
        asyncio.run(
            start._login_default_user_for_owner_api_key("https://tenant-x.aws.cognee.ai", {})
        )


def _probe_path(suite) -> str:
    """The test server is not a Cognee Cloud host, so every host asks for the bare
    spelling, the one an open-source server answers without a redirect."""
    return "/api/v1/datasets"


def test_liveness_is_one_request_on_its_own_path(guard, suite, isolated_modules, httpserver):
    pc = isolated_modules(suite, "_plugin_common")
    httpserver.expect_request(_probe_path(suite)).respond_with_json([])
    assert pc.authed_liveness(httpserver.url_for(""), "valid-key", timeout=1) == "ready"
    assert len(httpserver.log) == 1


def test_ready_hint_cannot_bypass_rejected_key(guard, suite, isolated_modules, monkeypatch):
    pc = isolated_modules(suite, "_plugin_common")
    url = "https://tenant.example"
    monkeypatch.setenv("COGNEE_BASE_URL", url)
    monkeypatch.setenv("COGNEE_API_KEY", "rejected-key")
    monkeypatch.setattr(pc, "server_ready_hint", lambda *a: True)
    # Claude Code's Cloud mode answers from the session's connection record.
    monkeypatch.setattr(pc, "connection_ready", lambda *a, **k: True, raising=False)
    guard._record(url, "rejected-key")
    assert pc.server_usable(url) is False
    monkeypatch.setenv("COGNEE_API_KEY", "replacement")
    assert pc.server_usable(url) is True


def test_warmup_queue_survives_refusal_and_replays_after_key_change(
    guard, suite, isolated_modules, httpserver, monkeypatch
):
    pc = isolated_modules(suite, "_plugin_common")
    monkeypatch.setenv("COGNEE_BASE_URL", httpserver.url_for(""))
    monkeypatch.setenv("COGNEE_API_KEY", "rejected-key")
    path = "/api/v1/remember/entry"
    httpserver.expect_request(path, headers={"X-Api-Key": "rejected-key"}).respond_with_data(
        "Unauthorized", status=401, headers={"WWW-Authenticate": guard.MARKER}
    )
    entries = [{"type": "qa", "question": "q", "answer": str(i)} for i in range(3)]
    for entry in entries:
        pc.append_warmup_entry("agent_sessions", "sid-1", entry)
    assert pc.drain_warmup_entries("agent_sessions", "sid-1") == (0, 3)
    before = pc._bridge_file("sid-1").read_bytes()
    for _ in range(3):
        assert pc.drain_warmup_entries("agent_sessions", "sid-1") == (0, 3)
    assert pc._bridge_file("sid-1").read_bytes() == before
    assert len(httpserver.log) == 1
    monkeypatch.setenv("COGNEE_API_KEY", "replacement")
    httpserver.expect_request(path, headers={"X-Api-Key": "replacement"}).respond_with_json(
        {"entry_id": "saved"}
    )
    assert pc.drain_warmup_entries("agent_sessions", "sid-1") == (3, 0)
    assert [req.json["entry"] for req, _ in httpserver.log[1:]] == entries


def test_cloud_spool_survives_refusal_and_agent_key_rotation(
    guard, suite, isolated_modules, httpserver, monkeypatch
):
    if suite.name != "claude-code":
        pytest.skip("Cloud worker")
    worker = isolated_modules(suite, "_cloud_worker")
    import _plugin_common as pc

    monkeypatch.setenv("COGNEE_SESSION_KEY", "host-a")
    monkeypatch.setenv("COGNEE_BASE_URL", httpserver.url_for(""))
    monkeypatch.setenv("COGNEE_API_KEY", "rejected-key")
    monkeypatch.setattr(
        worker, "target", lambda: {"base_url": httpserver.url_for(""), "principal": "same-owner"}
    )
    monkeypatch.setattr(worker, "ensure_worker", lambda: None)
    monkeypatch.setattr(worker, "_after_delivery", lambda *a: None)
    paths = [
        worker.enqueue("ds", "sid", {"type": "qa", "answer": str(i)}, "answer") for i in range(2)
    ]
    route = "/api/v1/remember/entry"
    httpserver.expect_request(route, headers={"X-Api-Key": "rejected-key"}).respond_with_data(
        "Unauthorized", status=401, headers={"WWW-Authenticate": guard.MARKER}
    )

    def send(item):
        return pc._json_http_request(route, item["entry"], timeout=1)

    later = worker.read(paths[0])["created_at"] + 20 * 86400  # past MAX_AGE, kept
    assert worker.drain(send) == 0
    assert worker.drain(send, now=later) == 0
    assert all(p.exists() for p in paths)
    assert len(httpserver.log) == 1
    monkeypatch.setenv("COGNEE_API_KEY", "replacement")
    httpserver.expect_request(route, headers={"X-Api-Key": "replacement"}).respond_with_json(
        {"entry_id": "saved"}
    )
    assert worker.drain(send, now=later) == 2
    assert [req.json["answer"] for req, _ in httpserver.log[1:]] == ["0", "1"]
    assert not any(p.exists() for p in paths)
