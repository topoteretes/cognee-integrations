"""The credit line: Claude closes a message that used what Cognee gave it with a
```` ```cognee ```` block (``> Cognee · …`` before), at most four a turn, and the Stop
hook counts them (``_credit``).

Claude Code only. The shared environment turns the line off (``COGNEE_CREDIT_LINE=off``
in ``DETERMINISTIC_ENV``); these tests turn it on after loading a module, since the
load sets the shared environment again.
"""

from __future__ import annotations

import asyncio
import json

import pytest
from utils.coding_memory import said, user, write_records
from utils.hooklog import hook_events
from utils.suites import state_dir

SESSION, PROMPT, AGENT = "session-credit-1", "prompt-0001", "ad83236d7eb2244bf"
ON = {"COGNEE_CREDIT_LINE": "on"}


@pytest.fixture
def credit(suite, isolated_modules, monkeypatch):
    if suite.name != "claude-code":
        pytest.skip(f"{suite.name}: the credit line is a Claude Code feature")
    module = isolated_modules(suite, "_credit")
    monkeypatch.setenv("COGNEE_CREDIT_LINE", "on")
    return module


def _events(suite, home, name) -> list:
    return [detail for event, detail in hook_events(suite, home) if event == name]


def _state(suite, home) -> dict:
    path = state_dir(suite, home) / "sessions" / SESSION / "credit_line.json"
    return json.loads(path.read_text(encoding="utf-8"))


# -- The instruction -----------------------------------------------------------------


def test_the_instruction_asks_for_a_line_per_message_at_most_four_a_turn(credit):
    text = credit.instruction(SESSION, PROMPT)
    assert text == credit.INSTRUCTION
    block = (
        "```cognee\nCognee's <lesson, memory, code graph, check or review> <what it showed>, "
        "so <what it changed in your answer>\n```"
    )
    assert block in text
    # The note names Cognee; the plugin's own lines already say what Cognee did.
    assert "One short sentence of at most 20 words that names Cognee" in text
    assert "name it in a few words and do not retell it" in text
    assert "in this conversation" in text, "what an earlier turn gave counts too"
    assert "not only your final answer" in text and "at most four times in a turn" in text
    assert credit.MAX_LINES == 4


def test_the_first_text_of_a_turn_carries_the_instruction_and_no_later_one(credit):
    assert credit.instruction(SESSION, PROMPT) == credit.INSTRUCTION
    assert credit.instruction(SESSION, PROMPT) == "", "once per turn"
    assert credit.instruction(SESSION, "prompt-0002") == credit.INSTRUCTION, "a new turn"


def test_a_subagent_is_never_asked(credit):
    assert credit.instruction(SESSION, PROMPT, AGENT) == ""
    assert credit.add_instruction("## Cognee · lessons for queue.py", SESSION, PROMPT, AGENT) == (
        "## Cognee · lessons for queue.py"
    )
    # The subagent did not use up the turn's instruction: the main conversation gets it.
    assert credit.instruction(SESSION, PROMPT) == credit.INSTRUCTION


def test_session_start_is_asked_every_time(credit):
    assert credit.instruction(SESSION, "") == credit.INSTRUCTION
    assert credit.instruction(SESSION, "") == credit.INSTRUCTION
    assert credit.instruction(SESSION, PROMPT) == credit.INSTRUCTION, "a prompt is its own turn"


def test_pending_says_what_would_be_given_and_records_nothing(credit):
    first = f"{credit.INSTRUCTION} {credit.FIRST_ADDENDUM}"
    assert credit.pending(SESSION, PROMPT, lessons=True) == first
    assert credit.pending(SESSION, PROMPT, lessons=True) == first
    assert credit.pending(SESSION, PROMPT, AGENT) == ""
    assert credit.instruction(SESSION, PROMPT, lessons=True) == first
    assert credit.pending(SESSION, PROMPT) == "", "given now"


def test_lessons_ask_how_they_connect_until_an_answer_credited_cognee(credit):
    assert credit.instruction(SESSION, PROMPT, lessons=True) == (
        f"{credit.INSTRUCTION} {credit.FIRST_ADDENDUM}"
    )
    credit.at_stop(SESSION, PROMPT, ["Done.\n\n> Cognee · the retry lesson, so I kept 3 tries"])
    assert credit.instruction(SESSION, "prompt-0002", lessons=True) == credit.INSTRUCTION
    assert credit.instruction(SESSION, "", lessons=True) == credit.INSTRUCTION


