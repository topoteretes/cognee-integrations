"""Asking enola about a checkout through the Cognee server (SDK-2025), Claude Code only."""

from __future__ import annotations

import importlib
import json
import os
import re
import subprocess
import time
from pathlib import Path

import pytest
from utils.hooklog import hook_events
from utils.mock_cognee import NO_HASHES_FIELD

SESSION, PROMPT, CHECKOUT = "session-enola-1", "prompt-0001", "/work/app"
CALL, REFRESH = "/api/v1/enola/call", "/api/v1/enola/refresh"
ASK = {"session_id": SESSION, "prompt_id": PROMPT, "instead": "this search went through unchanged"}
TEXT = "# Symbol: send_batch\n\n## app/queue.send_batch\n"


@pytest.fixture
def enola(suite, isolated_modules, monkeypatch, mock_server):
    if suite.name != "claude-code":
        pytest.skip(f"{suite.name}: the reads area is a Claude Code feature")
    module = isolated_modules(suite, "_enola")
    monkeypatch.setenv("COGNEE_BASE_URL", mock_server.url)
    monkeypatch.delenv("COGNEE_LOCAL_API_URL", raising=False)
    monkeypatch.delenv("COGNEE_HOOK_SERVER_WAIT", raising=False)
    return module


@pytest.fixture
def index_age(suite, isolated_modules):
    if suite.name != "claude-code":
        pytest.skip(f"{suite.name}: the reads area is a Claude Code feature")
    return isolated_modules(suite, "_index_age")


def _unavailable(suite, home) -> list[dict]:
    return [detail for event, detail in hook_events(suite, home) if event == "unavailable"]


def test_an_answer_of_enola_is_handed_back_with_its_text(enola, mock_server):
    mock_server.force_response(
        "POST", CALL, 200, {"available": True, "is_error": False, "text": TEXT}
    )
    answer = enola.ask_enola(CHECKOUT, "explore", {"focus": "send_batch"}, **ASK)
    assert answer == enola.EnolaAnswer(available=True, is_error=False, text=TEXT)
    sent = mock_server.assert_called("POST", CALL)["json"]
    assert sent == {"checkout": CHECKOUT, "tool": "explore", "arguments": {"focus": "send_batch"}}


def test_enolas_own_no_is_an_answer(enola, mock_server):
    # A name enola does not know: it knows the checkout and has nothing for the question.
    no = 'No facts matching focus "nope".'
    mock_server.force_response("POST", CALL, 200, {"available": True, "is_error": True, "text": no})
    answer = enola.ask_enola(CHECKOUT, "explore", {"focus": "nope"}, **ASK)
    assert answer == enola.EnolaAnswer(available=True, is_error=True, text=no)


@pytest.mark.parametrize(
    "is_error, text, settled",
    [
        (True, "enola: the snapshot is loading", False),
        (True, 'No facts matching focus "nope".', True),
        (False, TEXT, True),
    ],
)
def test_an_error_of_enola_is_not_an_answer_but_its_no_is(
    enola, mock_server, is_error, text, settled
):
    mock_server.force_response(
        "POST", CALL, 200, {"available": True, "is_error": is_error, "text": text}
    )
    questions = enola.EnolaCheckoutClient(
        CHECKOUT, agent_id="", deadline=time.monotonic() + 5, **ASK
    )
    questions.ask("explore", {"focus": "send_batch"})
    assert questions.all_answered is settled


def test_the_no_of_enola_starts_as_the_plugin_expects(answers, recorded):
    enola = importlib.import_module("_enola")
    assert recorded["explore:no_such_name_anywhere"]["text"].startswith(enola._NO_FACTS)


@pytest.mark.parametrize(
    "status, body, reason",
    [
        (
            200,
            {"available": False, "reason": "This server does not accept local file paths."},
            "available_false",
        ),
        (404, {"detail": "Not Found"}, "http_error"),  # a server from before these routes
        (500, {"detail": "boom"}, "http_error"),
    ],
)
def test_a_server_that_cannot_answer_is_not_a_failure(
    suite, enola, mock_server, temp_home, status, body, reason
):
    mock_server.force_response("POST", CALL, status, body)
    answer = enola.ask_enola(CHECKOUT, "explore", {"focus": "."}, **ASK)
    assert answer == enola.EnolaAnswer(), "not available, and no line for the user"
    [logged] = _unavailable(suite, temp_home)
    assert logged["tool"] == "explore" and logged["reason"] == reason
    if reason == "available_false":
        assert logged["server_reason"].startswith("This server does not accept")


