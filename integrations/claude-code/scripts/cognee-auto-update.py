#!/usr/bin/env python3
"""Update the cognee-memory plugin in the background (``_update_check.run_auto_update``).

Started detached by session-start when the update check has found a newer
version of an install from the ``cognee`` marketplace; never by a person.
Usage: ``cognee-auto-update.py <version>``.
"""

from __future__ import annotations

import sys


def main() -> int:
    latest = sys.argv[1].strip() if len(sys.argv) > 1 else ""
    if not latest:
        return 2
    try:
        from _plugin_common import hook_log, run_auto_update
    except Exception:
        return 1
    try:
        record = run_auto_update(latest)
    except Exception as exc:
        hook_log("auto_update_failed", {"version": latest, "error": str(exc)[:200]})
        return 1
    return 0 if record.get("status") in ("updated", None) else 1


if __name__ == "__main__":
    sys.exit(main())
