#!/usr/bin/env bash
# Build a test plan for the current change from the repository's code graph.
#
# Usage:
#   cognee-test-plan.sh [<base-ref>] [--budget <seconds>] [--json]
#
# The plan itself is cognee-test-plan.py (its docstring has the flags); this
# wrapper keeps the path the skills and the docs use.

set -euo pipefail

SELF_DIR="$(cd "$(dirname "${BASH_SOURCE[0]:-$0}")" >/dev/null 2>&1 && pwd)"
exec python3 "${SELF_DIR}/cognee-test-plan.py" "$@"
