"""What the code index says in place of a read (SDK-2025).

Three answers, each built from what enola returns and given to Claude in place of the
tool call it was about to make:

- ``answer_name_search``: where a name is defined and what uses it, for a search of
  the whole checkout for that name;
- ``answer_overview``: the repository's modules and declared scripts, for a listing of
  every file;
- ``answer_file_map``: a file's classes and functions with their lines, for a first
  full read of a large file.

Each takes ``ask``, a function ``(tool, arguments) -> _enola.EnolaAnswer`` that the
caller binds to the checkout and its time limit. Each returns a reason and a summary
line, or None.
None means the index has nothing to put in place of the call: enola could not be
asked, did not know the name, or knew it in several places. The call then goes
through. Nothing here decides whether to refuse; ``_read_gate`` does.

The ``parse_*`` functions read enola's answers: markdown for ``explore``, JSON for
``locate``. They are held to answers recorded from enola 0.5.4
(``tests/fixtures/enola_answers.json``) and return nothing for a text they do not
recognise, so a changed format costs an answer and never an error.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import NamedTuple

import _messages

#: Uses of a name listed in a search answer. enola 0.5.4 gives at most 20 in explore.
#: The total includes uses that explore leaves out.
MAX_USES = 50
#: enola 0.5.4 exploreSymbol returns up to 10 symbols for a name, shortest qualified names first.
EXPLORE_SYMBOL_LIMIT = 10
#: About how long an answer that lists many lines may be, in characters (a file's map,
#: the modules of an overview).
MAX_ANSWER_CHARS = 6000


# ---------------------------------------------------------------------------
# Reading enola's answers
# ---------------------------------------------------------------------------


class Definition(NamedTuple):
    """One place a name is defined, and the symbols or files that use it."""

    name: str  # app/queue.send_batch
    file: str
    line: int
    kind: str
    used_by: tuple = ()
    more_users: int = 0


class Symbol(NamedTuple):
    """One symbol of a file: its qualified name, its kind and the line it starts at."""

    name: str
    kind: str
    line: int


class Overview(NamedTuple):
    """``explore .``: the repository's modules, and how many files it has."""

    modules: tuple = ()
    files: int = 0


_BLOCK = re.compile(r"^## (?P<name>\S+)\s*$", re.MULTILINE)
_FIELD = re.compile(r"^- (File|Line|Kind): (.+)$", re.MULTILINE)
_USED_BY = re.compile(r"^- (?P<name>\S+) \(", re.MULTILINE)
_MORE_USERS = re.compile(r"^- \.\.\. and (?P<count>\d+) more\s*$", re.MULTILINE)
_FILE_SYMBOL = re.compile(
    r"^- \*\*(?P<name>[^*]+)\*\* \(line (?P<line>\d+)\) \[(?P<kind>[^\]]+)\]", re.MULTILINE
)


def _find_section_text(text: str, heading: str) -> str:
    """The text under a ``heading`` (``### Referenced By``), up to the next heading or rule."""
    start = text.find(heading)
    if start < 0:
        return ""
    body = text[start + len(heading) :]
    end = re.search(r"^(#{1,3} |---\s*$)", body, re.MULTILINE)
    return body[: end.start()] if end else body


def _get_unqualified_name(qualified: str) -> str:
    """``send_batch`` of ``app/queue.send_batch``; ``drain`` of ``app/queue.UploadQueue.drain``."""
    return qualified.rsplit("/", 1)[-1].rsplit(".", 1)[-1]


def _drop_module_prefix(qualified: str) -> str:
    """``UploadQueue.drain`` of ``app/queue.UploadQueue.drain``: the name without its module."""
    module_and_name = qualified.rsplit("/", 1)[-1]
    return module_and_name.split(".", 1)[-1] if "." in module_and_name else module_and_name


def parse_definitions(text: str, name: str) -> list:
    """The definitions of exactly ``name`` in the answer of ``explore`` for it.

    enola also answers with names that only contain the text asked for (``_send`` and
    ``send_batch`` for ``send``). Those are not this name, and are left out.
    """
    starts = list(_BLOCK.finditer(text))
    found = []
    for index, match in enumerate(starts):
        end = starts[index + 1].start() if index + 1 < len(starts) else len(text)
        block = text[match.start() : end]
        fields = dict(_FIELD.findall(block))
        is_this_name = _get_unqualified_name(match.group("name")) == name
        if not is_this_name or not fields.get("Line", "").isdigit():
            continue
        section = _find_section_text(block, "### Referenced By")
        users = _USED_BY.finditer(section)
        more = _MORE_USERS.search(section)
        found.append(
            Definition(
                match.group("name"),
                fields.get("File", ""),
                int(fields["Line"]),
                fields.get("Kind", ""),
                tuple(user.group("name") for user in users),
                more_users=int(more.group("count")) if more else 0,
            )
        )
    return found


