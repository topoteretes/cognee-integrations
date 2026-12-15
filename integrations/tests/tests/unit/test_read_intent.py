"""What one tool call is about to read (SDK-2025), Claude Code only."""

from __future__ import annotations

import os

import pytest


@pytest.fixture
def intent(suite, isolated_modules):
    if suite.name != "claude-code":
        pytest.skip(f"{suite.name}: the reads area is a Claude Code feature")
    return isolated_modules(suite, "_read_intent")


@pytest.fixture
def cwd(tmp_path):
    return os.path.realpath(tmp_path)


def _bash(intent, command: str, cwd: str):
    return intent.classify_read_intent("Bash", {"command": command}, cwd)


#: command -> (first, last, whole) of a read of ``queue.py``
FILE_READS = {
    "cat queue.py": (1, 0, True),
    "cat -n queue.py": (1, 0, True),
    "head queue.py": (1, 10, False),
    "head -40 queue.py": (1, 40, False),
    "head -n 40 queue.py": (1, 40, False),
    "head -n40 queue.py": (1, 40, False),
    "head --lines=40 queue.py": (1, 40, False),
    "head -n -5 queue.py": (0, 0, False),
    "tail -20 queue.py": (0, 0, False),
    "sed -n '10,20p' queue.py": (10, 20, False),
    "sed -n 12p queue.py": (12, 12, False),
    "sed -n '100,$p' queue.py": (100, 0, False),
}


@pytest.mark.parametrize("command", FILE_READS)
def test_a_bash_line_that_reads_one_file_is_a_file_read(intent, cwd, command):
    first, last, whole = FILE_READS[command]
    expected = intent.FileRead(os.path.join(cwd, "queue.py"), first, last, whole)
    assert _bash(intent, command, cwd) == expected


#: command -> (pattern, path under cwd or None for several, literal name, whole tree)
SEARCHES = {
    "grep -rn send_batch .": ("send_batch", ".", "send_batch", True),
    "grep -rn send_batch": ("send_batch", ".", "send_batch", True),
    "rg send_batch": ("send_batch", ".", "send_batch", True),
    "rg -n -m5 send_batch": ("send_batch", ".", "send_batch", True),
    "rg -e send_batch": ("send_batch", ".", "send_batch", True),
    "rg --regexp send_batch": ("send_batch", ".", "send_batch", True),
    "rg --regexp=send_batch -n": ("send_batch", ".", "send_batch", True),
    # grep's --color takes no next word: "send_batch" is the pattern, "src" the folder.
    "grep -rn --color send_batch src": ("send_batch", "src", "send_batch", False),
    "grep -rn --color=never send_batch .": ("send_batch", ".", "send_batch", True),
    "rg --color never send_batch": ("send_batch", ".", "send_batch", True),
    "grep -rnm5 send_batch .": ("send_batch", ".", "send_batch", True),
    # Without its case, a name is not the name the index knows.
    "rg -i send_batch": ("send_batch", ".", "", True),
    "rg -S send_batch": ("send_batch", ".", "", True),
    # A pattern is not a name.
    "rg 'send_batch\\('": ("send_batch\\(", ".", "", True),
    "grep -rn 'send|receive' .": ("send|receive", ".", "", True),
    # Narrowed to some files: still a search, not one over the whole tree.
    "rg -t py send_batch": ("send_batch", ".", "send_batch", False),
    "rg -tpy send_batch": ("send_batch", ".", "send_batch", False),
    "rg -g '*.py' send_batch": ("send_batch", ".", "send_batch", False),
    "grep -rn --include='*.py' send_batch .": ("send_batch", ".", "send_batch", False),
    "rg send_batch src": ("send_batch", "src", "send_batch", False),
    "grep -n send_batch queue.py": ("send_batch", "queue.py", "send_batch", False),
    "rg send_batch src tests": ("send_batch", None, "send_batch", False),
    "rg send_batch src/*.py": ("send_batch", None, "send_batch", False),
}


@pytest.mark.parametrize("command", SEARCHES)
def test_a_bash_line_that_searches_is_a_search(intent, cwd, command):
    pattern, path, name, whole_tree = SEARCHES[command]
    where = "" if path is None else os.path.normpath(os.path.join(cwd, path))
    # The search also carries its program, for the line the user sees.
    program = command.split()[0]
    assert _bash(intent, command, cwd) == intent.TextSearch(
        pattern, where, name, whole_tree, program
    )


