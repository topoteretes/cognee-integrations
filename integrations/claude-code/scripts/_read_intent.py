"""What one tool call is about to read (SDK-2025).

``classify_read_intent`` turns a ``Read``, ``Grep``, ``Glob`` or ``Bash`` call into one
intent: a file read, a search, a layout listing or a history lookup. It returns
``None`` for every call it is not sure about, and such a call goes through untouched.
Only single commands with the flags listed here are classified.

``classify_read_chain`` reads a Bash command of several parts, joined by ``&&``, ``||``
or ``;`` (SDK-2134). Each part is one of those commands, which may end in
``2>/dev/null`` and pipe its output through filters (``| head -20``); a filter that
prints a count or fields (``| wc -l``) is marked, since it asks another question than
the read. The chain is read-only when every part is a read; a part that runs anything
else, or that has any other redirect, makes it a mixed chain. Multi-line commands, ``$(…)``,
backticks, subshells, groups and an operator in quotes are not classified at all, and the
parts after a ``cd`` are not read: their paths are not known here.

Standard library only, and it never opens a file: ``resolve_path`` follows symbolic
links, and that is all it asks the file system.
"""

from __future__ import annotations

import os
import re
import shlex
from typing import NamedTuple

from _capture_policy import _sensitive_path


class FileRead(NamedTuple):
    """Lines ``first``..``last`` of ``path``, 0 where the call does not say.

    ``whole`` says the call asks for the file without a range.
    """

    path: str
    first: int = 0
    last: int = 0
    whole: bool = False


class TextSearch(NamedTuple):
    """A text search.

    ``path`` is the one file or folder searched, ``""`` when there are several.
    ``literal_name`` is the pattern when it is a plain identifier matched with its
    case, else ``""``. ``whole_tree`` says that nothing narrows the search below the
    working directory: no path, file pattern or file type. ``program`` is how the
    call is named to the user: ``grep``, ``rg``.
    """

    pattern: str
    path: str
    literal_name: str = ""
    whole_tree: bool = False
    program: str = ""


class FullListing(NamedTuple):
    """A listing of every file under ``path``, with no name filter and no depth limit.

    ``program`` is how the call is named to the user: ``ls -R``, ``find``, ``tree``.
    """

    path: str
    program: str = ""


class GitHistory(NamedTuple):
    """``git log`` or ``git blame`` (``kind``) of ``path``; ``""`` when no path is named."""

    kind: str
    path: str


class ChainPart(NamedTuple):
    """One part of a Bash chain, between ``&&``, ``||`` and ``;``.

    ``text`` names the part to Claude. ``intent`` is what its first command reads, or
    None when the part is not a read. ``filtered`` says that the read's output goes
    through filters (``| head -20``): the call shows less than it reads.
    ``changes_lines`` says that a filter prints something other than some of those
    lines as they came (``| wc -l``, ``| cut -d: -f1``, ``| grep -c x``): a count or
    fields, which is another question than the read's.
    """

    text: str
    intent: object = None
    filtered: bool = False
    changes_lines: bool = False


class ReadChain(NamedTuple):
    """The parts of a Bash chain, in order; ``read_only`` when every one is a read."""

    parts: tuple
    read_only: bool


