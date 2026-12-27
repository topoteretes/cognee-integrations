#!/usr/bin/env bash
# Store text in Cognee's permanent knowledge graph.
#
# Usage:
#   cognee-remember.sh <content> [--node-set <node_set>] [--dataset <dataset>]
#   cognee-remember.sh --file <path> [--node-set <node_set>] [--dataset <dataset>]
#
# --node-set: node set for categorization (default: user_context)
#             user_context | project_docs | agent_actions
#             In a session with a project node set (COGNEE_PROJECT_NODE_SET)
#             the memory is also saved under the project's tag.
# --dataset:  dataset name (default: this launch's active dataset); under
#             shared memory it resolves to the user's canonical copy, as a
#             dataset switch does
# --file:     upload a file under its REAL filename instead of inline text.
#             The extension is the server's routing signal: code files
#             (.py/.ts/.go/...) ride the zero-LLM code-graph route on
#             cognee >= 1.5.x; anything else flows through its normal loader.
#             With --file, positional <content> is not required.
#
# Configuration:
#   Resolves auth from env/api_key.json.
#   Dataset comes from this launch's record (follows a dataset switch), then
#   COGNEE_PLUGIN_DATASET, then agent_sessions.
#   Falls back to cognee-cli only if the server is unreachable.

set -euo pipefail

PLUGIN_DIR="${HOME}/.cognee-plugin/cursor"
SELF_DIR="$(cd "$(dirname "${BASH_SOURCE[0]:-$0}")" >/dev/null 2>&1 && pwd)"

# "auto" is not a dataset name: COGNEE_PLUGIN_DATASET=auto means the default
# dataset (SDK-1393), which is what an unset variable gives.
case "$(printf '%s' "${COGNEE_PLUGIN_DATASET:-}" | tr '[:space:]' ' ' | sed -e 's/^ *//' -e 's/ *$//' | tr '[:upper:]' '[:lower:]')" in
    auto) COGNEE_PLUGIN_DATASET="" ;;
esac
runtime_json="$(python3 - <<'PY' "${PLUGIN_DIR}" "${SELF_DIR}" 2>/dev/null || true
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
service_url = (os.environ.get("COGNEE_BASE_URL") or os.environ.get("COGNEE_LOCAL_API_URL") or "http://localhost:8011").strip()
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

dataset = (os.environ.get("COGNEE_PLUGIN_DATASET") or "").strip()
# ~/.cognee/.env (loaded above) can hold the reserved "auto" too: normalise as
# config.py does, so it never reaches a save or search as a dataset name.
try:
    from _plugin_common import configured_dataset_name
    dataset = configured_dataset_name(dataset)
except Exception:
    dataset = "" if dataset.lower() == "auto" else dataset
dataset_id = ""
session_id = ""
# The launch record wins (dataset chosen with switch-dataset.py, its canonical
# UUID under shared memory, the plugin-agent key the hooks use).
try:
    from _plugin_common import shell_runtime_overrides
    _rt = shell_runtime_overrides(service_url)
    dataset = _rt["dataset"] or dataset
    dataset_id = _rt["dataset_id"]
    api_key = _rt["api_key"] or api_key
    session_id = _rt.get("session_id") or ""
except Exception:
    pass

print(json.dumps({"service_url": service_url, "api_key": api_key, "dataset": dataset, "dataset_id": dataset_id, "session_id": session_id}))
PY
)"
DATASET_ID="$(python3 - <<'PY' "${runtime_json}" 2>/dev/null || true
import json, sys
try:
    print((json.loads(sys.argv[1] or "{}").get("dataset_id") or "").strip())
except Exception:
    pass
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
DATASET="$(python3 - <<'PY' "${runtime_json}" 2>/dev/null || true
import json, sys
try:
    print((json.loads(sys.argv[1] or "{}").get("dataset") or "").strip())
except Exception:
    pass
PY
)"
# The launch's own session and dataset: its project is what a project or agent
# memory is also saved under (_remember_http.project_node_sets), also when
# --dataset names another dataset below.
SESSION_ID="$(python3 - <<'PY' "${runtime_json}" 2>/dev/null || true
import json, sys
try:
    print((json.loads(sys.argv[1] or "{}").get("session_id") or "").strip())
except Exception:
    pass
PY
)"

[ -z "$SERVICE_URL" ] && SERVICE_URL="${COGNEE_BASE_URL:-${COGNEE_LOCAL_API_URL:-http://localhost:8011}}"
[ -z "$API_KEY" ] && API_KEY="${COGNEE_API_KEY:-}"
[ -z "$DATASET" ] && DATASET="${COGNEE_PLUGIN_DATASET:-agent_sessions}"
LAUNCH_DATASET="$DATASET"

