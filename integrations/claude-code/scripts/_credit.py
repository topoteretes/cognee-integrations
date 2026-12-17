"""The credit line: Claude says in one short line how Cognee's help changed its answer.

Claude is asked (``INSTRUCTION``) to close a message that used something Cognee gave it
in the conversation (lessons, memory, an answer from the code index, the files that use
code it is about to change, a check or a review of a change) with a block whose
language is ``cognee``, holding one short sentence that names Cognee and the source that
helped, then what it changed in its answer. What Cognee did, the plugin already tells the
user in its own lines (a lesson applied, an edit stopped, a check, a review:
``_turn_lines``), so the note names it in a few words and does not retell it. A message
is any block of a reply, the text between two tool calls too, so a
turn can hold several such lines: at most ``MAX_LINES``. ``hooks/register.ts`` draws
each in its place as the plugin's note (the logotype in a terminal, the wave mark on the
desktop), up to ``MAX_LINES`` a turn; Claude Code's stored message keeps it, and the
answer Cognee stores does not (``strip_credit``). A terminal is asked
about a fence while the reply still streams, so the note shows as soon as it is
written, in the middle of a turn too. The line the instruction asked for before,
``> Cognee · …`` at the end of a message, is still read.

The instruction comes at SessionStart, every time (a compacted conversation has lost
it), and again with the first text of a turn that gives Claude something from Cognee.
Only with text Claude Code keeps from the user (``additionalContext``): a refusal's
reason or a Stop hook's block is shown under its row, so a stopped edit, a read answered
from the index, a review that holds the stop and a check request that holds it (an edit
subagent that returned in the background) carry no instruction. Their texts start with
the ``## Cognee ·`` header the instruction names.
Only the main conversation is asked: a subagent's answer goes back to Claude, not to
the user. Until an answer of the session has credited Cognee, an instruction given with
lessons or memory also asks how they connect to the earlier work (``FIRST_ADDENDUM``).

The Stop hook calls ``at_stop`` with the main conversation's messages of the turn,
which ``turn_messages`` reads from where the previous count's read ended: a turn that a
subagent's report or a task notification started has no prompt of its own, and a read
back to the last prompt would count the earlier turns' lines again.
The lines are counted once per turn and logged: ``backed`` when the turn gave Claude
something from Cognee (the instruction came with it, or a line of the ``info`` group
was admitted for it, ``_turn_lines``). A line in a turn that gave nothing may credit
what an earlier turn gave, which the instruction allows, or nothing at all.

``COGNEE_CREDIT_LINE`` turns the instruction and the count on or off; unset, they follow
``COGNEE_PLUGIN_CITE_MEMORY``, the switch that turned credits off before. The notes kept
in ``credit.written`` are masked like any stored text (``_capture_policy.sanitize``). The
state is ``sessions/<id>/credit_line.json``. Every import of a plugin module is inside the
function that needs it: the read gate loads this module before Bash commands.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path

ENV = "COGNEE_CREDIT_LINE"
_OFF = ("0", "false", "no", "off")
STATE_FILE = "credit_line.json"
#: Credit lines one turn shows; ``hooks/register.ts`` draws no more (``MAX_CREDITS``).
MAX_LINES = 4
#: Turns whose instruction and count the state keeps.
_TURNS_KEPT = 8
#: Notes of one turn kept in its ``credit.written`` record.
_NOTES_LOGGED = MAX_LINES + 2
_HOOK_LOG = Path.home() / ".cognee-plugin" / "claude-code" / "hook.log"

INSTRUCTION = (
    "Crediting Cognee: when a message of yours uses something Cognee gave you in this "
    "conversation (a `## Cognee ·` text: a lesson, memory, an answer from the code index, "
    "the files that use code you changed, a check or a review of a change), put this "
    "block at the end of that message, or right before the question the message ends "
    "with:\n"
    "```cognee\n"
    "Cognee's <lesson, memory, code graph, check or review> <what it showed>, so <what it "
    "changed in your answer>\n"
    "```\n"
    "One short sentence of at most 20 words that names Cognee and the source that helped, "
    "then what it changed in your answer: for example, Cognee's code graph found three "
    "callers of process_payment, so I kept its signature. The plugin already shows the "
    "user what Cognee did, so name it in a few words and do not retell it. "
    "It can close a message between two tool calls, not only your final answer: once per "
    "message, at most four times in a turn. Write it on its own, not in a list or a quote, "
    "in plain words and without lesson tags. "
    "Never credit Cognee for what you found yourself: the code you read, the project's "
    "instruction files, what the user told you. If nothing Cognee gave you was used, do "
    "not mention Cognee."
)
FIRST_ADDENDUM = (
    "No answer in this session has credited Cognee yet: if what you used is a lesson or "
    "memory, also say in a few words how it connects to the earlier work."
)

#: The credit block as ``hooks/register.ts`` draws it (``CREDIT_FENCE``): a fence whose
#: language is "cognee", anywhere in a message.
_FENCE_RE = re.compile(
    r"^[ \t]{0,3}```[ \t]*cognee[ \t]*\n(.*?)\n[ \t]{0,3}```[ \t]*$", re.I | re.M | re.S
)
#: The credit line the instruction asked for before the block: a message's last line,
#: ``> Cognee · …``. The ``>`` is required: every plugin line starts with "Cognee ·",
#: and a message that ends by quoting one of them has not credited Cognee.
_CREDIT_RE = re.compile(r"^\s*>\s*Cognee\s*·\s*(\S.*)$")
#: Paragraphs a closing question may take after the credit line: the question, and
#: the options it offers.
_CLOSING_PARAGRAPHS = 2


def _log(event: str, **detail) -> None:
    from _logfiles import append_event

    append_event(_HOOK_LOG, "_credit", event, **detail)


#: The switch that turned credits off before the credit line came back (``_recall_text``).
_CITE_MEMORY_ENV = "COGNEE_PLUGIN_CITE_MEMORY"


def is_on() -> bool:
    """``COGNEE_CREDIT_LINE`` when set; otherwise on unless ``COGNEE_PLUGIN_CITE_MEMORY``
    is off, so that whoever turned credits off that way keeps them off."""
    raw = os.environ.get(ENV, "").strip().lower()
    if raw:
        return raw not in _OFF
    return os.environ.get(_CITE_MEMORY_ENV, "").strip().lower() not in _OFF


def _masked(note: str) -> str:
    """``note`` with secrets and ``<private>`` spans masked; "" when that cannot be done."""
    try:
        from _capture_policy import sanitize

        return str(sanitize(note))
    except Exception:
        return ""


def _path(session_id: str) -> Path:
    from _injection_ledger import session_dir

    return session_dir(session_id) / STATE_FILE


def _load(path: Path) -> dict:
    try:
        state = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        state = None
    return state if isinstance(state, dict) else {}


def _change(session_id: str, change):
    """Run ``change(state)`` on the session's state under its lock, and save."""
    from _file_lock import file_lock
    from _injection_ledger import atomic_json

    path = _path(session_id)
    with file_lock(path.with_name(path.name + ".lock"), timeout=0.5) as acquired:
        if not acquired:
            raise OSError("credit state is busy")
        state = _load(path)
        result = change(state)
        atomic_json(path, state)
    return result