def test_a_server_that_does_not_read_this_disk_is_not_asked(
    suite, enola, mock_server, monkeypatch, temp_home
):
    # Cognee Cloud cannot read the checkout. That is a state, not an event per call.
    monkeypatch.setenv("COGNEE_BASE_URL", "https://cloud.example")
    assert enola.ask_enola(CHECKOUT, "explore", {"focus": "."}, **ASK) == enola.EnolaAnswer()
    assert enola.request_enola_refresh(CHECKOUT) == enola.RefreshResult(False)
    assert mock_server.calls == [] and _unavailable(suite, temp_home) == []


def test_can_ask_enola_follows_the_server_and_the_setting(enola, mock_server, monkeypatch):
    monkeypatch.setenv("COGNEE_BASE_URL", "https://cloud.example")
    assert not enola.can_ask_enola()
    monkeypatch.setenv("COGNEE_BASE_URL", mock_server.url)
    monkeypatch.setenv("COGNEE_CODE_AUTOINDEX", "off")
    assert not enola.can_ask_enola()
    monkeypatch.delenv("COGNEE_CODE_AUTOINDEX")
    assert enola.can_ask_enola()


def test_a_server_declared_to_share_its_files_is_asked(enola, monkeypatch):
    common = importlib.import_module("_plugin_common")
    monkeypatch.setenv("COGNEE_BASE_URL", "https://cloud.example")
    calls = []

    def request(path, payload=None, **kwargs):
        calls.append(path)
        return {"available": True, "text": TEXT}

    monkeypatch.setattr(common, "_json_http_request", request)
    monkeypatch.setenv("COGNEE_CODE_SERVER_SHARES_FILES", "true")
    assert enola.ask_enola(CHECKOUT, "explore", {"focus": "send_batch"}, **ASK).available
    monkeypatch.delenv("COGNEE_CODE_SERVER_SHARES_FILES")
    assert not enola.ask_enola(CHECKOUT, "explore", {"focus": "send_batch"}, **ASK).available
    assert calls == [CALL]


def test_the_checkout_is_the_root_of_the_repository_as_a_real_path(enola, tmp_path):
    repo = tmp_path / "checkout"
    sub = repo / "sub"
    sub.mkdir(parents=True)
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    assert enola.find_checkout(str(sub), time.monotonic() + 5) == str(repo.resolve())
    assert enola.find_checkout(str(tmp_path)) == ""


def test_a_late_answer_is_not_available_and_shows_one_line_per_session(
    suite, enola, monkeypatch, temp_home
):
    monkeypatch.setenv("COGNEE_HOOK_SERVER_WAIT", "0.05")
    common = importlib.import_module("_plugin_common")

    calls = []

    def slow(path, payload=None, **kwargs):
        calls.append(path)
        time.sleep(0.5)
        return {"available": True, "is_error": False, "text": TEXT}

    monkeypatch.setattr(common, "_json_http_request", slow)
    first = enola.ask_enola(CHECKOUT, "explore", {"focus": "send_batch"}, **ASK)
    assert not first.available and first.text == ""
    assert first.late_line == (
        "Cognee · the code index did not answer in 0.05 s; this search went through unchanged"
    )
    assert enola.ask_enola(CHECKOUT, "explore", {"focus": "send_batch"}, **ASK) == (
        enola.EnolaAnswer()
    )
    assert len(calls) == 1
    old = time.time() - 61
    for marker in (temp_home / ".cognee-plugin" / "claude-code" / "markers").iterdir():
        os.utime(marker, (old, old))
    enola.ask_enola(CHECKOUT, "explore", {"focus": "send_batch"}, **ASK)
    assert len(calls) == 2
    assert _unavailable(suite, temp_home) == []


