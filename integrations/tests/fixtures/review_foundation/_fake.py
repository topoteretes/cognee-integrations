"""What the stand-ins are told to answer, and a record of the calls they got."""

import json
from pathlib import Path


def config() -> dict:
    try:
        return json.loads((Path.home() / "fake-foundation.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def record(call: str, **detail) -> None:
    with open(Path.home() / "fake-foundation-calls.jsonl", "a", encoding="utf-8") as stream:
        stream.write(json.dumps({"call": call, **detail}) + "\n")
