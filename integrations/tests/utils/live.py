"""Helpers for the live tier: real cognee server, real LLM, real graph.

The driver is the same as ``e2e/``'s — hook scripts run as subprocesses with
synthetic payloads — but the backend is a real cognee server that *the plugin
boots itself*, so the whole memory chain runs for real: identity, capture,
warmup drain, improve, cognify, recall.

Facts this module encodes (each learned the hard way in a spike; changing them
tends to make live tests pass while testing nothing):

* ``COGNEE_BASE_URL`` is what selects server mode. ``COGNEE_LOCAL_API_URL``
  alone leaves ``load_config()`` with an empty ``base_url``, so the plugin runs
  local-SDK mode, boots no server at all, and every hook still exits 0.
* The port must be a pinned ephemeral one. The default is 8011, which is very
  likely a developer's own running cognee — a live test must never attach to it
  and write test data into a real graph.
* ``improve_fired`` is NOT a completion signal: it can report ``ok: true`` with
  empty ``cognify``/``memify`` (no ``dataset_id`` came back, so nothing was
  polled) while the graph was in fact written. The only honest readiness gate is
  "poll recall until the content is retrievable".
* Never shell out through a wrapper: macOS has no GNU ``timeout``, and ``cmd &``
  inside a pipeline gets ``/dev/null`` as stdin, which silently empties hook
  payloads. ``subprocess.run(input=..., timeout=...)`` avoids both.
* With cognee >= 1.4.1 an omitted session id defaults to a dataset-derived
  session, so the **dataset** is the scoping key across sessions. A stable id is
  still threaded within one session because ``improve`` bridges the named
  session's cache, and ``session-start.py`` refuses to register without one.
"""

from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .hooklog import hook_events
from .suites import Suite, state_dir

#: The port a developer's own cognee almost certainly occupies.
FORBIDDEN_PORT = 8011


def deactivated_path() -> str:
    """PATH with this test venv removed — what a real user's shell looks like.

    ``uv run`` activates the test venv by prepending its ``bin`` to PATH and
    setting ``VIRTUAL_ENV``. Hooks inherited that, which is unlike any real
    install and breaks the plugin's own interpreter resolution (below).
    """
    venv = os.environ.get("VIRTUAL_ENV", "").strip()
    entries = os.environ.get("PATH", "").split(os.pathsep)
    if not venv:
        return os.pathsep.join(entries)
    venv_bin = str(Path(venv) / "bin")
    return os.pathsep.join(e for e in entries if e and e != venv_bin)


def host_python() -> str:
    """The interpreter the *host* would launch hooks with.

    hooks.json runs ``python3 <script>``, so live tests must too — and crucially
    the ``python3`` a *user* has, not this test venv's.

    Why it matters: on import, ``_plugin_common`` re-execs into the plugin venv so
    cognee is importable. It once skipped that on
    ``os.path.samefile(venv_python, sys.executable)`` — a trap, since a venv's
    ``bin/python`` is a symlink to its base interpreter, so the check was also
    true when hooks ran under that base directly (guaranteed in CI, where
    setup-python's 3.12 is both the ``python3`` on PATH and the base uv built
    the plugin venv from), and any local-SDK path (pre-compact's direct session
    fetch, for one) died with "No module named 'cognee'". The skip now keys on
    ``sys.prefix``, which only matches when actually launched through the venv.

    Resolving through :func:`deactivated_path` still matters: it launches hooks
    with the ``python3`` a *user* has — no test venv on PATH, no VIRTUAL_ENV —
    and exercises the re-exec for real.
    """
    return shutil.which("python3", path=deactivated_path()) or sys.executable


def free_port() -> int:
    """An ephemeral port nothing is listening on (never the default 8011)."""
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = int(sock.getsockname()[1])
    sock.close()
    if port == FORBIDDEN_PORT:  # pragma: no cover - astronomically unlikely
        raise RuntimeError("refusing to use port 8011 (a real server likely owns it)")
    return port


