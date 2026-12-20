"""Whether an edit changes code another file uses, from enola's recorded answers (SDK-2026a)."""

from __future__ import annotations

import importlib
import json
import os
import threading
import time
from pathlib import Path

import pytest

SESSION, PROMPT, CHECKOUT, QUEUE = "session-verdict-1", "prompt-0001", "/work/app", "app/queue.py"
CALL = "/api/v1/enola/call"
FIXTURE = Path(__file__).resolve().parents[2] / "fixtures" / "enola_edit_answers.json"


@pytest.fixture(scope="module")
def recorded():
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


@pytest.fixture
def verdicts(suite, isolated_modules, monkeypatch, mock_server):
    if suite.name != "claude-code":
        pytest.skip(f"{suite.name}: the edits area is a Claude Code feature")
    verdict = isolated_modules(suite, "_edit_verdict")
    # After the modules are loaded: loading them resets the plugin's environment.
    monkeypatch.setenv("COGNEE_BASE_URL", mock_server.url)
    monkeypatch.delenv("COGNEE_LOCAL_API_URL", raising=False)
    monkeypatch.setenv("COGNEE_HOOK_SERVER_WAIT", "20")
    return verdict, importlib.import_module("_enola"), importlib.import_module("_server_wait")


def _classify(modules, mock_server, recorded, case, side="old", path=QUEUE, **answers):
    """The verdict for a recorded edit, with enola's recorded answers for its symbols."""
    served = {key: value for key, value in recorded.items() if key.startswith("impact:")}
    served = {"impact_analysis:" + key[len("impact:") :]: value for key, value in served.items()}
    served["locate:" + side] = recorded[f"locate:{side}:{case}"]
    mock_server.set_enola_answers({**served, **answers})
    return _ask(modules, recorded["diff:" + case], side, path)


def _ask(modules, diff, side="old", path=QUEUE, checkout=CHECKOUT):
    verdict, enola, wait = modules
    questions = enola.EnolaCheckoutClient(
        checkout,
        session_id=SESSION,
        prompt_id=PROMPT,
        agent_id="",
        instead="this edit was not checked",
        deadline=wait.start_deadline(),
    )
    return verdict.classify_change(questions, path, diff, side)


def _asked(mock_server) -> list:
    calls = [call["json"] for call in mock_server.calls if call["path"] == CALL]
    return sorted((call["tool"], call["arguments"].get("target", "")) for call in calls)


def test_a_symbol_only_its_own_file_uses_is_trivial(verdicts, mock_server, recorded):
    # _send is used by send_batch, in the same file.
    verdict = _classify(verdicts, mock_server, recorded, "one_symbol")
    assert verdict == verdicts[0].Verdict("trivial", "", (), ("app/queue._send",))
    assert _asked(mock_server) == [("impact_analysis", "app/queue._send"), ("locate", "")]


def test_a_symbol_another_file_uses_is_nontrivial_with_those_files(verdicts, mock_server, recorded):
    verdict = _classify(verdicts, mock_server, recorded, "two_symbols")
    assert verdict.verdict == "nontrivial" and verdict.reason == ""
    # send_batch has users in three other files; app/queue.py itself does not count.
    assert verdict.users == ("app/cli.py", "app/worker.py", "tests/test_queue.py")
    # Named are the symbols other files use: _send changed too, and only this file uses it.
    assert verdict.symbols == ("app/queue.send_batch",)


def test_a_check_script_that_calls_the_code_is_not_one_of_its_users(
    verdicts, mock_server, recorded
):
    # Seen with a real server: the subagents' check scripts are in the index, and the
    # stop said "send_batch is used in 8 other files: .cognee/adhoc/c.py, ...".
    scripts = (
        "- .cognee/adhoc/c.py (file_ref) — .cognee/adhoc/c.py\n"
        "- .cognee/adhoc/chk.run (symbol) — .cognee/adhoc/chk.py:3\n"
    )

    def with_scripts(key: str) -> dict:
        text = recorded[key]["text"].replace("No dependents found.\n", "## Depth 1 (2)\n\n")
        return {"is_error": False, "text": text.replace("\n_Stats", scripts + "\n_Stats")}

    shared = with_scripts("impact:app/queue.send_batch")
    verdict = _classify(
        verdicts,
        mock_server,
        recorded,
        "two_symbols",
        **{"impact_analysis:app/queue.send_batch": shared},
    )
    assert verdict.users == ("app/cli.py", "app/worker.py", "tests/test_queue.py")
    # Code that only a check script calls is still used by nothing outside its file.
    private = with_scripts("impact:app/queue._send")
    verdict = _classify(
        verdicts,
        mock_server,
        recorded,
        "one_symbol",
        **{"impact_analysis:app/queue._send": private},
    )
    assert (verdict.verdict, verdict.users) == ("trivial", ())