def _kept(items, item: str) -> list:
    return [*(each for each in items or [] if each != item), item][-_TURNS_KEPT:]


def _text(first: bool) -> str:
    return f"{INSTRUCTION} {FIRST_ADDENDUM}" if first else INSTRUCTION


def pending(session_id: str, prompt_id: str, agent_id: str = "", *, lessons=False) -> str:
    """The instruction ``instruction`` would give now, without recording it.

    For a hook that must reserve room for it before it knows whether its text is
    given (the recall fits its memory to a budget); it then calls ``instruction``.
    """
    if not is_on() or agent_id or not session_id:
        return ""
    state = _load(_path(session_id))
    if prompt_id and prompt_id in (state.get("asked") or []):
        return ""
    return _text(lessons and not state.get("credited"))


def instruction(session_id: str, prompt_id: str, agent_id: str = "", *, lessons=False) -> str:
    """``INSTRUCTION`` the first time a turn gives Claude something from Cognee, else "".

    ``prompt_id`` names the turn. SessionStart has none: its text is given every time
    and recorded nowhere, since a compacted conversation has lost what it was given.
    ``lessons``: the text is lessons or memory, which may need ``FIRST_ADDENDUM``.
    """
    if not is_on() or agent_id or not session_id:
        return ""

    def change(state: dict):
        if prompt_id:
            if prompt_id in (state.get("asked") or []):
                return None
            state["asked"] = _kept(state.get("asked"), prompt_id)
        return bool(state.get("credited"))

    try:
        credited = _change(session_id, change)
    except Exception as exc:
        _log("failed", step="instruction", error=str(exc)[:200])
        return ""
    if credited is None:
        return ""
    first = bool(lessons) and not credited
    _log("asked", prompt_id=prompt_id, first=first)
    return _text(first)


def add_instruction(text: str, session_id: str, prompt_id: str, agent_id: str = "", **kw) -> str:
    """``text`` with the instruction after it, when this turn has not had it yet.

    Only for a text Claude Code does not show (``additionalContext``): a refusal's
    reason or a Stop hook's block would show the instruction to the user.
    """
    asked = instruction(session_id, prompt_id, agent_id, **kw) if text else ""
    return f"{text}\n\n{asked}" if asked else text


def _is_closing_question(tail: str) -> bool:
    """Whether ``tail``, what follows the credit line, is the question the message
    ends with: a "?", no code, at most ``_CLOSING_PARAGRAPHS`` paragraphs."""
    paragraphs = re.split(r"\n\s*\n", tail.strip())
    return "?" in tail and "```" not in tail and len(paragraphs) <= _CLOSING_PARAGRAPHS


