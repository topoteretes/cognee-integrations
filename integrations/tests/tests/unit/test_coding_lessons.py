"""Lessons at session start, on each prompt and on the first read of a file (SDK-2027).

Claude Code only. The server is a fake of the lessons request (cognee SDK-2023):
it filters, orders and cuts as the real one does, and records every request.
"""

from __future__ import annotations

import datetime
import io
import json
import os
import threading
import time
import urllib.error
import uuid

import pytest
from utils.hooklog import hook_events
from utils.suites import state_dir

SESSION, PROMPT, AGENT = "session-lessons-1", "prompt-0001", "ad83236d7eb2244bf"
DATASET = "11111111-1111-4111-8111-111111111111"
OTHER_DATASET = "22222222-2222-4222-8222-222222222222"
SCOPE = ["project-shop-0123456789abcdef"]
OLD_SCOPE = ["project-shop-fedcba9876543210"]
OTHER = ["project-cognee-00000000000000aa"]
#: The tests' dates are in December 2026; "today" is pinned so the year stays off.
TODAY = datetime.date(2026, 12, 11)


class _Today(datetime.date):
    @classmethod
    def today(cls):
        return TODAY


def lesson(
    number: int,
    statement: str,
    *,
    uses: int = 0,
    sets=None,
    files=(),
    distance=None,
    status="",
    moved_to="",
    origin="session",
) -> dict:
    metadata = {"session_date": f"2026-12-{number % 28 or 28:02d}", "git_branch": "main"}
    if origin == "markdown":
        metadata = {"source_file": "README.md"}
    row = {
        # The number is the tag: lesson 3 is [L-000003].
        "dataId": str(uuid.UUID(int=number << 104)),
        "statement": statement,
        "origin": origin,
        "projectNodeSets": list(SCOPE if sets is None else sets),
        "metadata": metadata,
        "gateStatus": "passed",
        "useCount": uses,
        "_files": list(files),
    }
    if distance is not None:
        row["distance"] = distance
    if status:
        row["stampStatus"] = status
    if moved_to:
        row["movedTo"] = moved_to
    return row


class Server:
    """The lessons request, as cognee answers it."""

    def __init__(self, rows=(), todo=()):
        self.rows = {DATASET: list(rows)}
        self.todo = list(todo)
        self.requests: list = []
        self.uses: list = []
        self.delay = 0.0
        #: A server from cognee #7313 on names the files that have a stamped lesson
        #: (``stampedFiles``); an older one does not, and neither do these scopes.
        self.names_stamped_files = False
        self.scopes_without_stamped_files: list = []

    def ask(self, dataset_id, body, timeout):
        self.requests.append((dataset_id, dict(body)))
        if self.delay:
            time.sleep(self.delay)
        scope = sorted(body["projectNodeSets"])
        rows = list(self.rows.get(dataset_id, []))
        own = [row for row in rows if sorted(row["projectNodeSets"]) == scope]
        if "file" in body:
            rows = [row for row in rows if body["file"] in row["_files"]]
        if "query" not in body:
            rows = [row for row in rows if row in own]
            rows.sort(key=lambda row: row["useCount"], reverse=True)
        else:
            if body.get("projects") == "own":
                rows = [row for row in rows if row in own]
            elif body.get("projects") == "others":
                rows = [row for row in rows if row not in own]
            if body.get("onlyUnstampedFromOtherProjects"):
                rows = [row for row in rows if row in own or not row["_files"]]
            if "maxDistance" in body:
                rows = [
                    row
                    for row in rows
                    if row.get("distance") is not None and row["distance"] <= body["maxDistance"]
                ]
            rows.sort(key=lambda row: row.get("distance", 9))
        total = len(rows)
        if body.get("limit"):
            rows = rows[: body["limit"]]
        answer = {
            "stampsChecked": bool(body.get("checkout")),
            "totalLessons": total,
            "lessons": [{k: v for k, v in row.items() if k != "_files"} for row in rows],
            "todoItems": self.todo if dataset_id == DATASET else [],
        }
        if (
            self.names_stamped_files
            and "file" not in body
            and body["projectNodeSets"] not in self.scopes_without_stamped_files
        ):
            # The request's project, whatever its query, distance or limit.
            answer["stampedFiles"] = sorted({path for row in own for path in row["_files"]})
        return answer


@pytest.fixture
def server():
    return Server()


@pytest.fixture
def cl(suite, isolated_modules, monkeypatch, server, tmp_path):
    """``_coding_lessons`` in coding mode, on the fake server, in project ``shop``."""
    if suite.name != "claude-code":
        pytest.skip(f"{suite.name}: lessons at these moments are a Claude Code feature")
    module = isolated_modules(suite, "_coding_lessons")
    monkeypatch.setattr(module, "date", _Today)
    monkeypatch.setenv("COGNEE_CODING_MEMORY", "true")
    monkeypatch.delenv("COGNEE_HOOK_SERVER_WAIT", raising=False)
    root = tmp_path / "shop"
    root.mkdir()
    project = {
        "dataset_id": DATASET,
        "scopes": [SCOPE],
        "name": "shop",
        "root": str(root),
        "folder": str(root),
        "checkout": str(root),
        "branch": "main",
    }
    monkeypatch.setattr(module, "supported", lambda **k: True)
    monkeypatch.setattr(module, "project_of", lambda cwd: project)
    monkeypatch.setattr(module, "_ask", server.ask)
    monkeypatch.setattr(
        module, "_send_uses", lambda datasets: server.uses.append(dict(datasets)) or True
    )
    module.project = project
    module.root = root
    return module


def _events(suite, home, name) -> list:
    return [detail for event, detail in hook_events(suite, home) if event == name]


def _state(suite, home) -> dict:
    path = state_dir(suite, home) / "sessions" / SESSION / "lessons.json"
    return json.loads(path.read_text(encoding="utf-8"))


# -- Session start -----------------------------------------------------------------------


def test_start_shows_one_header_with_the_counts_and_the_ten_most_used_lessons(
    suite, cl, server, temp_home
):
    server.rows[DATASET] = [lesson(n, f"Lesson number {n}.", uses=n) for n in range(1, 12)]
    server.rows[DATASET].append(lesson(12, "Read the README first.", uses=40, origin="markdown"))
    server.todo = [{"id": "t1", "text": "Finish the stamp test", "updatedAt": "2026-12-09T10:00"}]

    context, message = cl.at_start(SESSION, str(cl.root))

    shown = message.splitlines()
    assert shown[0] == "Cognee · shop · 12 lessons · 1 open item"
    lessons = [line for line in shown[1:] if not line.startswith("- open:")]
    assert len(lessons) == 10
    # Most used first, each with when and from what it was learned.
    assert lessons[0] == '- "Read the README first." · from README.md'
    assert lessons[1] == '- "Lesson number 11." · learned 11 Dec from a session on main'
    assert all(" · learned " in line or " · from " in line for line in lessons)
    assert shown[-1] == '- open: "Finish the stamp test (from 9 Dec)"'

    assert context.startswith("## Cognee · lessons for shop\n")
    assert context.count("\n- [L-") == 10
    assert "- Finish the stamp test (from 9 Dec)" in context
    # One request, for ten lessons of this branch, with the checkout.
    assert server.requests == [
        (
            DATASET,
            {
                "projectNodeSets": SCOPE,
                "limit": 10,
                "gitBranch": "main",
                "checkout": str(cl.root),
            },
        )
    ]
    state = _state(suite, temp_home)
    assert state["start_given"] is True and state["own_total"] == 12
    logged = _events(suite, temp_home, "coding_start_lessons")[0]
    assert len(logged["lessons"]) == 10 and logged["total"] == 12
    # The log names ids, never the text.
    assert "Lesson number" not in json.dumps(hook_events(suite, temp_home))


