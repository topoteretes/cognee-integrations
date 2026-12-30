"""Stop an edit to code other files use, once, and hand it over (SDK-2026b).

Before an edit tool runs, the change it is about to make is known: the tool's own
input says it. ``decide_whether_to_stop_edit`` builds that change, asks for its
verdict (``_edit_verdict``), and when another file uses the code it changes, refuses
the call. The refusal tells Claude to hand the change to the edit subagent, which
works with the files that use that code in view.

**The same edit sent again goes through:** Claude decided to make the change
itself, and that is logged. "The same" is meant exactly. Claude often sends several
edits in one message; a second one to the stopped file arrives before Claude has read
the refusal, and is not a decision. It is judged as any edit: stopped as well when it
changes shared code, and let through when it does not.

Only a verdict of "non-trivial" stops an edit. When the index does not hold the file
as it is, when enola is late, when the change cannot be told from the tool's input,
the edit goes through as it does today, and the hook after it records it.

Only the main conversation is stopped. An edit made by the edit subagent is the
handover, and any other subagent could not hand a change over: it cannot start a
subagent itself. Their edits are recorded with their verdict. A change a Bash command
makes cannot be stopped at all, since nothing names its files before it runs.
``COGNEE_CODING_EDIT_STOP=false`` keeps the record and the verdicts, and stops
nothing.

How a stop ended is kept with its hold (``_hold``): the key is ``build_hold_key`` of
the file, the note is the digest of the edit that was refused last, and the outcome
is ``HANDED`` or ``REPEATED``, set by the first edit that settles it and by no later
one.
"""

from __future__ import annotations

import hashlib
import json
import os
from typing import NamedTuple

import _edit_area
import _edit_record
import _edits
from _edit_checkout import find_tracked_checkout, is_under, name_file_in_checkout
from _edit_verdict import NONTRIVIAL, TRIVIAL, Verdict

#: The plugin's two subagents of a handed change: one makes it, one tests it.
EDIT_AGENT, CHECK_AGENT = "cognee-edit", "cognee-check"
#: How a stop ended: the edit subagent made the change, or Claude sent the edit again.
HANDED, REPEATED = "handed", "repeated"
_EDIT_KEY, _CHECK_KEY = "edit:", "check:"
_OFF = ("0", "false", "no", "off")


class StopDecision(NamedTuple):
    """What the hook before an edit does: ``refusal`` when the edit is stopped, and
    ``line`` when the session's one "the code index was late" line is due."""

    refusal: object = None
    line: str = ""


def is_edit_stop_on() -> bool:
    return os.environ.get("COGNEE_CODING_EDIT_STOP", "").strip().lower() not in _OFF


def build_hold_key(path: str) -> str:
    """What is held once per turn: the edits to one file."""
    return _EDIT_KEY + path


def build_check_hold_key(path: str) -> str:
    """What is asked once per turn: the check of the change to one file."""
    return _CHECK_KEY + path


#: The plugin's name (``.claude-plugin/plugin.json``): Claude Code names a plugin's
#: agent ``<plugin>:<agent>``.
PLUGIN = "cognee-memory"


def find_handover_agent_name(agent_type) -> str:
    """``cognee-edit`` or ``cognee-check`` for the plugin's agent of that name, else "".

    The plugin's agent is ``cognee-memory:cognee-edit``, or the name alone, as the
    plugin's own messages write it. Another plugin's agent of the same name is not
    ours: it is not put in the foreground, its edits settle no stop, and nothing is
    asked when it returns.
    """
    plugin, _, name = str(agent_type or "").rpartition(":")
    return name if plugin in ("", PLUGIN) and name in (EDIT_AGENT, CHECK_AGENT) else ""


def predict_text_after_edit(tool: str, tool_input: dict, before: str):
    """The file's text as the tool call will leave it, or None when that cannot be told.

    ``Edit`` and ``MultiEdit`` replace text that must be there exactly once (or with
    ``replace_all``, wherever it is); a call the tool itself would refuse is not
    predicted. ``Write`` gives the whole text.
    """
    if tool == "Write":
        content = tool_input.get("content")
        return content if isinstance(content, str) else None
    edits = tool_input.get("edits") if tool == "MultiEdit" else [tool_input]
    if tool not in ("Edit", "MultiEdit") or not isinstance(edits, list) or not edits:
        return None
    text = before
    for edit in edits:
        old, new = (edit or {}).get("old_string"), (edit or {}).get("new_string")
        if not isinstance(old, str) or not isinstance(new, str) or not old:
            return None
        found = text.count(old)
        if found == 0 or (found > 1 and not edit.get("replace_all")):
            return None
        text = text.replace(old, new)
    return text