def test_add_instruction_puts_it_after_the_text_and_leaves_an_empty_text_alone(credit):
    assert credit.add_instruction("", SESSION, PROMPT) == ""
    assert credit.add_instruction("## Cognee · code index: send", SESSION, PROMPT) == (
        "## Cognee · code index: send\n\n" + credit.INSTRUCTION
    )
    assert credit.add_instruction("## Cognee · map of a.py", SESSION, PROMPT) == (
        "## Cognee · map of a.py"
    )


def test_off_gives_no_instruction_and_counts_nothing(suite, credit, monkeypatch, temp_home):
    monkeypatch.setenv("COGNEE_CREDIT_LINE", "off")
    assert credit.instruction(SESSION, PROMPT) == ""
    assert credit.pending(SESSION, PROMPT) == ""
    credit.at_stop(SESSION, PROMPT, ["> Cognee · something"])
    assert _events(suite, temp_home, "written") == []


@pytest.mark.parametrize(
    ("credit_line", "cite_memory", "on"),
    [
        (None, None, True),
        (None, "off", False),
        (None, "on", True),
        ("on", "off", True),
        ("off", "on", False),
        ("off", None, False),
    ],
)
def test_unset_it_follows_the_switch_of_the_other_cognee_marks(
    credit, monkeypatch, credit_line, cite_memory, on
):
    for name, value in (
        ("COGNEE_CREDIT_LINE", credit_line),
        ("COGNEE_PLUGIN_CITE_MEMORY", cite_memory),
    ):
        if value is None:
            monkeypatch.delenv(name, raising=False)
        else:
            monkeypatch.setenv(name, value)
    assert credit.is_on() is on
    assert (credit.instruction(SESSION, PROMPT) == credit.INSTRUCTION) is on


# -- The line and its count -----------------------------------------------------------


@pytest.mark.parametrize(
    ("message", "note"),
    [
        (
            "Done.\n\n> Cognee · process_payment has 3 users, so I kept its signature",
            "process_payment has 3 users, so I kept its signature",
        ),
        ("Done.\n>Cognee· the lesson on totals  \n\n", "the lesson on totals"),
        # Every plugin line starts with "Cognee ·": quoting one is not a credit.
        ("The hook said:\nCognee · 2 lessons for this prompt", ""),
        ("> Cognee · an earlier line\nThen the message went on.", ""),
        ("> Cognee ·", ""),
        ("", ""),
        # A message that ends with a question has the line right before the question.
        (
            "Done.\n\n> Cognee · the check found 5 users, so I added a test\n\n"
            "Shall I round `add_vat` the same way?",
            "the check found 5 users, so I added a test",
        ),
        (
            "Done.\n\n> Cognee · the lesson on totals\n\n\nIt has two options.\n**Which one?**\n",
            "the lesson on totals",
        ),
        # The question can open its paragraph, and offer options in a second one.
        (
            "Done.\n\n> Cognee · the graph found only the tests\n\n"
            "Shall I go on? I would return a `Decimal` from `invoice_total`.",
            "the graph found only the tests",
        ),
        (
            "Done.\n\n> Cognee · the lesson on totals\n\nHow should I go on?\n\n"
            "1. Keep it\n2. Drop it",
            "the lesson on totals",
        ),
        # No question, more than the question, or code after the line: not a credit.
        ("Done.\n\n> Cognee · the lesson on totals\n\nThe tests pass.", ""),
        ("> Cognee · the lesson\n\nThe tests pass.\n\nIt is done.\n\nShall I go on?", ""),
        ("> Cognee · the lesson\n\n```py\nx = 1\n```\nShall I go on?", ""),
        ("Done.\n\nShall I go on?", ""),
    ],
)
def test_the_credit_line_is_the_messages_last_line_with_its_quote_mark(credit, message, note):
    assert credit.credit_note(message) == note