def test_a_resumed_session_gets_only_what_it_lacks_and_a_compaction_gets_all_again(cl, server):
    server.rows[DATASET] = [lesson(1, "Run the tests with `ENV=test pytest`.")]
    assert cl.at_start(SESSION, str(cl.root))[0]
    assert cl.at_start(SESSION, str(cl.root), "resume") == ("", "")
    again, message = cl.at_start(SESSION, str(cl.root), "compact")
    assert "[L-000001]" in again and message.startswith("Cognee · shop · 1 lesson")


def test_a_project_without_lessons_or_open_items_is_silent_at_start(suite, cl, temp_home):
    assert cl.at_start(SESSION, str(cl.root)) == ("", "")
    assert _state(suite, temp_home)["own_total"] == 0


def test_lessons_of_an_earlier_scope_of_the_project_count_too(cl, server):
    cl.project["scopes"] = [SCOPE, OLD_SCOPE]
    server.rows[DATASET] = [
        lesson(1, "New scope lesson.", uses=1),
        lesson(2, "Old scope lesson.", uses=5, sets=OLD_SCOPE),
    ]
    _context, message = cl.at_start(SESSION, str(cl.root))
    assert message.splitlines()[:3] == [
        "Cognee · shop · 2 lessons",
        '- "Old scope lesson." · learned 2 Dec from a session on main',
        '- "New scope lesson." · learned 1 Dec from a session on main',
    ]


def test_nothing_is_given_at_start_without_the_servers_lessons_request(cl, server, monkeypatch):
    monkeypatch.setattr(cl, "supported", lambda **k: False)
    server.rows[DATASET] = [lesson(1, "A lesson.")]
    assert cl.at_start(SESSION, str(cl.root)) == ("", "")
    assert server.requests == []
    assert cl.unsupported_notice() == (
        "Cognee · lessons are off (this Cognee server has no lesson store; update cognee)"
    )


# -- Lessons the instruction files already hold ----------------------------------------------


def test_a_lesson_that_an_instruction_file_holds_word_for_word_is_never_given(
    suite, cl, server, temp_home
):
    # CLAUDE.md imports AGENTS.md, as this repository's does; Claude Code loads both.
    (cl.root / "CLAUDE.md").write_text("@AGENTS.md\n", encoding="utf-8")
    (cl.root / "AGENTS.md").write_text(
        "# Guidance\n\n**Methodology**: surgical changes only;\nfix root causes, not symptoms.\n\n"
        "- [`workers/`](workers/) contains the subprocess workers.\n",
        encoding="utf-8",
    )
    (cl.root / "README.md").write_text("Read the README first.\n", encoding="utf-8")
    (cl.root / "queue.py").write_text("pass\n", encoding="utf-8")
    server.rows[DATASET] = [
        # A paragraph of AGENTS.md, wrapped there over two lines.
        lesson(1, "**Methodology**: surgical changes only; fix root causes, not symptoms.", uses=9),
        lesson(
            2,
            "[`workers/`](workers/) contains the subprocess workers.",
            uses=8,
            distance=0.1,
            files=["queue.py"],
        ),
        lesson(
            3, "Run the tests with `ENV=test pytest`.", uses=1, distance=0.2, files=["queue.py"]
        ),
        # README.md is not an instruction file: Claude Code does not load it.
        lesson(4, "Read the README first.", uses=0, origin="markdown"),
    ]

    context, message = cl.at_start(SESSION, str(cl.root), "resume")

    assert message.splitlines() == [
        "Cognee · shop · 4 lessons",
        '- "Run the tests with `ENV=test pytest`." · learned 3 Dec from a session on main',
        '- "Read the README first." · from README.md',
    ]
    assert "Methodology" not in context and "workers/" not in context
    assert _events(suite, temp_home, "coding_lessons_restated") == [
        {"lessons": [str(uuid.UUID(int=1 << 104)), str(uuid.UUID(int=2 << 104))]}
    ]
    assert sorted(_state(suite, temp_home)["known"]) == [
        str(uuid.UUID(int=3 << 104)),
        str(uuid.UUID(int=4 << 104)),
    ]
    # Neither a prompt near it nor the first read of its file gives it.
    assert cl.for_prompt(SESSION, PROMPT, "where are the workers?", str(cl.root)) == ("", "")
    block, _line = cl.for_file(SESSION, PROMPT, AGENT, str(cl.root / "queue.py"), str(cl.root))
    assert "[L-000003]" in block and "[L-000002]" not in block


def test_the_instruction_files_are_those_of_the_sessions_folders_and_their_imports(cl):
    package = cl.root / "packages" / "api"
    (package / ".claude").mkdir(parents=True)
    (cl.root / "docs").mkdir()
    (cl.root / "CLAUDE.md").write_text(
        "Root rules.\nSee @docs/style.md.\nNot `@docs/quoted.md`.\n```\n@docs/fenced.md\n```\n",
        encoding="utf-8",
    )
    # A relative import counts from the importing file; a file may import its importer.
    (cl.root / "docs" / "style.md").write_text("Style rules. @more.md @../CLAUDE.md\n", "utf-8")
    (cl.root / "docs" / "more.md").write_text("More   rules.\n", encoding="utf-8")
    (cl.root / "docs" / "quoted.md").write_text("Quoted.\n", encoding="utf-8")
    (cl.root / "docs" / "fenced.md").write_text("Fenced.\n", encoding="utf-8")
    (cl.root / "CLAUDE.local.md").write_text("Local rules.\n", encoding="utf-8")
    (package / ".claude" / "CLAUDE.md").write_text("Package rules.\n", encoding="utf-8")
    (cl.root / "packages" / "web").mkdir()
    (cl.root / "packages" / "web" / "CLAUDE.md").write_text("Web rules.\n", encoding="utf-8")
    (cl.root / "AGENTS.md").write_text("Nothing imports this.\n", encoding="utf-8")

    texts = " | ".join(cl.instruction_texts({"root": str(cl.root), "folder": str(package)}))

    for held in ("Root rules.", "Style rules.", "More rules.", "Local rules.", "Package rules."):
        assert held in texts
    for absent in ("Quoted.", "Fenced.", "Web rules.", "Nothing imports this."):
        assert absent not in texts
    assert texts.count("Root rules.") == 1


def _instructions(cl) -> list:
    return cl.instruction_texts({"root": str(cl.root), "folder": str(cl.root)})


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="needs pipes and links")
def test_an_import_that_never_ends_is_not_followed(cl):
    """Two links to their own folder doubled the paths at every import, and a pipe or a
    device blocks its reader: a resumed session waited for the hook's own limit."""
    for name in ("a", "b"):
        os.symlink(".", cl.root / name)
    os.mkfifo(cl.root / "pipe.md")
    (cl.root / "CLAUDE.md").write_text(
        "Rules. @a/CLAUDE.md @b/CLAUDE.md @pipe.md @/dev/null @more.md\n", encoding="utf-8"
    )
    (cl.root / "more.md").write_text("More rules.\n", encoding="utf-8")
    texts: list = []
    # On a thread, so that a walk without an end fails here and does not stop the suite.
    walk = threading.Thread(target=lambda: texts.extend(_instructions(cl)), daemon=True)
    walk.start()
    walk.join(10)
    assert not walk.is_alive()
    assert [text.split(" @")[0] for text in texts] == ["Rules.", "More rules."]