def test_the_index_after_the_edit_is_asked_with_the_new_side(verdicts, mock_server, recorded):
    verdict = _classify(verdicts, mock_server, recorded, "method", side="new")
    assert verdict.verdict == "nontrivial" and verdict.users == ("app/worker.py",)
    sent = next(c["json"] for c in mock_server.calls if c["json"].get("tool") == "locate")
    assert sent["arguments"] == {"diff": recorded["diff:method"], "side": "new"}
    # A function the edit adds is seen on that side, and nothing uses it yet.
    unused = recorded["impact:app/queue._backoff"]["text"].replace("_backoff", "_jitter")
    jitter = {"impact_analysis:app/queue._jitter": {"is_error": False, "text": unused}}
    added = _classify(verdicts, mock_server, recorded, "added_symbol", side="new", **jitter)
    assert added == verdicts[0].Verdict("trivial", "", (), ("app/queue._jitter",))


def test_a_deleted_symbol_is_seen_from_the_index_before_the_edit(verdicts, mock_server, recorded):
    assert _classify(verdicts, mock_server, recorded, "deleted_symbol").symbols == (
        "app/queue.run",
    )


@pytest.mark.parametrize(
    "case, side, path, reason",
    [
        ("module_level", "old", QUEUE, "outside_symbols"),  # a constant: enola names no symbol
        ("added_symbol", "old", QUEUE, "outside_symbols"),  # nothing there before the edit
        ("not_code", "old", "pyproject.toml", "not_indexed"),
        ("new_file", "old", "app/retry.py", "not_indexed"),
    ],
)
def test_what_enola_does_not_place_in_a_symbol_is_unknown(
    verdicts, mock_server, recorded, case, side, path, reason
):
    verdict = _classify(verdicts, mock_server, recorded, case, side=side, path=path)
    assert (verdict.verdict, verdict.reason, verdict.users) == ("unknown", reason, ())
    assert _asked(mock_server) == [("locate", "")]


def _located(recorded, names) -> dict:
    """``locate``'s answer for a diff that changes the symbols ``names`` of app/queue.py."""
    answer = json.loads(recorded["locate:old:one_symbol"]["text"])
    symbol = answer["diff"]["files"][0]["symbols"][0]
    answer["diff"]["files"][0]["symbols"] = [{**symbol, "name": name} for name in names]
    return {"is_error": False, "text": json.dumps(answer)}


def _no_users(name: str) -> dict:
    return {"is_error": False, "text": f"# Impact: {name}\n\nNo dependents found.\n"}


def _used_in(name: str, file: str) -> dict:
    text = f"# Impact: {name}\n\n## Depth 1 (1)\n\n- app/cli.main (symbol) — {file}:9\n"
    return {"is_error": False, "text": text}


def test_an_answer_enola_cut_or_that_is_not_its_format_is_never_trivial(
    verdicts, mock_server, recorded
):
    def classify(**answers):
        return _classify(verdicts, mock_server, recorded, "one_symbol", **answers)

    send = "impact_analysis:app/queue._send"
    cut = recorded["impact:max_nodes"]["text"].replace("app/cli.py", QUEUE)
    assert "truncated" in cut
    for answer in (
        {"is_error": False, "text": cut},  # only users in this file, but not all of them
        {"is_error": False, "text": "Something else entirely."},
        {"is_error": True, "text": 'no facts matching "app/queue._send"'},
    ):
        verdict = classify(**{send: answer})
        assert (verdict.verdict, verdict.reason) == ("unknown", "enola_unparseable"), answer
    # A cut list that already shows a user elsewhere is enough for non-trivial.
    shown = {"is_error": False, "text": recorded["impact:max_nodes"]["text"]}
    assert classify(**{send: shown}).users == ("app/cli.py",)
    assert (
        classify(**{"locate:old": {"is_error": False, "text": "{}"}}).reason == "enola_unparseable"
    )


# -- A large change (SDK-2161) ------------------------------------------------------------------