_IDENTIFIER = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\Z")
_OPERATOR = re.compile(r"[();<>|&]+\Z")
_COUNT = re.compile(r"\d+\Z")
#: ``sed -n`` scripts that print a range: ``12p``, ``12,40p``, ``12,$p``.
_SED_PRINT = re.compile(r"(\d+)(?:,(\d+|\$))?p\Z")
#: Not text, so there are no lines to record or to refuse.
_NOT_TEXT = (".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".ico", ".pdf", ".ipynb")
_EXPANDED = set("*?[]{}$")
_HEAD_DEFAULT = 10

# What a search flag does to the question, per program: the same letter can mean two
# things (``-r`` is "recursive" in grep and "replace" in rg). A flag that is in neither
# table, such as -c, -l, -v or -A, changes what the search returns or is not known
# here, and the call is not classified.
FLAG_PLAIN = "plain"  # leaves the question unchanged
FLAG_VALUE = "value"  # takes a value, which only cuts or colours the output
FLAG_NARROWING = "narrowing"  # takes a value that narrows the search to some files
FLAG_ANY_CASE = "any case"  # matches without the case of the pattern
FLAG_PATTERN = "pattern"  # takes the pattern as its value
FLAG_RECURSIVE = "recursive"  # searches the folders it is given

GREP_FLAGS = {
    **dict.fromkeys(("n", "H", "h", "I", "s", "E", "F", "P", "w"), FLAG_PLAIN),
    **dict.fromkeys(("--line-number", "--with-filename", "--no-filename"), FLAG_PLAIN),
    **dict.fromkeys(("--no-messages", "--word-regexp", "--fixed-strings"), FLAG_PLAIN),
    **dict.fromkeys(("--extended-regexp", "--perl-regexp"), FLAG_PLAIN),
    **dict.fromkeys(("r", "R", "--recursive"), FLAG_RECURSIVE),
    **dict.fromkeys(("i", "--ignore-case"), FLAG_ANY_CASE),
    **dict.fromkeys(("e", "--regexp"), FLAG_PATTERN),
    **dict.fromkeys(("m", "--max-count"), FLAG_VALUE),
    **dict.fromkeys(("--color", "--colour"), FLAG_PLAIN),
    **dict.fromkeys(("--include", "--exclude", "--exclude-dir"), FLAG_NARROWING),
}
RG_FLAGS = {
    **dict.fromkeys(("n", "N", "H", "I", "s", "F", "P", "w"), FLAG_PLAIN),
    **dict.fromkeys(("--line-number", "--with-filename", "--no-filename"), FLAG_PLAIN),
    **dict.fromkeys(("--no-heading", "--heading", "--hidden", "--no-messages"), FLAG_PLAIN),
    **dict.fromkeys(("--word-regexp", "--fixed-strings", "--no-ignore"), FLAG_PLAIN),
    **dict.fromkeys(("--case-sensitive",), FLAG_PLAIN),
    **dict.fromkeys(("i", "S", "--ignore-case", "--smart-case"), FLAG_ANY_CASE),
    **dict.fromkeys(("e", "--regexp"), FLAG_PATTERN),
    **dict.fromkeys(("m", "--max-count", "--max-columns", "--color", "--colour"), FLAG_VALUE),
    **dict.fromkeys(("g", "t", "T", "--glob", "--iglob", "--type", "--type-not"), FLAG_NARROWING),
    **dict.fromkeys(("--max-depth",), FLAG_NARROWING),
}
SEARCH_FLAGS = {"grep": GREP_FLAGS, "egrep": GREP_FLAGS, "fgrep": GREP_FLAGS, "rg": RG_FLAGS}
_TAKES_VALUE = (FLAG_VALUE, FLAG_NARROWING, FLAG_PATTERN)


def resolve_path(path: str, cwd: str) -> str:
    """The one form of ``path`` the record uses: absolute, with no ``..`` or symbolic link."""
    return os.path.realpath(os.path.join(cwd or os.getcwd(), os.path.expanduser(path)))


def _is_plain_path(word: str) -> bool:
    """False for a word the shell would expand: the real path is not known here."""
    return bool(word) and not _EXPANDED & set(word)


def _is_readable_text(path: str) -> bool:
    return not path.lower().endswith(_NOT_TEXT) and not _sensitive_path(path)


def _build_file_read(path: str, cwd: str, first: int = 0, last: int = 0, whole: bool = False):
    if not path:
        return None
    resolved = resolve_path(path, cwd)
    return FileRead(resolved, first, last, whole) if _is_readable_text(resolved) else None


def _build_search(pattern: str, paths: list, cwd: str, *, any_case: bool, narrowed: bool):
    if not pattern or any(_sensitive_path(path) for path in paths):
        return None
    here = resolve_path(".", cwd)
    if not paths:
        path = here
    elif len(paths) == 1 and _is_plain_path(paths[0]):
        path = resolve_path(paths[0], cwd)
    else:
        path = ""
    whole_tree = not narrowed and path == here
    name = pattern if _IDENTIFIER.match(pattern) and not any_case else ""
    return TextSearch(pattern, path, name, whole_tree)


# ---------------------------------------------------------------------------
# The Read, Grep and Glob tools
# ---------------------------------------------------------------------------


def _parse_number(value) -> int:
    try:
        return max(0, int(value))
    except (TypeError, ValueError):
        return 0


def _classify_read_tool_call(tool_input: dict, cwd: str):
    if tool_input.get("pages"):
        return None
    offset, limit = _parse_number(tool_input.get("offset")), _parse_number(tool_input.get("limit"))
    first = offset or 1
    last = first + limit - 1 if limit else 0
    whole = not offset and not limit
    return _build_file_read(str(tool_input.get("file_path") or ""), cwd, first, last, whole)


def _classify_grep_tool_call(tool_input: dict, cwd: str):
    # Only a search for the matching lines, as with grep in Bash, where -l and -c are
    # other questions. The tool's default mode lists files (``files_with_matches``).
    if tool_input.get("output_mode") != "content" or tool_input.get("multiline"):
        return None
    if any(tool_input.get(key) for key in ("-A", "-B", "-C", "context")):
        return None
    path = str(tool_input.get("path") or "")
    found = _build_search(
        str(tool_input.get("pattern") or ""),
        [path] if path else [],
        cwd,
        any_case=bool(tool_input.get("-i")),
        narrowed=bool(tool_input.get("glob") or tool_input.get("type")),
    )
    return found._replace(program="grep") if found else None


def _classify_glob_tool_call(tool_input: dict, cwd: str):
    if str(tool_input.get("pattern") or "") not in ("**", "**/*"):
        return None  # a pattern with a name in it looks for files, it does not list them all
    return FullListing(resolve_path(str(tool_input.get("path") or "."), cwd), "Glob")


# ---------------------------------------------------------------------------
# Bash
# ---------------------------------------------------------------------------


def _split_command(command: str):
    """The words of ``command`` and the operators between them, or None."""
    if "`" in command or "$(" in command or "\n" in command.strip():
        return None
    lexer = shlex.shlex(command, posix=True, punctuation_chars=True)
    lexer.whitespace_split = True
    lexer.commenters = ""
    try:
        return list(lexer)
    except ValueError:  # an unbalanced quote
        return None


def _parse_line_count_option(word: str, following: str):
    """One ``head``/``tail`` word as ``(value, words used)``.

    ``-n 40``, ``-n40``, ``--lines=40`` and ``-40`` all give ``"40"``. The value is None
    for an option that is not about lines (``-c``, ``-f``), and no word is used when
    ``word`` is not an option.
    """
    if word in ("-n", "--lines"):
        return following, 2
    if word.startswith("--lines="):
        return word[len("--lines=") :], 1
    if word.startswith("-n"):
        return word[2:], 1
    if word.startswith("-") and _COUNT.match(word[1:]):
        return word[1:], 1
    if word.startswith("-") and len(word) > 1:
        return None, 1
    return None, 0


def _split_line_count_options(words: list):
    """The N of ``head``/``tail`` options, and the other words.

    N is 0 when the options do not give a plain count (``-n -5``), and None for an
    option that is not about lines.
    """
    count, rest, index = _HEAD_DEFAULT, [], 0
    while index < len(words):
        value, used = _parse_line_count_option(words[index], "".join(words[index + 1 : index + 2]))
        if not used:
            rest.append(words[index])
        elif value is None:
            return None, []
        else:
            count = int(value) if _COUNT.match(value) else 0
        index += used or 1
    return count, rest


def _classify_cat_command(words: list, cwd: str):
    files = [word for word in words if not word.startswith("-")]
    flags = [word for word in words if word.startswith("-")]
    if len(files) != 1 or any(flag not in ("-n", "-b") for flag in flags):
        return None
    if not _is_plain_path(files[0]):
        return None
    return _build_file_read(files[0], cwd, 1, 0, whole=True)


def _classify_head_command(words: list, cwd: str):
    count, files = _split_line_count_options(words)
    if count is None or len(files) != 1 or not _is_plain_path(files[0]):
        return None
    return _build_file_read(files[0], cwd, 1 if count else 0, count)


def _classify_tail_command(words: list, cwd: str):
    count, files = _split_line_count_options(words)
    if count is None or len(files) != 1 or not _is_plain_path(files[0]):
        return None  # also ``tail -f``, which follows a file
    return _build_file_read(files[0], cwd)  # which lines these are depends on the file's length


def _classify_sed_command(words: list, cwd: str):
    if len(words) != 3 or words[0] != "-n" or not _is_plain_path(words[2]):
        return None
    match = _SED_PRINT.match(words[1])
    if not match:
        return None
    first = int(match.group(1))
    end = match.group(2)
    last = first if end is None else (0 if end == "$" else int(end))
    if first < 1 or (last and last < first):
        return None
    return _build_file_read(words[2], cwd, first, last)


def _split_short_flags(letters: str, table: dict) -> list:
    """``rn`` is ``r`` and ``n``; in ``m5`` the letter that takes a value takes the rest."""
    for position, letter in enumerate(letters):
        if table.get(letter) in _TAKES_VALUE:
            before = [(flag, "") for flag in letters[:position]]
            return [*before, (letter, letters[position + 1 :])]
    return [(flag, "") for flag in letters]


def _split_search_words(words: list, table: dict):
    """``(flags, others)`` of a search: each flag with its value, and the remaining words.

    ``table`` is the program's own (``GREP_FLAGS`` or ``RG_FLAGS``): it says which
    flags take the next word as their value. None when such a flag is the last word.
    """
    flags, others, rest = [], [], list(words)
    while rest:
        word = rest.pop(0)
        if word == "--":
            others += rest
            break
        if word == "-" or not word.startswith("-"):
            others.append(word)
            continue
        if word.startswith("--"):
            name, _, value = word.partition("=")
            group = [(name, value)]
        else:
            group = _split_short_flags(word[1:], table)
        name, value = group[-1]
        if table.get(name) in _TAKES_VALUE and not value:
            if not rest:
                return None
            group[-1] = (name, rest.pop(0))
        flags += group
    return flags, others


def _classify_search_command(program: str, words: list, cwd: str):
    """``grep`` or ``rg``: the pattern, the paths, and whether a flag changes the question."""
    table = SEARCH_FLAGS[program]
    split = _split_search_words(words, table)
    if split is None:
        return None
    flags, paths = split
    meanings = [table.get(name) for name, _ in flags]
    if None in meanings:
        return None  # a flag that changes what the search returns, or one not known here
    patterns = [value for name, value in flags if table[name] == FLAG_PATTERN]
    if not patterns and paths:
        patterns = [paths.pop(0)]
    if len(patterns) != 1:
        return None  # no pattern, or several: several patterns are several questions
    recursive = program == "rg" or FLAG_RECURSIVE in meanings
    if not recursive and not paths:
        return None  # grep without a file reads its input, which is not a file here
    narrowed = not recursive or FLAG_NARROWING in meanings or not all(map(_is_plain_path, paths))
    return _build_search(
        patterns[0], paths, cwd, any_case=FLAG_ANY_CASE in meanings, narrowed=narrowed
    )


def _classify_ls_command(words: list, cwd: str):
    flags = "".join(word[1:] for word in words if word.startswith("-") and word[1:2] != "-")
    paths = [word for word in words if not word.startswith("-")]
    if "R" not in flags or "d" in flags or len(paths) > 1:
        return None  # not recursive, or ``-d``: the folder itself, not what is in it
    if any(word.startswith("--") for word in words):
        return None
    return _build_layout(paths, cwd)


def _classify_tree_command(words: list, cwd: str):
    paths, index = [], 0
    while index < len(words):
        word = words[index]
        index += 1
        if word == "-I":
            index += 1
        elif word.startswith("--") or (word.startswith("-") and set(word[1:]) & set("dLPo")):
            return None  # a filter or a write cannot be replaced with a listing of every file
        elif not word.startswith("-"):
            paths.append(word)
    return _build_layout(paths, cwd) if len(paths) <= 1 else None


def _classify_find_command(words: list, cwd: str):
    paths, index = [], 0
    while index < len(words) and not words[index].startswith(("-", "!")):
        paths.append(words[index])
        index += 1
    while index < len(words):
        word = words[index]
        if word == "-type" and words[index + 1 : index + 2] == ["f"]:
            index += 2
        elif word == "-mindepth" and index + 1 < len(words):
            index += 2
        elif word in ("-not", "!") and words[index + 1 : index + 2] == ["-path"]:
            index += 3
        elif word == "-print":
            index += 1
        else:
            # A filter on names or dates, a depth limit (a look at the top level, which
            # the overview does not replace), or an action such as -delete or -exec.
            return None
    return _build_layout(paths, cwd) if len(paths) <= 1 and index == len(words) else None


def _build_layout(paths: list, cwd: str):
    path = paths[0] if paths else "."
    return FullListing(resolve_path(path, cwd)) if _is_plain_path(path) else None


def _classify_git_command(words: list, cwd: str):
    if not words or words[0] not in ("log", "blame"):
        return None
    kind, rest = words[0], words[1:]
    if any(word.startswith("--output") for word in rest):
        return None  # the command writes a file
    if "--" in rest:
        named = rest[rest.index("--") + 1 :]
    elif kind == "blame":
        named = [
            word
            for position, word in enumerate(rest)
            if not word.startswith("-") and rest[position - 1 : position] != ["-L"]
        ][-1:]
    else:
        named = []  # without ``--`` a word after ``git log`` can be a branch
    if len(named) > 1 or (kind == "blame" and not named):
        return None
    if named and (not _is_plain_path(named[0]) or _sensitive_path(named[0])):
        return None
    return GitHistory(kind, resolve_path(named[0], cwd) if named else "")


_COMMANDS = {
    "cat": _classify_cat_command,
    "head": _classify_head_command,
    "tail": _classify_tail_command,
    "sed": _classify_sed_command,
    "ls": _classify_ls_command,
    "tree": _classify_tree_command,
    "find": _classify_find_command,
    "git": _classify_git_command,
}


def _classify_bash_command(tool_input: dict, cwd: str):
    words = _split_command(str(tool_input.get("command") or ""))
    if not words or any(_OPERATOR.match(word) for word in words):
        return None
    return _classify_command_words(words, cwd)


def _classify_command_words(words: list, cwd: str):
    """The intent of one command, given as its words without an operator among them."""
    program, arguments = words[0], words[1:]
    if program in SEARCH_FLAGS:
        intent = _classify_search_command(program, arguments, cwd)
    elif program in _COMMANDS:
        intent = _COMMANDS[program](arguments, cwd)
    else:
        return None
    if isinstance(intent, (TextSearch, FullListing)):
        intent = intent._replace(program="ls -R" if program == "ls" else program)
    return intent


_TOOLS = {
    "Read": _classify_read_tool_call,
    "Grep": _classify_grep_tool_call,
    "Glob": _classify_glob_tool_call,
    "Bash": _classify_bash_command,
}


def classify_read_intent(tool: str, tool_input, cwd: str):
    """The intent of one tool call, or None when it is not a read this module is sure of."""
    classify = _TOOLS.get(tool)
    if classify is None or not isinstance(tool_input, dict):
        return None
    try:
        return classify(tool_input, cwd)
    except (ValueError, TypeError, IndexError):
        return None


# ---------------------------------------------------------------------------
# Bash chains
# ---------------------------------------------------------------------------

_SEPARATORS = ("&&", "||", ";")
#: The one redirect a part may end in: it drops error messages, and writes nothing.
_STDERR_DROPPED = ["2", ">", "/dev/null"]
#: Programs that only cut, sort or count the output piped into them.
_FILTERS = ("grep", "egrep", "fgrep", "sort", "uniq", "head", "tail", "wc", "cut")
#: After one of these, the paths of the following parts are not known here.
_CHANGES_DIRECTORY = ("cd", "pushd", "popd")
#: The words that open or close a subshell or a group of commands.
_GROUPING = {"(", ")", "{", "}"}
#: An operator in quotes is a word for the shell, but the same token here.
_QUOTED_OPERATOR = re.compile(r"""(['"])[();<>|&]+\1""")


def _join_words(words: list) -> str:
    """The words as one command line, quoted where the shell needs it."""
    return " ".join(word if _OPERATOR.match(word) else shlex.quote(word) for word in words)


def _split_on(words: list, separators) -> list:
    groups, current = [], []
    for word in words:
        if word in separators:
            groups.append(current)
            current = []
        else:
            current.append(word)
    groups.append(current)
    return groups


def _drop_stderr_redirect(words: list) -> list:
    if len(words) > len(_STDERR_DROPPED) and words[-len(_STDERR_DROPPED) :] == _STDERR_DROPPED:
        return words[: -len(_STDERR_DROPPED)]
    return words


def _is_output_filter(words: list) -> bool:
    """True for a filter that writes nothing but its output."""
    program, arguments = words[0], words[1:]
    if program not in _FILTERS:
        return False
    if program == "sort":
        # ``-o`` writes a file, and ``--compress-program`` runs one.
        return not any(
            word.startswith(("--output", "--compress-program"))
            or (word.startswith("-") and not word.startswith("--") and "o" in word)
            for word in arguments
        )
    if program == "uniq":
        return all(word.startswith("-") for word in arguments)  # a second name is written
    return True


#: The flags of a ``grep`` filter that print lines as they came in: a search's flags,
#: but for those about files, and ``-v``, which prints the other lines. ``-c``, ``-l``
#: or ``-o`` print a count, names or parts of lines, and are not in it.
_LINE_FILTER_FLAGS = {
    **{
        flag: meaning
        for flag, meaning in GREP_FLAGS.items()
        if meaning not in (FLAG_RECURSIVE, FLAG_NARROWING)
    },
    **dict.fromkeys(("v", "--invert-match"), FLAG_PLAIN),
}


def _keeps_lines(words: list) -> bool:
    """True for a filter that prints some of the lines piped into it, as they came.

    ``head -20``, ``tail -5`` and ``grep -v tests`` do. ``wc``, ``cut`` and ``grep -c``
    print a count or fields. ``sort`` and ``uniq`` keep whole lines only with some of
    their flags (``uniq -c`` counts), so this says False for them too.
    """
    program, arguments = words[0], words[1:]
    if program in ("head", "tail"):
        count, files = _split_line_count_options(arguments)
        return count is not None and not files
    if program not in ("grep", "egrep", "fgrep"):
        return False
    split = _split_search_words(arguments, _LINE_FILTER_FLAGS)
    if split is None:
        return False
    flags, others = split
    if any(name not in _LINE_FILTER_FLAGS for name, _ in flags):
        return False
    patterns = [value for name, value in flags if _LINE_FILTER_FLAGS[name] == FLAG_PATTERN]
    # One word after the pattern is a file, which grep reads in place of its input.
    return len(others) == (0 if patterns else 1)


def _classify_chain_part(words: list, cwd: str) -> ChainPart:
    commands = [_drop_stderr_redirect(command) for command in _split_on(words, ("|",))]
    if not all(commands) or any(_OPERATOR.match(word) for command in commands for word in command):
        return ChainPart(_join_words(words))  # another redirect, ``&``, or an empty command
    text = " | ".join(_join_words(command) for command in commands)
    first, filters = commands[0], commands[1:]
    if not all(_is_output_filter(command) for command in filters):
        return ChainPart(text)
    changes_lines = not all(_keeps_lines(command) for command in filters)
    return ChainPart(text, _classify_command_words(first, cwd), bool(filters), changes_lines)


def _classify_chain(command: str, cwd: str):
    if _QUOTED_OPERATOR.search(command):
        return None
    words = _split_command(command)
    if not words or not any(_OPERATOR.match(word) for word in words):
        return None  # a single command: ``classify_read_intent``
    if _GROUPING & set(words):
        return None  # a subshell or a group: what each part reads, and where, is not known here
    groups = _split_on(words, _SEPARATORS)
    if len(groups) > 1 and not groups[-1] and words[-1] == ";":
        groups.pop()  # a ``;`` at the end
    if not all(groups):
        return None
    parts, moved = [], False
    for group in groups:
        parts.append(ChainPart(_join_words(group)) if moved else _classify_chain_part(group, cwd))
        moved = moved or group[0] in _CHANGES_DIRECTORY
    if all(part.intent is None for part in parts):
        return None
    return ReadChain(tuple(parts), all(part.intent is not None for part in parts))


def classify_read_chain(tool: str, tool_input, cwd: str):
    """The parts of a Bash command that ``classify_read_intent`` leaves out, or None.

    None also when no part is a read, so that the call goes through untouched.
    """
    if tool != "Bash" or not isinstance(tool_input, dict):
        return None
    try:
        return _classify_chain(str(tool_input.get("command") or ""), cwd)
    except (ValueError, TypeError, IndexError):
        return None