# Parse arguments: content is first positional (unless --file leads); flags follow
CONTENT=""
NODE_SET="user_context"
FILE_PATH=""
DATASET_EXPLICIT=""

if [ "${1:-}" != "--file" ]; then
    CONTENT="${1:-}"
    shift || true
fi
while [ $# -gt 0 ]; do
    case "$1" in
        --node-set)
            shift
            NODE_SET="${1:-user_context}"
            ;;
        --dataset|-d)
            shift
            DATASET="${1:-$DATASET}"
            # "auto" is reserved for auto recall (SDK-1393): no save lands in a
            # dataset that could never be pinned afterwards.
            case "$(printf '%s' "$DATASET" | tr '[:space:]' ' ' | sed -e 's/^ *//' -e 's/ *$//' | tr '[:upper:]' '[:lower:]')" in
                auto)
                    echo "Error: 'auto' is reserved for auto recall, not a dataset name" >&2
                    exit 2
                    ;;
            esac
            # An explicit name wins over the launch's dataset; its canonical
            # UUID is resolved below, after every flag is read.
            DATASET_ID=""
            DATASET_EXPLICIT=1
            ;;
        --file)
            shift
            FILE_PATH="${1:-}"
            ;;
        *)
            ;;
    esac
    shift || true
done

if [ -n "$FILE_PATH" ] && [ ! -f "$FILE_PATH" ]; then
    echo "Error: --file path not found: $FILE_PATH" >&2
    exit 1
fi
if [ -z "$CONTENT" ] && [ -z "$FILE_PATH" ]; then
    echo "Error: no content provided" >&2
    exit 1
fi

# An explicit --dataset name resolves the way a dataset switch does: under
# shared memory, to the canonical copy the user owns (created if missing).
# Sent by name instead, the server would find or create an agent-owned copy
# of the same name that nobody else sees. Separated memory keeps the name.
if [ -n "$DATASET_EXPLICIT" ]; then
    DATASET_ID="$(python3 - <<'PY' "${SELF_DIR}" "${DATASET}" 2>/dev/null || true
import sys
sys.path.insert(0, sys.argv[1])
from _dataset_access import dataset_id
from _plugin_common import resolve_shared_dataset
# A UUID already addresses one dataset (_remember_http sends it as datasetId).
shared = {} if dataset_id(sys.argv[2]) else resolve_shared_dataset(sys.argv[2])
print(shared["dataset_id"] if shared.get("mode") == "shared" else "")
PY
)"
fi

# Server-first: POST to /api/v1/remember via _remember_http.py.
# UNREACHABLE → fall back to cognee-cli and warn.
# Any other result (ok or error) → authoritative; do not fall back.
RESULT="$(python3 "${SELF_DIR}/_remember_http.py" "$SERVICE_URL" "$API_KEY" "$CONTENT" "$DATASET" "$NODE_SET" "$FILE_PATH" "$DATASET_ID" "$SESSION_ID" "$LAUNCH_DATASET" || true)"

if [ -n "$RESULT" ] && [ "$RESULT" != "UNREACHABLE" ]; then
    # A save the server accepted gets the receipt instruction as its first line:
    # the answer ends with a logo-led "Saved to <dataset>" line, as a recall
    # ends with its credit.
    case "$RESULT" in
        *'"ok": true'*)
            RECEIPT_HEADER="$(python3 - <<'PY' "${SELF_DIR}" "${DATASET}" 2>/dev/null || true
import sys
sys.path.insert(0, sys.argv[1])
import _plugin_common
from _recall_text import credit_enabled, save_receipt_header
enabled = credit_enabled(_plugin_common.CITE_MEMORY_DEFAULT)
print(save_receipt_header(enabled, sys.argv[2]))
PY
)"
            [ -n "$RECEIPT_HEADER" ] && printf '%s\n' "$RECEIPT_HEADER"
            ;;
    esac
    printf '%s\n' "$RESULT"
elif [ -n "$FILE_PATH" ]; then
    # No CLI fallback for file uploads: the CLI path would re-read and rename
    # the content, losing the extension-based code routing this mode exists for.
    echo "[cognee-remember] server unreachable — file upload NOT stored; retry once the server is back" >&2
    echo "UNREACHABLE"
    exit 1
else
    echo "[cognee-remember] falling back to cognee-cli (degraded — server unreachable; verify the store succeeded once the server is back)" >&2
    # The server path sanitizes inside _remember_http.py; the CLI gets the same text.
    CONTENT="$(python3 "${SELF_DIR}/_capture_policy.py" "$CONTENT")" || exit 1
    uv run cognee-cli remember "$CONTENT" -d "$DATASET" --node-set "$NODE_SET" 2>/dev/null || true
fi
