"""Whether the edits area runs (SDK-2026a), from the environment and the env file.

The hooks of the edits area start at every edit and every Bash command of every
session. They ask this module first, which loads only the env file, so that a
session without the area pays for little more than the start of the process. The
area can refuse an edit, so it runs only when the user asked for it
(``_env_file.coding_area_requested``). A test holds this to
``config.coding_memory_enabled`` and ``config.coding_area_enabled("edits")``.
"""

from __future__ import annotations


def is_coding_memory_on() -> bool:
    from _env_file import coding_memory_on, load_env_file

    load_env_file()
    return coding_memory_on()


def is_area_on() -> bool:
    """True with coding memory on and the edits area asked for."""
    from _env_file import coding_area_requested

    # First: it loads the env file, which may set the switch that the second reads.
    return is_coding_memory_on() and coding_area_requested("edits")
