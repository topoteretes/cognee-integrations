"""Asking for a check of a change to shared code (SDK-2026b).

After a change to code that other files use was made, the plugin tells Claude to
start the check subagent, which tests the change. One request, asked at three
moments, each by the hook that sees it:

- the edit subagent returned (``build_check_request_after_edit_agent``), or returned
  in the background (``build_check_request_after_background_edit``, SDK-2158);
- Claude sent a stopped edit again and made the change itself
  (``build_check_request_after_own_change``), when no review follows at the end of
  the turn;
- a command changed shared code, which could not be stopped
  (``build_check_request_after_command``).

The request names the files that changed and the **unread callers**: of the files
that use the changed code, those no context of the session has opened, where a broken
caller is least likely to have been noticed. Only the main conversation is asked: a
subagent cannot start another one.

The check subagent tests, it does not change the project. ``deny_write_outside_adhoc``
refuses its edit tools outside ``.cognee/adhoc/``. That covers the edit tools only: a
Bash command of its own can still write, so "never changes the project" is what its
definition tells it, and this is the part of it a hook can hold.
"""

from __future__ import annotations

import os
import re
from pathlib import Path

import _edit_record
from _edit_checkout import find_tracked_checkout, is_under, name_file_in_checkout
from _edit_stop import (
    CHECK_AGENT,
    REPEATED,
    build_check_hold_key,
    build_hold_key,
    find_handover_agent_name,
)
from _edit_verdict import NONTRIVIAL
from _logfiles import append_event

_HOOK_LOG = Path.home() / ".cognee-plugin" / "claude-code" / "hook.log"
#: How many unread callers a request names at most.
MAX_UNREAD_CALLERS = 10
#: How much of a text Claude gave the edit subagent the plugin keeps and shows.
_ITEM_CHARS = 600
#: What ends a kept text that was longer.
CUT_MARK = " [… cut here]"


def _log(event: str, **detail) -> None:
    append_event(_HOOK_LOG, "_edit_check", event, **detail)


def list_unread_callers(session_id: str, root: str, users) -> list:
    """Those of ``users`` no context of the session has opened, at most ``MAX_UNREAD_CALLERS``.

    Opened means read, or edited: a file Claude has just rewritten is not one nobody
    has looked at, even when it wrote it without reading it first. ``users`` are paths
    relative to ``root``, in the order enola gave them; a file that no longer exists
    is left out.
    """
    import _context_record

    opened = set(_context_record.list_files_read_by_any_context(session_id))
    opened |= {path for path, _content in _edit_record.list_recorded_contents(session_id)}
    read = {os.path.realpath(path) for path in opened}
    unread = []
    for user in dict.fromkeys(str(each) for each in users):
        path = os.path.realpath(os.path.join(root, user))
        if path not in read and os.path.exists(path):
            unread.append(user)
    return unread[:MAX_UNREAD_CALLERS]


def keep_item_text(text) -> str:
    """The plugin's copy of a text Claude gave the edit subagent: its first
    ``_ITEM_CHARS`` characters, ending in ``CUT_MARK`` when there were more. The copy
    says what a change was for; it is not what the check subagent is to be given."""
    text = str(text or "")
    return text if len(text) <= _ITEM_CHARS else text[:_ITEM_CHARS] + CUT_MARK


def build_check_request_text(item: str, changed_files, unread_callers, revisions=None) -> str:
    """What Claude is told when a change to shared code is finished: start the check.

    ``item`` is what the change was for, in Claude's own words or the plugin's; the
    files are relative to the checkout. ``revisions`` is None for an item in the
    plugin's words. For one Claude gave the edit subagent it lists the messages
    Claude sent that subagent afterwards, in order: such a message can add to the
    item or replace it, and nothing in it says which, so the first text and each
    message are shown, and Claude, who wrote them, is asked for the item as it last
    stood. Its own text is asked for, not the plugin's copy, which can be cut and
    lacks a message no hook saw (one sent to the subagent by a name).
    """
    import _messages

    lines = [
        _messages.header("check this change before you go on"),
        "The change for this item touched code other files use: {}".format(
            item.strip() or "(no text)"
        ),
    ]
    if revisions:
        lines.append("You then sent the edit subagent, in this order:")
        lines.extend(
            "{}. {}".format(number, str(text).strip())
            for number, text in enumerate(revisions, start=1)
        )
    lines.append("Start the `{}` subagent with the Agent tool. Give it:".format(CHECK_AGENT))
    if revisions is None:
        lines.append("- the item, word for word;")
    else:
        lines.append(
            "- the item as you last gave it to the edit subagent, word for word and in "
            "full: the text you started it with, changed by each message you sent it "
            "afterwards. Take it from what you wrote, not from the copy above, which "
            "is cut where marked and holds only the messages the plugin saw;"
        )
    lines.append(
        "- the files that changed: {}.".format(", ".join(changed_files) or "(none recorded)")
    )
    if unread_callers:
        lines.append(
            "- these files, which use the changed code and which nobody has opened in "
            "this session: {}.".format(", ".join(unread_callers))
        )
    lines.append("Wait for its answer, then fix each problem it proved or say why not.")
    return "\n".join(lines)


