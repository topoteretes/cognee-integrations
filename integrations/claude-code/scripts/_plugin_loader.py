"""Load the common hook module after reading stdin without re-executing the hook.

`cognee_search.py` also guards `_plugin_common._reexec_into_venv` during import.
"""

from __future__ import annotations

import os


def load_plugin_common_without_reexec():
    """Import the common module from a hook that has already consumed its input."""
    previous = os.environ.get("COGNEE_PLUGIN_IN_VENV")
    os.environ["COGNEE_PLUGIN_IN_VENV"] = "1"
    try:
        import _plugin_common
    finally:
        if previous is None:
            os.environ.pop("COGNEE_PLUGIN_IN_VENV", None)
        else:
            os.environ["COGNEE_PLUGIN_IN_VENV"] = previous
    return _plugin_common
