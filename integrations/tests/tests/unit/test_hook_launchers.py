"""The Antigravity and Cursor hook launchers must pick a Python that runs."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

INTEGRATIONS_ROOT = Path(__file__).resolve().parents[3]
LAUNCHERS = {
    "antigravity": ("run-agy-hook", "agy_hook.py"),
    "cursor": ("run-cursor-hook", "cursor_hook.py"),
}


def _write_command(directory: Path, name: str, script: str) -> None:
    """Put a fake ``name`` command into ``directory``."""
    command = directory / name
    command.write_text(f"#!/bin/sh\n{script}\n", encoding="utf-8")
    command.chmod(0o755)


@pytest.mark.skipif(os.name == "nt", reason="POSIX launcher")
@pytest.mark.parametrize("plugin", sorted(LAUNCHERS))
@pytest.mark.parametrize(
    ("python3", "expected"),
    [("exit 49", "python"), (f'exec "{sys.executable}" "$@"', "python3"), (None, "python")],
    ids=["store-stub", "working", "missing"],
)
def test_posix_launcher_skips_a_python3_that_does_not_run(tmp_path, plugin, python3, expected):
    launcher_name, adapter = LAUNCHERS[plugin]
    launcher = tmp_path / launcher_name
    shutil.copy(INTEGRATIONS_ROOT / plugin / "scripts" / launcher_name, launcher)
    launcher.chmod(0o755)
    (tmp_path / adapter).write_text(
        "import os, sys\nprint(os.environ['PICKED'], sys.argv[1:], sys.stdin.read())\n",
        encoding="utf-8",
    )

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for tool in ("dirname", "sh"):
        (bin_dir / tool).symlink_to(shutil.which(tool))
    _write_command(bin_dir, "python", f'PICKED=python exec "{sys.executable}" "$@"')
    if python3 is not None:
        _write_command(bin_dir, "python3", f"export PICKED=python3\n{python3}")

    proc = subprocess.run(
        [str(launcher), "hook.py", "--stop"],
        input="payload",
        text=True,
        capture_output=True,
        env={"PATH": str(bin_dir)},
        timeout=30,
    )

    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() == f"{expected} ['hook.py', '--stop'] payload"
