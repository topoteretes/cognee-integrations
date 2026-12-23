#!/usr/bin/env bash
# Index a code repository into Cognee's code graph (enola pipeline).
#
# Usage:
#   cognee-index-repo.sh <repo-path-or-git-url> [--server <url> [--expect-server local|remote]] [--branch <name>] [--dataset <name>] [--index-vectors] [--wait <seconds>]
#   cognee-index-repo.sh <repo-path> [--server <url> [--expect-server local|remote]] --decline
#
# <repo-path-or-git-url>: a local repository path or a remote git URL (the
#                         server shallow-clones it). A local server reads the
#                         path in place. A remote server (Cognee Cloud) cannot
#                         read this disk, so for a path it is sent the
#                         checkout's git remote as an https URL and clones
#                         that: no file is uploaded, no local credential is
#                         sent, and a checkout with no remote is an error.
# --branch:        the branch to index instead of the remote's default. For a
#                  repository the server clones: a git URL, or a path on a
#                  remote server. A path that the server reads in place is
#                  indexed as it is checked out, so there it is an error. Each
#                  branch gets its own dataset. A checkout indexed at a branch
#                  keeps it (refreshes, and runs without --branch) until another
#                  one is named. Needs a server with cognee 1.6.18 or later; an
#                  older one is an error, never a silent default branch.
# --decline:       index nothing; record that this repository must not be
#                  offered for indexing at session start again (per kind of
#                  server: declining Cognee Cloud leaves a local server free
#                  to ask). Indexing the repository later lifts it.
# --dataset:       target dataset (default: codebase-<repo-name>-<digest> —
#                  one narrow dataset per repo keeps CODE searches fast. The
#                  digest is the indexed path: two checkouts often share a
#                  basename, and letting them share a dataset would let each
#                  ingestion's stale-node sweep delete the other's nodes. The
#                  resulting name is printed on success, and cognee-search.sh
#                  --code resolves it from the checkout automatically).
# --index-vectors: also embed the extracted code facts so semantic search can
#                  see them (needs an embedding provider; default off — the
#                  code graph itself needs no LLM/embedding calls; first lessons,
#                  in coding memory, do use the server's model). Automatic
#                  refreshes keep it, and embed only the facts that changed.
# --server:        the Cognee server to index on, instead of the one the
#                  environment names (COGNEE_BASE_URL, then
#                  COGNEE_LOCAL_API_URL). The session-start question passes the
#                  server it named, so a yes indexes there and nowhere else. A
#                  graph belongs to the server it was built on.
# --expect-server: "local" or "remote", what the question told the user about
#                  how the server reads the repository (in place, or by cloning
#                  its remote). The command stops, changing nothing, when it
#                  would read it the other way.
# --wait:          seconds to poll the code_graph_pipeline status before
#                  returning (default 0: submit in background and return).
#
# Requires a Cognee server >= 1.5.3. There is deliberately NO CLI fallback:
# an unreachable server prints UNREACHABLE and nothing is submitted.
#
# Indexing a repo here is also the opt-in for automatic freshness, and what
# "fresh" means depends on how the server reads the code:
#   * local path  -> the server reads the working tree in place, so the graph
#     includes uncommitted and untracked changes. The plugin records a git
#     fingerprint and re-submits in the background after any turn that changed
#     a file, keeping the graph current per turn.
#   * git URL     -> the server clones the repo and can only ever see PUSHED
#     commits on the default branch (or on the one --branch names). Local
#     edits are invisible to it, so the
#     plugin does NOT re-submit these on edits (a re-pull would change
#     nothing). A checkout indexed on a remote server is re-submitted at the
#     next session start after a push; a bare URL advances when you re-run
#     this command. Normal behavior, but the results look identical to the
#     local case, so it is worth saying out loud when answering from a
#     cloud-indexed graph.

set -euo pipefail

REPO="${1:-}"
DATASET=""
INDEX_VECTORS="false"
WAIT_SECONDS="0"
COMMAND="index"
SERVER=""
EXPECTED_SERVER=""
BRANCH=""

