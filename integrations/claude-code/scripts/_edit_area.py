"""Whether the edits area runs (SDK-2026a), from the environment alone.

The hooks of the edits area start at every edit and every Bash command of every
session. They ask this module first, which loads nothing else, so that a session
without coding memory pays for the start of the process only. A test holds it to
``config.coding_memory_enabled`` and ``config.coding_area_enabled("edits")``.
"""

from __future__ import annotations

import os

_ON, _OFF = ("1", "true", "yes", "on"), ("0", "false", "no", "off")


def is_coding_memory_on() -> bool:
    return os.environ.get("COGNEE_CODING_MEMORY", "").strip().lower() in _ON


def is_area_on() -> bool:
    """True with coding memory on, unless ``COGNEE_CODING_EDITS`` switches the area off."""
    area = os.environ.get("COGNEE_CODING_EDITS", "").strip().lower()
    return is_coding_memory_on() and area not in _OFF
