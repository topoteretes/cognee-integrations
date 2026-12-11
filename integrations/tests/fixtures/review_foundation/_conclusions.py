"""Stand-in for SDK-2026a's ``_conclusions``: the list at the end of a subagent's answer."""

import json
import re

_BLOCK = re.compile(r"```cognee-conclusions\s*\n(.*?)\n```", re.DOTALL)
_VERDICTS = {"problem", "passed", "unchecked"}


def parse(text):
    """``{conclusions, lessons}`` of the last block, or None for no valid block."""
    blocks = _BLOCK.findall(str(text or ""))
    if not blocks:
        return None
    try:
        data = json.loads(blocks[-1])
        conclusions = data["conclusions"]
    except (ValueError, KeyError, TypeError):
        return None
    if not isinstance(conclusions, list):
        return None
    for item in conclusions:
        if not isinstance(item, dict) or item.get("verdict") not in _VERDICTS:
            return None
    return {"conclusions": conclusions, "lessons": list(data.get("lessons") or [])}
