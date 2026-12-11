"""Asking for a check of a change to shared code (SDK-2026b).

After a change to code that other files use was made, by the edit subagent or by
Claude itself, the plugin tells Claude to start the check subagent, which tests the
change. ``write_check_request`` is that request. It names the files that changed and
the **unread callers**: of the files that use the changed code, those that no
context of the session has opened, where a broken caller is least likely to have been
noticed.

Delivering the request needs a hook of the main conversation at the moment the
change is finished (the return of the edit subagent's ``Agent`` call, or a to-do item
marked done). That part is not here yet: it builds on the tracking of the plugin's
subagents, which is in SDK-2028 for its reviewers.
"""

from __future__ import annotations

import os

#: The plugin's subagent that tests a handed change.
CHECK_AGENT = "cognee-check"
#: How many unread callers a request names at most.
MAX_UNREAD_CALLERS = 10


def list_unread_callers(session_id: str, root: str, users) -> list:
    """Those of ``users`` no context of the session has read, at most ``MAX_UNREAD_CALLERS``.

    ``users`` are paths relative to ``root``, in the order enola gave them; a file
    that no longer exists is left out.
    """
    import _context_record

    read = {
        os.path.realpath(path)
        for path in _context_record.list_files_read_by_any_context(session_id)
    }
    unread = []
    for user in dict.fromkeys(str(each) for each in users):
        path = os.path.realpath(os.path.join(root, user))
        if path not in read and os.path.exists(path):
            unread.append(user)
    return unread[:MAX_UNREAD_CALLERS]


def write_check_request(item: str, changed_files, unread_callers) -> str:
    """What Claude is told when a change to shared code is finished: start the check.

    ``item`` is the to-do item the change was for, in Claude's own words; the files
    are relative to the checkout.
    """
    import _messages

    lines = [
        _messages.header("check this change before you go on"),
        "The change for this item touched code other files use: {}".format(
            item.strip() or "(no text)"
        ),
        "Start the `{}` subagent with the Agent tool. Give it:".format(CHECK_AGENT),
        "- the item, word for word;",
        "- the files that changed: {}.".format(", ".join(changed_files) or "(none recorded)"),
    ]
    if unread_callers:
        lines.append(
            "- these files, which use the changed code and which nobody has opened in "
            "this session: {}.".format(", ".join(unread_callers))
        )
    lines.append("Wait for its answer, then fix each problem it proved or say why not.")
    return "\n".join(lines)