@pytest.mark.parametrize(
    ("message", "notes"),
    [
        (
            "Done.\n\n```cognee\nthe graph found 3 users, so I kept it\n```",
            ["the graph found 3 users, so I kept it"],
        ),
        # In its place: before the closing question, or anywhere in the message.
        ("Done.\n\n```cognee\nthe lesson\n```\n\nShall I go on?\n\nThere is more.", ["the lesson"]),
        # The terminal reads the language case-blind; a note over two lines is one.
        ("```Cognee\nthe check found\n5 users\n```", ["the check found 5 users"]),
        ("One.\n```cognee\nfirst\n```\nTwo.\n```cognee\nsecond\n```", ["first", "second"]),
        # Another language, an empty block, or the block inside a quote: not a credit.
        ("```python\nx = 1\n```", []),
        ("Done.\n```cognee\n\n```", []),
        ("> ```cognee\n> quoted\n> ```", []),
        # The line the instruction asked for before.
        ("Done.\n\n> Cognee · the lesson on totals", ["the lesson on totals"]),
    ],
)
def test_the_credit_block_is_read_in_its_place(credit, message, notes):
    assert credit.credit_notes(message) == notes


def test_a_credit_after_the_instruction_is_backed_and_counted_once(suite, credit, temp_home):
    credit.instruction(SESSION, PROMPT)
    messages = ["Done.\n\n> Cognee · send_batch is used by 2 files, so both were tested"]
    credit.at_stop(SESSION, PROMPT, messages)
    credit.at_stop(SESSION, PROMPT, messages)  # a second Stop of the same turn

    [written] = _events(suite, temp_home, "written")
    assert written["backed"] is True and written["asked"] is True
    assert (written["lines"], written["over_cap"]) == (1, 0)
    assert written["notes"] == ["send_batch is used by 2 files, so both were tested"]
    state = _state(suite, temp_home)
    assert state["credited"] == 1 and state["counted"] == [PROMPT]


def test_the_logged_notes_are_masked_like_any_stored_text(suite, credit, temp_home):
    credit.instruction(SESSION, PROMPT)
    messages = [
        "Done.\n\n```cognee\nUsed api_key=sk-live-0123456789abcdefghij from the memory\n```",
        "Then.\n\n```cognee\nKept <private>the client's name</private> out of the test\n```",
    ]
    credit.at_stop(SESSION, PROMPT, messages)

    [written] = _events(suite, temp_home, "written")
    assert written["lines"] == 2
    logged = json.dumps(written["notes"])
    assert "sk-live-0123456789abcdefghij" not in logged and "client's name" not in logged
    assert "[private]" in written["notes"][1]


def test_every_message_of_the_turn_counts_and_more_than_four_is_over_the_cap(
    suite, credit, temp_home
):
    credit.instruction(SESSION, PROMPT)
    messages = [f"Step {n}.\n\n> Cognee · note {n}" for n in range(1, 6)]
    messages.insert(2, "A message with no credit line.")

    credit.at_stop(SESSION, PROMPT, messages)

    [written] = _events(suite, temp_home, "written")
    assert (written["lines"], written["over_cap"]) == (5, 1)
    assert written["notes"] == [f"note {n}" for n in range(1, 6)]
    assert _state(suite, temp_home)["credited"] == 5


def test_a_turn_given_information_backs_a_credit_without_its_own_instruction(
    suite, credit, isolated_modules, monkeypatch, temp_home
):
    turn = isolated_modules(suite, "_turn_lines")
    monkeypatch.setenv("COGNEE_CREDIT_LINE", "on")
    # The instruction came in an earlier turn; this turn's answer came from the code index.
    credit.instruction(SESSION, "prompt-0000")
    turn.admit_chat_line(SESSION, PROMPT, "search_answered", "Cognee · grep send · search")
    turn.admit_chat_line(SESSION, PROMPT, "small_edit", "Cognee · small edit")
    assert turn.list_info_kinds(SESSION, PROMPT) == ["search_answered"]

    credit.at_stop(SESSION, PROMPT, ["> Cognee · the index named send's callers"])

    written = _events(suite, temp_home, "written")[0]
    assert written["backed"] is True and written["asked"] is False
    assert written["given"] == ["search_answered"]