@pytest.mark.parametrize(
    "command, path",
    [
        ("ls -R", "."),
        ("ls -laR src", "src"),
        ("tree", "."),
        ("tree -a -I node_modules src", "src"),
        ("find . -mindepth 1 -type f", "."),
        ("find .", "."),
        ("find . -type f", "."),
    ],
)
def test_a_bash_line_that_lists_every_file_is_a_layout(intent, cwd, command, path):
    program = "ls -R" if command.startswith("ls") else command.split()[0]
    expected = intent.FullListing(os.path.normpath(os.path.join(cwd, path)), program)
    assert _bash(intent, command, cwd) == expected


def test_git_log_and_blame_are_history(intent, cwd):
    queue = os.path.join(cwd, "queue.py")
    assert _bash(intent, "git log --oneline -5 -- queue.py", cwd) == intent.GitHistory("log", queue)
    assert _bash(intent, "git blame -L 10,20 queue.py", cwd) == intent.GitHistory("blame", queue)
    assert _bash(intent, "git blame queue.py -L 10,20", cwd) == intent.GitHistory("blame", queue)
    assert _bash(intent, "git blame -L10,20 queue.py", cwd) == intent.GitHistory("blame", queue)
    # Without ``--`` the word can be a branch, so no path is claimed.
    assert _bash(intent, "git log main", cwd) == intent.GitHistory("log", "")


@pytest.mark.parametrize(
    "command",
    [
        # Shell compositions are not one read: classify_read_chain reads them (below).
        "cat ./queue.py | head -50",
        "FORCE_COLOR=0 cat queue.py",
        "sed -n '10,200p' queue.py | head -20",
        "sed -n '10,20p' queue.py | head -50",
        "cat queue.py | tail -5",
        "cat queue.py | head -5 | tail -2",
        "cat queue.py 2>/dev/null",
        "grep -rnw send_batch . 2>/dev/null | head -20",
        "find . -type f -not -path './.git/*' | head -100",
        "cd src && cat queue.py",
        "cd src && rg send_batch",
        # not a read
        "git status",
        "pytest -q",
        "ls -la",
        "ls -Rd .",
        "echo cat queue.py",
        # more than one command, or output that goes elsewhere
        "cat queue.py && echo done",
        "cat queue.py; ls",
        "cat queue.py || true",
        "cat queue.py > copy.py",
        "cat queue.py >> copy.py",
        "cat queue.py | tee copy.py",
        "cat queue.py | wc -l",
        "cat queue.py | grep send",
        "cat queue.py &",
        "echo $(cat queue.py)",
        "echo `cat queue.py`",
        "cat queue.py\nrm queue.py",
        "cd src && cat queue.py && ls",
        "cat 'queue.py",
        # a file that is not known here, or more than one
        "cat queue.py worker.py",
        "cat *.py",
        "cat $FILE",
        "cat",
        "head -c 100 queue.py",
        "tail -f server.log",
        # a command that changes files
        "sed -i 's/a/b/' queue.py",
        "sed -n '/def /p' queue.py",
        "sed 's/a/b/' queue.py",
        "find . -type f -delete",
        "find . -name '*.py' -exec rm {} +",
        "find . -type f | xargs rm",
        "git log --output=out.txt -- a.py",
        "git log --output out.txt -- a.py",
        # a filter on names is a search for files, not a layout
        "find . -name '*.py'",
        "tree -P '*.py'",
        # a listing of folders or the top level does not list every file
        "find . -type d",
        "tree -d",
        "tree -ad",
        "tree -dL 2",
        "find . -maxdepth 1",
        "find . -maxdepth 2 -type d",
        "tree -L 1",
        "tree -L 2 src",
        # flags that change what a search returns
        "grep -c send_batch queue.py",
        "grep -rl send_batch .",
        "grep -rL send_batch .",
        "grep -rv send_batch .",
        "grep -rn -A3 send_batch .",
        "rg -C 2 send_batch",
        "rg -o send_batch",
        "rg --files",
        "rg -e send -e receive",
        # letters that mean something else in rg than in grep
        "rg -r new_name old_name",  # --replace
        "rg -E utf8 send_batch",  # --encoding
        "rg -R send_batch",
        "grep -rS send_batch .",
        "grep send_batch",
        # files whose content must not be handled
        "cat .env",
        "cat ~/.ssh/id_rsa",
        "grep -n TOKEN .env",
        "cat logo.png",
        "cat report.pdf",
        "git blame",
        "git -C src log",
    ],
)
def test_a_bash_line_the_module_is_not_sure_of_is_not_classified(intent, cwd, command):
    assert _bash(intent, command, cwd) is None


