"""Whether the edits area runs (SDK-2026a), from the environment and the env file.

The hooks of the edits area start at every edit and every Bash command of every
session. They ask this module first, which loads only the env file (whose
``COGNEE_BASE_URL`` decides whether coding memory is on by default), so that a
session without coding memory pays for little more than the start of the process.
A test holds it to ``config.coding_memory_enabled`` and
``config.coding_area_enabled("edits")``.
"""

from __future__ import annotations

import os

_OFF = ("0", "false", "no", "off")


def is_coding_memory_on() -> bool:
    from _env_file import coding_memory_on, load_env_file

    load_env_file()
    return coding_memory_on()


def is_area_on() -> bool:
    """True with coding memory on, unless ``COGNEE_CODING_EDITS`` switches the area off."""
    if not is_coding_memory_on():  # loads the env file, which may set the switch below
        return False
    return os.environ.get("COGNEE_CODING_EDITS", "").strip().lower() not in _OFF