def seed_plugin_venv(home: Path) -> bool:
    """Symlink the host's plugin venv into ``home`` so SessionStart skips install.

    Building it means ``uv`` plus a pinned cognee download — minutes per run.
    Symlinking caches the *install* only; boot, health-gating, registration and
    every pipeline still run for real. Returns False when no host venv exists
    (the plugin will then build its own, slowly).
    """
    host_venv = Path.home() / ".cognee-plugin" / "venv"
    if not host_venv.exists():
        return False
    link = home / ".cognee-plugin" / "venv"
    link.parent.mkdir(parents=True, exist_ok=True)
    if not link.exists():
        link.symlink_to(host_venv)
    return True


def cloud_base_url() -> str:
    """The cloud tenant's base URL, or "" for the default local-server backend."""
    return os.environ.get("COGNEE_LIVE_BASE_URL", "").strip().rstrip("/")


def cloud_api_key() -> str:
    """The cloud tenant's API key. Only meaningful alongside cloud_base_url()."""
    return os.environ.get("COGNEE_LIVE_API_KEY", "").strip()


def uses_cloud_worker(suite: Suite) -> bool:
    """True when ``suite``'s server calls go through its detached cloud worker.

    That is claude-code against a tenant (SDK-1090): every hook only writes to
    disk, so a scenario that waits on hook-side sync events would wait forever.
    """
    return suite.has_cloud_worker and bool(cloud_base_url())


def cloud_worker_record(suite: Suite, home: Path, session_id: str) -> dict:
    """The launch record SessionStart hands the cloud worker ({} if none)."""
    path = state_dir(suite, home) / "sessions" / session_id / "worker.json"
    try:
        return json.loads(path.read_text(encoding="utf-8")) or {}
    except Exception:
        return {}


def cloud_worker_pids(suite: Suite, home: Path) -> list[str]:
    """Pids of this HOME's cloud worker and its improve pass, found by their locks.

    Both hold a ``flock`` on their lock file for as long as they run, so
    ``lsof`` on those files names exactly this test's processes and never a
    developer's own worker under their real HOME.
    """
    state = state_dir(suite, home)
    locks = [str(state / name) for name in ("cloud-worker.lock", "improve-pass.lock")]
    locks = [path for path in locks if os.path.exists(path)]
    if not locks:
        return []
    found = subprocess.run(["lsof", "-t", *locks], capture_output=True, text=True).stdout
    return sorted(set(found.split()))


def reap_cloud_worker(suite: Suite, home: Path) -> list[str]:
    """Kill this HOME's cloud worker and improve pass; return the pids killed.

    The worker is detached and idles for 30 minutes before exiting on its own,
    so without this every test would leave one behind. Loops briefly because
    the worker may spawn an improve pass between the lookup and the kill.
    """
    killed: list[str] = []
    for _ in range(3):
        pids = [pid for pid in cloud_worker_pids(suite, home) if pid not in killed]
        if not pids:
            break
        for pid in pids:
            subprocess.run(["kill", pid], capture_output=True)
        killed.extend(pids)
        time.sleep(0.5)
    return killed


#: Every dataset this tier creates is named ``live_<uuid12>``. Cleanup deletes
#: exactly the datasets matching this prefix and nothing else, so the tier is safe
#: to point at a tenant that also holds real data.
TEST_DATASET_PREFIX = "live_"