def test_a_refresh_request_says_whether_the_server_took_it(enola, mock_server):
    mock_server.force_response("POST", REFRESH, 200, {"available": False, "reason": "not a folder"})
    assert enola.request_enola_refresh("/work/gone") == enola.RefreshResult(False, "not a folder")
    mock_server.force_response("POST", REFRESH, 200, {"available": True})
    assert enola.request_enola_refresh(CHECKOUT).took
    assert enola.request_enola_refresh(CHECKOUT) == enola.RefreshResult(False)
    calls = [
        call
        for call in mock_server.calls
        if call["path"] == REFRESH and call["json"]["checkout"] == CHECKOUT
    ]
    assert len(calls) == 1


def test_a_refresh_after_a_change_is_sent_within_the_30_seconds(enola, mock_server):
    # The edits area asks after each recorded change (SDK-2026a). A second edit within
    # 30 s of the first must reach the index too, or it stays unknown.
    mock_server.force_response("POST", REFRESH, 200, {"available": True})
    assert enola.request_enola_refresh(CHECKOUT).took
    assert enola.request_enola_refresh(CHECKOUT, after_change=True).took
    # Such a request starts the 30 s again: a search right after it sends none.
    assert enola.request_enola_refresh(CHECKOUT) == enola.RefreshResult(False)
    calls = [call for call in mock_server.calls if call["path"] == REFRESH]
    assert len(calls) == 2


STATUS = "/api/v1/enola/refresh/status"
HASH = "9f86d081884c7d659a2feae0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08"


def test_the_index_says_which_content_of_each_file_it_holds(enola, mock_server, tmp_path):
    checkout = str(tmp_path)
    held = {"app/queue.py": HASH, "app/other.py": HASH}
    mock_server.set_enola_index(held, refreshing=True, indexed_at=1765000000.5)
    absolute = str(tmp_path / "app" / "queue.py")
    state = enola.index_state(checkout, [absolute, "app/new.py", "app/gone.py"])
    # Every path comes back as it was given; a file the index does not have is None.
    assert state == {
        "hashes": {absolute: HASH, "app/new.py": None, "app/gone.py": None},
        "indexed_at": 1765000000.5,
        "refreshing": True,
        "last_error": None,
    }
    # The server is asked with the names enola lists files by.
    sent = mock_server.assert_called("POST", STATUS)["json"]
    assert sent == {"checkout": checkout, "files": ["app/gone.py", "app/new.py", "app/queue.py"]}


def test_hashes_that_come_with_an_error_are_not_trusted(enola, mock_server):
    # The server keeps its earlier hashes when a build fails. After a build that
    # succeeded and whose hashes it could not read, those describe an index enola no
    # longer answers from (cognee #7141). From here the two cannot be told apart.
    mock_server.set_enola_index({"q.py": HASH}, last_error="cannot read the files of the new index")
    assert enola.index_state(CHECKOUT, ["q.py"]) == {
        "hashes": {"q.py": None},
        "indexed_at": None,
        "refreshing": False,
        "last_error": "cannot read the files of the new index",
    }


def test_answers_from_another_index_than_the_status_described_are_told_apart(enola, mock_server):
    # A build can finish between the question about the index and enola's answers
    # (cognee #7141). The time each answer carries says which index it came from.
    mock_server.set_enola_answers({"explore": {"is_error": False, "text": TEXT}}, indexed_at=200.0)
    questions = enola.EnolaCheckoutClient(
        CHECKOUT, agent_id="", deadline=time.monotonic() + 2, **ASK
    )
    assert questions.ask("explore", {"focus": "send_batch"}).indexed_at == 200.0
    assert questions.answered_from_another_index(100.0)
    assert not questions.answered_from_another_index(200.0)
    # A server that does not say the time of its index: nothing to compare.
    assert not questions.answered_from_another_index(None)


def _last_question(mock_server) -> dict:
    return [call["json"] for call in mock_server.calls if call["path"] == CALL][-1]


def _ask_of_content(enola, content, needs_hashes=False):
    """``(answer, client)`` of one question whose answer must come from ``content``."""
    more = {"content": content, "needs_hashes": needs_hashes}
    questions = enola.EnolaCheckoutClient(
        CHECKOUT, agent_id="", deadline=time.monotonic() + 2, **ASK, **more
    )
    return questions.ask("explore", {"focus": "send_batch"}), questions


