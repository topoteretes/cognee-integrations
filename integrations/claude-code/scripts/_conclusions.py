"""The list a Cognee subagent ends its answer with (SDK-2026a).

A subagent of the plugin reports what it concluded as data, not prose: a fenced
block named ``cognee-conclusions`` at the end of its answer, holding JSON::

    {"conclusions": [{"conclusion": "...", "command": "...", "output": "...",
                      "verdict": "problem"}],
     "lessons": ["<id of a lesson it used>"]}

``verdict`` is ``problem`` (a test showed it), ``passed`` (a test showed the
opposite) or ``unchecked`` (not tested). The skill ``cognee-subagent-rules`` gives
the subagents this format; ``parse`` reads it. The reading is strict: a block that
is not exactly this is no list at all, so that a guess never counts as a finding.
"""

from __future__ import annotations

import json
import re

VERDICTS = ("problem", "passed", "unchecked")
#: How much of a subagent's text a record or the log keeps.
_TEXT_CAP = 600
_BLOCK = re.compile(r"```cognee-conclusions[ \t]*\r?\n(.*?)\r?\n[ \t]*```", re.DOTALL)


def _is_valid_conclusion(item) -> bool:
    """A sentence, a known verdict, and for anything but ``unchecked`` the command that
    shows it: a ``problem`` nobody ran a command for is a guess."""
    if not isinstance(item, dict) or item.get("verdict") not in VERDICTS:
        return False
    if not str(item.get("conclusion") or "").strip():
        return False
    return item["verdict"] == "unchecked" or bool(str(item.get("command") or "").strip())


def parse(text):
    """``{conclusions, lessons}`` of the last block in ``text``, or None for no valid one.

    None when there is no block, when it is not JSON of the shape above, or when one
    conclusion has no text, a verdict outside ``VERDICTS``, or the verdict ``problem``
    or ``passed`` without a command.
    """
    blocks = _BLOCK.findall(str(text or ""))
    if not blocks:
        return None
    try:
        data = json.loads(blocks[-1])
    except ValueError:
        return None
    conclusions = data.get("conclusions") if isinstance(data, dict) else None
    if not isinstance(conclusions, list):
        return None
    if not all(_is_valid_conclusion(item) for item in conclusions):
        return None
    lessons = data.get("lessons")
    return {
        "conclusions": conclusions,
        "lessons": [str(each) for each in lessons] if isinstance(lessons, list) else [],
    }


def shorten_text(text) -> str:
    """Model text as a record and the log keep it: without secrets, cut."""
    flat = " ".join(str(text or "").split())[:_TEXT_CAP]
    try:
        from _capture_policy import sanitize

        return str(sanitize(flat))
    except Exception:
        return ""


def list_for_record(parsed) -> list:
    """The conclusions of a parsed list as a record keeps them: each one's sentence,
    command, output and verdict, without secrets, cut. Empty for no list."""
    kept = []
    for item in (parsed or {}).get("conclusions") or []:
        fields = {key: shorten_text(item.get(key)) for key in ("conclusion", "command", "output")}
        kept.append({**fields, "verdict": item["verdict"]})
    return kept
