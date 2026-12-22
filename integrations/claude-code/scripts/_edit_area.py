"""Whether the edits area runs (SDK-2026a), from the environment and ``~/.cognee/.env``.

The hooks of the edits area start at every edit and every Bash command of every
session. They ask this module first, which loads the settings file and nothing else
of the plugin, so that a session without coding memory pays for the start of the
process and one small file. A test holds it to ``config.coding_memory_enabled`` and
``config.coding_area_enabled("edits")``, wherever the settings are.
"""

from __future__ import annotations

import os

from _env_file import load_env_file

# As ``_plugin_common`` does at import, which these hooks have not loaded yet: without
# it, coding memory set in ``~/.cognee/.env`` alone left the edits area off while the
# other areas ran. A real export still wins, and the file is read once per process.
load_env_file()

_ON, _OFF = ("1", "true", "yes", "on"), ("0", "false", "no", "off")


def is_coding_memory_on() -> bool:
    return os.environ.get("COGNEE_CODING_MEMORY", "").strip().lower() in _ON


def is_area_on() -> bool:
    """True with coding memory on, unless ``COGNEE_CODING_EDITS`` switches the area off."""
    area = os.environ.get("COGNEE_CODING_EDITS", "").strip().lower()
    return is_coding_memory_on() and area not in _OFF
