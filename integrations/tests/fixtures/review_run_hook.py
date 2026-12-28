"""Run one hook script of the review (SDK-2028) with two parts of it replaced.

``python review_run_hook.py <script>``: as ``python <script>``, with the plugin's
real modules, against the fake server the test gives in ``COGNEE_BASE_URL``. Only
what the fake server cannot answer is replaced, as ``review-test.json`` in HOME says:

- ``verdicts`` (file name -> verdict): ``_edits.classify_from_diff`` gives each
  unknown edit of those files that verdict, through the real ``_edit_record``,
  instead of asking enola about its diff. ``classify_seconds`` makes it take that
  long, as a slow server does. The files it is told the index leaves out get
  ``not_indexed`` at once, as the real one records them without asking.
- ``stop_seconds``: the review's budget at one Stop, ``_review.STOP_SECONDS``.
"""

import json
import os
import runpy
import sys
import time
from pathlib import Path

script = os.path.abspath(sys.argv[1])
sys.argv = [script, *sys.argv[2:]]
sys.path.insert(0, os.path.dirname(script))

try:
    config = json.loads((Path.home() / "review-test.json").read_text(encoding="utf-8"))
except (OSError, ValueError):
    config = {}

if "verdicts" in config:
    import _edit_record
    import _edits

    def classify_from_diff(session_id, prompt_id, checkout, paths, seconds=None, left_out=()):
        left_out = set(map(str, left_out))
        if left_out:
            not_indexed = {"verdict": "unknown", "reason": "not_indexed", "users": []}
            found = {path: dict(not_indexed) for path in left_out}
            _edit_record.update_unknown_edits(session_id, prompt_id, found)
        paths = [path for path in map(str, paths) if path not in left_out]
        delay = float(config.get("classify_seconds") or 0)
        if delay:
            time.sleep(min(delay, seconds) if seconds is not None else delay)
            if seconds is not None and delay >= seconds:
                return  # out of time: the edits stay unknown, as the real one leaves them
        found = {
            path: {
                "verdict": config["verdicts"].get(os.path.basename(path), "trivial"),
                "reason": "",
                "users": [],
            }
            for path in paths
        }
        _edit_record.update_unknown_edits(session_id, prompt_id, found)

    _edits.classify_from_diff = classify_from_diff

if "stop_seconds" in config:
    import _review

    _review.STOP_SECONDS = float(config["stop_seconds"])

runpy.run_path(script, run_name="__main__")