def _api_request(
    base_url: str, path: str, api_key: str, *, method: str = "GET", timeout: float = 60.0
):
    """One authenticated call; returns ``(status, body_text)`` or ``(None, error)``."""
    req = urllib.request.Request(
        f"{base_url.rstrip('/')}{path}",
        headers={"X-Api-Key": api_key},
        method=method,
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        return exc.code, exc.reason or ""
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        return None, str(exc)[:200]


def list_test_datasets(base_url: str, api_key: str) -> list[tuple[str, str]]:
    """``[(id, name)]`` for this principal's datasets whose name is ours.

    Filtering by name is what keeps the tier usable against a tenant holding real
    data: nothing outside the ``live_`` namespace is ever looked at, let alone
    deleted.
    """
    status, body = _api_request(base_url, "/api/v1/datasets", api_key)
    if status is None or not (200 <= status < 300):
        return []
    try:
        rows = json.loads(body) or []
    except (ValueError, TypeError):
        return []
    return [
        (str(r.get("id") or ""), str(r.get("name") or ""))
        for r in rows
        if isinstance(r, dict) and str(r.get("name") or "").startswith(TEST_DATASET_PREFIX)
    ]


def delete_test_datasets(base_url: str, api_key: str) -> tuple[int, list[str]]:
    """Delete only this tier's own datasets. Returns ``(deleted, failures)``.

    Deliberately NOT ``DELETE /api/v1/datasets`` (delete_all) nor
    ``POST /api/v1/forget {everything: true}``: both destroy every dataset the
    principal owns, which would take a tenant's real data with it. The whole point
    of the name prefix is that this stays safe on a shared tenant, so cleanup must
    never be broader than the thing it is cleaning up.

    N+1 calls (one list, one delete each) is the price of that, and N is small.
    """
    failures: list[str] = []
    deleted = 0
    for dataset_id, name in list_test_datasets(base_url, api_key):
        if not dataset_id:
            continue
        status, detail = _api_request(
            base_url, f"/api/v1/datasets/{dataset_id}", api_key, method="DELETE"
        )
        if status is not None and 200 <= status < 300:
            deleted += 1
        else:
            failures.append(f"{name} ({status}: {detail})")
    return deleted, failures


def build_live_env(
    *,
    home: Path,
    project: Path,
    base_url: str,
    dataset: str,
    llm_api_key: str,
    suite: Suite,
    api_key: str = "",
    extra: dict[str, str] | None = None,
) -> dict[str, str]:
    """The environment a live hook subprocess runs in.

    Inherited COGNEE_*/LLM_*/CLAUDE_*/CODEX_* are scrubbed so a developer's shell
    (or the parent agent's own session vars) cannot leak in and redirect the run
    at a real server.

    ``api_key`` is for the cloud backend: ``_resolve_single_principal_key`` reads
    ``COGNEE_API_KEY`` first, so supplying it skips minting. Left empty for a local
    server, where the plugin mints its own key against the server it just booted.
    """
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith(("COGNEE_", "LLM_", "CLAUDE", "CODEX"))
    }
    env.update(
        {
            "HOME": str(home),
            "USERPROFILE": str(home),
            suite.cwd_env: str(project),
            # Selects server mode AND the port the plugin boots on.
            "COGNEE_BASE_URL": base_url,
            "COGNEE_LOCAL_API_URL": base_url,
            "COGNEE_PLUGIN_DATASET": dataset,
            "LLM_API_KEY": llm_api_key,
            "LLM_INSTRUCTOR_MODE": "json_schema_mode",
            # Boot synchronously: a lazy bootstrap lets the first prompt race the
            # server and silently skip recall.
            "COGNEE_LAZY_BOOTSTRAP": "0",
            "COGNEE_UPDATE_CHECK": "off",
            "COGNEE_IDLE_DISABLED": "1",
            "COGNEE_SYNC_START_DELAY": "0.5",
            "TELEMETRY_DISABLED": "1",
            # Test-only patience for recall. In production the per-prompt hook's
            # COGNEE_RECALL_BUDGET is deliberately tight (12s, the deadline every
            # concurrent scope gets; COGNEE_RECALL_TIMEOUT bounds only the
            # explicit search path) so memory can never stall an
            # interactive prompt — and on a *cold* server the first graph query
            # exceeds that and is correctly dropped as "slow". These tests ask
            # "does memory cross sessions", not "is cold-start recall fast", so
            # they wait. Cold-start latency deserves its own scenario rather
            # than silently failing this one.
            "COGNEE_RECALL_TIMEOUT": "30",
            "COGNEE_RECALL_BUDGET": "60",
            # Hand the hooks a de-activated environment. Under `uv run` this
            # process has the test venv on PATH and VIRTUAL_ENV set, which no real
            # install has — and the plugin resolves `python3` itself when it
            # spawns watchers and boots its server, so leaving it in would point
            # those at an interpreter with no cognee.
            "PATH": deactivated_path(),
        }
    )
    env.pop("VIRTUAL_ENV", None)
    if uses_cloud_worker(suite):
        # COGNEE_IDLE_DISABLED also stops ensure_worker() from spawning the cloud
        # worker, and on a tenant nothing else reaches the server: the hooks
        # would spool every capture and none would ever be sent. Teardown reaps
        # the worker (reap_cloud_worker).
        env.pop("COGNEE_IDLE_DISABLED", None)
    if api_key:
        env["COGNEE_API_KEY"] = api_key
    if extra:
        env.update(extra)
    return env