def parse_locations(text: str) -> dict:
    """``{name: (file, line)}`` from ``locate``, for each name it found exactly once."""
    try:
        names = json.loads(text).get("names") or []
    except (ValueError, AttributeError):
        return {}
    found = {}
    for entry in names:
        if not isinstance(entry, dict):
            continue
        symbols = entry.get("symbols")
        if entry.get("match") == "one" and symbols:
            try:
                found[str(entry["name"])] = (str(symbols[0]["file"]), int(symbols[0]["line"]))
            except (KeyError, TypeError, ValueError):
                continue
    return found


def parse_file_symbols(text: str) -> list:
    """The symbols of one file, in the order of the lines of the file."""
    listed = _find_section_text(text, "## Symbols")
    return [
        Symbol(m.group("name"), m.group("kind"), int(m.group("line")))
        for m in _FILE_SYMBOL.finditer(listed)
    ]


def parse_overview(text: str) -> Overview:
    """The modules and the number of files from ``explore .``.

    Its "Key Symbols" are left out: enola lists the first thirty by name, which in a
    real repository are the ones that start with "a".
    """
    listed = _find_section_text(text, "## Modules").splitlines()
    modules = tuple(line[2:].strip() for line in listed if line.startswith("- "))
    files = re.search(r"^- Files: (\d+)$", text, re.MULTILINE)
    return Overview(modules, int(files.group(1)) if files else 0)


# ---------------------------------------------------------------------------
# Wording
# ---------------------------------------------------------------------------


def format_count_with_noun(number: int, one: str, many: str = "") -> str:
    """``1 use``, ``5 uses``; ``many`` for a plural that is not ``one`` plus "s"."""
    return "{} {}".format(number, one if number == 1 else many or one + "s")


def _fit_lines_to_limit(lines: list, limit: int) -> tuple[list, int]:
    """As many of ``lines`` as fit in ``limit`` characters, then how many were left out."""
    kept, used = [], 0
    for line in lines:
        if used + len(line) + 1 > limit:
            break
        kept.append(line)
        used += len(line) + 1
    left = len(lines) - len(kept)
    return kept, left


# ---------------------------------------------------------------------------
# A search for a name
# ---------------------------------------------------------------------------


def _locate_uses(ask, used_by: tuple, checkout: str) -> list | None:
    """``(file, line, name)`` for each use, or None when locate did not answer.

    Line 0 for a file that uses the name as a whole (enola names a test file so). The
    file is ``""`` for a symbol ``locate`` did not place: its name looks like a path
    (``app/queue.UploadQueue.drain``) but is not one.
    """
    listed = list(used_by[:MAX_USES])
    located = {}
    if listed:
        answer = ask("locate", {"names": listed})
        if not answer.available or answer.is_error:
            return None
        located = parse_locations(answer.text)
    uses = []
    for name in listed:
        is_file = name not in located and os.path.isfile(os.path.join(checkout, name))
        file, line = located.get(name, (name if is_file else "", 0))
        uses.append((file, line, name))
    return uses


def answer_name_search(ask, name: str, program: str, checkout: str):
    """The definition and uses when explore gives a complete answer with one exact match."""
    answer = ask("explore", {"focus": name})
    if not answer.available or answer.is_error:
        return None
    if len(_BLOCK.findall(answer.text)) >= EXPLORE_SYMBOL_LIMIT:
        return None
    definitions = parse_definitions(answer.text, name)
    if len(definitions) != 1:
        return None  # unknown here, or defined in several places: a text search is the better tool
    definition = definitions[0]
    uses = _locate_uses(ask, definition.used_by, checkout)
    if uses is None:
        return None
    total = len(definition.used_by) + definition.more_users
    files = {file for file, _line, _name in uses if file}
    # The number of files is given only when every use listed has its place.
    all_placed = total == len(uses) and all(file for file, _line, _name in uses)
    in_files = format_count_with_noun(len(files), "file") if all_placed else ""
    where = "{}:{}".format(definition.file, definition.line)
    lines = [
        _messages.header("code index: " + name),
        "`{}` is defined in {} ({}).".format(name, where, definition.kind or "symbol"),
    ]
    if total:
        lines.append(
            "It is used in {}{}. Each line is where the code that uses it starts, "
            "not the line of the call:".format(
                format_count_with_noun(total, "place"), ", in " + in_files if in_files else ""
            )
        )
        for file, line, used_by in uses:
            at = "{}:{}".format(file, line) if line else file or "(place not known)"
            lines.append("- {}{}".format(at, "" if at == used_by else " " + used_by))
        if total > len(uses):
            lines.append("- … and {} more".format(total - len(uses)))
    else:
        lines.append("The code index knows no use of it.")
    lines.append(
        "This comes from the code index and covers uses in code, not mentions in comments, "
        "strings or documents. If you need those, repeat the search and it goes through."
    )
    if total:
        uses_summary = "used in {}{}".format(
            format_count_with_noun(total, "place"), " in " + in_files if in_files else ""
        )
    else:
        uses_summary = "no known uses"
    summary = "defined in {}:{}, {}".format(
        os.path.basename(definition.file), definition.line, uses_summary
    )
    line = _messages.line("answered {} {} from the code index: {}".format(program, name, summary))
    return "\n".join(lines), line


