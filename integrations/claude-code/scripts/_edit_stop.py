"""Stop an edit to code other files use, once, and hand it over (SDK-2026b).

Before an edit tool runs, the change it is about to make is known: the tool's own
input says it. ``decide_edit`` builds that change, asks for its verdict
(``_edit_verdict``), and when another file uses the code it changes, refuses the call
once. The refusal tells Claude to hand the change to the edit subagent, which works
with the files that use that code in view. The same edit sent again goes through:
Claude decided to make the change itself, and that is logged.

Only a verdict of "non-trivial" stops an edit. When the index does not hold the file
as it is, when enola is late, when the change cannot be told from the tool's input,
the edit goes through as it does today, and the hook after it records it.

Only the main conversation is stopped. An edit made by the edit subagent is the
handover, and any other subagent could not hand a change over: it cannot start a
subagent itself. Their edits are recorded with their verdict. A change a Bash command
makes cannot be stopped at all, since nothing names its files before it runs.
``COGNEE_CODING_EDIT_STOP=false`` keeps the record and the verdicts, and stops
nothing.
"""

from __future__ import annotations

import os

import _edit_area
import _edits
from _edit_checkout import find_tracked_checkout, is_under, name_file_in_checkout
from _edit_verdict import NONTRIVIAL, Verdict
from _injection_ledger import atomic_json

#: The plugin's subagent that makes a handed change. Its edits are never stopped.
EDIT_AGENT = "cognee-edit"
_OFF = ("0", "false", "no", "off")


def is_stop_on() -> bool:
    return os.environ.get("COGNEE_CODING_EDIT_STOP", "").strip().lower() not in _OFF


def build_hold_key(path: str) -> str:
    """What is held once per turn: the edits to one file."""
    return "edit:" + path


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


def _ask_verdict_before_edit(call, root: str, kept: dict, after_text: str):
    """The verdict of the change the tool is about to make, or None when the index
    does not hold the file as it is now. Asked under the hook's one limit."""
    import _edit_verdict as verdicts
    import _enola
    import _server_wait

    deadline = _server_wait.start_deadline()
    state = _enola.index_state(root, [call.path], _server_wait.seconds_left(deadline))
    if verdicts.find_side_index_holds(state, call.path, kept["before_hash"], None) != "old":
        return None
    questions = _enola.EnolaQuestions(
        root,
        session_id=call.session_id,
        prompt_id=call.prompt_id,
        agent_id=call.agent_id,
        instead="this edit was not checked",
        deadline=deadline,
    )
    rel_path = name_file_in_checkout(root, call.path)
    diff = _edits.build_diff(rel_path, kept["before"], after_text)
    return verdicts.classify_change(questions, rel_path, diff, "old")


def _keep_verdict_for_hook_after(kept_path, kept: dict, verdict: Verdict, after_text: str) -> None:
    """Leave the verdict with the kept file, so that the hook after the edit does not
    ask enola again when the file ends as predicted."""
    known = {
        "verdict": verdict.verdict,
        "reason": verdict.reason,
        "users": list(verdict.users),
        "symbols": list(verdict.symbols),
        "after_hash": _edits.hash_content(after_text.encode("utf-8")),
    }
    atomic_json(kept_path, {**kept, "known": known})


def _write_refusal(call, root: str, verdict: Verdict):
    """The refusal of one edit: what Claude is told to do, and the user's line."""
    import _messages
    import _turn_lines
    from _read_answers import shorten_qualified_name
    from _read_gate import Refusal

    names = [shorten_qualified_name(name) for name in verdict.symbols]
    what = " and ".join(names) if len(names) <= 2 else "{} symbols".format(len(names))
    are = "is" if len(names) == 1 else "are"
    files = len(verdict.users)
    others = "{} other file{}".format(files, "" if files == 1 else "s")
    listed = ", ".join(verdict.users[:5]) + (", …" if files > 5 else "")
    rel_path = name_file_in_checkout(root, call.path)
    reason = "\n".join(
        [
            _messages.header("this edit changes code other files use"),
            "`{}` in `{}` {} used in {}: {}.".format(what, rel_path, are, others, listed),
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
    return Refusal(reason, shown)


def _find_edit_to_decide(payload: dict, kept):
    """``(call, checkout)`` of an edit that may be stopped, or None when it never is."""
    if not kept or kept.get("before") is None or not kept.get("existed"):
        return None  # a new file has no users yet; without the text there is no change to ask about
    call = _edits.build_edit_call(payload, str(kept["path"]))
    if not (call.session_id and call.prompt_id and _edit_area.is_area_on() and is_stop_on()):
        return None
    if _edits.name_kind_of_file(call.path) != _edits.READ_CODE:
        return None
    checkout = find_tracked_checkout(str(payload.get("cwd") or ""), call.session_id)
    if checkout is None or not is_under(checkout.scope, call.path):
        return None
    return call, checkout


def _log_how_hold_ended(call, payload: dict) -> bool:
    """Log a handed or repeated change; True when this edit goes through without a verdict.

    An edit by a subagent always does. Only the main conversation is stopped: a
    subagent cannot start another one, so it could not hand the change over. The
    first edit of a stopped file says how the stop ended, and a later one does not
    change that: Claude fixing what the check found is not Claude repeating the edit.
    """
    import _hold

    key = build_hold_key(call.path)
    stopped = _hold.held(call.session_id, call.prompt_id, key)
    undecided = stopped and not _hold.read_outcome(call.session_id, call.prompt_id, key)
    if call.agent_id:
        if undecided and EDIT_AGENT in str(payload.get("agent_type") or ""):
            _hold.release(call.session_id, call.prompt_id, key, "handed")
        return True
    if undecided:
        # Claude sent the stopped edit again: it makes the change itself.
        _hold.release(call.session_id, call.prompt_id, key, "repeated")
    return stopped


def decide_edit(payload: dict, kept):
    """PreToolUse of an edit tool: a ``Refusal`` for an edit to stop, else None.

    ``kept`` is what ``_edits.save_file_before_edit`` kept of the file. Never raises:
    an edit is stopped only on purpose.
    """
    try:
        found = _find_edit_to_decide(payload, kept)
        if found is None:
            return None
        call, checkout = found
        if _log_how_hold_ended(call, payload):
            return None
        tool_input = (
            payload.get("tool_input") if isinstance(payload.get("tool_input"), dict) else {}
        )
        after_text = predict_text_after_edit(call.tool, tool_input, kept["before"])
        if after_text is None or after_text == kept["before"]:
            return None
        verdict = _ask_verdict_before_edit(call, checkout.root, kept, after_text)
        if verdict is None:
            return None
        kept_path = _edits.build_kept_path(call.session_id, str(payload.get("tool_use_id") or ""))
        _keep_verdict_for_hook_after(kept_path, kept, verdict, after_text)
        import _hold

        key = build_hold_key(call.path)
        if verdict.verdict != NONTRIVIAL or not _hold.hold(call.session_id, call.prompt_id, key):
            return None
        kept_path.unlink(missing_ok=True)  # the edit will not run: nothing to compare after it
        rel_path = name_file_in_checkout(checkout.root, call.path)
        _edits.log_refused_edit(rel_path, call, verdict)
        return _write_refusal(call, checkout.root, verdict)
    except Exception as exc:
        _edits.log_edit_failure("stop", exc)
        return None
