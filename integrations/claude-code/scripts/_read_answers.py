"""What the code index says in place of a read (SDK-2025).

Three answers, each built from what enola returns (``_enola``) and given to Claude in
place of the tool call it was about to make:

- ``answer_name_search``: where a name is defined and what uses it, for a search of
  the whole checkout for that name;
- ``answer_layout``: the repository's modules, key symbols and declared scripts, for a
  listing of every file;
- ``answer_large_file``: a file's classes and functions with their lines, for a first
  full read of a large file.

Each takes ``ask``, a function ``(tool, arguments) -> _enola.EnolaAnswer`` that the
caller binds to the checkout and to its time limit, and returns an ``IndexAnswer`` or
None. None means the index has nothing to put in place of the call: enola could not
be asked, did not know the name, or knew it in several places. The call then goes
through. Nothing here decides whether to refuse; ``_read_gate`` does.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import NamedTuple

import _enola
import _messages

#: Uses of a name listed in a search answer; the total is always given.
MAX_USES = 50
#: About how long an overview or a file's map may be, in characters.
MAX_ANSWER_CHARS = 6000


class IndexAnswer(NamedTuple):
    """``text`` for Claude in place of the call, and ``line`` for the user."""

    text: str
    line: str


def _count(number: int, one: str, many: str = "") -> str:
    return "{} {}".format(number, one if number == 1 else many or one + "s")


def _fit(lines: list, limit: int, what: str) -> list:
    """As many of ``lines`` as fit in ``limit`` characters, then how many were left out."""
    kept, used = [], 0
    for line in lines:
        if used + len(line) + 1 > limit:
            break
        kept.append(line)
        used += len(line) + 1
    left = len(lines) - len(kept)
    return kept + (["- … and {} more {}".format(left, what)] if left else [])


# ---------------------------------------------------------------------------
# A search for a name
# ---------------------------------------------------------------------------


def _locate_uses(ask, used_by: tuple, checkout: str) -> list:
    """``(file, line, name)`` for each use.

    Line 0 for a file that uses the name as a whole (enola names a test file so). The
    file is ``""`` for a symbol ``locate`` did not place: its name looks like a path
    (``app/queue.UploadQueue.drain``) but is not one.
    """
    listed = list(used_by[:MAX_USES])
    located = {}
    if listed:
        answer = ask("locate", {"names": listed})
        if answer.available and not answer.is_error:
            located = _enola.parse_locations(answer.text)
    uses = []
    for name in listed:
        is_file = name not in located and os.path.isfile(os.path.join(checkout, name))
        file, line = located.get(name, (name if is_file else "", 0))
        uses.append((file, line, name))
    return uses


def answer_name_search(ask, name: str, program: str, checkout: str):
    """The definition of ``name`` and its uses, when enola knows it in exactly one place."""
    answer = ask("explore", {"focus": name})
    if not answer.available or answer.is_error:
        return None
    definitions = _enola.parse_definitions(answer.text, name)
    if len(definitions) != 1:
        return None  # unknown here, or defined in several places: a text search is the better tool
    definition = definitions[0]
    uses = _locate_uses(ask, definition.used_by, checkout)
    total = len(definition.used_by)
    files = {file for file, _line, _name in uses if file}
    # The number of files is given only when every use listed has its place.
    all_placed = total == len(uses) and all(file for file, _line, _name in uses)
    in_files = ", in {}".format(_count(len(files), "file")) if all_placed else ""
    where = "{}:{}".format(definition.file, definition.line)
    lines = [
        _messages.header("code index: " + name),
        "`{}` is defined in {} ({}).".format(name, where, definition.kind or "symbol"),
    ]
    if total:
        lines.append(
            "It is used in {}{}. Each line is where the code that uses it starts, "
            "not the line of the call:".format(_count(total, "place"), in_files)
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
    summary = "defined in {}:{}, {}{}".format(
        os.path.basename(definition.file),
        definition.line,
        _count(total, "use"),
        in_files.replace(", in", " in"),
    )
    line = _messages.line("answered {} {} from the code index: {}".format(program, name, summary))
    return IndexAnswer("\n".join(lines), line)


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


def answer_layout(ask, checkout: str, command: str):
    """The repository's modules, declared scripts and key symbols, for a listing of every file."""
    answer = ask("explore", {"focus": "."})
    if not answer.available or answer.is_error:
        return None
    overview = _enola.parse_overview(answer.text)
    if not overview.modules and not overview.symbols:
        return None
    scripts = read_declared_scripts(checkout)
    lines = [_messages.header("repository overview")]
    if overview.files:
        lines.append("{} of code.".format(_count(overview.files, "file")))
    if overview.modules:
        lines.append("Modules ({}): {}".format(len(overview.modules), ", ".join(overview.modules)))
    if scripts:
        lines.append("Entry points the project declares: " + "; ".join(scripts))
    symbols = [
        "- {}:{} {} ({})".format(symbol.file, symbol.line, symbol.name, symbol.kind)
        for symbol in overview.symbols
    ]
    if symbols:
        lines.append("Key symbols:")
        lines += _fit(symbols, MAX_ANSWER_CHARS - sum(map(len, lines)), "key symbols")
    lines.append(
        "This is the code index's overview in place of the full listing. To list one folder, "
        "name it; if you need every file, repeat the command and it goes through."
    )
    counts = [_count(len(scripts), "entry point")] if scripts else []
    counts.append(_count(len(overview.modules), "module"))
    line = _messages.line(
        "sent the repository overview instead of {}: {}".format(command, ", ".join(counts))
    )
    return IndexAnswer("\n".join(lines), line)


# ---------------------------------------------------------------------------
# A first full read of a large file
# ---------------------------------------------------------------------------


def _local_name(qualified: str) -> str:
    """``UploadQueue.drain`` of ``app/queue.UploadQueue.drain``: the name without its module."""
    module_and_name = qualified.rsplit("/", 1)[-1]
    return module_and_name.split(".", 1)[-1] if "." in module_and_name else module_and_name


def answer_large_file(ask, rel_path: str, size: int):
    """The classes and functions of a file with their lines, in place of its full text."""
    answer = ask("explore", {"focus": rel_path})
    if not answer.available or answer.is_error:
        return None
    symbols = _enola.parse_file_symbols(answer.text)
    if not symbols:
        return None
    top = [symbol for symbol in symbols if symbol.kind != "method"]
    kb = max(1, size // 1024)
    lines = [
        _messages.header("map of " + rel_path),
        "{} is {} KB. Its {} with the line each starts at:".format(
            rel_path, kb, _count(len(top), "class or function", "classes and functions")
        ),
    ]
    # Methods are listed with their classes when everything fits; else the top level only.
    listed = symbols if sum(len(s.name) + 20 for s in symbols) < MAX_ANSWER_CHARS else top
    entries = [
        "- {} {} {}".format(symbol.line, symbol.kind, _local_name(symbol.name)) for symbol in listed
    ]
    lines += _fit(entries, MAX_ANSWER_CHARS, "symbols")
    lines.append(
        "Read the lines you need with offset and limit. If you need the whole file, "
        "repeat this read and it goes through."
    )
    line = _messages.line(
        "sent the map of {} instead of the full file".format(os.path.basename(rel_path)),
        reason="{} KB, {}".format(
            kb, _count(len(top), "class or function", "classes and functions")
        ),
    )
    return IndexAnswer("\n".join(lines), line)