# ---------------------------------------------------------------------------
# A listing of the whole repository
# ---------------------------------------------------------------------------

_SCRIPTS_TABLE = re.compile(r"^\[project\.scripts\]\s*$(?P<body>.*?)(?=^\[|\Z)", re.M | re.S)
_SCRIPT = re.compile(r"^\s*(?P<name>[\w.-]+)\s*=\s*[\"'](?P<target>[^\"']+)[\"']", re.M)


def read_declared_scripts(checkout: str) -> list:
    """The commands a project declares: ``[project.scripts]`` and the ``bin`` of package.json.

    enola names a framework's entry points and nothing else, so for most
    repositories these are the entry points there are. ``["demo = app.cli:main"]``.
    """
    scripts = []
    try:
        text = Path(checkout, "pyproject.toml").read_text(encoding="utf-8")
        table = _SCRIPTS_TABLE.search(text)
        for match in _SCRIPT.finditer(table.group("body") if table else ""):
            scripts.append("{} = {}".format(match.group("name"), match.group("target")))
    except OSError:
        pass
    try:
        package = json.loads(Path(checkout, "package.json").read_text(encoding="utf-8"))
        declared = package.get("bin") if isinstance(package, dict) else None
        if isinstance(declared, str):
            declared = {str(package.get("name") or "bin"): declared}
        for name, target in (declared or {}).items():
            scripts.append("{} = {}".format(name, target))
    except (OSError, ValueError, AttributeError):
        pass
    return scripts


def answer_overview(ask, checkout: str, program: str):
    """The repository's modules and declared scripts, for a listing of every file."""
    answer = ask("explore", {"focus": "."})
    if not answer.available or answer.is_error:
        return None
    overview = parse_overview(answer.text)
    if not overview.modules:
        return None
    scripts = read_declared_scripts(checkout)
    lines = [_messages.header("repository overview")]
    if overview.files:
        lines.append("{} of code.".format(format_count_with_noun(overview.files, "file")))
    lines.append("Modules ({}):".format(len(overview.modules)))
    modules, left = _fit_lines_to_limit(
        ["- " + module for module in overview.modules], MAX_ANSWER_CHARS
    )
    lines += modules
    if left:
        lines.append("- … and {} more modules".format(left))
    if scripts:
        lines.append("Entry points the project declares: " + "; ".join(scripts))
    lines.append(
        "This is the code index's overview in place of the full listing. To see what a "
        "module holds, list its folder; if you need every file, repeat the command and it "
        "goes through."
    )
    counts = [format_count_with_noun(len(scripts), "entry point")] if scripts else []
    counts.append(format_count_with_noun(len(overview.modules), "module"))
    line = _messages.line(
        "sent the repository overview instead of {}: {}".format(program, ", ".join(counts))
    )
    return "\n".join(lines), line


# ---------------------------------------------------------------------------
# A first full read of a large file
# ---------------------------------------------------------------------------


def answer_file_map(ask, rel_path: str, size: int):
    """The classes and functions of a file with their lines, in place of its full text."""
    answer = ask("explore", {"focus": rel_path})
    if not answer.available or answer.is_error:
        return None
    symbols = parse_file_symbols(answer.text)
    if not symbols:
        return None
    top = [symbol for symbol in symbols if symbol.kind != "method"]
    kb = max(1, size // 1024)
    how_many = format_count_with_noun(len(top), "class or function", "classes and functions")

    def entry(symbol):
        return "- {} {} {}".format(symbol.line, symbol.kind, _drop_module_prefix(symbol.name))

    everything = [entry(symbol) for symbol in symbols]
    with_methods = sum(len(line) + 1 for line in everything) <= MAX_ANSWER_CHARS
    listed = symbols if with_methods else top
    if with_methods:
        heading = "{} is {} KB. Its {}, with their methods, and the line each starts at:"
    else:
        heading = (
            "{} is {} KB. Its {} with the line each starts at. Their methods are not listed; "
            "read the lines of a class to see them:"
        )
    lines = [_messages.header("map of " + rel_path), heading.format(rel_path, kb, how_many)]
    entries = everything if with_methods else [entry(symbol) for symbol in top]
    kept, left = _fit_lines_to_limit(entries, MAX_ANSWER_CHARS)
    lines += kept
    if left:
        after = " after line {}".format(listed[len(kept) - 1].line) if kept else ""
        lines.append(
            "- … and {} more symbols{}. To find one of them, search the file for its name.".format(
                left, after
            )
        )
    lines.append(
        "Read the lines you need with offset and limit. If you need the whole file, "
        "repeat this read and it goes through."
    )
    line = _messages.line(
        "sent the map of {} instead of the full file".format(os.path.basename(rel_path)),
        reason="{} KB, {}".format(kb, how_many),
    )
    return "\n".join(lines), line