def test_an_answer_is_taken_only_from_the_content_it_was_asked_of(enola, mock_server):
    # The answer says which content of the named files its index holds (cognee
    # #7314): the status route can describe another index than the one that answers.
    mock_server.set_enola_answers({"explore": {"is_error": False, "text": TEXT}})
    mock_server.set_enola_index({"app/queue.py": "a" * 64})
    asked = {os.path.join(CHECKOUT, "app", "queue.py"): "a" * 64}
    answer, questions = _ask_of_content(enola, asked)
    assert (answer.available, answer.text, questions.index_behind) == (True, TEXT, False)
    assert answer.hashes == {"app/queue.py": "a" * 64}
    assert _last_question(mock_server)["files"] == ["app/queue.py"]
    # Other content, a file that index does not hold, and an index the server cannot
    # name (``hashes`` null): no answer, and the client says the index is behind.
    for held in ({"app/queue.py": "b" * 64}, {}, None):
        mock_server.set_enola_answer_hashes(held)
        answer, questions = _ask_of_content(enola, asked)
        assert (answer.available, answer.text, questions.index_behind) == (False, "", True)
        assert not questions.all_answered


def test_an_answer_without_hashes_is_taken_unless_the_caller_needs_them(enola, mock_server):
    # A server from before cognee #7314 ignores ``files`` and sends no ``hashes``.
    mock_server.set_enola_answers({"explore": {"is_error": False, "text": TEXT}})
    mock_server.set_enola_index({"app/queue.py": "a" * 64})
    mock_server.set_enola_answer_hashes(NO_HASHES_FIELD)
    answer, questions = _ask_of_content(enola, {"app/queue.py": "a" * 64})
    assert (answer.available, answer.hashes, questions.index_behind) == (True, None, False)
    answer, questions = _ask_of_content(enola, {"app/queue.py": "a" * 64}, needs_hashes=True)
    assert (answer.available, questions.index_behind) == (False, True)


def test_a_question_without_content_names_no_files(enola, mock_server):
    mock_server.set_enola_answers({"explore": {"is_error": False, "text": TEXT}})
    mock_server.set_enola_index({"app/queue.py": "a" * 64})
    answer, questions = _ask_of_content(enola, None)
    assert (answer.available, answer.hashes, questions.index_behind) == (True, None, False)
    assert "files" not in _last_question(mock_server)


def test_a_file_outside_the_checkout_is_not_sent_and_has_no_hash(enola, mock_server, tmp_path):
    # The server refuses a whole request for one path that is absolute or has "..".
    checkout = tmp_path / "repo"
    (checkout / "app").mkdir(parents=True)
    mock_server.set_enola_index({"app/queue.py": HASH})
    inside, outside = str(checkout / "app" / "queue.py"), str(tmp_path / "notes.py")
    state = enola.index_state(str(checkout), [inside, outside, "../up.py", "./app/queue.py"])
    assert state["hashes"] == {
        inside: HASH,
        outside: None,
        "../up.py": None,
        "./app/queue.py": HASH,
    }
    sent = mock_server.assert_called("POST", STATUS)["json"]
    assert sent["files"] == ["app/queue.py"]


def test_an_error_of_one_status_request_does_not_stop_the_next(enola, mock_server):
    # Only a server without the route (404) is left alone for a while.
    mock_server.set_enola_index({"q.py": HASH})
    mock_server.force_response("POST", STATUS, 422, {"detail": "not a relative path"})
    assert enola.index_state(CHECKOUT, ["q.py"])["hashes"] == {"q.py": None}
    assert not enola.was_unavailable_lately(CHECKOUT, "refresh_status")
    # The next request is sent, and answered.
    mock_server.clear_forced("POST", STATUS)
    assert enola.index_state(CHECKOUT, ["q.py"])["hashes"] == {"q.py": HASH}