def test_imports_are_followed_as_far_as_claude_code_follows_them(cl, monkeypatch):
    names = ["CLAUDE.md", *(f"{hop}.md" for hop in range(1, 7))]
    for hop, name in enumerate(names):
        following = f"@{hop + 1}.md" if hop < 6 else ""
        (cl.root / name).write_text(f"Rule {hop}. {following}\n", encoding="utf-8")
    assert [text[:7] for text in _instructions(cl)] == [f"Rule {hop}." for hop in range(5)]
    # The shortest way to a file counts: 3.md is one import away now, so 6.md is four away.
    (cl.root / "CLAUDE.md").write_text("Rule 0. @1.md @3.md\n", encoding="utf-8")
    assert len(_instructions(cl)) == 7

    monkeypatch.setattr(cl, "MAX_INSTRUCTION_FILES", 3)
    assert [text[:7] for text in _instructions(cl)] == ["Rule 0.", "Rule 1.", "Rule 3."]
    monkeypatch.setattr(cl, "MAX_INSTRUCTION_BYTES", 6)
    assert _instructions(cl) == ["Rule 0"]


# -- Each prompt ---------------------------------------------------------------------------


def test_a_prompt_gets_the_nearest_lessons_it_lacks_and_none_twice(suite, cl, server, temp_home):
    server.rows[DATASET] = [
        lesson(1, "Most used.", uses=9, distance=0.9),
        *[lesson(n, f"Near lesson {n}.", distance=n / 10) for n in range(2, 7)],
    ]
    # Start gives one lesson: the cap is lowered so the rest stays for the prompts.
    cl.START_LIMIT = 1
    cl.at_start(SESSION, str(cl.root))
    server.requests.clear()

    context, line = cl.for_prompt(SESSION, PROMPT, "how do I run the queue tests?", str(cl.root))

    assert line == 'Cognee · 3 lessons for this prompt: "Near lesson 2." and 2 more'
    assert context.startswith("## Cognee · lessons for this prompt\n")
    assert [part[:10] for part in context.split("\n- ")[1:]] == [
        "[L-000002]",
        "[L-000003]",
        "[L-000004]",
    ]
    assert "Near lesson 2." in context and "Near lesson 4." in context
    assert "Near lesson 6." not in context  # farther than the cutoff, 0.5
    (_dataset, body) = server.requests[0]
    assert body["projects"] == "own" and body["maxDistance"] == 0.5
    assert body["query"] == "how do I run the queue tests?"

    # The next prompt gets only the one lesson within the cutoff it lacks.
    context, line = cl.for_prompt(SESSION, "prompt-0002", "and the worker tests?", str(cl.root))
    assert line == 'Cognee · 1 lesson for this prompt: "Near lesson 5."'
    assert cl.for_prompt(SESSION, "prompt-0003", "and again?", str(cl.root)) == ("", "")
    assert len(_events(suite, temp_home, "coding_prompt_lessons")) == 2


def test_a_prompt_that_matches_no_lesson_shows_no_line(cl, server):
    server.rows[DATASET] = [lesson(1, "Far away.", distance=0.95)]
    cl.at_start(SESSION, str(cl.root), "compact")
    assert cl.for_prompt(SESSION, PROMPT, "an unrelated question", str(cl.root)) == ("", "")


def test_the_first_prompt_gives_the_start_lessons_when_session_start_could_not(cl, server):
    server.rows[DATASET] = [lesson(1, "Use the worker queue.", uses=3, distance=0.2)]
    context, line = cl.for_prompt(SESSION, PROMPT, "how does the queue work?", str(cl.root))
    assert line.splitlines() == [
        "Cognee · shop · 1 lesson",
        '- "Use the worker queue." · learned 1 Dec from a session on main',
    ]
    assert context.count("[L-") == 1 + cl.INSTRUCTION.count("[L-")
    assert cl.for_prompt(SESSION, "prompt-0002", "how does the queue work?", str(cl.root)) == (
        "",
        "",
    )


@pytest.mark.parametrize("source", ["startup", "clear"])
def test_a_new_conversation_gets_nothing_at_start_and_its_first_prompt_ranks_the_start(
    suite, cl, server, temp_home, source
):
    server.rows[DATASET] = [
        lesson(1, "About the earlier session's work.", uses=9, distance=0.9),
        lesson(2, "About the queue.", distance=0.2),
        lesson(3, "About another project.", distance=0.1, sets=OTHER),
    ]
    server.todo = [{"id": "t1", "text": "Finish the queue", "updatedAt": "2026-12-09"}]

    assert cl.at_start(SESSION, str(cl.root), source) == ("", "")
    assert server.requests == []

    context, line = cl.for_prompt(SESSION, PROMPT, "how does the queue work?", str(cl.root))

    # One request: the start lessons ranked by the prompt, of this project only, with
    # the branch's open items, and no cutoff, so a far lesson still fills the block.
    assert len(server.requests) == 1
    (_dataset, body) = server.requests[0]
    assert body["query"] == "how does the queue work?" and body["projects"] == "own"
    assert body["gitBranch"] == "main" and body["limit"] == cl.START_LIMIT
    assert "maxDistance" not in body
    assert line.splitlines() == [
        "Cognee · shop · 2 lessons · 1 open item",
        '- "About the queue." · learned 2 Dec from a session on main',
        '- "About the earlier session\'s work." · learned 1 Dec from a session on main',
        '- open: "Finish the queue (from 9 Dec)"',
    ]
    assert context.index("[L-000002]") < context.index("[L-000001]")
    assert "[L-000003]" not in context
    assert _events(suite, temp_home, "coding_start_lessons")[-1]["source"] == "prompt"
    # The next prompt asks as before, for the nearest lessons it lacks.
    server.requests.clear()
    cl.for_prompt(SESSION, "prompt-0002", "and the worker?", str(cl.root))
    assert [body.get("maxDistance") for _d, body in server.requests] == [0.5]


def test_a_cleared_session_whose_start_was_given_ranks_it_again_by_the_next_prompt(cl, server):
    server.rows[DATASET] = [lesson(1, "A lesson.", distance=0.3)]
    assert cl.at_start(SESSION, str(cl.root), "compact")[0]
    cl.at_start(SESSION, str(cl.root), "clear")
    server.requests.clear()
    cl.for_prompt(SESSION, PROMPT, "a question", str(cl.root))
    assert server.requests[0][1]["query"] == "a question"


def test_a_new_conversation_in_a_project_without_lessons_asks_other_projects(cl, server):
    server.rows[DATASET] = [lesson(3, "A lesson of another project.", distance=0.1, sets=OTHER)]
    cl.at_start(SESSION, str(cl.root), "startup")
    context, line = cl.for_prompt(SESSION, PROMPT, "a question", str(cl.root))
    assert [body.get("projects") for _d, body in server.requests] == ["own", "others"]
    assert "A lesson of another project." in context and "from cognee" in line


def test_the_first_prompt_of_a_new_conversation_says_when_the_checkout_cannot_be_read(
    cl, server, monkeypatch
):
    ask = server.ask
    monkeypatch.setattr(cl, "_ask", lambda *args: {**ask(*args), "stampsChecked": False})
    cl.at_start(SESSION, str(cl.root), "clear")
    notice = (
        "Cognee · lessons are not checked against your code (the Cognee server cannot "
        "read this checkout)"
    )
    # Said with no lessons to give too, and once.
    assert cl.for_prompt(SESSION, PROMPT, "a question", str(cl.root)) == ("", notice)
    server.rows[DATASET] = [lesson(1, "A lesson.", distance=0.1)]
    _context, line = cl.for_prompt(SESSION, "prompt-0002", "a question", str(cl.root))
    assert notice not in line