def test_a_credit_in_a_turn_cognee_gave_nothing_is_logged_as_not_backed(suite, credit, temp_home):
    # Allowed (a lesson from an earlier turn), or made up: the log tells them apart later.
    credit.at_stop(SESSION, PROMPT, ["> Cognee · a lesson from earlier in the conversation"])
    written = _events(suite, temp_home, "written")[0]
    assert written["backed"] is False and written["given"] == []


# -- The hooks ------------------------------------------------------------------------


def test_the_stop_hook_counts_the_main_conversations_lines_of_the_turn(
    suite, run_hook, temp_home, tmp_path
):
    if suite.name != "claude-code":
        pytest.skip(f"{suite.name}: the credit line is a Claude Code feature")
    final = "Done.\n\n> Cognee · the retry lesson, so I kept three tries"
    transcript = write_records(
        tmp_path / "session.jsonl",
        [
            said("a0", "Earlier turn.\n\n> Cognee · not this turn", "2026-12-16T09:59:00.000Z"),
            user("u1", "Make the queue retry", "2026-12-16T10:00:00.000Z"),
            said("a1", "Looking.\n\n> Cognee · queue.py has 2 users", "2026-12-16T10:00:05.000Z"),
            said("a2", "Running the tests.", "2026-12-16T10:00:20.000Z"),
            said("a3", final, "2026-12-16T10:00:40.000Z"),
        ],
    )
    stop = {
        "hook_event_name": "Stop",
        "session_id": SESSION,
        "prompt_id": PROMPT,
        "transcript_path": str(transcript),
        "last_assistant_message": final,
    }
    result = run_hook(suite, "turn-summary.py", stdin=stop, env=ON)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "", "the count shows nothing in chat"
    [written] = _events(suite, temp_home, "written")
    assert written["notes"] == ["queue.py has 2 users", "the retry lesson, so I kept three tries"]


def test_the_stop_hook_adds_a_last_message_the_transcript_does_not_hold_yet(
    suite, run_hook, temp_home
):
    if suite.name != "claude-code":
        pytest.skip(f"{suite.name}: the credit line is a Claude Code feature")
    stop = {
        "hook_event_name": "Stop",
        "session_id": SESSION,
        "prompt_id": PROMPT,
        "last_assistant_message": "Done.\n\n> Cognee · the retry lesson, so I kept three tries",
    }
    result = run_hook(suite, "turn-summary.py", stdin=stop, env=ON)
    assert result.returncode == 0, result.stderr
    [written] = _events(suite, temp_home, "written")
    assert written["notes"] == ["the retry lesson, so I kept three tries"]


HANDED = "Handing it over.\n\n```cognee\nCognee's lesson on pricing.py, so I used cognee-edit\n```"
REVIEWED = "Done.\n\n```cognee\nCognee's review found no breakage, so I made no fixes\n```"
REQUEST = user("u1", "Make add_vat refuse a negative rate", "2026-12-17T16:21:02.000Z")
# A turn a background subagent's report starts has no prompt the user typed.
HAND_BACK = user(
    "m1",
    'Another Claude session sent a message:\n<agent-message from="a02f2f7ca86f20e21">\n'
    "[Subagent hand-back]",
    "2026-12-17T16:22:09.000Z",
    isMeta=True,
)
NOTIFICATION = user(
    "n1",
    "<task-notification>\n<task-id>a4ed</task-id>\n</task-notification>",
    "2026-12-17T16:24:48.000Z",
)
FINISHED = "The subagent finished."


def _stop(suite, run_hook, prompt_id: str, transcript, last: str) -> None:
    stop = {
        "hook_event_name": "Stop",
        "session_id": SESSION,
        "prompt_id": prompt_id,
        "transcript_path": str(transcript),
        "last_assistant_message": last,
    }
    result = run_hook(suite, "turn-summary.py", stdin=stop, env=ON)
    assert result.returncode == 0, result.stderr