def test_a_server_without_the_status_route_keeps_its_other_enola_answers(
    enola, mock_server, suite, temp_home
):
    # The enola routes of cognee #7081 without the one that says what the index holds:
    # the server that ships first. Asking it about its index must not switch off the
    # answers the reads area gets from it.
    mock_server.set_enola_answers({"explore:send_batch": {"is_error": False, "text": TEXT}})
    state = enola.index_state(CHECKOUT, ["q.py"])
    assert state["hashes"] == {"q.py": None} and state["refreshing"] is False
    assert state["last_error"]
    assert [each["tool"] for each in _unavailable(suite, temp_home)] == ["refresh_status"]
    assert not enola.was_unavailable_lately(CHECKOUT)
    assert enola.ask_enola(CHECKOUT, "explore", {"focus": "send_batch"}, **ASK).available
    assert enola.request_enola_refresh(CHECKOUT).took
    # The question about the index itself is left alone for a while, and gives a
    # reason at once, so that a caller waiting for the index stops waiting.
    asked = [call for call in mock_server.calls if call["path"] == STATUS]
    assert enola.index_state(CHECKOUT, ["q.py"])["last_error"]
    assert [call for call in mock_server.calls if call["path"] == STATUS] == asked == asked[:1]


def test_a_server_that_cannot_serve_the_checkout_is_left_alone_for_every_question(
    enola, mock_server, suite, temp_home
):
    mock_server.set_enola_answers({"explore:send_batch": {"is_error": False, "text": TEXT}})
    mock_server.set_enola_index({})
    refused = {"available": False, "reason": "This server does not accept local file paths."}
    mock_server.force_response("POST", STATUS, 200, refused)
    state = enola.index_state(CHECKOUT, ["q.py"])
    assert state["hashes"] == {"q.py": None} and state["last_error"].startswith("This server")
    # That is true of the checkout, not of one route.
    assert enola.was_unavailable_lately(CHECKOUT)
    assert not enola.ask_enola(CHECKOUT, "explore", {"focus": "send_batch"}, **ASK).available


def test_the_git_index_file_is_found_without_git_also_in_a_worktree(index_age, tmp_path):
    # git is not started for it: on a slow machine each start takes part of the limit.
    main = tmp_path / "app"
    (main / ".git" / "worktrees" / "fix").mkdir(parents=True)
    assert index_age._find_git_index_file(str(main)) == str(main / ".git" / "index")
    # A worktree's .git is a file that names its folder in the main checkout.
    worktree = tmp_path / "app-fix"
    worktree.mkdir()
    named = main / ".git" / "worktrees" / "fix"
    (worktree / ".git").write_text(f"gitdir: {named}\n", encoding="utf-8")
    assert index_age._find_git_index_file(str(worktree)) == str(named / "index")
    (worktree / ".git").write_text("something else", encoding="utf-8")
    with pytest.raises(OSError):
        index_age._find_git_index_file(str(worktree))


def test_the_receipt_dates_the_index(index_age, recorded):
    # 2026-12-11T13:47:05Z, to the second: what an answer of enola is as old as.
    assert index_age.parse_snapshot_time(recorded["snapshot_receipt"]["text"]) == 1796996825.0
    assert index_age.parse_snapshot_time("no receipt here") == 0


def test_a_server_that_could_not_answer_is_left_alone_for_a_while(
    suite, enola, mock_server, monkeypatch, temp_home
):
    # A server from before these routes answers 404 every time. One question finds
    # that out; the next ones, for that checkout, are not sent or logged.
    for _ in range(3):
        assert enola.ask_enola(CHECKOUT, "explore", {"focus": "."}, **ASK) == enola.EnolaAnswer()
    assert enola.request_enola_refresh(CHECKOUT) == enola.RefreshResult(False)
    assert len(mock_server.calls) == 1 and len(_unavailable(suite, temp_home)) == 1

    # Another checkout is asked, and so is this one once the pause is over.
    enola.ask_enola("/work/other", "explore", {"focus": "."}, **ASK)
    monkeypatch.setattr(enola, "UNAVAILABLE_SECONDS", 0)
    enola.ask_enola(CHECKOUT, "explore", {"focus": "."}, **ASK)
    assert len(mock_server.calls) == 3


# --- reading enola's answers (recorded from enola 0.5.4) ----------------------------


