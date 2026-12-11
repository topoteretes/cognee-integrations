"""Stand-in for SDK-2026a's ``_edits``: classify a turn's edits from their diff."""

import json
import os

from _fake import config, record
from _injection_ledger import atomic_json, session_dir


def classify_from_diff(session_id, prompt_id, checkout, paths) -> None:
    """Give each of ``paths`` the verdict ``verdicts`` names for its file name."""
    verdicts = config().get("verdicts", {})
    path = session_dir(session_id) / "edits.json"
    record_ = json.loads(path.read_text(encoding="utf-8"))
    for edit in record_[prompt_id]["edits"]:
        if edit["path"] in paths:
            edit["verdict"] = verdicts.get(os.path.basename(edit["path"]), "trivial")
            edit["reason"] = ""
    atomic_json(path, record_)
    record("classify_from_diff", paths=list(paths))