def test_the_read_tool_is_a_file_read_with_the_lines_it_asks_for(intent, cwd):
    queue = os.path.join(cwd, "queue.py")
    classify = intent.classify_read_intent
    assert classify("Read", {"file_path": queue}, cwd) == intent.FileRead(queue, 1, 0, True)
    ranged = classify("Read", {"file_path": "queue.py", "offset": 200, "limit": 50}, cwd)
    assert ranged == intent.FileRead(queue, 200, 249, False)
    # No shell reads this path, so brackets are part of its name.
    page = os.path.join(cwd, "app", "[id]", "page.tsx")
    assert classify("Read", {"file_path": page}, cwd) == intent.FileRead(page, 1, 0, True)
    for other in ({"file_path": "logo.png"}, {"file_path": "a.pdf", "pages": "1-3"}, {}):
        assert classify("Read", other, cwd) is None
    assert classify("Read", {"file_path": os.path.join(cwd, ".env")}, cwd) is None


def test_the_grep_and_glob_tools(intent, cwd):
    classify = intent.classify_read_intent
    lines = {"pattern": "send_batch", "output_mode": "content"}
    found = intent.TextSearch("send_batch", cwd, "send_batch", True, "grep")
    assert classify("Grep", lines, cwd) == found
    assert not classify("Grep", {**lines, "glob": "*.py"}, cwd).whole_tree
    assert not classify("Grep", {**lines, "path": "src"}, cwd).whole_tree
    assert classify("Grep", {**lines, "-i": True}, cwd).literal_name == ""
    # The tool's default lists the files that match, as grep -l does: another question,
    # like a count, lines of context or a search across lines.
    for other in (
        {"pattern": "send_batch"},
        {"pattern": "send_batch", "output_mode": "files_with_matches"},
        {"pattern": "send_batch", "output_mode": "count"},
        {**lines, "-A": 3},
        {**lines, "multiline": True},
    ):
        assert classify("Grep", other, cwd) is None

    assert classify("Glob", {"pattern": "**/*"}, cwd) == intent.FullListing(cwd, "Glob")
    assert classify("Glob", {"pattern": "**/*.py"}, cwd) is None


def test_another_tool_or_a_broken_input_is_not_classified(intent, cwd):
    classify = intent.classify_read_intent
    assert classify("Edit", {"file_path": "queue.py"}, cwd) is None
    assert classify("Bash", None, cwd) is None
    assert classify("Bash", {"command": 12}, cwd) is None


def test_two_spellings_of_a_path_are_one_file(intent, cwd):
    os.makedirs(os.path.join(cwd, "src"))
    os.symlink(os.path.join(cwd, "src"), os.path.join(cwd, "link"))
    queue = os.path.join(cwd, "src", "queue.py")
    for spelling in ("src/queue.py", "./src/../src/queue.py", "link/queue.py", queue):
        assert intent.resolve_path(spelling, cwd) == queue


# --- chains of commands (SDK-2134) ---------------------------------------------------


def _chain(intent, command: str, cwd: str):
    return intent.classify_read_chain("Bash", {"command": command}, cwd)


def test_a_chain_of_reads_is_read_part_by_part(intent, cwd):
    chain = _chain(intent, "cat queue.py && grep -n send notes.py; sed -n 1,40p worker.py", cwd)
    assert chain.read_only
    assert [part.text for part in chain.parts] == [
        "cat queue.py",
        "grep -n send notes.py",
        "sed -n 1,40p worker.py",
    ]
    assert [part.intent for part in chain.parts] == [
        intent.FileRead(os.path.join(cwd, "queue.py"), 1, 0, True),
        intent.TextSearch("send", os.path.join(cwd, "notes.py"), "send", False, "grep"),
        intent.FileRead(os.path.join(cwd, "worker.py"), 1, 40, False),
    ]
    assert not any(part.filtered for part in chain.parts)
    # The chain is not one read: classify_read_intent still leaves it alone.
    assert _bash(intent, "cat queue.py && grep -n send notes.py", cwd) is None


def test_a_search_piped_into_filters_is_the_search(intent, cwd):
    chain = _chain(intent, "grep -rn send_batch . 2>/dev/null | grep -v tests | head -20", cwd)
    [part] = chain.parts
    assert chain.read_only and part.filtered and not part.changes_lines
    assert part.intent == intent.TextSearch("send_batch", cwd, "send_batch", True, "grep")
    assert part.text == "grep -rn send_batch . | grep -v tests | head -20"


