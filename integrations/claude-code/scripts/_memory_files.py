#!/usr/bin/env python3
"""Import a project's hand-written agent memory files as coding lessons (Claude Code).

A repository already holds memory written by hand: ``CLAUDE.md``, ``AGENTS.md``,
``.cursor/rules/*.mdc``, ``MEMORY.md`` and the like. The Cognee server turns the
content of such files into coding lessons of the project, one per statement,
anchored to the code each is about and stamped with its current version
(``POST /api/v1/datasets/memory-files``; cognee ``docs/coding-distillation.md``,
"Importing memory files"). This module is the plugin side: it finds the files,
reads and redacts them, sends them in one request, renders the server's report,
and decides when the automatic import at SessionStart has something to do.

What is sent: the redacted text of each file with its path relative to the
repository root, the lessons dataset and project scope of the repository (those
of a session working in it, else what a new session there would get: see
``target``), and, when the checkout is indexed by path, the name of its code
dataset and repository. Nothing else of the working tree.

The import is one request. The server has no request-size limit on this route,
and it removes a lesson only for a file present in the request, so sending the
files one batch at a time would be safe too; there is nothing to gain from it.

A server older than the route answers 404 ``Not Found`` or 405 on it (``/health``
advertises no capability for it). That answer is remembered an hour per server
with the plugin's other server capabilities, so the next import says so without
sending the files again.

The automatic import keeps, per (server, dataset, project scope, repository),
the hash of every file as it was last imported (``coding/memory-files/``). It
runs only when the discovered files or their hashes differ from that record, or
when the checkout got a code graph since; the record is written only after the
server accepted the import. A request the server refused for good (403, 422) is
remembered by its hashes and not sent again until a file changes.

Stdlib only. ``opener`` is injectable for tests, as in ``_code_analysis``.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

import _capture_policy
import _code_analysis
import _code_graph

FEATURE = "memory import"
ENDPOINT = "/api/v1/datasets/memory-files"
ENV = "COGNEE_MEMORY_FILES"
#: The server capability name the "this server has no such route" answer is kept under.
CAPABILITY = "memory_files"
#: Seconds one import may take: the server judges the new statements with a
#: model (one call per 20) and builds the graph of what it stored.
IMPORT_TIMEOUT_SECONDS = 600.0
_FALSE = {"0", "false", "no", "off"}

#: Instruction files: read at the repository root and in every subdirectory
#: (``shop/pricing/AGENTS.md`` governs ``shop/pricing``).
_ANYWHERE = frozenset({"CLAUDE.md", "CLAUDE.local.md", "AGENTS.md", "GEMINI.md", ".cursorrules"})
#: Memory files with one place, relative to the repository root.
_ROOT_FILES = frozenset({"MEMORY.md", "docs/MEMORY.md", ".github/copilot-instructions.md"})
#: Memory directories at the repository root: every ``*.md`` under them.
_ROOT_DIRECTORIES = ("memory/", "docs/memory/", ".claude/memory/")
_CURSOR_RULES = ".cursor/rules/"
#: What a path of the user's own Claude Code auto-memory is sent under.
USER_PREFIX = "~/.claude/projects/"
#: Responses the server gives for good: the same request would be refused again.
_REFUSALS = (403, 422)


class ImportProblem(Exception):
    """The import cannot be prepared; ``str()`` is the line to show."""


# -- Discovery ---------------------------------------------------------------------


def is_memory_file(rel: str) -> bool:
    """Whether ``rel`` (repository-relative, forward slashes) is a memory file."""
    directory, _, name = rel.rpartition("/")
    if name in _ANYWHERE:
        return True
    if name.endswith(".mdc") and ("/" + directory + "/").endswith("/" + _CURSOR_RULES):
        return True
    if rel in _ROOT_FILES:
        return True
    return name.endswith(".md") and rel.startswith(_ROOT_DIRECTORIES)


def _inside(path: str, directory: str) -> bool:
    return path == directory or path.startswith(directory.rstrip(os.sep) + os.sep)


def _candidate(rel: str, absolute: str, boundary: str, outside: str, source: str) -> dict:
    """One file to read, or why it is not sent (``reason``)."""
    entry = {"path": rel, "source": source}
    real = os.path.realpath(absolute)
    if _capture_policy._sensitive_path(rel) or _capture_policy._sensitive_path(real):
        return {**entry, "reason": "sensitive path (the capture deny list)"}
    if not _inside(real, boundary):
        return {**entry, "reason": outside}
    if not os.path.isfile(real):
        return {**entry, "reason": "not a regular file"}
    return {**entry, "file": real}


def user_memory_directory(root: str) -> tuple:
    """``(slug, directory)`` of Claude Code's auto-memory for the repository at ``root``.

    Claude Code keeps it in ``~/.claude/projects/<slug>/memory``, where the slug
    is the path of the repository's main working tree (a linked worktree shares
    its main tree's memory) with every character that is not an ASCII letter or
    digit replaced by ``-``.
    """
    common = _code_graph._run_git(
        ["rev-parse", "--path-format=absolute", "--git-common-dir"], root
    ).strip()
    main = os.path.dirname(common) if os.path.basename(common) == ".git" else root
    slug = re.sub(r"[^A-Za-z0-9]", "-", os.path.realpath(main))
    return slug, str(Path.home() / ".claude" / "projects" / slug / "memory")


def discover(root: str, *, include_user_memory: bool = False) -> dict:
    """The memory files of the repository at ``root``.

    ``{"files": [{"path", "file", "source"}], "skipped": [{"path", "reason",
    "source"}], "user_memory": None | {"directory", "found"}}``, both lists in
    path order. Files inside the repository are those git tracks plus the
    untracked ones it does not ignore, so ``.gitignore`` is respected. A
    sensitive path, a symlink that leaves the repository and anything that is
    not a regular file are skipped with the reason. ``include_user_memory``
    adds ``*.md`` of the user's own Claude Code auto-memory for this project.
    """
    listing = _code_graph._run_git(
        ["ls-files", "-z", "--cached", "--others", "--exclude-standard"], root
    )
    if not listing:
        raise ImportProblem("git lists no files in %s (git ls-files failed or it is empty)" % root)
    boundary = os.path.realpath(root)
    found = []
    for rel in sorted(set(filter(None, listing.split("\0")))):
        absolute = os.path.join(root, rel)
        # A tracked file deleted from the working tree is still listed.
        if is_memory_file(rel) and os.path.lexists(absolute):
            found.append(
                _candidate(rel, absolute, boundary, "a symlink out of the repository", "repo")
            )
    user_memory = None
    if include_user_memory:
        slug, directory = user_memory_directory(root)
        user_memory = {"directory": directory, "found": os.path.isdir(directory)}
        if user_memory["found"]:
            for name in sorted(os.listdir(directory)):
                if name.endswith(".md"):
                    found.append(
                        _candidate(
                            "%s%s/memory/%s" % (USER_PREFIX, slug, name),
                            os.path.join(directory, name),
                            os.path.realpath(directory),
                            "a symlink out of the memory directory",
                            "user",
                        )
                    )
    return {
        "files": [entry for entry in found if "file" in entry],
        "skipped": [entry for entry in found if "reason" in entry],
        "user_memory": user_memory,
    }


def named(root: str, cwd: str, paths: list) -> dict:
    """The files the user named, as ``discover`` returns them. A named file is
    sent whatever its name and whether or not git ignores it; one that is
    missing, outside the repository or sensitive is an ``ImportProblem``."""
    boundary = os.path.realpath(root)
    files = []
    for given in paths:
        absolute = os.path.abspath(os.path.join(cwd, os.path.expanduser(given)))
        if not os.path.exists(absolute):
            raise ImportProblem("no such file: %s" % given)
        if not _inside(os.path.realpath(absolute), boundary):
            raise ImportProblem("%s is not inside the repository %s" % (given, root))
        location = os.path.join(
            os.path.realpath(os.path.dirname(absolute)), os.path.basename(absolute)
        )
        rel = os.path.relpath(location, boundary).replace(os.sep, "/")
        entry = _candidate(rel, absolute, boundary, "a symlink out of the repository", "repo")
        if "reason" in entry:
            raise ImportProblem("%s is not sent: %s" % (given, entry["reason"]))
        files.append(entry)
    if len({entry["path"] for entry in files}) != len(files):
        raise ImportProblem("a file is named more than once")
    return {"files": sorted(files, key=lambda e: e["path"]), "skipped": [], "user_memory": None}


# -- Reading and redaction -----------------------------------------------------------

_REDACTED = re.compile(r"\[redacted:[a-z-]+\]")


def read(found: dict) -> dict:
    """Read the discovered files and redact them as every text the plugin sends is
    (``_capture_policy.sanitize``: ``<private>`` spans, then the secret patterns).

    ``{"files": [{"path", "content", "source", "bytes", "lines", "sha256",
    "redacted", "private"}], "skipped": [...]}``: ``content`` is what is sent,
    ``bytes`` / ``lines`` / ``sha256`` are of it, ``redacted`` counts the
    secrets replaced and ``private`` the private spans removed. A file that is
    not UTF-8 text or cannot be read joins ``skipped``.
    """
    files, skipped = [], list(found["skipped"])
    for entry in found["files"]:
        try:
            raw = Path(entry["file"]).read_text(encoding="utf-8")
        except UnicodeDecodeError:
            skipped.append({**_listed(entry), "reason": "not UTF-8 text"})
            continue
        except OSError as exc:
            skipped.append({**_listed(entry), "reason": "unreadable (%s)" % exc.strerror})
            continue
        files.append(_sendable(entry["path"], entry["source"], raw))
    return {"files": files, "skipped": sorted(skipped, key=lambda e: e["path"])}


def _listed(entry: dict) -> dict:
    return {"path": entry["path"], "source": entry["source"]}


def _sendable(path: str, source: str, raw: str) -> dict:
    content = _capture_policy.sanitize(raw)
    encoded = content.encode("utf-8")
    return {
        "path": path,
        "content": content,
        "source": source,
        "bytes": len(encoded),
        "lines": len(content.splitlines()),
        "sha256": hashlib.sha256(encoded).hexdigest(),
        "redacted": len(_REDACTED.findall(content)) - len(_REDACTED.findall(raw)),
        "private": content.count(_capture_policy.PRIVATE_PLACEHOLDER)
        - raw.count(_capture_policy.PRIVATE_PLACEHOLDER),
    }


# -- What is imported where ------------------------------------------------------------


def _session_in(root: str, rt: dict) -> dict:
    """The launch record of the session ``runtime`` found, when that session works
    in this repository: its working directory's git root is ``root`` (both
    resolved). ``{}`` for no session and for a session of another directory: a
    command run from a shell is matched to the newest launch it can find, which
    need not be one of the repository whose files are imported."""
    from _plugin_common import _read_map_record

    record = _read_map_record(str(rt.get("host_key") or ""))
    cwd = str(record.get("cwd") or "")
    if cwd and _code_graph.git_repo_root(cwd) == os.path.realpath(root):
        return record
    return {}


def target(root: str, rt: dict) -> dict:
    """Where the lessons go and what they are stamped against.

    The dataset and project scope are those of the REPOSITORY at ``root``:

    * A session that works in this repository (``_session_in``) lends its own:
      the launch's dataset (a ``switch-dataset.py`` choice included) and the
      node set pinned for it at SessionStart (``_coding_memory.project_scope``).
    * Otherwise (no session, or one of another directory) they are what a new
      session started in this repository would get: the configured dataset
      (``COGNEE_PLUGIN_DATASET``, else the default) and
      ``project_tag(root, COGNEE_PROJECT_NODE_SET)``, where coding mode
      defaults the setting to ``auto`` (``project-<directory>-<hash of root>``)
      and an unset or ``off`` setting gives no scope.

    ``code_dataset`` and ``repo`` are those of the checkout's path index, or ""
    with ``not_indexed`` saying why the import is unstamped.
    """
    import _coding_memory
    from _plugin_common import configured_dataset_name, dataset_id_for
    from _project_memory import project_tag

    session = _session_in(root, rt)
    if session:
        dataset = str(session.get("dataset") or "").strip() or configured_dataset_name(
            os.environ.get("COGNEE_PLUGIN_DATASET", "")
        )
        dataset_id = dataset_id_for(dataset, str(session.get("host_key") or rt["host_key"]))
        scope = _coding_memory.project_scope(dataset, str(session.get("session_id") or ""), root)
    else:
        dataset = configured_dataset_name(os.environ.get("COGNEE_PLUGIN_DATASET", ""))
        dataset_id = ""
        tag = project_tag(root, os.environ.get("COGNEE_PROJECT_NODE_SET", ""))
        scope = [tag] if tag else []
    state = _code_graph.find_indexed_repo(root)
    indexed = (
        state.get("spec_kind") == "path"
        and state.get("dataset")
        and os.path.realpath(str(state.get("repo_root") or "")) == os.path.realpath(root)
    )
    return {
        "repo_root": root,
        "service_url": rt["service_url"],
        "dataset": dataset,
        "dataset_id": dataset_id,
        "project_node_sets": scope,
        "session": str(session.get("session_id") or ""),
        "code_dataset": str(state["dataset"]) if indexed else "",
        "repo": _code_analysis.repo_name(state) if indexed else "",
        "state": state if indexed else {},
        "not_indexed": ""
        if indexed
        else "this checkout is not indexed by path, so the lessons are stored without stamps. "
        "Index it (cognee-index-repo.sh %s) and run cognee-import-memory.sh again to stamp "
        "them onto the code." % root,
    }


def build_request(where: dict, files: list, use_llm: bool) -> dict:
    """The body of the one ``POST /api/v1/datasets/memory-files``."""
    body: dict = (
        {"datasetId": where["dataset_id"]} if where["dataset_id"] else {"dataset": where["dataset"]}
    )
    body["files"] = [{"path": entry["path"], "content": entry["content"]} for entry in files]
    body["projectNodeSets"] = list(where["project_node_sets"])
    if where["code_dataset"]:
        body["codeDataset"] = where["code_dataset"]
        body["repo"] = where["repo"]
    body["useLlm"] = bool(use_llm)
    return body


# -- The request -----------------------------------------------------------------------


def _older_server(rt: dict) -> dict:
    return _code_analysis._failure(
        "unsupported",
        _code_analysis.newer_server_message(FEATURE, rt, "POST %s route" % ENDPOINT),
    )


def send(rt: dict, body: dict, *, timeout=IMPORT_TIMEOUT_SECONDS, opener=None) -> dict:
    """``{"ok": True, "result": <the server's report>}`` or ``{"ok": False,
    "code", "message", "status"}``. Never raises on a server or transport failure."""
    if _code_analysis._cached_capability(rt["service_url"], CAPABILITY) is False:
        return _older_server(rt)
    status, payload = _code_analysis.request(
        rt, "POST", ENDPOINT, body, timeout=timeout, opener=opener
    )
    if status == 200 and isinstance(payload, dict) and isinstance(payload.get("totals"), dict):
        return {"ok": True, "result": payload}
    detail = _code_analysis._detail(payload)
    if status == 405 or (status == 404 and detail in ("Not Found", "")):
        # The route is missing: an older server. /health advertises no capability
        # for it, so the route's own answer is what tells.
        _code_analysis._store_capability(rt["service_url"], CAPABILITY, False)
        return _older_server(rt)
    name = body.get("dataset") or body.get("datasetId")
    if status == 0:
        message = _code_analysis._transport_message(rt, payload) + "."
        code = "unreachable"
    elif status == 401:
        message, code = "unauthorized (HTTP 401); check COGNEE_API_KEY.", "unauthorized"
    elif status == 403:
        message = (
            "the import has lessons to remove or replace, which needs delete permission on "
            "the dataset %s, and this key has none (HTTP 403: %s). Nothing was written."
            % (name, detail[:300])
        )
        code = "forbidden"
    elif status == 404:
        message = (
            "a dataset was not found or this key may not use it (HTTP 404: %s). The lessons "
            "dataset needs write permission, the code dataset read permission." % detail[:300]
        )
        code = "dataset_not_found"
    elif status == 422:
        message = "the server refused the request (HTTP 422): %s" % (detail[:600] or "no detail")
        if body.get("codeDataset"):
            message += (
                ". The code dataset %s must hold the code graph of the repository %s: "
                "index it again with cognee-index-repo.sh." % (body["codeDataset"], body["repo"])
            )
        code = (str(payload.get("code") or "") if isinstance(payload, dict) else "") or "invalid"
    else:
        message = "the server could not import the files (HTTP %s): %s" % (
            status,
            detail[-600:] or "no detail",
        )
        code = "http_%s" % status
    failure = _code_analysis._failure(code, "Cognee %s: %s" % (FEATURE, message))
    failure["status"] = status
    return failure


# -- The record of the last import -------------------------------------------------------


def record_path(where: dict) -> Path:
    import _coding_memory

    key = json.dumps(
        [
            where["service_url"].rstrip("/"),
            where["dataset"],
            sorted(where["project_node_sets"]),
            os.path.realpath(where["repo_root"]),
        ]
    )
    return _coding_memory._root() / "memory-files" / (_coding_memory._digest(key) + ".json")


def load_record(where: dict) -> dict:
    import _coding_memory

    return _coding_memory._read_json(record_path(where))


def _hashes(files: list, source: str) -> dict:
    return {entry["path"]: entry["sha256"] for entry in files if entry["source"] == source}


def deleted(where: dict, record: dict, files: list, sources: tuple) -> list:
    """Files of the last import that are gone from disk, as empty files to send.

    The server removes a lesson only for a file present in the request, so a
    deleted file's lessons would stay for ever; sent empty, they are removed. A
    file that still exists but is no longer discovered (ignored or denied now)
    is left alone.
    """
    present = {entry["path"] for entry in files}
    gone = []
    for source in sources:
        for path in sorted(record.get("user_files" if source == "user" else "files") or {}):
            location = (
                os.path.join(str(Path.home()), path[2:])
                if source == "user"
                else os.path.join(where["repo_root"], path)
            )
            if path not in present and not os.path.lexists(location):
                gone.append({**_sendable(path, source, ""), "deleted": True})
    return gone


def write_record(where: dict, record: dict, files: list, sources: tuple, use_llm: bool) -> None:
    """Keep what was imported; a source that was not part of this import keeps
    its earlier entry."""
    import _coding_memory

    sent = [entry for entry in files if not entry.get("deleted")]
    _coding_memory._write_json(
        record_path(where),
        {
            "files": _hashes(sent, "repo") if "repo" in sources else record.get("files") or {},
            "user_files": _hashes(sent, "user")
            if "user" in sources
            else record.get("user_files") or {},
            "code_dataset": where["code_dataset"],
            "use_llm": bool(use_llm),
            "imported_at": time.time(),
        },
    )


# -- One import ----------------------------------------------------------------------


def _locked(where: dict):
    from _file_lock import file_lock

    return file_lock(record_path(where).with_suffix(".lock"))


def run(
    cwd: str,
    rt: dict,
    *,
    paths=(),
    dry_run: bool = False,
    use_llm: bool = True,
    include_user_memory: bool = False,
    opener=None,
) -> dict:
    """Discover (or take ``paths``), read, and import.

    ``{"ok": True, "plan", "result", "graph_lag"}`` (``result`` None on a dry
    run or when there is no file to send), or ``{"ok": False, "code", "message"}``.
    ``plan`` is everything about the request but the contents: where it goes,
    the files with size and hash, the files left out with the reason, and how
    many requests were made.
    """
    root = _code_graph.git_repo_root(cwd)
    if not root:
        return _problem("not_a_repository", "%s is not inside a git repository" % cwd)
    try:
        where = target(root, rt)
        found = (
            named(root, cwd, list(paths))
            if paths
            else discover(root, include_user_memory=include_user_memory)
        )
        local = read(found)
    except (ImportProblem, ValueError) as exc:
        return _problem("not_prepared", str(exc))
    sources = () if paths else (("repo", "user") if include_user_memory else ("repo",))
    record = load_record(where)
    files = local["files"] + deleted(where, record, local["files"], sources)
    plan = {
        **{key: value for key, value in where.items() if key != "state"},
        "use_llm": bool(use_llm),
        "dry_run": bool(dry_run),
        "files": [{k: v for k, v in entry.items() if k != "content"} for entry in files],
        "skipped": local["skipped"],
        "user_memory": found["user_memory"],
        "requests": 0,
    }
    outcome = {"ok": True, "plan": plan, "result": None, "graph_lag": ""}
    if dry_run or not files:
        return outcome
    with _locked(where) as acquired:
        if not acquired:
            return _problem(
                "already_running",
                "an import of this project's memory files is running (the automatic import "
                "of a session start, or another command); run it again when that finished",
            )
        if where["state"]:
            import _code_review

            # The anchors are read from the graph: load a tree edited since the last index.
            try:
                outcome["graph_lag"] = _code_review._refresh_graph(
                    where["state"], rt, _code_review.REFRESH_TIMEOUT_SECONDS, opener
                )
            except Exception as exc:
                outcome["graph_lag"] = str(exc)[:160]
        answer = send(rt, build_request(where, files, use_llm), opener=opener)
        plan["requests"] = 1
        if not answer["ok"]:
            return {**answer, "plan": plan}
        outcome["result"] = answer["result"]
        if sources:
            write_record(where, record, files, sources, use_llm)
    return outcome


def _problem(code: str, message: str) -> dict:
    return _code_analysis._failure(code, "Cognee %s: %s." % (FEATURE, message.rstrip(".")))


# -- The automatic import (SessionStart, detached) ------------------------------------------


def auto_enabled() -> bool:
    """The automatic import runs in coding mode unless ``COGNEE_MEMORY_FILES`` or
    ``COGNEE_CAPTURE`` turns it off. It sends file contents without being asked,
    so it follows the switch of automatic capture, in local and cloud mode alike."""
    import _coding_memory

    return (
        _coding_memory.enabled()
        and os.environ.get(ENV, "").strip().lower() not in _FALSE
        and _capture_policy.capture_enabled()
    )


def spawn_auto(cwd: str) -> bool:
    """Start the detached automatic import (called by SessionStart); never raises."""
    from _plugin_common import hook_log

    try:
        if not auto_enabled():
            return False
        subprocess.Popen(
            [
                sys.executable,
                os.path.join(os.path.dirname(os.path.abspath(__file__)), "cognee-import-memory.py"),
                "--auto",
                cwd,
            ],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            env=os.environ.copy(),
            start_new_session=True,
            close_fds=True,
        )
        return True
    except Exception as exc:
        hook_log("memory_files_spawn_failed", {"error": str(exc)[:200]})
        return False


def _fingerprint(files: list, where: dict) -> dict:
    return {"files": _hashes(files, "repo"), "code_dataset": where["code_dataset"]}


def auto_import(cwd: str, rt: dict, *, opener=None) -> dict:
    """Import when the repository's memory files differ from the last import.

    ``{"imported": True, "totals", ...}``, ``{"imported": False, "skipped":
    reason}`` or ``{"imported": False, "failed": code, "error"}``. Never the
    user's own auto-memory. The model step is the one of the last import of
    this project (on, unless a manual import said ``--no-llm``).
    """
    if not auto_enabled():
        return {"imported": False, "skipped": "off"}
    root = _code_graph.git_repo_root(cwd)
    if not root:
        return {"imported": False, "skipped": "not_a_repository"}
    where = target(root, rt)
    local = read(discover(root))
    record = load_record(where)
    files = local["files"] + deleted(where, record, local["files"], ("repo",))
    if not files:
        return {"imported": False, "skipped": "no_files"}
    current = _fingerprint(local["files"], where)
    if current == {"files": record.get("files"), "code_dataset": record.get("code_dataset")}:
        return {"imported": False, "skipped": "unchanged"}
    if current == record.get("refused"):
        return {"imported": False, "skipped": "refused_before"}
    use_llm = record.get("use_llm", True) is not False
    with _locked(where) as acquired:
        if not acquired:
            return {"imported": False, "skipped": "already_running"}
        if where["state"]:
            import _code_review

            _code_review._refresh_graph(
                where["state"], rt, _code_review.REFRESH_TIMEOUT_SECONDS, opener
            )
        answer = send(rt, build_request(where, files, use_llm), opener=opener)
        if not answer["ok"]:
            if answer.get("status") in _REFUSALS:
                import _coding_memory

                _coding_memory._write_json(record_path(where), {**record, "refused": current})
            return {
                "imported": False,
                "failed": answer["code"],
                "error": " ".join(str(answer["message"]).split())[:200],
            }
        write_record(where, record, files, ("repo",), use_llm)
    result = answer["result"]
    return {
        "imported": True,
        "files": len(files),
        "stamped": bool(result.get("stamped")),
        "llm_calls": int(result.get("llm_calls") or 0),
        "totals": result["totals"],
    }


# -- The report --------------------------------------------------------------------------

_FILE_COUNTS = ("found", "stored", "replaced", "relocated", "unchanged", "duplicates", "removed")
_DROP_REASONS = {
    "import": "an @path import line",
    "link_only": "links only",
    "fragment": "a single word",
    "code_block": "a code block with no statement before it",
    "table": "a table with no statement before it",
    "not_a_lesson": "the model judged it no lesson",
}


def _plural(count: int, word: str) -> str:
    return "%d %s%s" % (count, word, "" if count == 1 else "s")


def _lines(lines) -> str:
    start, end = (list(lines) + [0, 0])[:2]
    return str(start) if start == end else "%s-%s" % (start, end)


def _places(sources) -> str:
    return ", ".join("%s:%s" % (s.get("file"), _lines(s.get("lines") or [])) for s in sources or [])


def _destination(plan: dict) -> str:
    scope = ", ".join(plan["project_node_sets"]) or "none"
    stamps = (
        "stamped against the code dataset %s (repository %s)" % (plan["code_dataset"], plan["repo"])
        if plan["code_dataset"]
        else "not stamped"
    )
    return "dataset %s, project scope %s, %s" % (plan["dataset"], scope, stamps)


def _sent_lines(plan: dict) -> list:
    """What was (or would be) sent, what was redacted in it and what was left out."""
    files = plan["files"]
    redacted = sum(entry["redacted"] for entry in files)
    private = sum(entry["private"] for entry in files)
    lines = [
        "Redacted before sending: %s, %s."
        % (_plural(redacted, "secret"), _plural(private, "private span"))
    ]
    gone = [entry["path"] for entry in files if entry.get("deleted")]
    if gone:
        lines.append(
            "Deleted since the last import, sent empty so their lessons are removed (%d): %s."
            % (len(gone), ", ".join(gone))
        )
    memory = plan.get("user_memory")
    if memory and not memory["found"]:
        lines.append("Your Claude Code auto-memory: none at %s." % memory["directory"])
    if plan["skipped"]:
        lines += ["", "Not sent (%d)" % len(plan["skipped"])]
        lines += ["- %s: %s" % (entry["path"], entry["reason"]) for entry in plan["skipped"]]
    return lines


def dry_run_report(plan: dict) -> str:
    files = plan["files"]
    name = os.path.basename(plan["repo_root"])
    if not files:
        lines = ["Cognee memory import (dry run) for %s: no memory files found." % name]
        return "\n".join(lines + _sent_lines(plan)[1:])
    lines = [
        "Cognee memory import (dry run, nothing was sent) for %s: would send %s, %d bytes, "
        "in 1 request to %s."
        % (
            name,
            _plural(len(files), "file"),
            sum(entry["bytes"] for entry in files),
            plan["service_url"],
        ),
        "Into: %s. Model step: %s."
        % (_destination(plan), "on" if plan["use_llm"] else "off (--no-llm)"),
    ]
    if plan["not_indexed"]:
        lines.append("Not indexed: " + plan["not_indexed"])
    lines += ["", "Files"]
    for entry in files:
        note = []
        if entry["source"] == "user":
            note.append("your Claude Code auto-memory")
        if entry.get("deleted"):
            note.append("deleted, sent empty")
        if entry["redacted"] or entry["private"]:
            note.append(
                "%s and %s redacted"
                % (
                    _plural(entry["redacted"], "secret"),
                    _plural(entry["private"], "private span"),
                )
            )
        lines.append(
            "- %s: %d bytes, %s%s"
            % (
                entry["path"],
                entry["bytes"],
                _plural(entry["lines"], "line"),
                " (%s)" % "; ".join(note) if note else "",
            )
        )
    lines += ["", *_sent_lines(plan)]
    lines += [
        "",
        "Statements are counted by the server, which splits the files: a dry run lists "
        "files and sizes only.",
    ]
    return "\n".join(lines)


def _anchor_line(anchor: dict) -> str:
    where = "%s%s" % (anchor.get("kind"), ", " + anchor["file"] if anchor.get("file") else "")
    return "    -> %s (%s): %s %s, %s%s" % (
        anchor.get("name"),
        where,
        anchor.get("evidence"),
        json.dumps(str(anchor.get("matched") or "")),
        "stamped" if anchor.get("stamp") == "stamped" else "no stamp",
        ", AMBIGUOUS name (the model chose among several)" if anchor.get("ambiguous") else "",
    )


def _lesson_lines(lesson: dict, stamped: bool) -> list:
    lines = [
        "- [%s%s] %s (%s)"
        % (
            lesson.get("lesson_type") or "?",
            ", replaced" if lesson.get("status") == "replaced" else "",
            lesson.get("statement"),
            _places(lesson.get("sources")),
        )
    ]
    if not stamped:
        return lines
    anchors = lesson.get("anchors") or []
    lines += [_anchor_line(anchor) for anchor in anchors] or ["    not anchored to code"]
    for entry in lesson.get("ambiguous") or []:
        candidates = entry.get("candidates") or []
        lines.append(
            "    AMBIGUOUS: %s names %s, none chosen: %s"
            % (entry.get("reference"), _plural(len(candidates), "symbol"), ", ".join(candidates))
        )
    if lesson.get("unresolved"):
        lines.append(
            "    possibly out of date: %s"
            % ", ".join(str(entry.get("reference")) for entry in lesson["unresolved"])
        )
    return lines


def report(outcome: dict) -> str:
    """The import as text a person can audit. Lessons stored or replaced are
    listed with their anchors; relocated and unchanged ones are counted."""
    plan, result = outcome["plan"], outcome["result"]
    name = os.path.basename(plan["repo_root"])
    if result is None:
        lines = ["Cognee memory import for %s: no memory files found, nothing was sent." % name]
        return "\n".join(lines + _sent_lines(plan)[1:])
    totals = result["totals"]
    stamped = bool(result.get("stamped"))
    lessons = [lesson for lesson in result.get("lessons") or [] if isinstance(lesson, dict)]
    lines = [
        "Cognee memory import for %s: %s, %s, in %s."
        % (
            name,
            _plural(len(plan["files"]), "file"),
            _plural(int(totals.get("found") or 0), "statement"),
            _plural(plan["requests"], "request"),
        ),
        "Into: %s." % _destination(plan),
    ]
    if plan["not_indexed"]:
        lines.append("Not stamped: " + plan["not_indexed"])
    if outcome.get("graph_lag"):
        lines.append(
            "Code graph refresh: %s; anchors were read from the graph as last indexed."
            % outcome["graph_lag"]
        )

    lines += ["", "Files"]
    for entry in result.get("files") or []:
        lines.append(
            "- %s: %s, dropped %d"
            % (
                entry.get("path"),
                ", ".join("%s %d" % (key, int(entry.get(key) or 0)) for key in _FILE_COUNTS),
                len(entry.get("dropped") or []),
            )
        )

    fresh = [lesson for lesson in lessons if lesson.get("status") in ("stored", "replaced")]
    lines += ["", "Stored or replaced (%d)" % len(fresh)]
    lines += [line for lesson in fresh for line in _lesson_lines(lesson, stamped)] or ["- none"]
    quiet = {
        status: sum(1 for lesson in lessons if lesson.get("status") == status)
        for status in ("relocated", "unchanged")
    }
    if quiet["relocated"] or quiet["unchanged"]:
        lines.append(
            "Not listed: %d relocated (only the place in the file changed), %d unchanged; "
            "--json lists every lesson." % (quiet["relocated"], quiet["unchanged"])
        )

    stale = [(lesson, entry) for lesson in lessons for entry in lesson.get("unresolved") or []]
    lines += ["", "Possibly out of date (%d)" % len(stale)]
    if not stamped:
        lines.append("- not checked: without a code graph no reference can be checked")
    elif not stale:
        lines.append("- none: every code reference the files name is in the code graph")
    else:
        lines.append("The files name code the code graph does not hold (every lesson, new or not):")
    for lesson, entry in stale:
        lines.append(
            "- %s (%s): %s" % (entry.get("reference"), entry.get("kind"), entry.get("reason"))
        )
        lines.append("    %s: %s" % (_places(lesson.get("sources")), lesson.get("statement")))

    removed = result.get("removed") or []
    if removed:
        lines += ["", "Removed (%d): statements that are in their file no more" % len(removed)]
        lines += [
            "- %s (was %s)" % (entry.get("statement"), _places(entry.get("sources")))
            for entry in removed
        ]

    dropped = [
        (entry.get("path"), block)
        for entry in result.get("files") or []
        for block in entry.get("dropped") or []
    ]
    lines += ["", "Dropped (%d): blocks that became no lesson" % len(dropped)]
    lines += [
        "- %s:%s (%s): %s"
        % (
            path,
            _lines(block.get("lines") or []),
            _DROP_REASONS.get(block.get("reason"), block.get("reason")),
            " ".join(str(block.get("text") or "").split()),
        )
        for path, block in dropped
    ] or ["- none"]

    lines += ["", *_sent_lines(plan)]
    lines += [
        "",
        "Totals: %s; %s, %d with a stamp, %s; %s."
        % (
            ", ".join(
                "%s %d" % (key, int(totals.get(key) or 0))
                for key in ("files", *_FILE_COUNTS, "dropped")
            ),
            _plural(int(totals.get("lessons") or 0), "lesson"),
            int(totals.get("stamped_lessons") or 0),
            _plural(int(totals.get("stamps") or 0), "stamp"),
            _plural(int(totals.get("unresolved") or 0), "unresolved reference"),
        ),
    ]
    calls = int(result.get("llm_calls") or 0)
    if not result.get("llm_enabled"):
        model = "off (--no-llm): types read from the wording, only explicit anchors kept"
    elif calls:
        model = "ran (%s)" % _plural(calls, "call")
    else:
        model = "on, not needed (no statement was new or changed)"
    lines.append("Model step: %s." % model)
    return "\n".join(lines)