def hash_files_named_in(payload: dict, request: str) -> dict:
    """``{path: SHA-256 of its content now}`` of the session's changed files that
    ``request`` names, what Claude gave a check subagent: the code that check tests.

    A file is named by its path in the checkout, as the request for a check lists it
    (``build_check_request_text``), or by its absolute path, as a whole path and not
    as the end of a longer one. The review of the whole change takes a file for
    checked while it still has this content (``_review``).
    """
    import _edits

    session_id = str(payload.get("session_id") or "")
    checkout = find_tracked_checkout(str(payload.get("cwd") or ""), session_id)
    if checkout is None:
        return {}
    named = {}
    for path in _edit_record.list_session_files(session_id):
        names = [path]
        if is_under(checkout.root, path):
            names.append(name_file_in_checkout(checkout.root, path))
        if any(_names_path(request, name) for name in names):
            named[path] = _edits.hash_file(path)
    return named


def _names_path(text: str, path: str) -> bool:
    return bool(re.search(r"(?<![\w./\\-])" + re.escape(path) + r"(?![\w/\\-]|\.\w)", text))


def _read_turn_of_main_conversation(payload: dict):
    """``(session_id, prompt_id, edits of the turn)`` for a hook of the main
    conversation, or None: only it can start the check subagent."""
    session_id, prompt_id = (
        str(payload.get("session_id") or ""),
        str(payload.get("prompt_id") or ""),
    )
    if payload.get("agent_id") or not (session_id and prompt_id):
        return None
    edits = _edit_record.read_turn_edits(session_id, prompt_id).get("edits") or []
    return session_id, prompt_id, edits


def _build_check_request(
    payload: dict, session_id: str, edits: list, item: str, revisions=None
) -> str:
    """The request for a check of ``edits``, or "" when there is nothing to check.

    ``item`` is what the change was for; a ``{}`` in it stands for the changed files.
    ``revisions``: as in ``build_check_request_text``, where a ``{}`` is left as it is.
    The files that use the change are those the edits' verdicts name, and those the
    stop of an edit to one of these files named: an edit recorded while the index was
    behind has no verdict, and would name none.
    """
    checkout = find_tracked_checkout(str(payload.get("cwd") or ""), session_id)
    if checkout is None or not edits:
        return ""
    names = [name_file_in_checkout(checkout.root, edit["path"]) for edit in edits]
    changed = list(dict.fromkeys(names))
    prompt_id = str(payload.get("prompt_id") or "")
    paths = [edit["path"] for edit in edits]
    at_stop = _edit_record.list_users_known_at_stop(session_id, prompt_id, paths)
    named = [*(user for edit in edits for user in edit.get("users") or []), *at_stop]
    users = [user for user in dict.fromkeys(named) if user not in changed]
    unread = list_unread_callers(session_id, checkout.root, users)
    if revisions is None:
        item = item.replace("{}", ", ".join(changed))
    return build_check_request_text(item, changed, unread, revisions)


def build_check_request_after_edit_agent(payload: dict, agent_id: str) -> str:
    """PostToolUse ``Agent``: the check of what the edit subagent that just returned
    changed, or "" when it changed nothing."""
    turn = _read_turn_of_main_conversation(payload)
    if turn is None or not agent_id:
        return ""
    session_id, _prompt_id, edits = turn
    agent_edits = [edit for edit in edits if edit.get("agent_id") == agent_id]
    tool_input = payload.get("tool_input") if isinstance(payload.get("tool_input"), dict) else {}
    # A subagent in the foreground holds the conversation until it returns: Claude
    # could send it nothing meanwhile.
    item = keep_item_text(tool_input.get("prompt"))
    return _build_check_request(payload, session_id, agent_edits, item, revisions=[])