def test_the_start_shows_the_newest_open_items_and_counts_them_all(cl, server):
    server.rows[DATASET] = [lesson(1, "A lesson.")]
    server.todo = [
        {"id": f"t{n}", "text": f"Item {n}", "updatedAt": f"2026-12-0{n}T10:00"}
        for n in range(1, 10)
    ]
    _context, message = cl.at_start(SESSION, str(cl.root))
    shown = message.splitlines()
    assert shown[0] == "Cognee · shop · 1 lesson · 9 open items"
    assert [line for line in shown if line.startswith("- open:")] == [
        f'- open: "Item {n} (from {n} Dec)"' for n in range(5, 10)
    ]


def test_without_a_branch_the_start_shows_no_open_items(cl, server):
    cl.project["branch"] = ""
    server.rows[DATASET] = [lesson(1, "A lesson.")]
    server.todo = [{"id": "t1", "text": "Another branch's item", "updatedAt": "2026-12-09"}]
    context, message = cl.at_start(SESSION, str(cl.root))
    assert "open" not in message
    assert "Another branch's item" not in context


def test_a_server_that_cannot_read_the_checkout_says_so_at_start(cl, server, monkeypatch):
    server.rows[DATASET] = [lesson(1, "A lesson.")]
    ask = server.ask
    monkeypatch.setattr(cl, "_ask", lambda *args: {**ask(*args), "stampsChecked": False})
    _context, message = cl.at_start(SESSION, str(cl.root))
    assert message.splitlines()[-1] == (
        "Cognee · lessons are not checked against your code (the Cognee server cannot "
        "read this checkout)"
    )


REPOSITORY_DATASET = "00000000-0000-0000-0000-00000000c0de"


def test_the_first_lessons_of_an_indexed_repository_are_given_too(cl, server):
    server.rows[DATASET] = [lesson(1, "Learned in a session.", distance=0.2)]
    server.rows[REPOSITORY_DATASET] = [
        lesson(2, "Run the tests with ENV=test.", distance=0.1, origin="markdown")
    ]
    cl.project["first_lessons_dataset_id"] = REPOSITORY_DATASET
    context, line = cl.for_prompt(SESSION, PROMPT, "a question", str(cl.root))
    assert "Learned in a session." in context and "Run the tests with ENV=test." in context
    assert "2 lessons" in line and "from README.md" in line
    # Under the project the session writes with, in both datasets.
    asked = [(dataset, body["projectNodeSets"]) for dataset, body in server.requests]
    assert sorted(asked) == sorted([(DATASET, SCOPE), (REPOSITORY_DATASET, SCOPE)])


def test_a_failing_dataset_of_the_repository_costs_no_lesson_of_the_sessions(
    cl, server, monkeypatch
):
    server.rows[DATASET] = [lesson(1, "Learned in a session.", distance=0.2)]
    cl.project["first_lessons_dataset_id"] = REPOSITORY_DATASET
    ask = server.ask

    def refuse(dataset_id, body, timeout):
        if dataset_id == REPOSITORY_DATASET:
            raise urllib.error.HTTPError("http://x", 404, "deleted", {}, None)
        return ask(dataset_id, body, timeout)

    monkeypatch.setattr(cl, "_ask", refuse)
    assert "Learned in a session." in cl.for_prompt(SESSION, PROMPT, "q", str(cl.root))[0]


@pytest.mark.parametrize("code, given", [(422, True), (500, False)])
def test_first_lessons_are_given_while_the_sessions_dataset_is_still_empty(
    cl, server, monkeypatch, code, given
):
    """cognee before #7458 answers 422 to a query on a dataset without text: a new
    user's. Another failure of that dataset is one, as before."""
    server.rows[REPOSITORY_DATASET] = [lesson(2, "Run the tests with ENV=test.", distance=0.1)]
    cl.project["first_lessons_dataset_id"] = REPOSITORY_DATASET
    ask = server.ask

    def answer(dataset_id, body, timeout):
        if dataset_id == DATASET:
            raise urllib.error.HTTPError("http://x", code, "error", {}, None)
        return ask(dataset_id, body, timeout)

    monkeypatch.setattr(cl, "_ask", answer)
    context, _line = cl.for_prompt(SESSION, PROMPT, "a question", str(cl.root))
    assert ("Run the tests with ENV=test." in context) is given


def _nothing_to_search() -> urllib.error.HTTPError:
    """cognee's answer to a query on a dataset without any stored text (cognee #7458)."""
    detail = {"detail": "No searchable memory in dataset 'shop' (id: 1): empty [NoDataError]"}
    body = io.BytesIO(json.dumps(detail).encode())
    return urllib.error.HTTPError("http://x", 404, "Not Found", {}, body)


def test_a_dataset_with_nothing_to_search_yet_has_no_lessons(
    suite, cl, server, monkeypatch, temp_home
):
    """A dataset that was just made: no lessons, no failure, and no line that says the
    lessons are not checked."""
    monkeypatch.setattr(cl, "_ask", lambda *args: (_ for _ in ()).throw(_nothing_to_search()))
    assert cl.for_prompt(SESSION, PROMPT, "a question", str(cl.root)) == ("", "")
    assert _events(suite, temp_home, "coding_lessons_failed") == []
    assert _events(suite, temp_home, "coding_lessons_unchecked") == []
    state = _state(suite, temp_home)
    assert state["start_given"] is True and state["own_total"] == 0


@pytest.mark.parametrize("source", ["repository", "other project"])
def test_a_dataset_with_nothing_to_search_yet_costs_no_lesson_of_another(
    suite, cl, server, monkeypatch, temp_home, source
):
    """The first lessons of the repository and the lessons of other projects still come."""
    import _plugin_common as plugin_common

    monkeypatch.setattr(
        plugin_common, "resolve_active_dataset_ids", lambda *a: (DATASET, [DATASET, OTHER_DATASET])
    )
    if source == "repository":
        server.rows[REPOSITORY_DATASET] = [lesson(2, "From elsewhere.", distance=0.1)]
        cl.project["first_lessons_dataset_id"] = REPOSITORY_DATASET
    else:
        server.rows[OTHER_DATASET] = [lesson(4, "From elsewhere.", sets=OTHER, distance=0.2)]
    ask = server.ask

    def answer(dataset_id, body, timeout):
        if dataset_id == DATASET and "query" in body:
            raise _nothing_to_search()
        return ask(dataset_id, body, timeout)

    monkeypatch.setattr(cl, "_ask", answer)
    context, _line = cl.for_prompt(SESSION, PROMPT, "a question", str(cl.root))
    assert "From elsewhere." in context
    assert _events(suite, temp_home, "coding_lessons_failed") == []


@pytest.mark.parametrize("code", [403, 404, 500])
def test_another_error_of_the_sessions_dataset_is_still_a_failure(
    suite, cl, server, monkeypatch, temp_home, code
):
    """A 404 that does not name the empty dataset (a route the server lacks) is one too."""

    def refuse(dataset_id, body, timeout):
        body = io.BytesIO(b'{"detail": "Not Found"}')
        raise urllib.error.HTTPError("http://x", code, "error", {}, body)

    monkeypatch.setattr(cl, "_ask", refuse)
    assert cl.for_prompt(SESSION, PROMPT, "a question", str(cl.root)) == ("", "")
    failed = _events(suite, temp_home, "coding_lessons_failed")
    assert [event["moment"] for event in failed] == ["prompt"]
    assert str(code) in failed[0]["error"]


# -- The project's lessons in the other datasets it learned in --------------------------------