def test_a_turn_a_subagents_report_starts_does_not_count_the_earlier_turns_notes_again(
    suite, run_hook, temp_home, tmp_path
):
    if suite.name != "claude-code":
        pytest.skip(f"{suite.name}: the credit line is a Claude Code feature")
    path = tmp_path / "session.jsonl"
    first = [REQUEST, said("a1", HANDED, "2026-12-17T16:21:25.000Z")]
    report = [HAND_BACK, said("a2", FINISHED, "2026-12-17T16:22:12.000Z")]
    notified = [NOTIFICATION, said("a3", REVIEWED, "2026-12-17T16:24:59.000Z")]

    _stop(suite, run_hook, "prompt-0001", write_records(path, first), HANDED)
    _stop(suite, run_hook, "prompt-0002", write_records(path, first + report), FINISHED)
    _stop(suite, run_hook, "prompt-0003", write_records(path, first + report + notified), REVIEWED)

    written = _events(suite, temp_home, "written")
    assert [(each["prompt_id"], each["notes"]) for each in written] == [
        ("prompt-0001", ["Cognee's lesson on pricing.py, so I used cognee-edit"]),
        ("prompt-0003", ["Cognee's review found no breakage, so I made no fixes"]),
    ]
    assert _state(suite, temp_home)["credited"] == 2


def test_a_last_message_taken_from_the_payload_is_not_counted_again_once_written(
    suite, run_hook, temp_home, tmp_path
):
    if suite.name != "claude-code":
        pytest.skip(f"{suite.name}: the credit line is a Claude Code feature")
    path = tmp_path / "session.jsonl"
    # The transcript does not hold the answer yet: the Stop takes it from its payload.
    _stop(suite, run_hook, "prompt-0001", write_records(path, [REQUEST]), HANDED)
    written_later = [
        REQUEST,
        said("a1", HANDED, "2026-12-17T16:21:25.000Z"),
        HAND_BACK,
        said("a2", FINISHED, "2026-12-17T16:22:12.000Z"),
    ]
    _stop(suite, run_hook, "prompt-0002", write_records(path, written_later), FINISHED)

    written = _events(suite, temp_home, "written")
    assert [each["prompt_id"] for each in written] == ["prompt-0001"]


@pytest.fixture
def start(suite, hook_module, monkeypatch):
    if suite.name != "claude-code":
        pytest.skip(f"{suite.name}: the credit line is a Claude Code feature")
    module = hook_module(suite, "session-start.py")
    monkeypatch.setenv("COGNEE_CREDIT_LINE", "on")
    return module


def test_session_start_leads_its_context_with_the_instruction(start):
    credit = __import__("_credit")
    first = f"{credit.INSTRUCTION} {credit.FIRST_ADDENDUM}"
    payload = {"session_id": SESSION, "source": "startup"}

    alone = start._apply_credit_instruction({}, payload)
    assert alone["hookSpecificOutput"]["additionalContext"] == first

    output = {"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": "x"}}
    assert start._apply_credit_instruction(output, payload)["hookSpecificOutput"] == {
        "hookEventName": "SessionStart",
        "additionalContext": f"{first}\n\nx",
    }


def test_session_start_without_a_session_id_adds_nothing(start):
    assert start._apply_credit_instruction({}, {}) == {}


@pytest.fixture
def lookup(suite, hook_module, monkeypatch):
    if suite.name != "claude-code":
        pytest.skip(f"{suite.name}: the credit line is a Claude Code feature")
    module = hook_module(suite, "session-context-lookup.py")
    monkeypatch.setattr(module, "get_session_key", lambda: "credit-recall")
    monkeypatch.setenv("COGNEE_CREDIT_LINE", "on")
    return module


def _passages(count: int) -> dict:
    body = "## Relevant passages\n" + "\n---\n".join(
        f"passage {i}: " + "a" * 200 for i in range(count)
    )
    return {"graph": [{"source": "graph", "text": body}]}


def test_recalled_memory_asks_for_the_line_under_the_header_once_a_turn(lookup, monkeypatch):
    from utils.recall import drive_recall

    credit = __import__("_credit")
    first = f"{credit.INSTRUCTION} {credit.FIRST_ADDENDUM}"
    run = drive_recall(
        lookup,
        monkeypatch,
        recall=_passages(2),
        prompt="how is the queue retried?",
        turn=(SESSION, PROMPT),
    )
    context = run.output["hookSpecificOutput"]["additionalContext"]
    header, rest = context.split("\n", 1)
    assert header.startswith("Cognee · recall ")
    assert rest.lstrip("\n").startswith(first + "\n"), "right under the header"
    assert "passage 0" in context

    # Another recall of the same turn: memory, and no second instruction.
    again = drive_recall(
        lookup, monkeypatch, recall=_passages(3), prompt="and how often?", turn=(SESSION, PROMPT)
    )
    assert "Crediting Cognee" not in again.output["hookSpecificOutput"]["additionalContext"]