@pytest.mark.parametrize(
    ("filters", "changes_lines"),
    [
        # Some of the search's lines, as they came.
        ("| head -20", False),
        ("| head -n 5", False),
        ("| tail -5", False),
        ("| grep def", False),
        ("| grep -v tests | head", False),
        ("| grep -i -e send -e batch", False),
        # A count, fields, names, parts of lines or another order: another question.
        ("| wc -l", True),
        ("| cut -d: -f1 | sort -u", True),
        ("| sort", True),
        ("| uniq -c", True),
        ("| head -20 | wc -l", True),
        ("| head -c 100", True),
        ("| grep -c def", True),
        ("| grep -ic def", True),
        ("| grep --count def", True),
        ("| grep -l def", True),
        ("| grep -o send", True),
        # grep reads a file, or the folder, in place of what is piped into it.
        ("| grep def notes.py", True),
        ("| grep -r def", True),
    ],
)
def test_a_filter_that_prints_a_count_or_fields_changes_the_lines(
    intent, cwd, filters, changes_lines
):
    chain = _chain(intent, f"grep -rn send_batch . {filters}", cwd)
    [part] = chain.parts
    assert chain.read_only and part.filtered
    assert part.intent == intent.TextSearch("send_batch", cwd, "send_batch", True, "grep")
    assert part.changes_lines is changes_lines


@pytest.mark.parametrize(
    "command",
    [
        "cat queue.py | wc -l",
        "cat queue.py | grep send | sort | uniq -c",
        "sed -n 10,80p queue.py | cut -c1-80 | tail -5",
        "find . -type f | sort -u | head -100",
        "git log --oneline -3 && grep -rn send_batch .",
        "cat queue.py || tail -5 queue.py",
        "cat queue.py 2>/dev/null; rg send_batch",
        "cat queue.py;",
    ],
)
def test_a_chain_made_only_of_reads_is_read_only(intent, cwd, command):
    chain = _chain(intent, command, cwd)
    assert chain.read_only and all(part.intent is not None for part in chain.parts)


@pytest.mark.parametrize(
    ("command", "reads"),
    [
        ("pytest -q && cat queue.py", [False, True]),
        ("cat queue.py && ls", [True, False]),
        ("cat queue.py || echo missing", [True, False]),
        ("make build; grep -rn send_batch .", [False, True]),
        ("grep -rn send_batch . | xargs echo && cat queue.py", [False, True]),
        ("cat queue.py | tee copy.py; cat notes.py", [False, True]),
        ("cat queue.py | sort -o sorted.txt; cat notes.py", [False, True]),
        ("cat queue.py | uniq - out.txt; cat notes.py", [False, True]),
        ("cat queue.py > copy.py; cat notes.py", [False, True]),
        ("cat queue.py 2>&1 | head; cat notes.py", [False, True]),
        ("FORCE_COLOR=0 cat queue.py; cat notes.py", [False, True]),
        # After a cd the paths of the later parts are not known here.
        ("cat queue.py && cd src && cat queue.py", [True, False, False]),
    ],
)
def test_a_chain_that_runs_anything_else_is_mixed(intent, cwd, command, reads):
    chain = _chain(intent, command, cwd)
    assert not chain.read_only
    assert [part.intent is not None for part in chain.parts] == reads


@pytest.mark.parametrize(
    "command",
    [
        # a single command: classify_read_intent's
        "cat queue.py",
        "pytest -q",
        # no part is a read
        "pytest -q && echo ok",
        "grep x notes.py > out.txt",
        "cd src && cat queue.py",
        "cat queue.py & cat notes.py",
        # what this module does not read at all
        "cat queue.py && cat notes.py\nrm queue.py",
        "cat queue.py\ncat notes.py",
        "cat $(ls) && cat queue.py",
        "cat `ls` && cat queue.py",
        "(cd src; cat queue.py)",
        "{ cat queue.py; cat notes.py; } | head",
        "grep -n '|' queue.py && cat notes.py",
        'grep -n "&&" queue.py; cat notes.py',
        "cat queue.py && && cat notes.py",
        "cat queue.py | | head",
        "cat 'queue.py && cat notes.py",
    ],
)
def test_a_command_with_no_part_to_read_is_not_a_chain(intent, cwd, command):
    assert _chain(intent, command, cwd) is None


def test_another_tool_or_a_broken_input_is_not_a_chain(intent, cwd):
    assert intent.classify_read_chain("Read", {"command": "cat a.py && cat b.py"}, cwd) is None
    assert intent.classify_read_chain("Bash", None, cwd) is None
    assert intent.classify_read_chain("Bash", {"command": 12}, cwd) is None