def test_a_change_to_many_symbols_is_asked_about_every_one_up_to_the_limit(
    verdicts, mock_server, recorded
):
    # Nine symbols were past the earlier limit of eight, and were not asked about at all.
    names = [f"app/queue.f{n}" for n in range(9)]
    answers = {f"impact_analysis:{name}": _no_users(name) for name in names}
    mock_server.set_enola_answers({"locate:old": _located(recorded, names), **answers})

    verdict = _ask(verdicts, recorded["diff:one_symbol"])

    assert (verdict.verdict, verdict.reason, len(verdict.symbols)) == ("trivial", "", 9)
    assert len([tool for tool, _ in _asked(mock_server) if tool == "impact_analysis"]) == 9


def test_a_change_past_the_limit_is_asked_about_its_public_symbols_first(
    verdicts, mock_server, recorded
):
    module = verdicts[0]
    public = [f"app/queue.f{n}" for n in range(module.MAX_SYMBOLS_ASKED - 4)]
    private = [f"app/queue._p{n}" for n in range(8)]
    names = [name for pair in zip(private, public) for name in pair] + public[len(private) :]
    no_users = {f"impact_analysis:{name}": _no_users(name) for name in names}
    located = {"locate:old": _located(recorded, names)}

    mock_server.set_enola_answers({**located, **no_users})
    verdict = _ask(verdicts, recorded["diff:one_symbol"])

    # Not one of those asked about has a user elsewhere, and four were not asked about.
    assert (verdict.verdict, verdict.reason) == ("unknown", "too_many_symbols")
    assert verdict.symbols == tuple(names)
    asked = [target for tool, target in _asked(mock_server) if tool == "impact_analysis"]
    assert sorted(asked) == sorted(public + private[:4])

    # One public symbol another file uses is enough for non-trivial.
    used = {f"impact_analysis:{public[7]}": _used_in(public[7], "app/cli.py")}
    mock_server.set_enola_answers({**located, **no_users, **used})
    verdict = _ask(verdicts, recorded["diff:one_symbol"])
    assert verdict == module.Verdict("nontrivial", "", ("app/cli.py",), (public[7],))


def test_the_symbols_other_files_most_likely_use_are_asked_about_first(verdicts, monkeypatch):
    module = verdicts[0]
    monkeypatch.setattr(module, "MAX_SYMBOLS_ASKED", 5)
    names = (
        "app/queue._backoff",
        "app/queue.UploadQueue.drain",
        "app/queue.UploadQueue.__init__",
        "app/queue._Cache.get",
        "app/queue.UploadQueue",
        "app/queue.run",
        "app/queue._Cache",
    )

    # Public classes and functions of the module, then public members, then private ones.
    assert module.choose_symbols_to_ask(names) == (
        "app/queue.UploadQueue",
        "app/queue.run",
        "app/queue.UploadQueue.drain",
        "app/queue.UploadQueue.__init__",
        "app/queue._backoff",
    )
    assert module.choose_symbols_to_ask(names[:5]) == names[:5], "up to the limit, all"


def test_no_more_than_eight_questions_about_users_are_sent_at_once(verdicts, monkeypatch):
    module = verdicts[0]
    lock, running, most = threading.Lock(), [0], [0]

    def ask(questions, name):
        with lock:
            running[0] += 1
            most[0] = max(most[0], running[0])
        time.sleep(0.05)
        with lock:
            running[0] -= 1
        return module.DirectUsers((), True)

    monkeypatch.setattr(module, "_ask_who_uses", ask)
    names = tuple(f"app/queue.f{n}" for n in range(module.MAX_SYMBOLS_ASKED))

    verdict = module._build_verdict_from_users(None, QUEUE, names)

    assert verdict.verdict == "trivial"
    assert 1 < most[0] <= 8


