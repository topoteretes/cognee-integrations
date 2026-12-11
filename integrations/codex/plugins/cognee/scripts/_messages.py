"""Every line the plugin shows the user, in one voice.

A line starts with ``Cognee``, then its parts joined by ``SEPARATOR``: what Cognee
did, as a past-tense phrase, then a count where there is one, then the reason in
parentheses, as in ``Cognee · gave Claude 2 lessons · queue.py (first read)``. A
problem is one plain sentence with the next step in parentheses. The headers of
text added for the model, and error lines on stderr, use the same prefix. No
exclamation marks and no capitals for emphasis.

Stdlib only and free of plugin imports. The Claude Code and Codex plugins carry
identical copies apart from ``SEPARATOR`` and ``QUOTE_WIDTH``.
"""

from __future__ import annotations

PREFIX = "Cognee"
#: Joins the parts of a line.
SEPARATOR = " · "
#: Longest quote of a lesson or finding kept in a line, in characters.
QUOTE_WIDTH = 80


def _clean(text) -> str:
    return " ".join(str(text or "").split())


def line(*parts, reason="") -> str:
    """``Cognee · <part> · <part> (<reason>)``; empty parts are left out."""
    text = SEPARATOR.join([PREFIX, *(p for p in map(_clean, parts) if p)])
    reason = _clean(reason)
    return f"{text} ({reason})" if reason else text


def problem(what, next_step="") -> str:
    """A failure: what did not happen, then what to do about it in parentheses."""
    return line(what, reason=next_step)


def header(title) -> str:
    """The header of a block of text added for the model: ``## Cognee · <title>``."""
    return "## " + line(title)


def shorten_quote(text, width: int = QUOTE_WIDTH) -> str:
    """``text`` on one line in double quotes, cut at ``width`` characters."""
    flat = _clean(text)
    if len(flat) > width:
        flat = flat[: width - 1].rstrip() + "…"
    return f'"{flat}"'