def server_health(base_url: str, timeout: float = 3.0) -> int | None:
    """The /health status code, or None when nothing is listening."""
    try:
        with urllib.request.urlopen(f"{base_url}/health", timeout=timeout) as resp:
            return int(resp.status)
    except urllib.error.HTTPError as exc:
        return int(exc.code)
    except Exception:
        return None


def reap_port(port: int) -> list[str]:
    """Kill anything still listening on ``port``; return the pids killed."""
    found = subprocess.run(
        ["lsof", "-ti", f"tcp:{port}"], capture_output=True, text=True
    ).stdout.split()
    for pid in found:
        subprocess.run(["kill", pid], capture_output=True)
    return found


def kill_server(base_url: str, port: int, *, deadline: float = 30.0) -> list[str]:
    """Kill the server and wait until it really stops answering.

    SIGTERM is not instant: uvicorn finishes in-flight work first, so a health
    probe right after ``kill`` still returns 200. A test that asserts "the server
    is down" without waiting is asserting a race.
    """
    killed = reap_port(port)
    end = time.monotonic() + deadline
    while time.monotonic() < end:
        if server_health(base_url, timeout=1.0) is None:
            return killed
        time.sleep(0.5)
    raise AssertionError(f"server on {base_url} still answering {deadline}s after kill {killed}")


def read_last_recall(suite: Suite, home: Path) -> dict:
    """The per-scope hit counts the last recall recorded (what the bar shows).

    Structural evidence that a scope actually returned something, independent of
    how a semantic search happened to phrase its answer.
    """
    path = state_dir(suite, home) / "last_recall.json"
    if not path.exists():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8")) or {}
    except Exception:
        return {}


def bridge_state(suite: Suite, home: Path) -> dict:
    """Every session's bridge file merged into one dict.

    ``pending_entries`` under a key is the warmup spillway holding entries the
    server has not accepted yet — the observable proof that a write survived an
    outage instead of being dropped.
    """
    merged: dict[str, Any] = {}
    bridge_dir = state_dir(suite, home) / "bridge"
    if not bridge_dir.exists():
        return merged
    for path in bridge_dir.glob("*.json"):
        try:
            merged.update(json.loads(path.read_text(encoding="utf-8")) or {})
        except Exception:
            continue
    return merged


def pending_entries(suite: Suite, home: Path) -> list:
    """Warmup-buffered entries across all sessions, undelivered so far."""
    buffered: list = []
    for key, value in bridge_state(suite, home).items():
        if key == "_state" or not isinstance(value, dict):
            continue
        buffered.extend(value.get("pending_entries") or [])
    return buffered


def wait_for_event(
    suite: Suite, home: Path, name: str, *, deadline: float, interval: float = 2.0
) -> dict | None:
    """Poll hook.log until ``name`` appears; return its detail, or None on timeout.

    Careful with repeated actions: this returns immediately if an *earlier* round
    already logged ``name``. To wait for a new occurrence, use
    :func:`wait_for_event_count` with the expected total.
    """
    end = time.monotonic() + deadline
    while time.monotonic() < end:
        for event, detail in hook_events(suite, home):
            if event == name:
                return detail
        time.sleep(interval)
    return None


def wait_for_event_count(
    suite: Suite, home: Path, name: str, count: int, *, deadline: float, interval: float = 2.0
) -> int:
    """Poll until ``name`` has been logged ``count`` times; return the count seen.

    The honest way to wait on a repeated step. Waiting on mere *presence* of an
    event silently succeeds on the previous round's entry — which is how a test
    ends up asserting state from before the action it just performed.
    """
    end = time.monotonic() + deadline
    seen = 0
    while time.monotonic() < end:
        seen = sum(1 for event, _ in hook_events(suite, home) if event == name)
        if seen >= count:
            return seen
        time.sleep(interval)
    return seen