@pytest.fixture
def answers(suite, isolated_modules):
    if suite.name != "claude-code":
        pytest.skip(f"{suite.name}: the reads area is a Claude Code feature")
    return isolated_modules(suite, "_read_answers")


def _explore_text(symbols, users=(), more=0):
    blocks = [f"# Symbol: {symbols[0].rsplit('.', 1)[-1]}"]
    for index, qualified in enumerate(symbols):
        module, _ = qualified.rsplit(".", 1)
        line = 24 if index == 0 else 30 + index
        lines = [f"## {qualified}", f"- File: {module}.py", f"- Line: {line}", "- Kind: function"]
        if index == 0:
            lines += ["", "### Referenced By", ""]
            lines += [f"- {user} (calls)" for user in users]
            if more:
                lines.append(f"- ... and {more} more")
        if index < len(symbols) - 1:
            lines += ["", "---"]
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks) + "\n"


def test_a_name_with_200_users_is_answered_with_its_total(answers, tmp_path):
    enola = importlib.import_module("_enola")
    users = [f"app/m{index}.caller" for index in range(20)]

    def ask(tool, arguments):
        if tool == "explore":
            text = _explore_text(["app/queue.send_batch"], users=users, more=180)
        else:
            assert tool == "locate" and arguments == {"names": users}
            text = json.dumps(
                {
                    "names": [
                        {
                            "name": user,
                            "match": "one",
                            "symbols": [{"file": "app/m1.py", "line": 3}],
                        }
                        for user in users
                    ]
                }
            )
        return enola.EnolaAnswer(True, False, text)

    reason, summary = answers.answer_name_search(ask, "send_batch", "grep", str(tmp_path))
    assert "It is used in 200 places." in reason
    assert "- … and 180 more" in reason
    assert [line for line in reason.splitlines() if line.startswith("- app/m1.py:3 ")] == [
        f"- app/m1.py:3 {user}" for user in users
    ]
    assert summary == (
        "Cognee · answered grep send_batch from the code index: "
        "defined in queue.py:24, used in 200 places"
    )


def test_a_name_without_uses_is_answered_without_a_count(answers, tmp_path):
    enola = importlib.import_module("_enola")

    def ask(tool, arguments):
        assert tool == "explore"
        return enola.EnolaAnswer(True, False, _explore_text(["app/queue.make_batch"]))

    reason, summary = answers.answer_name_search(ask, "make_batch", "grep", str(tmp_path))
    assert "The code index knows no use of it." in reason
    assert summary == (
        "Cognee · answered grep make_batch from the code index: "
        "defined in queue.py:24, no known uses"
    )


def test_a_use_without_a_place_is_not_counted_as_a_file(answers, recorded, tmp_path):
    # When locate cannot place a symbol, its name still looks like a path
    # (app/queue.UploadQueue.drain). It is not a file, and the number of files is not given.
    enola = importlib.import_module("_enola")

    def ask(tool, arguments):
        if tool == "locate":
            locations = json.loads(recorded["locate:referencers_of_send_batch"]["text"])
            for index, entry in enumerate(locations["names"]):
                if entry["name"] == "app/cli.main":
                    locations["names"][index] = {"name": "app/cli.main", "match": "none"}
                    break
            return enola.EnolaAnswer(True, False, json.dumps(locations))
        found = recorded["explore:send_batch"]
        return enola.EnolaAnswer(True, found["is_error"], found["text"])

    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_queue.py").write_text("", encoding="utf-8")
    reason, summary = answers.answer_name_search(ask, "send_batch", "grep", str(tmp_path))
    assert summary == (
        "Cognee · answered grep send_batch from the code index: "
        "defined in queue.py:24, used in 5 places"
    )
    assert "It is used in 5 places. Each line" in reason
    assert "- (place not known) app/cli.main" in reason
    assert "- tests/test_queue.py\n" in reason, "this one is a file of the checkout"