def build_check_request_after_background_edit(
    payload: dict, agent_id: str, prompt_id: str, item: str, revisions=()
) -> str:
    """The check of what an edit subagent changed in the background, or "" when it
    changed nothing (SDK-2158).

    Asked by the main conversation's hook that tells its return, in a later turn: the
    edits are the subagent's own, found by its id: under the turn that started it, or,
    when a hook could not read that launch, under the prompt current then. ``prompt_id``
    is the turn that started it, whose stopped edits name the files that use the
    change, ``item`` is what that turn asked of it, and ``revisions`` are the messages
    Claude sent it while it worked, both as the plugin kept them (``keep_item_text``).
    """
    session_id = str(payload.get("session_id") or "")
    if payload.get("agent_id") or not (session_id and prompt_id and agent_id):
        return ""
    agent_edits = _edit_record.list_agent_edits(session_id, agent_id)
    started = {**payload, "prompt_id": prompt_id}
    return _build_check_request(started, session_id, agent_edits, item, list(revisions))


#: The review of the whole change at the end of a turn (SDK-2028), and the key of its
#: hold in ``_hold`` (``_review.HOLD_KEY``).
_REVIEW_MODULE = Path(__file__).resolve().parent / "_review.py"
_REVIEW_HOLD = "review"


def is_end_of_turn_review_on() -> bool:
    """Whether the plugin reviews the whole change when a turn ends (SDK-2028): it has
    that review, and neither coding memory nor the review area is switched off."""
    from config import coding_area_enabled, coding_memory_enabled

    return _REVIEW_MODULE.is_file() and coding_memory_enabled() and coding_area_enabled("review")


def will_turn_still_be_reviewed(session_id: str, prompt_id: str) -> bool:
    """Whether the review of the whole change is still to come for this turn.

    It reviews a turn once. After it has held the turn, or decided there was nothing
    to review, an edit Claude makes is reviewed by nothing: one made to fix what the
    review found, for example.
    """
    import _hold

    return is_end_of_turn_review_on() and not _hold.held(session_id, prompt_id, _REVIEW_HOLD)


def build_check_request_after_own_change(payload: dict, path: str) -> str:
    """PostToolUse of an edit tool: the check of a change Claude made itself after the
    edit was stopped, once per file per turn, or "".

    Nothing is asked when the review of the whole change is still to come for this
    turn. Claude repeats an edit it judges harmless, such as a comment; a check right
    after it tests a change that may be half made, and the review tests it whole.
    Without that review, or after it, this check is the only one the change gets.
    """
    import _hold

    turn = _read_turn_of_main_conversation(payload)
    if turn is None or not path:
        return ""
    session_id, prompt_id, edits = turn
    if will_turn_still_be_reviewed(session_id, prompt_id):
        return ""
    if _hold.read_hold_outcome(session_id, prompt_id, build_hold_key(path)) != REPEATED:
        return ""
    if not _hold.hold(session_id, prompt_id, build_check_hold_key(path)):
        return ""
    own_edits = [edit for edit in edits if edit.get("path") == path]
    return _build_check_request(payload, session_id, own_edits, "the change you just made to {}")


def build_check_request_after_command(payload: dict) -> str:
    """PostToolUse ``Bash``: the check of the code other files use that this turn's
    commands changed, once per file per turn, or "". A command cannot be stopped
    before it runs, so its change is Claude's own. Only a change that already has its
    verdict is asked about: most have none until the index catches up.
    """
    import _hold

    turn = _read_turn_of_main_conversation(payload)
    if turn is None:
        return ""
    session_id, prompt_id, edits = turn
    shared = [e for e in edits if e.get("tool") == "Bash" and e.get("verdict") == NONTRIVIAL]
    asked_now = [
        edit
        for edit in shared
        if not edit.get("agent_id")
        and _hold.hold(session_id, prompt_id, build_check_hold_key(str(edit["path"])))
    ]
    item = "the change your last command made to {}"
    return _build_check_request(payload, session_id, asked_now, item)


def deny_write_outside_adhoc(payload: dict):
    """PreToolUse of an edit tool inside the check subagent: the hook's output that
    refuses a write outside ``.cognee/adhoc/``, or None."""
    import _edits
    from _read_intent import resolve_path

    if find_handover_agent_name(payload.get("agent_type")) != CHECK_AGENT:
        return None
    tool_input = payload.get("tool_input") if isinstance(payload.get("tool_input"), dict) else {}
    named = str(tool_input.get("file_path") or tool_input.get("notebook_path") or "")
    # Resolved first: a path that goes into the folder and out again is not in it.
    if named and _edits.is_adhoc_path(resolve_path(named, str(payload.get("cwd") or ""))):
        return None
    reason = (
        "Cognee · you check this change, you do not make it: write only check scripts "
        "under .cognee/adhoc/. Report what has to change as a conclusion in your list."
    )
    _log("refused", agent=CHECK_AGENT, prompt_id=str(payload.get("prompt_id") or ""))
    specific = {"permissionDecision": "deny", "permissionDecisionReason": reason}
    return {"hookSpecificOutput": {"hookEventName": "PreToolUse", **specific}}