@pytest.mark.parametrize("used", [True, False])
def test_the_questions_stop_once_answered_or_before_they_would_answer_late(
    verdicts, mock_server, recorded, monkeypatch, used
):
    # Review of PR #760: the 64 questions went out at once. With a server that took
    # 0.3 s a question, a 70-symbol edit used the hook's whole 2 s, its late answers
    # stopped the questions about the checkout for a minute, and the edit was unknown.
    module = verdicts[0]
    names = [f"app/queue.f{n}" for n in range(70)]
    mock_server.set_enola_answers({"locate:old": _located(recorded, names)})
    asked = []

    def slow(questions, name):
        asked.append(name)
        time.sleep(0.3)
        files = ("app/cli.py",) if used and name == "app/queue.f2" else ()
        return module.DirectUsers(files, True)

    monkeypatch.setattr(module, "_ask_who_uses", slow)
    monkeypatch.setenv("COGNEE_HOOK_SERVER_WAIT", "2")
    started = time.monotonic()
    verdict = _ask(verdicts, recorded["diff:one_symbol"])
    took = time.monotonic() - started
    if used:
        # The first group's answers settle it: no other group is sent.
        assert (verdict.verdict, verdict.users, len(asked)) == ("nontrivial", ("app/cli.py",), 8)
    else:
        # No group is sent that the time left could not hold; the rest were not asked.
        assert (verdict.verdict, verdict.reason) == ("unknown", "too_many_symbols")
        assert 8 <= len(asked) < 64 and len(asked) % 8 == 0
    assert took < 2.2


def test_a_server_that_cannot_answer_or_is_late_is_unknown_with_the_reason(
    verdicts, mock_server, recorded, monkeypatch
):
    diff = recorded["diff:one_symbol"]
    # Late: the first question took more than the limit, and no other is asked. The
    # limit is above the 0.05 s below which a question is not sent at all.
    monkeypatch.setenv("COGNEE_HOOK_SERVER_WAIT", "0.2")
    common = importlib.import_module("_plugin_common")
    asked = []

    def slow(path, payload=None, **kwargs):
        asked.append(payload["tool"])
        time.sleep(0.5)
        return {"available": True, **recorded["locate:old:one_symbol"]}

    with monkeypatch.context() as patch:
        patch.setattr(common, "_json_http_request", slow)
        late = _ask(verdicts, diff)
    assert (late.verdict, late.reason, asked) == ("unknown", "enola_no_answer", ["locate"])
    # A server from before these routes (the fake server's default) cannot answer at all.
    # Another checkout: the late answer stops questions about the first one for a minute.
    gone = _ask(verdicts, diff, checkout="/work/other")
    assert (gone.verdict, gone.reason) == ("unknown", "enola_unavailable")


def test_the_wrong_side_of_a_diff_names_other_symbols_without_an_error(recorded, verdicts):
    # Why an edit is classified only against the content the index holds: asked for
    # the old side after the index moved on, enola names the function that now sits
    # on those lines.
    parse = verdicts[0].parse_changed_symbols
    assert parse(recorded["locate:old:deleted_symbol"]["text"]).names == ("app/queue.run",)
    wrong = parse(recorded["locate:old_after_refresh:deleted_symbol"]["text"])
    assert wrong.names == ("app/queue._backoff",)


# The line enola puts first when the checkout moved after its last build (SDK-2155).
STALE = "⚠️ Snapshot may be stale: app (commit moved). Run generate_snapshot to refresh.\n\n"


def test_an_answer_under_enolas_stale_snapshot_line_is_still_read(verdicts, mock_server, recorded):
    # Seen with a real server: every answer started with this line, and each edit
    # was "enola_unparseable" although the answer under it was whole.
    def stale(key: str) -> dict:
        return {"is_error": False, "text": STALE + recorded[key]["text"]}

    verdict = _classify(
        verdicts,
        mock_server,
        recorded,
        "two_symbols",
        **{
            "locate:old": stale("locate:old:two_symbols"),
            "impact_analysis:app/queue.send_batch": stale("impact:app/queue.send_batch"),
            "impact_analysis:app/queue._send": stale("impact:app/queue._send"),
        },
    )
    assert (verdict.verdict, verdict.reason) == ("nontrivial", "")
    assert verdict.users == ("app/cli.py", "app/worker.py", "tests/test_queue.py")


def test_only_enolas_own_first_line_is_taken_off_an_answer(verdicts):
    enola = verdicts[1]
    assert enola.strip_stale_warning(STALE + "# Impact: x") == "# Impact: x"
    assert enola.strip_stale_warning(STALE.replace("️", "")) == ""
    # The same words anywhere else are the answer's own.
    inside = "# Impact: x\n\n" + STALE
    assert enola.strip_stale_warning(inside) == inside
    assert enola.strip_stale_warning("Snapshot may be stale: no sign") == (
        "Snapshot may be stale: no sign"
    )


