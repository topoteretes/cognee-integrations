#!/usr/bin/env bash
# Import the project's hand-written memory files (CLAUDE.md, AGENTS.md, ...)
# into Cognee as coding lessons stamped onto the code they are about.
#
# Usage:
#   cognee-import-memory.sh [--dry-run] [--no-llm] [--include-user-memory] [--json] [<file>...]
#
# The import itself is cognee-import-memory.py (its docstring has the flags);
# this wrapper keeps the path the skills and the docs use.

set -euo pipefail

SELF_DIR="$(cd "$(dirname "${BASH_SOURCE[0]:-$0}")" >/dev/null 2>&1 && pwd)"
exec python3 "${SELF_DIR}/cognee-import-memory.py" "$@"