def test_a_new_conversation_gets_the_lessons_its_project_learned_in_another_dataset(
    suite, cl, server, temp_home
):
    """An earlier session of the project had switched datasets and learned there."""
    server.rows[DATASET] = [lesson(1, "Pin the cognee version in CI.", sets=OTHER, distance=0.1)]
    server.rows[OTHER_DATASET] = [
        lesson(2, "Run the tests with ENV=test.", distance=0.3),
        lesson(3, "Of another project.", sets=OTHER, distance=0.1),
        lesson(4, "Stored without a project.", sets=[], distance=0.1),
    ]
    cl.project["other_dataset_ids"] = [OTHER_DATASET]
    cl.at_start(SESSION, str(cl.root), "startup")

    context, line = cl.for_prompt(SESSION, PROMPT, "how do I run the tests?", str(cl.root))

    assert context.startswith("## Cognee · lessons for shop\n")
    assert "Run the tests with ENV=test." in context
    assert "Of another project." not in context and "Stored without a project." not in context
    assert line.startswith("Cognee · shop · 1 lesson\n")
    asked = [(dataset, body["projectNodeSets"]) for dataset, body in server.requests]
    assert sorted(asked) == sorted([(DATASET, SCOPE), (OTHER_DATASET, SCOPE)])
    assert _events(suite, temp_home, "coding_start_lessons")[0]["total"] == 1
    assert _events(suite, temp_home, "coding_cross_project_lessons") == []
    # A use is sent to the dataset the lesson is in.
    assert _state(suite, temp_home)["known"][lesson(2, "")["dataId"]]["d"] == OTHER_DATASET


def test_lessons_in_another_dataset_are_given_at_start_on_later_prompts_and_for_a_file(
    suite, cl, server, temp_home
):
    server.names_stamped_files = True
    server.rows[OTHER_DATASET] = [
        lesson(1, "Most used.", uses=5, distance=0.9),
        lesson(2, "Retry a queue job three times.", distance=0.2, files=["queue.py"]),
    ]
    cl.project["other_dataset_ids"] = [OTHER_DATASET]
    cl.START_LIMIT = 1

    context, _line = cl.at_start(SESSION, str(cl.root), "resume")
    assert "Most used." in context and "Retry a queue job" not in context
    assert _state(suite, temp_home)["own_total"] == 2
    assert _state(suite, temp_home)["stamped"]["files"] == ["queue.py"]

    context, _line = cl.for_file(SESSION, PROMPT, AGENT, str(cl.root / "queue.py"), str(cl.root))
    assert "Retry a queue job three times." in context

    context, line = cl.for_prompt(SESSION, PROMPT, "how do we retry a job?", str(cl.root))
    assert "Retry a queue job three times." in context
    assert line.startswith("Cognee · 1 lesson for this prompt")


def test_the_other_datasets_are_not_asked_for_the_lessons_without_a_project(cl, server):
    """With an empty scope the server answers the lessons that carry no project, and
    in another dataset those are of any project."""
    server.rows[OTHER_DATASET] = [lesson(1, "Stored without a project.", sets=[], distance=0.1)]
    cl.project["scopes"] = [[]]
    cl.project["other_dataset_ids"] = [OTHER_DATASET]
    cl.at_start(SESSION, str(cl.root), "resume")
    cl.for_prompt(SESSION, PROMPT, "a question", str(cl.root))
    assert OTHER_DATASET not in [
        dataset for dataset, body in server.requests if body.get("projects") != "others"
    ]


def test_an_earlier_scope_is_asked_only_in_the_sessions_dataset(cl, server):
    cl.project["scopes"] = [SCOPE, OLD_SCOPE]
    cl.project["other_dataset_ids"] = [OTHER_DATASET]
    cl.at_start(SESSION, str(cl.root), "resume")
    asked = [(dataset, body["projectNodeSets"]) for dataset, body in server.requests]
    assert sorted(asked) == sorted([(DATASET, SCOPE), (DATASET, OLD_SCOPE), (OTHER_DATASET, SCOPE)])


def test_no_more_datasets_are_asked_than_the_bound_and_the_first_recorded_are(cl, server):
    listed = [str(uuid.UUID(int=number)) for number in range(1, 10)]
    cl.project["first_lessons_dataset_id"] = REPOSITORY_DATASET
    cl.project["other_dataset_ids"] = [REPOSITORY_DATASET, DATASET, *listed]
    cl.at_start(SESSION, str(cl.root), "resume")
    assert [dataset for dataset, _body in server.requests] == [
        DATASET,
        REPOSITORY_DATASET,
        *listed[: cl.CROSS_DATASETS - 2],
    ]


def _refuse(cl, server, monkeypatch, code) -> None:
    ask = server.ask

    def refuse(dataset_id, body, timeout):
        if dataset_id == OTHER_DATASET:
            raise urllib.error.HTTPError("http://x", code, "error", {}, None)
        return ask(dataset_id, body, timeout)

    monkeypatch.setattr(cl, "_ask", refuse)


def test_another_dataset_that_fails_costs_no_lesson_of_the_sessions(cl, server, monkeypatch):
    server.rows[DATASET] = [lesson(1, "Learned in a session.", distance=0.2)]
    cl.project["other_dataset_ids"] = [OTHER_DATASET]
    forgotten = []
    monkeypatch.setattr(
        cl, "_forget_learning_datasets", lambda project, gone: forgotten.append(gone)
    )
    _refuse(cl, server, monkeypatch, 500)
    assert "Learned in a session." in cl.for_prompt(SESSION, PROMPT, "q", str(cl.root))[0]
    assert forgotten == []


def test_another_dataset_the_server_refuses_to_read_is_not_asked_again(
    suite, cl, server, temp_home, monkeypatch
):
    """403: the dataset was deleted, or is no longer shared with this user."""
    plugin_common = __import__("_plugin_common")
    monkeypatch.setattr(plugin_common, "auto_recall_active", lambda *a: True)
    monkeypatch.setattr(cl, "_session_folder", lambda: str(cl.root))
    kept = str(uuid.UUID(int=7))
    cl.note_learning_dataset(OTHER_DATASET)
    cl.note_learning_dataset(kept)
    key = __import__("_project_identity").identify_project_and_checkout(str(cl.root))["key"]
    cl.project["key"] = key
    cl.project["other_dataset_ids"] = cl._other_datasets(key, DATASET)
    assert sorted(cl.project["other_dataset_ids"]) == sorted([OTHER_DATASET, kept])
    server.rows[DATASET] = [lesson(1, "Learned in a session.", distance=0.2)]
    _refuse(cl, server, monkeypatch, 403)

    assert "Learned in a session." in cl.for_prompt(SESSION, PROMPT, "q", str(cl.root))[0]

    assert cl._other_datasets(key, DATASET) == [kept]
    assert _events(suite, temp_home, "coding_lessons_dataset_forgotten") == [{"datasets": 1}]


CHECK_FAILED = (
    "Cognee · lessons are not checked against your code (the Cognee server failed to "
    "check them, HTTP 500)"
)


def _fail_with_a_checkout(cl, server, monkeypatch, code=500) -> None:
    """The server fails every request that names the checkout, as cognee 1.6.18 does
    after a commit: enola then puts a warning before its JSON."""

    def ask(dataset_id, body, timeout):
        if "checkout" in body:
            server.requests.append((dataset_id, dict(body)))
            raise urllib.error.HTTPError("http://x", code, "error", {}, None)
        return server.ask(dataset_id, body, timeout)

    monkeypatch.setattr(cl, "_ask", ask)


def test_lessons_come_unchecked_when_the_server_fails_on_the_checkout(
    suite, cl, server, monkeypatch, temp_home
):
    server.rows[DATASET] = [lesson(1, "A lesson.")]
    _fail_with_a_checkout(cl, server, monkeypatch)
    context, message = cl.at_start(SESSION, str(cl.root))
    assert "A lesson." in context
    assert message.splitlines()[-1] == CHECK_FAILED
    first, second = [body for _dataset, body in server.requests]
    assert first.pop("checkout") and first == second  # the same request, without it
    assert _events(suite, temp_home, "coding_lessons_check_failed")[0]["status"] == 500