@dataclass
class HookRun:
    """One hook subprocess invocation."""

    script: str
    args: tuple[str, ...]
    returncode: int | str
    stdout: str
    stderr: str
    seconds: float

    @property
    def ok(self) -> bool:
        return self.returncode == 0

    def json_output(self) -> dict:
        """The hook's stdout parsed as the host would parse it ({} when empty)."""
        text = self.stdout.strip()
        if not text:
            return {}
        return json.loads(text)

    def additional_context(self) -> str:
        """The context this hook would have injected into the agent's prompt."""
        payload = self.json_output()
        hook_specific = payload.get("hookSpecificOutput") or {}
        return str(hook_specific.get("additionalContext") or "")


@dataclass
class LiveSession:
    """Drives one simulated agent session through the real hook scripts.

    A "fresh session" is simply another LiveSession on the same dataset — with
    cognee >= 1.4.1 the dataset is the scoping key, so nothing needs correlating
    between them.
    """

    suite: Suite
    home: Path
    project: Path
    env: dict[str, str]
    session_id: str
    runs: list[HookRun] = field(default_factory=list)

    # -- plumbing ----------------------------------------------------------
    def run(self, script: str, payload: dict, *args: str, timeout: float = 900.0) -> HookRun:
        started = time.monotonic()
        try:
            proc = subprocess.run(
                [host_python(), str(self.suite.scripts_dir / script), *args],
                input=json.dumps(payload),
                env=self.env,
                cwd=str(self.project),
                capture_output=True,
                text=True,
                timeout=timeout,
            )
            rc: int | str = proc.returncode
            out, err = proc.stdout, proc.stderr
        except subprocess.TimeoutExpired:
            rc, out, err = "TIMEOUT", "", ""
        run = HookRun(script, args, rc, out, err, time.monotonic() - started)
        self.runs.append(run)
        return run

    def run_shell(self, script: str, *args: str, timeout: float = 300.0) -> HookRun:
        """Run one of the suite's shell entrypoints (cognee-search.sh, …).

        These are what a user invokes directly, so they get exercised the same
        way — same env, same HOME, no stdin.
        """
        started = time.monotonic()
        try:
            proc = subprocess.run(
                ["bash", str(self.suite.scripts_dir / script), *args],
                env=self.env,
                cwd=str(self.project),
                capture_output=True,
                text=True,
                timeout=timeout,
            )
            rc: int | str = proc.returncode
            out, err = proc.stdout, proc.stderr
        except subprocess.TimeoutExpired:
            rc, out, err = "TIMEOUT", "", ""
        run = HookRun(script, args, rc, out, err, time.monotonic() - started)
        self.runs.append(run)
        return run

    def _payload(self, **fields: Any) -> dict:
        base = {"session_id": self.session_id, "cwd": str(self.project)}
        base.update(fields)
        return base

    # -- the session lifecycle --------------------------------------------
    def start(self, source: str = "startup") -> HookRun:
        """SessionStart — the plugin boots/joins its server and registers."""
        return self.run(
            "session-start.py",
            self._payload(hook_event_name="SessionStart", source=source),
        )

    def prompt(self, text: str, *, turn_id: str = "t1") -> HookRun:
        """UserPromptSubmit — capture the user's prompt for this turn."""
        return self.run(
            "store-user-prompt.py",
            self._payload(hook_event_name="UserPromptSubmit", prompt=text, turn_id=turn_id),
            timeout=300,
        )

    def recall(self, text: str, *, turn_id: str = "t1") -> HookRun:
        """UserPromptSubmit's sibling — what memory would be injected for ``text``.

        The returned run's ``additional_context()`` is the plugin's actual
        contract with the agent: the memory it hands the model.
        """
        return self.run(
            "session-context-lookup.py",
            self._payload(hook_event_name="UserPromptSubmit", prompt=text, turn_id=turn_id),
            timeout=300,
        )

    def answer(self, text: str, *, turn_id: str = "t1") -> HookRun:
        """Stop — capture the assistant's answer for this turn.

        Returns once the answer is on the server: directly, or, through the
        cloud worker, once the worker has delivered the spooled entry.
        """
        delivered_before = self._deliveries("answer")
        run = self.run(
            "store-to-session.py",
            self._payload(
                hook_event_name="Stop",
                assistant_message=text,
                last_assistant_message=text,
                turn_id=turn_id,
            ),
            "--stop",
            timeout=300,
        )
        self._await_cloud_delivery("answer", delivered_before)
        return run

    def tool(self, name: str, tool_input: Any, output: Any, *, turn_id: str = "t1") -> HookRun:
        """PostToolUse — capture one tool trace (delivered, like ``answer``)."""
        delivered_before = self._deliveries("trace")
        run = self.run(
            "store-to-session.py",
            self._payload(
                hook_event_name="PostToolUse",
                tool_name=name,
                tool_input=tool_input,
                tool_response=output,
                tool_output=output,
                turn_id=turn_id,
            ),
            timeout=300,
        )
        self._await_cloud_delivery("trace", delivered_before)
        return run

    def _deliveries(self, kind: str) -> int:
        """How many ``kind`` captures the cloud worker has delivered for this session."""
        if not uses_cloud_worker(self.suite):
            return 0
        return sum(
            1
            for event, detail in hook_events(self.suite, self.home)
            if event == "cloud_capture_delivered"
            and detail.get("session") == self.plugin_session_id
            and detail.get("kind") == kind
        )

    def _await_cloud_delivery(self, kind: str, before: int, *, deadline: float = 120.0) -> None:
        """Through the cloud worker a capture hook only spools; wait for the delivery.

        Keeps ``answer()``/``tool()`` meaning "the server has it" on every suite:
        the direct path returns after its own POST, and a test that recalls
        right after a turn (or reads the per-turn save counters that the
        delivery bumps) must not race the worker's next pass. A timeout is not
        an error here — the test's own assertion names what is missing.
        """
        if not uses_cloud_worker(self.suite):
            return
        end = time.monotonic() + deadline
        while time.monotonic() < end:
            if self._deliveries(kind) > before:
                return
            time.sleep(1.0)

    def end(self, reason: str = "exit") -> HookRun:
        """SessionEnd — hands the graph write to a detached worker and returns.

        The hook exiting says nothing about the write; wait on
        ``sync_bridge_done`` (and ultimately on recall) instead.
        """
        return self.run(
            "sync-session-to-graph.py",
            self._payload(hook_event_name="SessionEnd", reason=reason),
            "--session-end",
        )

    # -- observability -----------------------------------------------------
    @property
    def plugin_session_id(self) -> str:
        """The session id the plugin uses server-side (``<prefix>_<host id>``)."""
        return f"{self.suite.session_prefix}_{self.session_id}"

    def improves_landed(self) -> list[dict]:
        """This session's successful cloud-worker improves, oldest first."""
        return [
            detail
            for event, detail in hook_events(self.suite, self.home)
            if event == "improve_fired"
            and detail.get("ok")
            and detail.get("session") == self.plugin_session_id
        ]

    def wait_for_sync(self, *, deadline: float = 600.0) -> dict | None:
        """Wait for the detached worker to report the session was bridged.

        Through the cloud worker that report is a successful ``improve_fired``
        for this session; elsewhere it is the sync worker's ``sync_bridge_done``.
        Either way it says the request went through, not that the graph is
        readable yet: follow it with ``GraphClient.wait_until_recalled``.
        """
        if not uses_cloud_worker(self.suite):
            return wait_for_event(self.suite, self.home, "sync_bridge_done", deadline=deadline)
        end = time.monotonic() + deadline
        while time.monotonic() < end:
            landed = self.improves_landed()
            if landed:
                # Same shape as ``sync_bridge_done`` so a test can assert on
                # ``wrote`` whichever worker bridged the session. The cloud
                # worker's ``improve_fired`` carries ``ok`` instead, and
                # ``improves_landed`` already keeps only ``ok: true``.
                return {**landed[0], "wrote": True, "via": "cloud_worker"}
            time.sleep(2.0)
        return None