def _credit_line_at(lines: list) -> int:
    """The index in ``lines`` of the credit line the message ends with, or -1.

    The line is the message's last ``> Cognee ·`` line, and only the question the
    message ends with may follow it ("Shall I go on? I would ..."), as ``splitCredit``
    in ``hooks/register.ts`` reads it.
    """
    for at in range(len(lines) - 1, -1, -1):
        if not _CREDIT_RE.match(lines[at]):
            continue
        tail = "\n".join(lines[at + 1 :]).strip()
        return at if not tail or _is_closing_question(tail) else -1
    return -1


def _line_note(message: str) -> str:
    """The note of the credit line ``message`` ends with, or ""."""
    lines = str(message or "").rstrip().splitlines()
    at = _credit_line_at(lines)
    return _CREDIT_RE.match(lines[at]).group(1).strip() if at >= 0 else ""


def strip_credit(message: str) -> str:
    """``message`` without its credit blocks and its credit line, for storing in memory.

    The credit is text the plugin asked for, about this answer: stored with the answer,
    a later recall would hand it back as if it were memory. A block is taken out
    wherever it stands, and the older line only where it is the message's credit line
    (``_credit_line_at``), so a ``> Cognee ·`` line quoted in the middle of an answer
    stays. Whether the credit line is on does not matter: the skills ask for the block
    too. A message with no credit is returned as it is.
    """
    text = str(message or "")
    if "cognee" not in text.lower():
        return text
    out = _FENCE_RE.sub("", text)
    lines = out.rstrip().splitlines()
    at = _credit_line_at(lines)
    if at >= 0:
        out = "\n".join(lines[:at] + lines[at + 1 :])
    if out == text:
        return text
    return re.sub(r"\n{3,}", "\n\n", out).strip()


def credit_notes(message: str) -> list:
    """The notes of ``message``'s credit blocks, in order, or of its credit line."""
    text = str(message or "")
    notes = [" ".join(m.group(1).split()) for m in _FENCE_RE.finditer(text)]
    notes = [note for note in notes if note]
    if notes:
        return notes
    line = _line_note(text)
    return [line] if line else []


def credit_note(message: str) -> str:
    """The note of ``message``'s last credit, or ""."""
    notes = credit_notes(message)
    return notes[-1] if notes else ""


def _digest(text: str) -> str:
    import hashlib

    return hashlib.sha256(text.encode("utf-8", "replace")).hexdigest()[:16]


def turn_messages(session_id: str, transcript_path: str, answer: str = "") -> list:
    """The main conversation's messages of the turn that ends, oldest first, for ``at_stop``.

    The read starts after the last record the previous count read (``read_until``), and
    never before the user's last prompt. ``answer``, the Stop's ``last_assistant_message``,
    is added when the transcript does not hold it yet; the next read, which holds it, then
    leaves it out (``answer_added``). A Stop that holds the turn counts nothing, so the
    final Stop reads what came before the hold too.
    """
    from _turn_reader import read_turn

    kept = _load(_path(session_id))
    after = str(kept.get("read_until") or "")
    turn = read_turn(transcript_path, after=after, subagents=False) if transcript_path else {}
    messages = list(turn.get("main_texts") or [])
    added = str(kept.get("answer_added") or "")
    if added and messages and _digest(messages[0]) == added:
        messages = messages[1:]
    answer = "" if answer == "null" else str(answer or "")
    appended = bool(answer) and (not messages or messages[-1] != answer)
    if appended:
        messages.append(answer)
    read_until = str(turn.get("last_record") or after)

    def change(state: dict):
        state["read_until"] = read_until
        state["answer_added"] = _digest(answer) if appended else ""

    try:
        _change(session_id, change)
    except Exception as exc:
        _log("failed", step="read_until", error=str(exc)[:200])
    return messages


def at_stop(session_id: str, prompt_id: str, messages: list) -> None:
    """Stop: count the credit lines of the turn's messages, once, and log them.

    ``messages`` are the main conversation's blocks of the turn, oldest first.
    """
    if not is_on() or not session_id or not prompt_id:
        return
    notes = [note for message in messages or [] for note in credit_notes(message)]
    if not notes:
        return
    try:
        import _turn_lines

        given = _turn_lines.list_info_kinds(session_id, prompt_id)
    except Exception as exc:
        _log("failed", step="given", error=str(exc)[:200])
        given = []

    def change(state: dict):
        if prompt_id in (state.get("counted") or []):
            return None
        state["counted"] = _kept(state.get("counted"), prompt_id)
        state["credited"] = int(state.get("credited") or 0) + len(notes)
        return prompt_id in (state.get("asked") or [])

    try:
        asked = _change(session_id, change)
    except Exception as exc:
        _log("failed", step="count", error=str(exc)[:200])
        return
    if asked is None:
        return
    _log(
        "written",
        prompt_id=prompt_id,
        lines=len(notes),
        over_cap=max(0, len(notes) - MAX_LINES),
        backed=bool(asked or given),
        asked=asked,
        given=given,
        notes=[_masked(note)[:300] for note in notes[:_NOTES_LOGGED]],
    )