@pytest.mark.parametrize(
    "available, is_error, text", [(False, False, ""), (True, True, "enola: boom")]
)
def test_a_search_is_not_answered_when_locate_does_not_answer(
    answers, recorded, tmp_path, available, is_error, text
):
    enola = importlib.import_module("_enola")

    def ask(tool, arguments):
        if tool == "locate":
            return enola.EnolaAnswer(available, is_error, text)
        found = recorded["explore:send_batch"]
        return enola.EnolaAnswer(True, found["is_error"], found["text"])

    assert answers.answer_name_search(ask, "send_batch", "grep", str(tmp_path)) is None


@pytest.fixture(scope="module")
def recorded():
    path = Path(__file__).resolve().parents[2] / "fixtures" / "enola_answers.json"
    return {key: value for key, value in json.loads(path.read_text(encoding="utf-8")).items()}


def test_a_name_defined_once_gives_its_definition_and_who_uses_it(answers, recorded):
    [found] = answers.parse_definitions(recorded["explore:send_batch"]["text"], "send_batch")
    assert found == answers.Definition(
        name="app/queue.send_batch",
        file="app/queue.py",
        line=24,
        kind="function",
        used_by=(
            "app/cli.main",
            "app/queue.UploadQueue",
            "app/queue.UploadQueue.drain",
            "app/worker.flush",
            "tests/test_queue.py",
        ),
    )


def test_a_name_with_more_users_than_enola_lists_has_the_count_of_the_rest(answers):
    symbols = ["app/queue.send_batch"]
    users = [f"app/m{index}.caller" for index in range(20)]
    [found] = answers.parse_definitions(_explore_text(symbols, users, 180), "send_batch")
    assert found.used_by == tuple(users)
    assert found.more_users == 180
    [found] = answers.parse_definitions(_explore_text(symbols, users), "send_batch")
    assert found.more_users == 0


def test_a_name_enola_may_have_cut_off_is_not_answered(answers, tmp_path):
    enola = importlib.import_module("_enola")
    symbols = ["app/queue.run", *(f"app/queue.run_helper_{index}" for index in range(9))]
    calls = []

    def ask(tool, arguments):
        calls.append(tool)
        return enola.EnolaAnswer(True, False, _explore_text(symbols))

    assert answers.answer_name_search(ask, "run", "grep", str(tmp_path)) is None
    assert calls == ["explore"]

    symbols.pop()
    reason, _ = answers.answer_name_search(ask, "run", "grep", str(tmp_path))
    assert "`run` is defined in" in reason


def test_a_name_defined_twice_is_two_definitions(answers, recorded):
    found = answers.parse_definitions(recorded["explore:run"]["text"], "run")
    assert [(d.file, d.line) for d in found] == [("app/queue.py", 39), ("app/worker.py", 17)]
    assert found[0].used_by == ()


def test_names_that_only_contain_the_text_are_not_the_name(answers, recorded):
    # enola answers "send" with _send and send_batch. Neither is a symbol named send.
    assert answers.parse_definitions(recorded["explore:send"]["text"], "send") == []
    [exact] = answers.parse_definitions(recorded["explore:send"]["text"], "send_batch")
    assert exact.line == 24
    unknown = recorded["explore:no_such_name_anywhere"]
    assert unknown["is_error"] and answers.parse_definitions(unknown["text"], "no_such_name") == []


def test_locate_gives_file_and_line_for_the_symbols_it_finds_once(answers, recorded):
    found = answers.parse_locations(recorded["locate:referencers_of_send_batch"]["text"])
    assert found == {
        "app/cli.main": ("app/cli.py", 9),
        "app/queue.UploadQueue": ("app/queue.py", 9),
        "app/queue.UploadQueue.drain": ("app/queue.py", 18),
        "app/worker.flush": ("app/worker.py", 13),
    }, "a file that uses the name is not a symbol: it has no line"


def test_a_file_gives_its_symbols_with_their_lines(answers, recorded):
    small = answers.parse_file_symbols(recorded["explore:app/queue.py"]["text"])
    assert [(s.name, s.kind, s.line) for s in small] == [
        ("app/queue.UploadQueue", "class", 9),
        ("app/queue.UploadQueue.__init__", "method", 12),
        ("app/queue.UploadQueue.add", "method", 15),
        ("app/queue.UploadQueue.drain", "method", 18),
        ("app/queue.send_batch", "function", 24),
        ("app/queue._send", "function", 34),
        ("app/queue.run", "function", 39),
    ]
    large = answers.parse_file_symbols(recorded["explore:app/uploader.py"]["text"])
    assert len(large) == 380
    assert [s.line for s in large] == sorted(s.line for s in large)
    assert sum(s.kind == "class" for s in large) == 40
    assert large[-1] == answers.Symbol("app/uploader.step_259", "function", 2478)


