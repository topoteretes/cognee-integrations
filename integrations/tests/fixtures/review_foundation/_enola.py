"""The plugin's own ``_enola`` with what SDK-2026a adds to it: ``index_state``.

Everything else is the real module, loaded from the plugin's scripts folder. The
refresh is recorded and not sent: the tests have no server.
"""

import hashlib
import importlib.util
import os

from _fake import config, record

_spec = importlib.util.spec_from_file_location(
    "_enola_of_the_plugin", os.path.join(os.environ["REVIEW_TEST_SCRIPTS"], "_enola.py")
)
_real = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_real)
globals().update({name: value for name, value in vars(_real).items() if not name.startswith("__")})


def request_enola_refresh(checkout) -> bool:
    record("refresh", checkout=str(checkout))
    return True


def index_state(checkout, files) -> dict:
    """``index``: ``current`` (the default), ``behind`` or ``error``."""
    mode = config().get("index", "current")
    record("index_state", files=list(files))
    hashes = {}
    for path in files:
        full = path if os.path.isabs(path) else os.path.join(checkout, path)
        try:
            with open(full, "rb") as stream:
                current = hashlib.sha256(stream.read()).hexdigest()
        except OSError:
            current = None
        hashes[path] = current if mode == "current" else "0" * 64
    return {
        "hashes": hashes,
        "refreshing": mode == "behind",
        "last_error": "snapshot failed" if mode == "error" else None,
    }
