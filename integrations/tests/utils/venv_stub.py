"""A plugin venv whose python stands in for the real one (SDK-2156).

Importing ``_plugin_common`` re-execs a hook under ``~/.cognee-plugin/venv``'s
python once that exists. The stand-in writes down how many bytes it got on stdin,
one line for each start, so a test can tell a hook that re-execed with its payload
from one that re-execed after reading it. POSIX only: it is a shell script, and on
Windows ``os.execv`` starts a new process instead (SDK-1010).
"""

from __future__ import annotations

import shlex
import stat
import sys
from pathlib import Path


def install_venv_stub(home: Path, *, run: bool) -> Path:
    """Put the stand-in at ``home``'s plugin venv; return the file it writes to.

    With ``run``, it then goes on as this test's interpreter, with the same arguments
    and the same stdin, so the hook runs to its end in the venv's place. Without, it
    exits at once.
    """
    python = home / ".cognee-plugin" / "venv" / "bin" / "python"
    python.parent.mkdir(parents=True, exist_ok=True)
    received = home / "venv-stdin.txt"
    lines = [
        "#!/bin/sh",
        'saved="$(mktemp)"',
        'cat > "$saved"',
        'wc -c < "$saved" | tr -d " " >> ' + shlex.quote(str(received)),
        # The saved payload becomes stdin, and the file is not left behind.
        'exec < "$saved"',
        'rm -f "$saved"',
        'exec {} "$@"'.format(shlex.quote(sys.executable)) if run else "exit 0",
    ]
    python.write_text("\n".join(lines) + "\n", encoding="utf-8")
    python.chmod(python.stat().st_mode | stat.S_IEXEC)
    return received


def read_starts(received: Path) -> list:
    """The bytes of stdin the stand-in got, for each time a hook re-execed into it."""
    if not received.exists():
        return []
    return [int(line) for line in received.read_text(encoding="utf-8").split()]
