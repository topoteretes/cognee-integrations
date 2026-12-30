"""Lightweight mock Cognee HTTP server built on pytest-httpserver.

Wraps a running ``HTTPServer`` and registers every endpoint the claude-code /
codex hooks call, backed by the stateful ``IdentityFake`` for the identity flow.
Stateless endpoints (health, remember, recall, improve, ...) return sensible,
per-test-overridable responses.

Request shapes are matched leniently — assertions check only the fields a test
cares about (``assert_called``), never a deep-equal of the whole body.
"""

from __future__ import annotations

import json
import re
from typing import Any

from werkzeug import Request, Response

from .identity_fake import IdentityFake

_ENTRY_SCHEMA_REF = "#/components/schemas/RememberEntryPayload"

#: Terminal cognify status the clients poll for on /api/v1/datasets/status.
STATUS_COMPLETED = "DATASET_PROCESSING_COMPLETED"
STATUS_ERRORED = "DATASET_PROCESSING_ERRORED"
STATUS_PROCESSING = "DATASET_PROCESSING_STARTED"

#: Stable ids for the default dataset/data the forget surface serves.
DEFAULT_DATASET_ID = "11111111-1111-5111-8111-111111111111"
DEFAULT_DATA_ID = "22222222-2222-5222-8222-222222222222"
# ``set_enola_answer_hashes``: as the status route says, or as a server before the field.
HASHES_OF_INDEX = "index"
NO_HASHES_FIELD = "no_field"


def _json(status: int, body: Any) -> Response:
    return Response(json.dumps(body), status=status, content_type="application/json")


def _norm_path(path: str) -> str:
    """Canonical request path: trailing slash dropped (except for the root)."""
    return path.rstrip("/") or "/"


