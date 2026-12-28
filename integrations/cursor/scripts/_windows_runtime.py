"""Choose an installed Windows server Python that keeps listening after WinError 64."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

WINDOWS = sys.platform == "win32"
FIXED = (3, 14, 11)
PREFERRED = ">=3.14.11,<3.15"
UPGRADE_DIR = "venv-win314"


def active_dir(root: Path) -> Path:
    """Only use the sibling venv once the installer has published it atomically."""
    if WINDOWS:
        candidate = root / UPGRADE_DIR / "Scripts" / "python.exe"
        if candidate.is_file():
            try:
                ready = json.loads((root / "venv-ready.json").read_text(encoding="utf-8"))
                # Never execute an arbitrary path read from the marker.
                if isinstance(ready, dict) and ready.get("python") == str(candidate):
                    return candidate.parent.parent
            except (OSError, ValueError):
                pass
    return root / "venv"


def fixed(version: tuple) -> bool:
    return FIXED <= version < (3, 15)


def _output(cmd: list[str]) -> str:
    try:
        return subprocess.run(
            cmd,
            check=True,
            env={
                **os.environ,
                "UV_PYTHON_DOWNLOADS": "never",
                "PYTHON_MANAGER_AUTOMATIC_INSTALL": "false",
            },
            cwd=str(Path.home()),
            capture_output=True,
            text=True,
            timeout=15,
        ).stdout.strip()
    except (OSError, subprocess.SubprocessError, UnicodeError):
        return ""


def version(python: Path) -> tuple:
    """Read the actual interpreter version, including the patch level."""
    if not python.is_file():
        return ()
    if python == Path(sys.executable):
        return tuple(sys.version_info[:3])
    raw = _output([str(python), "-I", "-c", "import sys; print('%d.%d.%d' % sys.version_info[:3])"])
    return tuple(map(int, raw.split("."))) if re.fullmatch(r"\d+\.\d+\.\d+", raw) else ()


def _candidates(uv: str, override: str):
    if uv:
        # Search the user's uv installations too. Setup normally points uv at
        # the plugin's old private Python directory. Discovery must not install.
        yield _output([uv, "python", "find", "--system", override or PREFERRED])
    if override:
        yield shutil.which(override) or ""
        return
    yield sys.executable
    for name in ("python3.14", "python3", "python"):
        yield shutil.which(name) or ""
    launcher = shutil.which("py")
    if launcher:
        # Listing is safe with both Windows launchers. Running py -3.14 can
        # download a missing interpreter with the newer install manager.
        for line in _output([launcher, "-0p"]).splitlines():
            match = re.search(r"([a-z]:\\.*\\python\.exe)\s*$", line, re.IGNORECASE)
            if match:
                yield match[1]


def preferred(uv: str) -> str:
    """An installed patched interpreter, or leave the supported range in effect."""
    seen = set()
    for candidate in _candidates(uv, os.getenv("COGNEE_PLUGIN_PYTHON", "")):
        if candidate and candidate not in seen:
            seen.add(candidate)
            if fixed(version(Path(candidate))):
                return candidate
    return ""


def verified(python: Path, cognee: str, drivers: list[str]) -> bool:
    """Before publishing, require the patch, the chosen release and its configured drivers."""
    if not fixed(version(python)):
        return False
    probe = (
        "import sys, uvicorn\n"
        "from importlib.metadata import version\n"
        "for name in sys.argv[1:]: version(name)\n"
        "print(version('cognee'))"
    )
    return _output([str(python), "-I", "-c", probe, *drivers]) == cognee


def warning(venv: Path) -> str:
    """SessionStart must not wait for an interpreter probe or the boot worker."""
    if Path(sys.prefix) == venv:
        current = tuple(sys.version_info[:3])
    else:
        try:
            cfg = (venv / "pyvenv.cfg").read_text(encoding="utf-8")
        except (OSError, UnicodeError):
            return ""
        match = re.search(r"^version(?:_info)?\s*=\s*(\d+)\.(\d+)\.(\d+)", cfg, re.MULTILINE)
        if not match:
            return ""
        current = tuple(map(int, match.groups()))
    if fixed(current):
        return ""
    override = " Check COGNEE_PLUGIN_PYTHON." if os.getenv("COGNEE_PLUGIN_PYTHON") else ""
    return (
        f"Cognee's local server uses Python {'.'.join(map(str, current))}. "
        "On Windows a dropped connection can leave it unreachable. "
        "Install Python 3.14.11 or a later 3.14 release when possible. "
        f"After the server stops, start a new session.{override}"
    )