shift || true
while [ $# -gt 0 ]; do
    case "$1" in
        --dataset|-d)
            shift
            DATASET="${1:-}"
            ;;
        --branch|-b)
            shift
            BRANCH="${1:-}"
            if [ -z "$BRANCH" ]; then
                echo "Error: --branch needs a branch name" >&2
                exit 1
            fi
            ;;
        --index-vectors)
            INDEX_VECTORS="true"
            ;;
        --wait)
            shift
            WAIT_SECONDS="${1:-0}"
            ;;
        --decline)
            COMMAND="decline"
            ;;
        --server)
            shift
            SERVER="${1:-}"
            ;;
        --expect-server)
            shift
            EXPECTED_SERVER="${1:-}"
            ;;
        *)
            ;;
    esac
    shift || true
done

PLUGIN_DIR="${HOME}/.cognee-plugin/claude-code"
SELF_DIR="$(cd "$(dirname "${BASH_SOURCE[0]:-$0}")" >/dev/null 2>&1 && pwd)"
runtime_json="$(python3 - <<'PY' "${PLUGIN_DIR}" "${SELF_DIR}" "${SERVER}" 2>/dev/null || true
import json
import pathlib
import sys

plugin_dir = pathlib.Path(sys.argv[1])
import os
# One-time config from ~/.cognee/.env (shell exports still win).
sys.path.insert(0, sys.argv[2])
try:
    from _env_file import load_env_file
    load_env_file()
except Exception:
    pass
service_url = (sys.argv[3] or os.environ.get("COGNEE_BASE_URL") or os.environ.get("COGNEE_LOCAL_API_URL") or "http://localhost:8011").strip()
api_key = (os.environ.get("COGNEE_API_KEY") or "").strip()

if not api_key:
    cache_path = plugin_dir.parent / "api_key.json"
    if cache_path.exists():
        try:
            cache = json.loads(cache_path.read_text())
            if isinstance(cache, dict):
                key = str(cache.get("api_key") or "").strip()
                cached_url = str(cache.get("base_url") or "").strip().rstrip("/")
                if key and (not cached_url or cached_url == service_url.rstrip("/")):
                    api_key = key
        except Exception:
            pass

print(json.dumps({"service_url": service_url, "api_key": api_key}))
PY
)"

SERVICE_URL="$(python3 - <<'PY' "${runtime_json}" 2>/dev/null || true
import json, sys
try:
    print((json.loads(sys.argv[1] or "{}").get("service_url") or "").strip())
except Exception:
    pass
PY
)"
API_KEY="$(python3 - <<'PY' "${runtime_json}" 2>/dev/null || true
import json, sys
try:
    print((json.loads(sys.argv[1] or "{}").get("api_key") or "").strip())
except Exception:
    pass
PY
)"

[ -z "$SERVICE_URL" ] && SERVICE_URL="${SERVER:-${COGNEE_BASE_URL:-${COGNEE_LOCAL_API_URL:-http://localhost:8011}}}"
[ -z "$API_KEY" ] && API_KEY="${COGNEE_API_KEY:-}"

if [ -z "$REPO" ]; then
    echo "Error: no repository path or git URL provided" >&2
    echo "Usage: cognee-index-repo.sh <repo-path-or-git-url> [--server <url> [--expect-server local|remote]] [--branch <name>] [--dataset <name>] [--index-vectors] [--wait <seconds>] | <repo-path> [--server <url>] --decline" >&2
    exit 1
fi

RESULT="$(python3 "${SELF_DIR}/_code_graph.py" "$SERVICE_URL" "$API_KEY" "$COMMAND" "$REPO" "$DATASET" "$INDEX_VECTORS" "$WAIT_SECONDS" "$EXPECTED_SERVER" "$BRANCH" || true)"

if [ -n "$RESULT" ] && [ "$RESULT" != "UNREACHABLE" ]; then
    printf '%s\n' "$RESULT"
else
    echo "[cognee-index-repo] server unreachable at ${SERVICE_URL} — nothing was submitted. Start the server (new session) or fix COGNEE_BASE_URL, then re-run." >&2
    echo "UNREACHABLE"
    exit 1
fi