def test_a_server_that_starts_to_fail_in_a_session_is_reported_once(cl, server, monkeypatch):
    server.rows[DATASET] = [lesson(n, f"Lesson {n}.", distance=0.1 * n) for n in (1, 2, 3)]
    _context, message = cl.at_start(SESSION, str(cl.root))
    assert CHECK_FAILED not in message
    server.rows[DATASET].append(lesson(4, "A new lesson.", distance=0.1))
    _fail_with_a_checkout(cl, server, monkeypatch)  # the commit
    context, line = cl.for_prompt(SESSION, PROMPT, "a question", str(cl.root))
    assert "A new lesson." in context and CHECK_FAILED in line
    _context, line = cl.for_prompt(SESSION, "prompt-0002", "a question", str(cl.root))
    assert CHECK_FAILED not in line


@pytest.mark.parametrize("code", [400, 404])
def test_a_refused_request_is_not_sent_again(cl, server, monkeypatch, code):
    server.rows[DATASET] = [lesson(1, "A lesson.")]
    _fail_with_a_checkout(cl, server, monkeypatch, code)
    assert cl.at_start(SESSION, str(cl.root)) == ("", "")
    assert len(server.requests) == 1


def test_a_files_lessons_are_not_asked_for_without_the_checkout(cl, server, monkeypatch):
    server.rows[DATASET] = [lesson(1, "A lesson.", files=("app.py",))]
    cl.at_start(SESSION, str(cl.root), "startup")
    _fail_with_a_checkout(cl, server, monkeypatch)
    assert cl.for_file(SESSION, PROMPT, "", str(cl.root / "app.py"), str(cl.root)) == ("", "")
    assert [body.get("file") for _dataset, body in server.requests] == ["app.py"]


def _end_the_pause(cl) -> None:
    """Date the lessons' pause marker a minute back, as if the pause were over."""
    server_wait = __import__("_server_wait")
    then = time.time() - server_wait.SLOW_SECONDS - 1
    os.utime(server_wait._marker_path(cl.SLOW_KEY), (then, then))


def test_a_late_server_costs_the_prompt_nothing_but_one_line(cl, server, monkeypatch):
    monkeypatch.setenv("COGNEE_HOOK_SERVER_WAIT", "0.2")
    server.rows[DATASET] = [lesson(1, "A lesson.", distance=0.1)]
    cl.at_start(SESSION, str(cl.root))
    server.delay = 0.6
    context, line = cl.for_prompt(SESSION, PROMPT, "a question about it", str(cl.root))
    assert context == ""
    assert line == "Cognee · Cognee's lessons did not answer in 0.2 s; this prompt got none"
    # The late answer pauses the lessons requests: the next prompt asks nothing.
    asked = len(server.requests)
    assert cl.for_prompt(SESSION, "prompt-0002", "another question", str(cl.root)) == ("", "")
    assert len(server.requests) == asked


def test_the_prompt_hook_waits_longer_only_while_the_start_lessons_are_owed(cl, server):
    server_wait = __import__("_server_wait")
    owed = cl.prompt_deadline(SESSION) - time.monotonic()
    assert server_wait.wait_seconds() < owed <= cl.START_WAIT
    server.rows[DATASET] = [lesson(1, "A lesson.")]
    cl.at_start(SESSION, str(cl.root))
    assert cl.prompt_deadline(SESSION) - time.monotonic() <= server_wait.wait_seconds()


# -- Lessons of other projects ----------------------------------------------------------------


def test_a_project_without_lessons_gets_unstamped_lessons_of_other_projects(
    suite, cl, server, temp_home, monkeypatch
):
    plugin_common = __import__("_plugin_common")
    monkeypatch.setattr(
        plugin_common, "resolve_active_dataset_ids", lambda *a: (DATASET, [DATASET, OTHER_DATASET])
    )
    server.rows[DATASET] = [
        lesson(1, "Pin the cognee version in CI.", sets=OTHER, distance=0.6),
        lesson(2, "Stamped on their code.", sets=OTHER, distance=0.1, files=["api.py"]),
        lesson(3, "Too far.", sets=OTHER, distance=0.85),
    ]
    server.rows[OTHER_DATASET] = [lesson(4, "From a shared dataset.", sets=OTHER, distance=0.7)]
    cl.at_start(SESSION, str(cl.root))
    server.requests.clear()

    context, line = cl.for_prompt(SESSION, PROMPT, "how do I pin versions?", str(cl.root))

    assert line == 'Cognee · 2 lessons from cognee: "Pin the cognee version in CI." and 1 more'
    assert context.startswith("## Cognee · lessons from your other projects\n")
    assert "(from the project cognee)" in context
    assert "Stamped on their code." not in context and "Too far." not in context
    cross = [body for _dataset, body in server.requests if body.get("projects") == "others"]
    assert len(cross) == 2 and all(
        body["onlyUnstampedFromOtherProjects"]
        and body["maxDistance"] == 0.8
        and body["limit"] == 5
        and "checkout" not in body
        for body in cross
    )
    assert len(_events(suite, temp_home, "coding_cross_project_lessons")[0]["lessons"]) == 2


def test_no_lesson_of_another_project_within_the_cutoff_shows_no_line(cl, server):
    server.rows[DATASET] = [lesson(1, "Too far.", sets=OTHER, distance=0.85)]
    cl.at_start(SESSION, str(cl.root))
    assert cl.for_prompt(SESSION, PROMPT, "an unrelated question", str(cl.root)) == ("", "")


# -- The first read of a file --------------------------------------------------------------------


def _note_read(path: str, context: str = "main") -> None:
    record = __import__("_context_record")
    record.record_lines_read(SESSION, context, path, 1, 50)


def test_the_first_read_of_a_file_gets_its_lessons_and_a_second_read_nothing(
    suite, cl, server, temp_home
):
    queue = str(cl.root / "src" / "queue.py")
    server.rows[DATASET] = [
        lesson(1, "Retry a queue job at most three times.", files=["src/queue.py"]),
        lesson(2, "About another file.", files=["src/worker.py"]),
    ]
    # Start gives the most used lesson only, so the file's lesson is still new.
    server.rows[DATASET].append(lesson(3, "Most used.", uses=5))
    cl.START_LIMIT = 1
    cl.at_start(SESSION, str(cl.root))
    server.requests.clear()

    context, line = cl.for_file(SESSION, PROMPT, "", queue, str(cl.root))

    assert line == 'Cognee · 1 lesson for queue.py: "Retry a queue job at most three times."'
    assert context.startswith("## Cognee · lessons for queue.py\n")
    assert "About another file." not in context
    assert server.requests[0][1]["file"] == "src/queue.py"

    # The read happened (PostToolUse recorded it): a second read asks nothing.
    _note_read(queue)
    server.requests.clear()
    assert cl.for_file(SESSION, PROMPT, "", queue, str(cl.root)) == ("", "")
    assert server.requests == []
    assert _events(suite, temp_home, "coding_file_lessons")[0]["context"] == "main"


def test_a_late_first_answer_for_a_file_is_asked_again_after_the_pause(cl, server, monkeypatch):
    queue = str(cl.root / "queue.py")
    server.rows[DATASET] = [lesson(3, "Most used.", uses=5)]
    cl.at_start(SESSION, str(cl.root))
    server.rows[DATASET].append(lesson(1, "Retry a queue job three times.", files=["queue.py"]))
    monkeypatch.setenv("COGNEE_HOOK_SERVER_WAIT", "0.2")
    server.delay = 0.6
    assert cl.for_file(SESSION, PROMPT, "", queue, str(cl.root))[0] == ""
    _note_read(queue)  # the read went ahead and PostToolUse recorded it
    server.delay = 0.0
    # Inside the minute after a late answer, a read asks nothing and waits for nothing.
    asked = len(server.requests)
    assert cl.for_file(SESSION, PROMPT, "", queue, str(cl.root)) == ("", "")
    assert len(server.requests) == asked
    _end_the_pause(cl)
    context, _line = cl.for_file(SESSION, PROMPT, "", queue, str(cl.root))
    assert "Retry a queue job three times." in context