def _build_edit_digest(tool: str, tool_input: dict) -> str:
    """What makes two tool calls the same edit: the tool and its whole input."""
    text = json.dumps([tool, tool_input], sort_keys=True, default=str)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _ask_verdict_before_edit(call, root: str, kept: dict, after_text: str):
    """``(verdict, late line)`` for the change the tool is about to make.

    The verdict is None when the index does not hold the file as it is now, also
    after the wait for a build that is under way. Asked under the hook's one limit;
    the line is the session's first late line, if this is it.
    """
    import _edit_verdict as verdicts
    import _enola
    import _server_wait

    deadline = _server_wait.start_deadline()
    state = _enola.index_state(root, [call.path], _server_wait.seconds_left(deadline))
    side = verdicts.find_side_index_holds(state, call.path, kept["before_hash"], None)
    if not side:
        # Most often the edit before this one, to the same file: its build is under way.
        state, side = _edits.wait_for_index_to_hold_side(
            root, call.path, state, kept["before_hash"], None, deadline
        )
    if side != "old":
        return None, ""
    questions = _enola.EnolaCheckoutClient(
        root,
        session_id=call.session_id,
        prompt_id=call.prompt_id,
        agent_id=call.agent_id,
        instead="this edit was not checked",
        deadline=deadline,
    )
    rel_path = name_file_in_checkout(root, call.path)
    diff = _edits.build_diff(rel_path, kept["before"], after_text)
    return verdicts.classify_change(questions, rel_path, diff, "old"), questions.late_line


class SharedCode(NamedTuple):
    """A non-trivial verdict in words: ``what`` changed ("send_batch", "3 symbols"),
    the verb that goes with it, and in how many ``others`` it is used."""

    what: str
    are: str
    others: str


def name_shared_code(verdict: Verdict) -> SharedCode:
    from _read_answers import _get_unqualified_name

    names = [_get_unqualified_name(name) for name in verdict.symbols]
    what = " and ".join(names) if len(names) <= 2 else "{} symbols".format(len(names))
    files = len(verdict.users)
    others = "{} other file{}".format(files, "" if files == 1 else "s")
    return SharedCode(what, "is" if len(names) == 1 else "are", others)


def describe_shared_code(verdict: Verdict, rel_path: str) -> str:
    """One sentence for Claude: the symbols of ``rel_path`` that changed, and the
    files that use them, of which at most five are named."""
    what, are, others = name_shared_code(verdict)
    listed = ", ".join(verdict.users[:5]) + (", …" if len(verdict.users) > 5 else "")
    return "`{}` in `{}` {} used in {}: {}.".format(what, rel_path, are, others, listed)


def _build_refusal(call, root: str, verdict: Verdict):
    """The refusal of one edit: what Claude is told to do, and the user's line."""
    import _messages
    import _turn_lines
    from _read_decision import Denial

    what, are, others = name_shared_code(verdict)
    rel_path = name_file_in_checkout(root, call.path)
    reason = "\n".join(
        [
            _messages.header("this edit changes code other files use"),
            describe_shared_code(verdict, rel_path),
            "The edit was not made. A change to shared code goes to the `{}` subagent, "
            "which makes it with those files in view and tests it:".format(EDIT_AGENT),
            "1. Write one to-do item for each change this needs.",
            "2. Start `{}` with the Agent tool for each item, one at a time. Give it "
            "the item, this file, and the files above.".format(EDIT_AGENT),
            "3. When it returns, go on from its answer.",
            "Make the change yourself only when it cannot affect those files, such as a "
            "comment or a docstring: the same edit sent again goes through.",
        ]
    )
    # The edit was stopped. Whether the change is handed over is Claude's next step,
    # and is said when it happens.
    line = _messages.line(
        "{} {} used in {}: stopped once, to hand the change to a subagent".format(what, are, others)
    )
    shown = _turn_lines.admit_chat_line(
        call.session_id, call.prompt_id, "edit_stopped", line, agent_id=call.agent_id
    )
    return Denial(reason, shown)