def test_an_answer_under_an_unknown_first_line_says_what_stood_in_the_way(
    verdicts, mock_server, recorded
):
    # The stale line is matched by its words. Should enola word a notice otherwise, the
    # verdict is still unreadable, and keeps the notice's line for the log.
    notice = "ℹ️ Snapshot may be outdated: app (commit moved). " + "x" * 80
    under = {"is_error": False, "text": notice + "\n\n" + recorded["locate:old:one_symbol"]["text"]}
    located = _classify(verdicts, mock_server, recorded, "one_symbol", **{"locate:old": under})
    assert (located.reason, located.answer_start) == ("enola_unparseable", notice)
    # The same for the answer about a symbol's users.
    impact = {"is_error": False, "text": "ℹ️ Something new.\n\n# Impact: app/queue._send"}
    users = _classify(
        verdicts, mock_server, recorded, "one_symbol", **{"impact_analysis:app/queue._send": impact}
    )
    assert (users.reason, users.answer_start) == ("enola_unparseable", "ℹ️ Something new.")
    # An answer that was read leaves nothing to show.
    assert _classify(verdicts, mock_server, recorded, "one_symbol").answer_start == ""


def test_a_file_the_finished_index_has_no_code_of_is_left_out_not_behind(verdicts, tmp_path):
    verdict = verdicts[0]
    test_file = tmp_path / "test_queue.py"
    test_file.write_text("def test_x():\n    pass\n", encoding="utf-8")
    path = str(test_file)
    changed = verdict.read_changed_at(path)

    def left_out(**state) -> bool:
        state = {"hashes": {path: None}, "refreshing": False, "last_error": None, **state}
        return verdict.is_left_out_of_index(state, path, changed)

    # Built after the file last changed, and the build is over: no build will add it.
    assert left_out(indexed_at=changed + 5)
    # Any doubt, and the index may still catch up: a build runs or failed, the file
    # changed after the build started, or the server does not say when it started.
    assert not left_out(indexed_at=changed + 5, refreshing=True)
    assert not left_out(indexed_at=changed + 5, last_error="load failed")
    assert not left_out(indexed_at=changed - 5)
    assert not left_out(indexed_at=None)
    assert not left_out(indexed_at=changed + 5, hashes={path: "0" * 64})
    assert verdict.read_changed_at(str(tmp_path / "gone.py")) is None
    # Right after an edit no build has seen it: the edit hooks still say "behind".
    state = {"hashes": {path: None}, "indexed_at": changed + 5}
    assert verdict.explain_missing_side(state).reason == "index_behind"
    # With when the file last changed before the edit, kept by the hook before it, the
    # same rule answers at the edit.
    assert verdict.explain_missing_side(state, path, False, changed).reason == "not_indexed"
    assert verdict.explain_missing_side(state, path, False, changed + 9).reason == "index_behind"
    building = {**state, "refreshing": True}
    assert verdict.explain_missing_side(building, path, False, changed).reason == "index_behind"


def test_a_file_the_change_created_is_trivial_unless_the_index_holds_the_path(verdicts):
    verdict = verdicts[0]
    path = "/repo/app/retry.py"
    state = {"hashes": {path: None}, "indexed_at": 5.0, "refreshing": True, "last_error": None}
    assert verdict.explain_missing_side(state, path, True) == ("trivial", "new_file", (), (), "")
    # Removed and written again: the index still holds what other files may use.
    held = {**state, "hashes": {path: "0" * 64}}
    assert verdict.explain_missing_side(held, path, True)[:2] == ("unknown", "index_behind")
    # A server that cannot say what its index holds has not said it holds nothing.
    failed = {**state, "last_error": "load failed"}
    assert verdict.explain_missing_side(failed, path, True)[:2] == ("unknown", "enola_unavailable")


@pytest.mark.skipif(os.name == "nt", reason="Windows gives the creation time instead")
def test_a_file_moved_with_its_old_modification_time_is_not_taken_for_left_out(verdicts, tmp_path):
    # mv, git mv and cp -p keep a file's modification time: a build that started a
    # moment ago has not seen the file at its new path, although it is "newer".
    verdict = verdicts[0]
    moved = tmp_path / "orders.py"
    moved.write_text("def total():\n    return 0\n", encoding="utf-8")
    month_ago = time.time() - 30 * 86400
    os.utime(moved, (month_ago, month_ago))
    state = {"hashes": {str(moved): None}, "refreshing": False, "indexed_at": time.time() - 60}
    assert not verdict.is_left_out_of_index(state, str(moved), verdict.read_changed_at(str(moved)))