def test_a_late_answer_inside_a_subagent_shows_its_line_when_the_turn_ends(cl, server, monkeypatch):
    queue = str(cl.root / "queue.py")
    server.rows[DATASET] = [lesson(3, "Most used.", uses=5)]
    cl.at_start(SESSION, str(cl.root))
    monkeypatch.setenv("COGNEE_HOOK_SERVER_WAIT", "0.2")
    server.delay = 0.6
    assert cl.for_file(SESSION, PROMPT, AGENT, queue, str(cl.root)) == ("", "")
    turn_lines = __import__("_turn_lines")
    assert turn_lines.close_turn_and_collect_lines(SESSION, PROMPT) == [
        "Cognee · Cognee's lessons did not answer in 0.2 s; this read got none"
    ]


def test_a_read_whose_hook_has_no_time_left_asks_nothing_and_is_asked_again(cl, server):
    queue = str(cl.root / "queue.py")
    server.rows[DATASET] = [lesson(3, "Most used.", uses=5)]
    cl.at_start(SESSION, str(cl.root))
    server.rows[DATASET].append(lesson(1, "Retry a queue job three times.", files=["queue.py"]))
    asked = len(server.requests)
    # The read gate of the same hook used the whole limit.
    spent = time.monotonic()
    assert cl.for_file(SESSION, PROMPT, "", queue, str(cl.root), deadline=spent) == ("", "")
    assert len(server.requests) == asked
    context, _line = cl.for_file(SESSION, PROMPT, "", queue, str(cl.root))
    assert "Retry a queue job three times." in context


def test_a_subagent_is_its_own_context_and_its_line_waits_for_the_end_of_the_turn(cl, server):
    queue = str(cl.root / "queue.py")
    server.rows[DATASET] = [lesson(1, "Retry a queue job three times.", files=["queue.py"])]
    cl.at_start(SESSION, str(cl.root))
    # The main conversation got the lesson at start: its read adds nothing.
    assert cl.for_file(SESSION, PROMPT, "", queue, str(cl.root)) == ("", "")
    context, line = cl.for_file(SESSION, PROMPT, AGENT, queue, str(cl.root))
    assert "Retry a queue job three times." in context
    assert line == ""  # the user does not see a subagent's line until the turn ends
    turn_lines = __import__("_turn_lines")
    assert turn_lines.close_turn_and_collect_lines(SESSION, PROMPT) == [
        'Cognee · 1 lesson for queue.py: "Retry a queue job three times."'
    ]
    _note_read(queue, f"agent-{AGENT}")
    assert cl.for_file(SESSION, PROMPT, AGENT, queue, str(cl.root)) == ("", "")


@pytest.mark.parametrize(
    ("status", "moved_to", "note"),
    [
        ("changed", "", "(code changed)"),
        ("moved", "src/worker.py", "(moved to worker.py)"),
        ("removed", "", "(code removed)"),
        ("several_matches", "", "(several matches)"),
        ("not_checked", "", "(code may have changed)"),
        ("unchanged", "", ""),
    ],
)
def test_a_lesson_says_what_happened_to_the_code_it_names(cl, server, status, moved_to, note):
    server.rows[DATASET] = [
        lesson(1, "Retry three times.", files=["queue.py"], status=status, moved_to=moved_to)
    ]
    context, _line = cl.for_file(SESSION, PROMPT, "", str(cl.root / "queue.py"), str(cl.root))
    last = context.splitlines()[-1]
    assert last == (
        "- [L-000001] Retry three times. (learned 1 Dec from a session on main)"
        + (f" {note}" if note else "")
    )


def test_a_file_outside_the_repository_and_a_project_without_lessons_cost_no_request(
    cl, server, tmp_path
):
    server.rows[DATASET] = [lesson(1, "A lesson.", files=["queue.py"])]
    assert cl.for_file(SESSION, PROMPT, "", str(tmp_path / "elsewhere.py"), str(cl.root)) == (
        "",
        "",
    )
    assert server.requests == []
    server.rows[DATASET] = []
    cl.at_start(SESSION, str(cl.root))
    server.requests.clear()
    assert cl.for_file(SESSION, PROMPT, "", str(cl.root / "queue.py"), str(cl.root)) == ("", "")
    assert server.requests == []


# -- The files that have a stamped lesson (cognee #7313) ---------------------------------------


def test_a_file_the_server_names_no_stamped_lesson_for_costs_no_request(
    suite, cl, server, temp_home
):
    server.names_stamped_files = True
    queue, worker = str(cl.root / "src" / "queue.py"), str(cl.root / "src" / "worker.py")
    server.rows[DATASET] = [
        lesson(1, "Retry a queue job at most three times.", files=["src/queue.py"]),
        lesson(3, "Most used.", uses=5),
    ]
    cl.START_LIMIT = 1
    cl.at_start(SESSION, str(cl.root))
    assert _state(suite, temp_home)["stamped"] == {"root": str(cl.root), "files": ["src/queue.py"]}
    server.requests.clear()

    # Not in the list: no request, in the main conversation and in a subagent.
    assert cl.for_file(SESSION, PROMPT, "", worker, str(cl.root)) == ("", "")
    assert cl.for_file(SESSION, PROMPT, AGENT, worker, str(cl.root)) == ("", "")
    assert server.requests == []

    # In the list: asked as before.
    context, _line = cl.for_file(SESSION, PROMPT, "", queue, str(cl.root))
    assert "Retry a queue job at most three times." in context
    assert [body["file"] for _dataset, body in server.requests] == ["src/queue.py"]


def test_a_project_whose_lessons_are_stamped_on_no_file_asks_for_no_file(
    suite, cl, server, temp_home
):
    server.names_stamped_files = True
    server.rows[DATASET] = [lesson(3, "Most used.", uses=5)]
    cl.at_start(SESSION, str(cl.root))
    assert _state(suite, temp_home)["stamped"]["files"] == []
    server.requests.clear()
    assert cl.for_file(SESSION, PROMPT, AGENT, str(cl.root / "queue.py"), str(cl.root)) == ("", "")
    assert server.requests == []


def test_a_server_that_names_no_stamped_files_is_asked_for_every_file(suite, cl, server, temp_home):
    # An older server: the answer has no ``stampedFiles``.
    server.rows[DATASET] = [lesson(3, "Most used.", uses=5)]
    cl.at_start(SESSION, str(cl.root))
    cl.for_prompt(SESSION, PROMPT, "how do we retry a job?", str(cl.root))
    assert "stamped" not in _state(suite, temp_home)
    server.requests.clear()
    assert cl.for_file(SESSION, PROMPT, "", str(cl.root / "queue.py"), str(cl.root)) == ("", "")
    assert [body["file"] for _dataset, body in server.requests] == ["queue.py"]


def test_one_scope_that_names_no_stamped_files_makes_them_not_known(suite, cl, server, temp_home):
    server.names_stamped_files = True
    server.scopes_without_stamped_files = [OLD_SCOPE]
    cl.project["scopes"] = [SCOPE, OLD_SCOPE]
    server.rows[DATASET] = [
        lesson(3, "Most used.", uses=5, files=["src/worker.py"]),
        lesson(1, "Retry a queue job three times.", sets=OLD_SCOPE, files=["queue.py"]),
    ]
    cl.START_LIMIT = 1
    cl.at_start(SESSION, str(cl.root))
    assert "stamped" not in _state(suite, temp_home)
    context, _line = cl.for_file(SESSION, PROMPT, "", str(cl.root / "queue.py"), str(cl.root))
    assert "Retry a queue job three times." in context

    # Once every scope names them, the list is their union.
    server.scopes_without_stamped_files = []
    cl.for_prompt(SESSION, PROMPT, "how do we retry a job?", str(cl.root))
    assert _state(suite, temp_home)["stamped"]["files"] == ["queue.py", "src/worker.py"]