class MockCogneeServer:
    """Registers Cognee routes on a pytest-httpserver ``HTTPServer``.

    Construct with an already-started server; call ``.url`` for the base URL to
    inject as COGNEE_BASE_URL. Use ``.identity`` to seed identity branches,
    ``.set_recall_results`` / ``.set_dataset_status`` / ``.set_improve_response``
    / ``.set_credits_overview`` / ``.set_health_status`` to configure responses,
    and ``.assert_called`` / ``.calls`` to inspect traffic.
    """

    def __init__(self, httpserver, identity: IdentityFake | None = None) -> None:
        self.server = httpserver
        self.identity = identity or IdentityFake()
        self._recall_results: list[Any] = []
        self._health_status = 200
        self._health_modes: dict | None = None
        # Cognify/memify status reported for every dataset id: a status string,
        # or a list walked one entry per poll (see set_dataset_status).
        self._dataset_status: Any = STATUS_COMPLETED
        self._status_polls = 0
        # None -> default: {"dataset_id": "ds-<dataset_name>", "status": "submitted"}.
        # {} is meaningful: the client treats it as "improve lock busy, retry".
        self._improve_response: dict | None = None
        self._credits_overview: Any = {"tenants": []}
        self._credits_fetches = 0
        # Forget surface: dataset listing, per-dataset data, raw content.
        # Named `_static_datasets`, NOT `_datasets_list`: that is the GET handler
        # below, and an instance attribute of the same name shadows the method —
        # `route(..., self._datasets_list)` then registers a list, every GET
        # /api/v1/datasets 500s with "'list' object is not callable", and the
        # merge of the forget skill with dataset switching did exactly that.
        self._static_datasets: list[dict] = [
            {"id": DEFAULT_DATASET_ID, "name": "agent_sessions", "createdAt": "2026-01-01T00:00:00"}
        ]
        self._dataset_data: list[dict] = [
            {"id": DEFAULT_DATA_ID, "name": "session_doc", "datasetId": DEFAULT_DATASET_ID}
        ]
        self._raw_content = "Session ID: test_session\n\nraw stored text"
        # None: a server from before the enola routes (404). A dict gives the answers
        # of POST /api/v1/enola/call by "<tool>:<focus>", or by "<tool>" alone.
        self._enola_answers: dict | None = None
        # The build time POST /api/v1/enola/call gives with each answer; None gives none.
        self._enola_answered_at: float | None = None
        # None: a server from before the route that says what the index holds
        # (SDK-2026a). A dict is the body of POST /api/v1/enola/refresh/status.
        self._enola_index: dict | None = None
        # ``end_enola_build_after``: the status requests left before the build ends, and
        # the hashes the index holds from then on.
        self._enola_build_ends: tuple | None = None
        # What POST /api/v1/enola/call says of the files a question names (cognee #7314).
        self._enola_answer_hashes = HASHES_OF_INDEX
        # (method, path) -> (status, body): short-circuits the normal handler.
        self._forced: dict[tuple[str, str], tuple[int, Any]] = {}
        self.calls: list[dict[str, Any]] = []
        #: Collection-route redirect mode, mirroring how real servers disagree
        #: about the trailing slash: see ``set_collection_redirect``.
        self._collection_redirect = None
        self._register_routes()

    # -- public surface ----------------------------------------------------
    @property
    def url(self) -> str:
        return self.server.url_for("").rstrip("/")

    def set_recall_results(self, results: list[Any]) -> None:
        """Configure the JSON array returned by POST /api/v1/recall."""
        self._recall_results = list(results)

    def set_health_modes(self, modes: dict | None) -> None:
        """Report ``modes`` on GET /health, as newer servers do (cognee PR #7204)."""
        self._health_modes = modes

    def set_health_status(self, status: int) -> None:
        """Configure GET /health (e.g. 503 for the not-ready / skip path)."""
        self._health_status = status

    def set_dataset_status(self, status: str | list) -> None:
        """Configure the pipeline status GET /api/v1/datasets/status reports.

        Use STATUS_COMPLETED (default) / STATUS_ERRORED / STATUS_PROCESSING.
        Anything non-terminal makes pollers run to their deadline — keep
        deadlines short in such tests.

        Pass a list to drive a sequence across successive polls (the last entry
        sticks once exhausted). An ``int`` entry answers with that HTTP status
        instead of a body, which is how a transient poll failure mid-sequence
        is simulated.
        """
        self._dataset_status = status

    def set_improve_response(self, body: dict | None) -> None:
        """Configure POST /api/v1/improve. ``{}`` simulates the busy/lock skip."""
        self._improve_response = body

    def set_datasets(self, datasets: list[dict]) -> None:
        """Configure the JSON array returned by GET /api/v1/datasets when the
        identity fake has no seeded datasets (see ``_datasets_list``)."""
        self._static_datasets = list(datasets)

    def set_dataset_data(self, data: list[dict]) -> None:
        """Configure the JSON array returned by GET /api/v1/datasets/<id>/data."""
        self._dataset_data = list(data)

    def set_raw_content(self, text: str) -> None:
        """Configure the body of GET /api/v1/datasets/<id>/data/<id>/raw."""
        self._raw_content = text

    def set_credits_overview(self, overview: dict | list) -> None:
        """Configure GET /api/v1/billing/credits/overview.

        Real shape: {"tenants": [{"tenantId", "remainingUsd", "spentUsd",
        "maxBudgetUsd"}, ...]} — tenantId must equal the connected tenant
        (identity.tenant_id) for the client to show anything.

        Pass a list to drive successive fetches (the last entry sticks), which
        is how balance movement between two refreshes is expressed. An ``int``
        entry answers with that HTTP status instead of a body.
        """
        self._credits_overview = overview

    def set_collection_redirect(self, mode: str | None) -> None:
        """Make POST /api/v1/datasets redirect between its two spellings.

        Real servers disagree about the trailing slash and answer 307 to the
        spelling they do not serve — in *opposite* directions:

          * ``"to_slashed"`` — cloud tenants: ``/datasets`` -> ``/datasets/``
          * ``"to_bare"``    — a local server: ``/datasets/`` -> ``/datasets``
          * ``None``         — accept both (the default)

        urllib refuses to replay a POST across a 307, so a client that does not
        follow the redirect itself fails against one of the two. Accepting both
        spellings unconditionally is what hid that from this suite.
        """
        assert mode in (None, "to_slashed", "to_bare"), mode
        self._collection_redirect = mode

    def force_response(self, method: str, path: str, status: int, body: Any = None) -> None:
        """Force one route to answer (status, body), bypassing its handler.

        Use for error-branch tests (e.g. recall -> 401/503). Pass ``bytes`` to
        send the body verbatim (for malformed-JSON tests); anything else is
        JSON-encoded. The request is still recorded. Clear with
        ``clear_forced``.
        """
        self._forced[(method, _norm_path(path))] = (status, body if body is not None else {})

    def clear_forced(self, method: str | None = None, path: str | None = None) -> None:
        """Drop forced responses (all of them, or one method+path pair)."""
        if method is None and path is None:
            self._forced.clear()
        else:
            self._forced.pop((method, _norm_path(path)), None)

    def assert_called(self, method: str, path: str, **json_fields: Any) -> dict[str, Any]:
        """Assert a matching request was recorded; return the call entry.

        ``json_fields`` are matched against the recorded JSON body (subset match).
        """
        for entry in self.calls:
            if entry["method"] != method or entry["path"] != path:
                continue
            if not json_fields:
                return entry
            body = entry.get("json") or {}
            if all(body.get(k) == v for k, v in json_fields.items()):
                return entry
        raise AssertionError(
            f"No recorded request matched {method} {path} {json_fields}. "
            f"Recorded: {[(c['method'], c['path']) for c in self.calls]}"
        )

    def assert_not_called(self, method: str, path: str) -> None:
        for entry in self.calls:
            if entry["method"] == method and entry["path"] == path:
                raise AssertionError(f"Unexpected request {method} {path}")

    # -- recording ---------------------------------------------------------
    def _record(self, req: Request) -> None:
        entry: dict[str, Any] = {
            "method": req.method,
            # Trailing slash normalized: clients may send either spelling (see the
            # POST /api/v1/datasets route), tests key on the bare path.
            "path": _norm_path(req.path),
            # As sent, for the tests that pin which spelling a client uses.
            "raw_path": req.path,
            "query": dict(req.args),
            "headers": dict(req.headers),
        }
        ctype = req.headers.get("Content-Type", "")
        try:
            if "application/json" in ctype:
                entry["json"] = req.get_json(silent=True)
            elif "multipart/form-data" in ctype:
                entry["form"] = dict(req.form)
                # Every value of a repeated field (node_set), in the order sent.
                entry["form_lists"] = req.form.to_dict(flat=False)
                entry["files"] = list(req.files.keys())
                entry["filenames"] = [f.filename for f in req.files.values()]
            elif "application/x-www-form-urlencoded" in ctype:
                entry["form"] = dict(req.form)
        except Exception:  # pragma: no cover - defensive
            pass
        self.calls.append(entry)

    # -- route registration ------------------------------------------------
    def _register_routes(self) -> None:
        s = self.server

        def route(uri, method, handler):
            def dispatch(req: Request, _handler=handler) -> Response:
                forced = self._forced.get((req.method, _norm_path(req.path)))
                if forced is not None:
                    self._record(req)
                    status, body = forced
                    if isinstance(body, bytes):
                        # Verbatim: lets a test serve a body that is NOT valid JSON.
                        return Response(body, status=status, content_type="application/json")
                    return _json(status, body)
                return _handler(req)

            s.expect_request(uri, method=method).respond_with_handler(dispatch)

        # health / reachability
        route("/health", "GET", self._health)
        route("/docs", "GET", self._docs)
        # No client under test reads capabilities off the spec any more; it
        # stays served (empty) so a regression into probing it is visible as
        # a recorded request rather than a 404.
        route("/openapi.json", "GET", self._openapi)

        # auth + identity (single-principal-key flow)
        route("/api/v1/auth/login", "POST", self._login)
        route("/api/v1/auth/api-keys", "GET", self._list_api_keys)
        route("/api/v1/auth/api-keys", "POST", self._create_api_key)
        route("/api/v1/users/me", "GET", self._users_me)

        # agent session lifecycle
        route("/api/v1/agents/register", "POST", self._agents_register)
        route("/api/v1/agents/unregister", "POST", self._agents_unregister)
        route("/api/v1/agents/connections/me", "GET", self._agents_connections_me)

        # enola for hooks (cognee SDK-2021). Not found by default, as on a server
        # from before these routes; a test gives the answer with force_response.
        route("/api/v1/enola/call", "POST", self._enola_call)
        route("/api/v1/enola/refresh", "POST", self._enola_refresh)
        route("/api/v1/enola/refresh/status", "POST", self._enola_refresh_status)

        # plugin identity provisioning (per-plugin agent sub-user + key).
        route(
            re.compile(r"^/api/v1/integrations/plugins/[^/]+/keys/[^/]+$"),
            "DELETE",
            self._plugin_key_revoke,
        )
        route(
            re.compile(r"^/api/v1/integrations/plugins/[^/]+/keys$"),
            "GET",
            self._plugin_keys_list,
        )
        route("/api/v1/integrations/status", "GET", self._integrations_status)
        # Exact-path routing, so each known plugin key gets its own route.
        # "cursor" is what the Cursor plugin sends; cognee's KNOWN_PLUGINS
        # (cognee/modules/integrations/plugins.py) has to list it as well, or a
        # real server answers 404 and the plugin stays on the principal's key.
        for plugin_key in ("claude-code", "codex", "antigravity", "cursor"):
            route(
                f"/api/v1/integrations/plugins/{plugin_key}/provision",
                "POST",
                self._plugins_provision,
            )
            route(
                f"/api/v1/integrations/plugins/{plugin_key}",
                "DELETE",
                self._plugins_disconnect,
            )

        # permissions (shared agent memory: tenants, roles, dataset grants).
        # Fixed paths first — pytest-httpserver matches in registration order.
        route("/api/v1/permissions/tenants/me", "GET", self._tenants_me)
        route("/api/v1/permissions/tenants/select", "POST", self._tenant_select)
        route("/api/v1/permissions/tenants", "POST", self._tenants_create)
        route(re.compile(r"^/api/v1/permissions/tenants/[^/]+/roles$"), "GET", self._tenant_roles)
        route("/api/v1/permissions/roles", "POST", self._roles_create)
        route(
            re.compile(r"^/api/v1/permissions/users/[^/]+/tenants$"), "POST", self._tenant_add_user
        )
        route(re.compile(r"^/api/v1/permissions/users/[^/]+/roles$"), "POST", self._role_add_user)
        route(
            re.compile(r"^/api/v1/permissions/users/[^/]+/roles$"), "DELETE", self._role_remove_user
        )
        route(re.compile(r"^/api/v1/permissions/datasets/[^/]+$"), "POST", self._grant_datasets)

        # memory
        route("/api/v1/remember", "POST", self._remember)
        route("/api/v1/remember/entry", "POST", self._remember_entry)
        route("/api/v1/recall", "POST", self._recall)
        route("/api/v1/improve", "POST", self._improve)
        # POST serves both spellings by default; ``set_collection_redirect``
        # makes one of them 307 to the other, as real servers do (in opposite
        # directions on cloud vs local).
        route(re.compile(r"^/api/v1/datasets/?$"), "POST", self._datasets)
        route("/api/v1/datasets", "GET", self._datasets_list)
        route("/api/v1/datasets/", "GET", self._datasets_list)
        route(
            re.compile(r"/api/v1/permissions/principals/[^/]+/datasets"),
            "GET",
            # The real route lists a principal's DIRECT grants (no role expansion).
            lambda req: _json(
                200,
                self.identity.principal_datasets(
                    req.path.split("/")[-2], req.args.get("permission_name", "read")
                ),
            ),
        )
        route("/api/v1/datasets/status", "GET", self._datasets_status)

        # forget surface (dataset inspection + deletion); the listing itself is
        # the shared GET /api/v1/datasets route above.
        route(re.compile(r"^/api/v1/datasets/[^/]+/data$"), "GET", self._dataset_data_get)
        route(re.compile(r"^/api/v1/datasets/[^/]+/data/[^/]+/raw$"), "GET", self._dataset_raw_get)
        route("/api/v1/forget", "POST", self._forget)

        # cloud platform (billing)
        route("/api/v1/billing/credits/overview", "GET", self._credits)

    # -- handlers ----------------------------------------------------------
    def set_enola_answers(self, answers: dict | None, *, indexed_at: float | None = None) -> None:
        """Serve the enola routes: ``{"explore:send_batch": {"is_error": ..., "text": ...}}``.

        A question with no entry gets enola's own "no" (``is_error``). None goes back
        to a server from before these routes. ``indexed_at`` is the build time of the
        index every answer comes from.
        """
        self._enola_answers = None if answers is None else dict(answers)
        self._enola_answered_at = indexed_at

    def set_enola_index(
        self,
        hashes: dict | None,
        *,
        refreshing: bool = False,
        last_error: str | None = None,
        indexed_at: float | None = None,
    ) -> None:
        """Say which content the code index holds: ``{"app/queue.py": "<sha256>"}``.

        A file that is asked about and not in ``hashes`` is not indexed (null). None
        goes back to a server from before this route. ``indexed_at`` is the build time
        of that index.
        """
        if hashes is None:
            self._enola_index = None
        else:
            self._enola_index = {
                "hashes": dict(hashes),
                "indexed_at": indexed_at,
                "refreshing": refreshing,
                "last_error": last_error,
            }

    def end_enola_build_after(self, status_requests: int, hashes: dict) -> None:
        """A build that is under way ends: the next ``status_requests`` requests to the
        status route still get the index ``set_enola_index`` gave, and every later one
        an index that holds ``hashes`` and is not ``refreshing``."""
        self._enola_build_ends = (status_requests, dict(hashes))

    def set_enola_answer_hashes(self, hashes) -> None:
        """Say which content the index that answers POST /api/v1/enola/call holds.

        ``HASHES_OF_INDEX`` (the default): what ``set_enola_index`` holds, and no
        ``hashes`` key while it holds nothing. A dict: those hashes, of an index other
        than the one the status route describes. None: ``hashes`` is null, the server
        cannot say which index answered. ``NO_HASHES_FIELD``: a server from before the
        field, which ignores ``files``.
        """
        self._enola_answer_hashes = hashes

    def _read_enola_answer_hashes(self, files) -> dict:
        """The ``hashes`` part of an answer to a question that named ``files``."""
        held = self._enola_answer_hashes
        if held == HASHES_OF_INDEX:
            held = self._enola_index["hashes"] if self._enola_index else NO_HASHES_FIELD
        if not files or held == NO_HASHES_FIELD:
            return {}
        if held is None:
            return {"hashes": None}
        return {"hashes": {str(each): held.get(str(each)) for each in files}}

    def _enola_refresh_status(self, req: Request) -> Response:
        self._record(req)
        if self._enola_index is None:
            return _json(404, {"detail": "Not Found"})
        if self._enola_build_ends is not None:
            left, built = self._enola_build_ends
            self._enola_build_ends = (left - 1, built)
            if left <= 0:
                self._enola_build_ends = None
                self._enola_index = {**self._enola_index, "hashes": built, "refreshing": False}
        files = (req.get_json(silent=True) or {}).get("files") or []
        hashes = {str(each): self._enola_index["hashes"].get(str(each)) for each in files}
        return _json(200, {"available": True, **self._enola_index, "hashes": hashes})

    def _enola_call(self, req: Request) -> Response:
        self._record(req)
        if self._enola_answers is None:
            return _json(404, {"detail": "Not Found"})
        body = req.get_json(silent=True) or {}
        tool = str(body.get("tool") or "")
        arguments = body.get("arguments") or {}
        # What a question is about: a focus, a target (impact_analysis), or for a
        # diff the side asked for (locate).
        focus = str(
            arguments.get("focus") or arguments.get("target") or arguments.get("side") or ""
        )
        answer = self._enola_answers.get(f"{tool}:{focus}") or self._enola_answers.get(tool)
        if answer is None:
            answer = {"is_error": True, "text": f'No facts matching focus "{focus}".'}
        when = {} if self._enola_answered_at is None else {"indexed_at": self._enola_answered_at}
        hashes = self._read_enola_answer_hashes(body.get("files"))
        return _json(200, {"available": True, **when, **hashes, **answer})

    def _enola_refresh(self, req: Request) -> Response:
        self._record(req)
        if self._enola_answers is None:
            return _json(404, {"detail": "Not Found"})
        return _json(200, {"available": True})

    def _health(self, req: Request) -> Response:
        self._record(req)
        status = self._health_status
        body: dict = {"status": "ok" if status < 400 else "unavailable"}
        if self._health_modes is not None:
            body["modes"] = self._health_modes
        return _json(status, body)

    def _docs(self, req: Request) -> Response:
        self._record(req)
        return Response("ok", status=200)

    def _login(self, req: Request) -> Response:
        self._record(req)
        status, body = self.identity.login(
            req.form.get("username", ""), req.form.get("password", "")
        )
        return _json(status, body)

    def _list_api_keys(self, req: Request) -> Response:
        self._record(req)
        status, body = self.identity.list_api_keys(req.cookies.get("auth_token"))
        return _json(status, body)

    def _create_api_key(self, req: Request) -> Response:
        self._record(req)
        status, body = self.identity.create_api_key(req.cookies.get("auth_token"))
        return _json(status, body)

    def _users_me(self, req: Request) -> Response:
        self._record(req)
        status, body = self.identity.users_me(req.headers.get("X-Api-Key"))
        return _json(status, body)

    def _agents_register(self, req: Request) -> Response:
        self._record(req)
        if self.identity.register_checks_keys and not self.identity.user_id_for_key(
            req.headers.get("X-Api-Key")
        ):
            return _json(401, {"detail": "invalid api key"})
        payload = req.get_json(silent=True) or {}
        if self.identity.register_checks_datasets:
            caller = self.identity.user_id_for_key(req.headers.get("X-Api-Key"))
            for name in payload.get("dataset_names") or []:
                owned = any(
                    row["name"] == name and row["ownerId"] == caller
                    for row in self.identity.dataset_rows.values()
                )
                if not owned:
                    return _json(403, {"detail": f"Dataset '{name}' not accessible."})
        status, body = self.identity.agents_register(payload)
        return _json(status, body)

    def _agents_unregister(self, req: Request) -> Response:
        self._record(req)
        status, body = self.identity.agents_unregister(req.get_json(silent=True) or {})
        return _json(status, body)

    def _agents_connections_me(self, req: Request) -> Response:
        self._record(req)
        status, body = self.identity.agents_connections_me(req.args.get("agent_session_name"))
        return _json(status, body)

    def _openapi(self, req: Request) -> Response:
        self._record(req)
        paths: dict[str, Any] = {}
        if self.identity.additive_keys:
            paths["/api/v1/integrations/plugins/{plugin_key}/provision"] = {
                "post": {"x-cognee-additive-plugin-keys": True}
            }
        if self.identity.typed_dataset_ids:
            # As a real server describes it: the entry's request body, behind a
            # $ref, lists dataset_id.
            paths["/api/v1/remember/entry"] = {
                "post": {
                    "requestBody": {
                        "content": {"application/json": {"schema": {"$ref": _ENTRY_SCHEMA_REF}}}
                    }
                }
            }
        schemas: dict[str, Any] = {
            "RememberEntryPayload": {
                "properties": {
                    "dataset_id": {},
                    "dataset_name": {},
                    "entry": {},
                    "session_id": {},
                }
            }
        }
        if getattr(self, "typed_entry_node_sets", False):
            # A server that stores a node set on typed entries, which is what a
            # project node set needs (``_project_memory.prepare``). Off unless a
            # test sets the attribute, so every other test sees the old schema.
            for name in ("QAEntry", "TraceEntry"):
                schemas[name] = {"properties": {"node_set": {}}}
        return _json(200, {"paths": paths, "components": {"schemas": schemas}})

    def _plugin_keys_list(self, req: Request) -> Response:
        self._record(req)
        parts = req.path.rstrip("/").split("/")
        status, body = self.identity.plugin_keys_list(parts[-2], req.headers.get("X-Api-Key"))
        return _json(status, body)

    def _integrations_status(self, req: Request) -> Response:
        self._record(req)
        status, body = self.identity.integrations_status(req.headers.get("X-Api-Key"))
        return _json(status, body)

    def _plugin_key_revoke(self, req: Request) -> Response:
        self._record(req)
        parts = req.path.rstrip("/").split("/")
        status, body = self.identity.plugin_key_revoke(
            parts[-3], req.headers.get("X-Api-Key"), parts[-1]
        )
        return _json(status, body)

    def _plugins_provision(self, req: Request) -> Response:
        self._record(req)
        # /api/v1/integrations/plugins/{plugin_key}/provision
        plugin_key = req.path.rstrip("/").split("/")[-2]
        status, body = self.identity.plugins_provision(plugin_key, req.headers.get("X-Api-Key"))
        return _json(status, body)

    def _plugins_disconnect(self, req: Request) -> Response:
        self._record(req)
        # DELETE /api/v1/integrations/plugins/{plugin_key}
        plugin_key = req.path.rstrip("/").split("/")[-1]
        status, body = self.identity.plugins_disconnect(plugin_key, req.headers.get("X-Api-Key"))
        return _json(status, body)

    def _remember(self, req: Request) -> Response:
        self._record(req)
        # Background remember returns an enqueue handle the client may poll
        # via /api/v1/datasets/status. ``datasetId`` addresses an existing
        # dataset the caller must hold "write" on (shared-memory path);
        # ``datasetName`` creates-or-gets the caller's own dataset by name.
        api_key = req.headers.get("X-Api-Key")
        dataset_id = req.form.get("datasetId", "")
        if dataset_id:
            caller = self.identity.user_id_for_key(api_key)
            if dataset_id not in self.identity.dataset_rows:
                return _json(404, {"detail": "Dataset not found"})
            if caller and dataset_id not in self.identity.writable_dataset_ids(caller):
                return _json(403, {"detail": "no write permission on dataset"})
            return _json(
                200, {"dataset_id": dataset_id, "pipeline_run_id": f"run-{len(self.calls)}"}
            )
        dataset = req.form.get("datasetName", "")
        status, ds = self.identity.datasets_create(dataset or "default", api_key)
        if status == 401:
            return _json(status, ds)
        return _json(
            200,
            {"dataset_id": ds["id"], "pipeline_run_id": f"run-{len(self.calls)}"},
        )

    def _remember_entry(self, req: Request) -> Response:
        self._record(req)
        return _json(200, {"entry_id": f"entry-{len(self.calls)}"})

    def _recall(self, req: Request) -> Response:
        self._record(req)
        # ``dataset_ids`` are authorised against the caller (the real server
        # raises PermissionDenied for ids the caller cannot read) so a test can
        # prove cross-agent recall really is permitted, not just requested.
        body_in = req.get_json(silent=True) or {}
        ids = [str(x) for x in (body_in.get("dataset_ids") or [])]
        caller = self.identity.user_id_for_key(req.headers.get("X-Api-Key"))
        if ids and caller:
            readable = set(self.identity.readable_dataset_ids(caller))
            if any(ds not in readable for ds in ids):
                return _json(403, {"detail": "Request owner does not have permission: [read]"})
        # Response MUST be a top-level JSON array (both clients expect a list).
        return _json(200, self._recall_results)

    def _tenants_me(self, req: Request) -> Response:
        self._record(req)
        return _json(*self.identity.tenants_me(req.headers.get("X-Api-Key")))

    def _tenants_create(self, req: Request) -> Response:
        self._record(req)
        return _json(
            *self.identity.tenants_create(
                req.headers.get("X-Api-Key"), req.args.get("tenant_name", "")
            )
        )

    def _tenant_select(self, req: Request) -> Response:
        self._record(req)
        body_in = req.get_json(silent=True) or {}
        return _json(
            *self.identity.tenant_select(req.headers.get("X-Api-Key"), body_in.get("tenant_id"))
        )

    def _tenant_roles(self, req: Request) -> Response:
        self._record(req)
        tenant_id = req.path.rstrip("/").split("/")[-2]
        return _json(*self.identity.tenant_roles(req.headers.get("X-Api-Key"), tenant_id))

    def _roles_create(self, req: Request) -> Response:
        self._record(req)
        return _json(
            *self.identity.roles_create(req.headers.get("X-Api-Key"), req.args.get("role_name", ""))
        )

    def _tenant_add_user(self, req: Request) -> Response:
        self._record(req)
        target = req.path.rstrip("/").split("/")[-2]
        return _json(
            *self.identity.tenant_add_user(
                req.headers.get("X-Api-Key"), target, req.args.get("tenant_id", "")
            )
        )

    def _role_add_user(self, req: Request) -> Response:
        self._record(req)
        target = req.path.rstrip("/").split("/")[-2]
        return _json(
            *self.identity.role_add_user(
                req.headers.get("X-Api-Key"), target, req.args.get("role_id", "")
            )
        )

    def _role_remove_user(self, req: Request) -> Response:
        self._record(req)
        target = req.path.rstrip("/").split("/")[-2]
        return _json(
            *self.identity.role_remove_user(
                req.headers.get("X-Api-Key"), target, req.args.get("role_id", "")
            )
        )

    def _grant_datasets(self, req: Request) -> Response:
        self._record(req)
        principal = req.path.rstrip("/").split("/")[-1]
        ids = req.get_json(silent=True) or []
        return _json(
            *self.identity.grant_datasets(
                req.headers.get("X-Api-Key"),
                principal,
                [str(x) for x in ids] if isinstance(ids, list) else [],
                req.args.get("permission_name", ""),
            )
        )

    def _improve(self, req: Request) -> Response:
        self._record(req)
        if self._improve_response is not None:
            return _json(200, self._improve_response)
        body_in = req.get_json(silent=True) or {}
        dataset = str(body_in.get("dataset_name") or "default")
        if self.identity.is_foreign_minted_key(req.headers.get("X-Api-Key")):
            return _json(401, {"detail": "invalid api key"})
        _, ds = self.identity.datasets_create(dataset)
        return _json(200, {"dataset_id": ds["id"], "status": "submitted"})

    def _redirect_target(self, path: str) -> str:
        """Absolute Location for a collection request in the wrong spelling, else ""."""
        mode = self._collection_redirect
        if mode is None:
            return ""
        slashed = path.endswith("/")
        if mode == "to_slashed" and not slashed:
            return f"{self.url}{path}/"
        if mode == "to_bare" and slashed:
            return f"{self.url}{path.rstrip('/')}"
        return ""

    def _datasets(self, req: Request) -> Response:
        redirect_to = self._redirect_target(req.path)
        if redirect_to:
            self._record(req)
            return Response("", status=307, headers={"Location": redirect_to})
        self._record(req)
        body_in = req.get_json(silent=True) or {}
        status, body = self.identity.datasets_create(
            body_in.get("name", "default"), req.headers.get("X-Api-Key")
        )
        return _json(status, body)

    def _datasets_list(self, req: Request) -> Response:
        """GET /api/v1/datasets — one route, two kinds of test behind it.

        Tests that model ownership (dataset switching) seed the identity fake and
        get exactly what they seeded, camelCase like the real OutDTO (``ownerId``).
        Tests that only need *a* listing (the forget skill's ``datasets`` command)
        seed nothing and get the fixed ``set_datasets`` list instead.
        """
        self._record(req)
        # Identity-backed once anything permission-relevant exists: seeded
        # datasets, or a provisioned plugin agent (shared memory lists datasets
        # per caller BEFORE any dataset exists — the static list would hand it a
        # phantom dataset nobody owns).
        if self.identity.dataset_rows or self.identity.plugin_agents:
            status, body = self.identity.datasets_list(req.headers.get("X-Api-Key"))
            return _json(status, body)
        return _json(200, self._static_datasets)

    def _dataset_data_get(self, req: Request) -> Response:
        self._record(req)
        return _json(200, self._dataset_data)

    def _dataset_raw_get(self, req: Request) -> Response:
        self._record(req)
        return Response(self._raw_content, status=200, content_type="text/plain")

    def _forget(self, req: Request) -> Response:
        self._record(req)
        return _json(200, {"status": "success"})

    def _datasets_status(self, req: Request) -> Response:
        self._record(req)
        dataset_id = req.args.get("dataset", "")
        status = self._dataset_status
        if isinstance(status, list):
            # Walk the sequence once per poll; the final entry sticks.
            index = min(self._status_polls, len(status) - 1) if status else 0
            self._status_polls += 1
            status = status[index] if status else STATUS_COMPLETED
        if isinstance(status, int):
            # An HTTP status instead of a body: a transient poll failure.
            return _json(status, {"detail": f"status poll failed ({status})"})
        # Clients accept {<dataset_id>: "<STATUS>"} (or a nested per-pipeline
        # dict; the flat string form serves every pipeline).
        return _json(200, {dataset_id: status})

    def _credits(self, req: Request) -> Response:
        self._record(req)
        overview = self._credits_overview
        if isinstance(overview, list):
            index = min(self._credits_fetches, len(overview) - 1) if overview else 0
            self._credits_fetches += 1
            overview = overview[index] if overview else {"tenants": []}
        if isinstance(overview, int):
            return _json(overview, {"detail": f"billing fetch failed ({overview})"})
        return _json(200, overview)