def test_a_recall_with_no_memory_has_no_instruction_and_leaves_the_turn_its_own(
    lookup, monkeypatch
):
    from utils.recall import drive_recall

    credit = __import__("_credit")
    run = drive_recall(
        lookup, monkeypatch, recall={"graph": []}, prompt="anything here?", turn=(SESSION, PROMPT)
    )
    output = run.output or {}
    assert "Crediting Cognee" not in json.dumps(output)
    assert credit.pending(SESSION, PROMPT) == credit.INSTRUCTION, "the turn still has it to give"


# -- What Cognee stores ----------------------------------------------------------------

BLOCK = "```cognee\nCognee's lesson named the retry limit, so I kept it at three\n```"


@pytest.mark.parametrize(
    "message, stored",
    [
        (f"The limit stays at three.\n\n{BLOCK}", "The limit stays at three."),
        (
            f"I read the queue.\n\n{BLOCK}\n\nNow the tests.\n\n{BLOCK}",
            "I read the queue.\n\nNow the tests.",
        ),
        (f"Done.\n\n{BLOCK}\n\nShall I go on?", "Done.\n\nShall I go on?"),
        ("Done.\n\n> Cognee · the lesson kept the limit", "Done."),
        (
            "Done.\n\n> Cognee · the lesson kept the limit\n\nShall I go on?",
            "Done.\n\nShall I go on?",
        ),
    ],
)
def test_strip_credit_takes_the_blocks_and_the_credit_line_out(credit, message, stored):
    assert credit.strip_credit(message) == stored
    assert credit.credit_notes(credit.strip_credit(message)) == []


@pytest.mark.parametrize(
    "message",
    [
        "An answer with no credit.\n\n\n\nIts blank lines stay.",
        # A plugin line quoted in the middle of an answer is not the credit line.
        "The row said:\n\n> Cognee · applied 1 lesson\n\nThat lesson is about retries.",
        "```python\nimport cognee\n```",
        "",
    ],
)
def test_strip_credit_leaves_a_message_without_a_credit_as_it_is(credit, message):
    assert credit.strip_credit(message) == message


def test_the_answer_cognee_stores_has_no_credit_block(suite, credit, hook_module, monkeypatch):
    """The Stop capture (``store-to-session.py``): the block is the plugin's own request,
    and stored with the answer a later recall would hand it back as memory."""
    store = hook_module(suite, "store-to-session.py")
    entries: list = []
    monkeypatch.setattr(store, "cloud_enabled", lambda *args: False)
    monkeypatch.setattr(store, "hook_log", lambda *a, **k: None)
    monkeypatch.setattr(store, "notify", lambda *a, **k: None)
    monkeypatch.setattr(
        store, "resolve_runtime_mode", lambda: {"mode": "http", "base_url": "http://x"}
    )
    monkeypatch.setattr(store, "_load_session", lambda: (SESSION, "ds", "uid"))
    monkeypatch.setattr(store, "touch_activity", lambda: None)
    monkeypatch.setattr(store, "bump_turn_counter", lambda sid: (1, False))
    monkeypatch.setattr(store, "bump_save_counter", lambda *a, **k: None)
    monkeypatch.setattr(store, "pop_pending_prompt", lambda sid, **k: {"prompt": "q"})
    monkeypatch.setattr(store, "phase_begin", lambda *a, **k: None)
    monkeypatch.setattr(store, "phase_end", lambda *a, **k: None)
    monkeypatch.setattr(store, "server_usable", lambda url="": True)
    monkeypatch.setattr(
        store,
        "remember_entry_via_http",
        lambda dataset, session, entry: entries.append(entry) or {"entry_id": "e"},
    )

    answer = f"The limit stays at three.\n\n{BLOCK}"
    asyncio.run(store._store_assistant_stop({"last_assistant_message": answer}))
    # A message that is only the credit has no answer to store.
    asyncio.run(store._store_assistant_stop({"last_assistant_message": BLOCK}))

    assert [entry["answer"] for entry in entries] == ["The limit stays at three."]