def _find_edit_that_may_be_stopped(payload: dict, kept):
    """``(call, checkout)`` of an edit that may be stopped, or None when it never is."""
    if not kept or kept.get("before") is None or not kept.get("existed"):
        return None  # a new file has no users yet; without its text there is no change to ask about
    call = _edits.build_edit_call(payload, str(kept["path"]))
    on = _edit_area.is_area_on() and is_edit_stop_on()
    if not (call.session_id and call.prompt_id and on):
        return None
    if _edits.name_kind_of_file(call.path) != _edits.READ_CODE:
        return None
    checkout = find_tracked_checkout(str(payload.get("cwd") or ""), call.session_id)
    if checkout is None or not is_under(checkout.scope, call.path):
        return None
    return call, checkout


def _settle_earlier_stop(call, payload: dict, digest: str) -> bool:
    """Say how an earlier stop of this file ended, when this edit settles it.

    True when the edit goes through without a verdict: any edit by a subagent, any
    edit after the stop was settled, and a stopped edit sent again. False for the
    first edit to a file, and for an edit not stopped before while the stop is not
    settled.

    A file can have several stopped edits, when Claude sent them in one message. Any
    of them sent again is a repeat: were only the last one remembered, two edits sent
    again together would each be taken for a new one, and refused every time.
    """
    import _hold

    key = build_hold_key(call.path)
    stopped = _hold.held(call.session_id, call.prompt_id, key)
    settled = bool(_hold.read_hold_outcome(call.session_id, call.prompt_id, key))
    if call.agent_id:
        made_by_edit_agent = find_handover_agent_name(payload.get("agent_type")) == EDIT_AGENT
        if stopped and not settled and made_by_edit_agent:
            _hold.release(call.session_id, call.prompt_id, key, HANDED)
        return True
    if not stopped or settled:
        return stopped
    if digest not in _hold.read_hold_note(call.session_id, call.prompt_id, key).split():
        return False  # an edit not stopped before, most likely of the same message
    # Claude sent a stopped edit again: it makes the change itself.
    _hold.release(call.session_id, call.prompt_id, key, REPEATED)
    return True


def _claim_stop(call, digest: str) -> bool:
    """True when this edit is now one of those stopped for its file: the first of the
    turn, or another one while the stop is not settled. False when the record cannot
    say, so that an edit is never refused without a way to send it again."""
    import _hold

    key = build_hold_key(call.path)
    if _hold.hold(call.session_id, call.prompt_id, key, note=digest):
        return True
    return _hold.add_to_hold_note(call.session_id, call.prompt_id, key, digest)


def decide_whether_to_stop_edit(payload: dict, kept) -> StopDecision:
    """PreToolUse of an edit tool, after the file was kept: stop the edit or not.

    ``kept`` is what ``_edits.save_file_before_edit`` kept of the file. Never raises:
    an edit is stopped only on purpose.
    """
    try:
        found = _find_edit_that_may_be_stopped(payload, kept)
        if found is None:
            return StopDecision()
        call, checkout = found
        raw_input = payload.get("tool_input")
        tool_input = raw_input if isinstance(raw_input, dict) else {}
        digest = _build_edit_digest(call.tool, tool_input)
        if _settle_earlier_stop(call, payload, digest):
            return StopDecision()
        after_text = predict_text_after_edit(call.tool, tool_input, kept["before"])
        if after_text is None or after_text == kept["before"]:
            return StopDecision()
        verdict, late_line = _ask_verdict_before_edit(call, checkout.root, kept, after_text)
        if verdict is None:
            return StopDecision(line=late_line)
        call_id = str(payload.get("tool_use_id") or "")
        if verdict.verdict in (TRIVIAL, NONTRIVIAL):
            # A verdict that could not be made now may be made after the edit, of an
            # enola that has warmed up: only a definite one is kept for that hook.
            _edits.save_verdict_made_before_edit(
                call.session_id, call_id, kept, verdict, after_text
            )
        if verdict.verdict != NONTRIVIAL or not _claim_stop(call, digest):
            return StopDecision(line=late_line)
        _edits.delete_kept_file(call.session_id, call_id)  # the edit will not run
        _edit_record.add_stopped_edit(call.session_id, call.prompt_id, call.path, verdict.users)
        _edits.log_refused_edit(name_file_in_checkout(checkout.root, call.path), call, verdict)
        refusal = _build_refusal(call, checkout.root, verdict)
        both = "\n".join(text for text in (refusal.line, late_line) if text)
        return StopDecision(refusal._replace(line=both))
    except Exception as exc:
        _edits.log_edit_failure("stop", exc)
        return StopDecision()