def test_a_map_that_does_not_fit_says_what_it_leaves_out(answers, recorded):
    enola = importlib.import_module("_enola")

    def ask(tool, arguments):
        text = recorded[f"{tool}:{arguments['focus']}"]["text"]
        return enola.EnolaAnswer(True, False, text)

    reason, _ = answers.answer_file_map(ask, "app/uploader.py", 46 * 1024)
    assert len(reason) < 7000
    assert "Their methods are not listed" in reason
    assert "- … and 47 more symbols after line 2102" in reason
    assert not any(" method " in line for line in reason.splitlines() if line.startswith("- "))

    reason, _ = answers.answer_file_map(ask, "app/queue.py", 46 * 1024)
    assert "with their methods" in reason
    assert "- 12 method UploadQueue.__init__" in reason
    assert "more symbols" not in reason


def test_the_overview_gives_the_modules_and_the_number_of_files(answers, recorded):
    # Not enola's "key symbols": it lists the first thirty by name, whatever they are.
    overview = answers.parse_overview(recorded["explore:."]["text"])
    assert overview == answers.Overview(modules=("app",), files=9)


def test_the_overview_of_a_large_repository_is_cut(answers):
    enola = importlib.import_module("_enola")
    text = (
        "## Summary\n\n- Files: 9000\n\n## Modules (2000)\n\n"
        + "\n".join(f"- package/module_{index}" for index in range(2000))
        + "\n\n## Key Symbols (showing up to 30)\n"
    )
    reason, summary = answers.answer_overview(
        lambda tool, arguments: enola.EnolaAnswer(True, False, text),
        "/no/such/checkout",
        "ls -R",
    )
    assert len(reason) < answers.MAX_ANSWER_CHARS + 1000
    assert "Modules (2000):\n- package/module_0\n" in reason
    omitted = re.search(r"^- … and (\d+) more modules$", reason, re.MULTILINE)
    assert omitted and int(omitted.group(1)) + reason.count("- package/module_") == 2000
    assert summary.endswith("2000 modules")


def test_one_malformed_entry_does_not_cost_the_others(answers):
    text = json.dumps(
        {
            "names": [
                "not an entry",
                {"name": "app/cli.main", "match": "one", "symbols": [{"file": "app/cli.py"}]},
                {
                    "name": "app/worker.flush",
                    "match": "one",
                    "symbols": [{"file": "app/worker.py", "line": 13}],
                },
            ]
        }
    )
    assert answers.parse_locations(text) == {"app/worker.flush": ("app/worker.py", 13)}


@pytest.mark.parametrize("text", ["", "not what enola says", "{}", "## \n- Line: x"])
def test_a_text_that_is_not_recognised_gives_nothing(answers, text):
    assert answers.parse_definitions(text, "send_batch") == []
    assert answers.parse_locations(text) == {}
    assert answers.parse_file_symbols(text) == []
    assert answers.parse_overview(text) == answers.Overview()


# --- the pause is per checkout and per server --------------------------------------------


def test_the_pause_is_per_server(enola, monkeypatch):
    enola._mark_unavailable(CHECKOUT)
    assert enola.was_unavailable_lately(CHECKOUT)

    # The hooks are pointed at another local server: it is asked at once.
    monkeypatch.setenv("COGNEE_BASE_URL", "http://localhost:9")
    assert not enola.was_unavailable_lately(CHECKOUT)


def test_a_refresh_a_server_answers_404_says_it_has_no_routes(enola, mock_server):
    result = enola.request_enola_refresh(CHECKOUT)

    assert result == (False, enola.NO_ROUTES)
    assert enola.was_unavailable_lately(CHECKOUT, enola.NO_ROUTES)
    assert enola.was_unavailable_lately(CHECKOUT)