@dataclass
class GraphClient:
    """Queries the real graph the way cognee-search does, independent of hooks.

    Deliberately suite-agnostic: the principal key is minted once per HOME at the
    shared ``~/.cognee-plugin`` root, and the graph itself is scoped by dataset
    rather than by plugin. That is what makes the shared-brain claim testable —
    one client can verify what either integration wrote.
    """

    base_url: str
    dataset: str
    home: Path

    @property
    def api_key(self) -> str:
        """The principal key for this backend.

        Cloud first: the tenant key comes in through ``COGNEE_LIVE_API_KEY`` and is
        handed to the hooks as ``COGNEE_API_KEY``, which ``_resolve_single_principal_key``
        honours *before* the cache — so on cloud the plugin never mints a key and
        ``api_key.json`` is never written. Reading only the cache here left every
        cloud recall keyless: the tenant answered 401 for the whole ``deadline``,
        each graph assertion burned its full 15 minutes, and the job hit its
        timeout with two tests reported. Locally the plugin mints against the
        server it booted and caches the result, so the cache is the source there.
        """
        env_key = cloud_api_key()
        if env_key:
            return env_key
        cache = self.home / ".cognee-plugin" / "api_key.json"
        if not cache.exists():
            return ""
        try:
            return str((json.loads(cache.read_text(encoding="utf-8")) or {}).get("api_key") or "")
        except Exception:
            return ""

    def dataset_id(self) -> str:
        """The UUID of this run's dataset: the copy the principal owns.

        A UUID reaches a dataset for every key that can read it. A name resolves
        only among the datasets the caller owns, and under shared memory the
        plugin's key reads this dataset without owning it.
        """
        status, body = _api_request(self.base_url, "/api/v1/datasets", self.api_key)
        assert status == 200, f"/api/v1/datasets answered {status}: {body[:300]}"
        rows = [d for d in json.loads(body) if d.get("name") == self.dataset]
        assert rows, f"no dataset named {self.dataset!r} on {self.base_url}"
        if len(rows) > 1:
            # Same-named copies owned by an agent can be readable too.
            status, me = _api_request(self.base_url, "/api/v1/users/me", self.api_key)
            assert status == 200, f"/api/v1/users/me answered {status}: {me[:300]}"
            principal_id = str(json.loads(me).get("id"))
            owned = [d for d in rows if str(d.get("owner_id") or d.get("ownerId")) == principal_id]
            assert owned, f"the principal owns no dataset named {self.dataset!r}"
            rows = owned
        return str(rows[0]["id"])

    def recall(self, query: str, *, top_k: int = 5, timeout: float = 180.0) -> str:
        """POST /api/v1/recall scoped to this run's dataset; returns raw text."""
        body = json.dumps(
            {
                "query": query,
                "top_k": top_k,
                "only_context": True,
                "scope": "auto",
                "datasets": [self.dataset],
            }
        ).encode()
        req = urllib.request.Request(
            f"{self.base_url}/api/v1/recall",
            data=body,
            headers={"Content-Type": "application/json", "X-Api-Key": self.api_key},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.read().decode("utf-8", "replace")

    def wait_until_recalled(
        self,
        query: str,
        *terms: str,
        deadline: float = 600.0,
        interval: float = 10.0,
    ) -> str:
        """Poll recall until every term is present. Returns the matching body.

        This is the readiness gate for a graph write. ``improve_fired`` cannot
        serve that role: it reports ok with empty cognify/memify status when the
        improve response carried no dataset_id, even though the graph was built.
        """
        end = time.monotonic() + deadline
        last = ""
        while time.monotonic() < end:
            try:
                last = self.recall(query)
            except urllib.error.HTTPError as exc:
                # 401/403 will not turn into a 200 by waiting: the key is wrong or
                # missing. Retrying it for the full deadline is how a keyless client
                # once spent 15 minutes per assertion and timed the whole job out.
                # Anything else (404 before the dataset exists, 5xx while cognify
                # is still running) is legitimately transient, so keep polling.
                if exc.code in (401, 403):
                    raise AssertionError(
                        f"recall on {self.base_url} rejected the key (HTTP {exc.code}) "
                        f"— api_key {'is empty' if not self.api_key else 'was supplied'}; "
                        f"the graph cannot be verified with this credential"
                    ) from exc
                last = f"<recall error: HTTP {exc.code}: {exc.reason}>"
            except Exception as exc:  # server may be booting or briefly down
                last = f"<recall error: {type(exc).__name__}: {exc}>"
            lowered = last.lower()
            if all(term.lower() in lowered for term in terms):
                return last
            time.sleep(interval)
        missing = [t for t in terms if t.lower() not in last.lower()]
        raise AssertionError(
            f"graph never returned {missing} for {query!r} within {deadline}s.\n"
            f"last recall body: {last[:2000]}"
        )