def test_each_later_answer_replaces_the_stamped_files(suite, cl, server, temp_home):
    server.names_stamped_files = True
    queue = str(cl.root / "queue.py")
    server.rows[DATASET] = [lesson(3, "Most used.", uses=5, distance=0.9)]
    cl.at_start(SESSION, str(cl.root))
    assert _state(suite, temp_home)["stamped"]["files"] == []
    assert cl.for_file(SESSION, PROMPT, "", queue, str(cl.root)) == ("", "")

    # A learning run stamps a lesson on the file; the next prompt's answer names it.
    server.rows[DATASET].append(
        lesson(1, "Retry a queue job three times.", distance=0.9, files=["queue.py"])
    )
    assert cl.for_prompt(SESSION, PROMPT, "an unrelated prompt", str(cl.root)) == ("", "")
    assert _state(suite, temp_home)["stamped"]["files"] == ["queue.py"]
    server.requests.clear()
    context, _line = cl.for_file(SESSION, PROMPT, "", queue, str(cl.root))
    assert "Retry a queue job three times." in context
    assert [body["file"] for _dataset, body in server.requests] == ["queue.py"]

    # A later answer that names none (one scope did not say) leaves the list as it is.
    server.scopes_without_stamped_files = [SCOPE]
    server.rows[DATASET] = [lesson(3, "Most used.", uses=5, distance=0.9)]
    cl.for_prompt(SESSION, PROMPT, "another prompt", str(cl.root))
    assert _state(suite, temp_home)["stamped"]["files"] == ["queue.py"]


def test_a_read_from_another_checkout_does_not_go_by_the_sessions_stamped_files(cl, server):
    server.names_stamped_files = True
    server.rows[DATASET] = [lesson(3, "Most used.", uses=5)]
    cl.at_start(SESSION, str(cl.root))
    server.requests.clear()
    # A subagent in a worktree: the same project, its paths from another root.
    worktree = cl.root / ".claude" / "worktrees" / "fix"
    worktree.mkdir(parents=True)
    cl.project["root"] = str(worktree)
    cl.for_file(SESSION, PROMPT, AGENT, str(worktree / "queue.py"), str(worktree))
    assert [body["file"] for _dataset, body in server.requests] == ["queue.py"]


# -- The end of a turn -----------------------------------------------------------------------------


def test_a_cited_lesson_is_counted_once_and_shown_as_applied(suite, cl, server, temp_home):
    server.rows[DATASET] = [
        lesson(0xABCDEF, "Run the plugin tests with `ENV=test pytest`."),
        lesson(2, "Never used."),
    ]
    cl.at_start(SESSION, str(cl.root))
    turn = {"texts": ["I ran the tests with the test env [L-abcdef]."], "calls": []}

    assert cl.end_of_turn(SESSION, PROMPT, turn) == [
        'Cognee · applied "Run the plugin tests with `ENV=test pytest`."'
    ]
    used = str(uuid.UUID(int=0xABCDEF << 104))
    assert server.uses == [{used: DATASET}]
    assert _events(suite, temp_home, "coding_lessons_used") == [{"lessons": [used], "sent": True}]
    # A second Stop of the same turn does not count it again.
    assert cl.end_of_turn(SESSION, PROMPT, turn) == []
    assert len(server.uses) == 1


def test_running_the_command_a_lesson_names_does_not_count_as_using_it(cl, server):
    server.rows[DATASET] = [
        lesson(1, "Never run `git push --force` on main."),
        lesson(2, "Run `go test` before pushing."),
    ]
    cl.at_start(SESSION, str(cl.root))
    calls = [
        {"name": "Bash", "input": {"command": "git push --force origin main"}},
        {"name": "Bash", "input": {"command": "cargo test --all"}},
    ]
    assert cl.end_of_turn(SESSION, PROMPT, {"texts": ["done"], "calls": calls}) == []
    assert server.uses == []


def test_only_a_bracketed_tag_counts_as_a_citation(cl, server):
    server.rows[DATASET] = [lesson(0xAAAAAA, "Retry three times.")]
    cl.at_start(SESSION, str(cl.root))
    bare = {"texts": ["I will not follow L-aaaaaa here."], "calls": []}
    assert cl.end_of_turn(SESSION, PROMPT, bare) == []
    cited = {"texts": ["Following [L-aaaaaa], I retried."], "calls": []}
    applied = cl.end_of_turn(SESSION, "prompt-0002", cited)
    assert applied == ['Cognee · applied "Retry three times."']


def test_a_date_of_an_earlier_year_names_the_year(cl):
    assert cl._day("2026-12-03T10:00") == "3 Dec"
    assert cl._day("2025-12-03") == "3 Dec 2025"


def test_a_tag_is_the_first_six_hex_digits_of_the_lesson_id(cl):
    assert cl.tag("3F2A1C9e-0000-4000-8000-000000000000") == "L-3f2a1c"


def test_lessons_switched_off_give_nothing_anywhere(cl, server, monkeypatch):
    monkeypatch.setenv("COGNEE_CODING_LESSONS", "off")
    server.rows[DATASET] = [lesson(1, "A lesson.", files=["queue.py"], distance=0.1)]
    assert cl.at_start(SESSION, str(cl.root)) == ("", "")
    assert cl.for_prompt(SESSION, PROMPT, "a question", str(cl.root)) == ("", "")
    assert cl.for_file(SESSION, PROMPT, "", str(cl.root / "queue.py"), str(cl.root)) == ("", "")
    assert server.requests == []


def test_with_the_credit_line_on_a_turn_s_first_lessons_ask_for_it_once(cl, server, monkeypatch):
    # The shared environment turns the credit line off (``_credit``); it is on here.
    monkeypatch.setenv("COGNEE_CREDIT_LINE", "on")
    credit = __import__("_credit")
    queue = str(cl.root / "src" / "queue.py")
    server.rows[DATASET] = [
        lesson(1, "Most used.", uses=9, distance=0.9),
        lesson(2, "Near lesson.", distance=0.2),
        lesson(3, "Retry a queue job at most three times.", files=["src/queue.py"]),
    ]
    cl.START_LIMIT = 1

    # SessionStart's whole context leads with the instruction (``session-start.py``),
    # so the start lessons do not carry it again.
    start, _ = cl.at_start(SESSION, str(cl.root))
    assert start.startswith("## Cognee · lessons for shop\n")
    assert "Crediting Cognee" not in start

    context, _ = cl.for_prompt(SESSION, PROMPT, "how do I run the queue tests?", str(cl.root))
    # First: a hook's text over 10,000 characters is cut to a preview in Claude Code.
    assert context.startswith(f"{credit.INSTRUCTION} {credit.FIRST_ADDENDUM}\n\n## Cognee · ")

    # The same turn's first read of a file: its lessons, no second instruction.
    file_context, _ = cl.for_file(SESSION, PROMPT, "", queue, str(cl.root))
    assert file_context.startswith("## Cognee · lessons for queue.py\n")
    assert "Crediting Cognee" not in file_context

    # A subagent's read in the next turn: lessons, and never the instruction.
    agent_context, _ = cl.for_file(SESSION, "prompt-0002", AGENT, queue, str(cl.root))
    assert agent_context.startswith("## Cognee · lessons for queue.py\n")
    assert "Crediting Cognee" not in agent_context
