"""Every log line is stamped to the millisecond, by one helper (SDK-2022)."""

from __future__ import annotations

import re
from datetime import datetime

import pytest

STAMP = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}\+00:00")
# A ts written by hand in whole seconds: what the helper replaced.
BY_HAND = re.compile(
    r'(?:"ts":|\bts =)\s*'
    r'(?:\w+\.now\(.*timespec="seconds"|time\.strftime\(|__import__\("datetime"\))'
    r'|strftime\("%Y-%m-%dT%H:%M:%S(?:\+00:00|Z|%z)"'
)


def test_the_stamp_is_utc_to_the_millisecond(suite, isolated_modules):
    logfiles = isolated_modules(suite, "_logfiles")
    stamp = logfiles.log_stamp(1796809395.4821)
    assert STAMP.fullmatch(stamp)
    assert stamp == "2026-12-09T09:43:15.482+00:00"
    assert logfiles.log_stamp(59.9996) == "1970-01-01T00:01:00.000+00:00", "the carry"
    assert datetime.fromisoformat(stamp).timestamp() == pytest.approx(1796809395.482)
    assert STAMP.fullmatch(logfiles.log_stamp())


def test_no_script_stamps_a_log_line_by_hand(suite):
    found = [
        f"{path.name}:{number}"
        for path in sorted(suite.scripts_dir.glob("*.py"))
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1)
        if BY_HAND.search(line)
    ]
    assert not found, f"use _logfiles.log_stamp(): {found}"
