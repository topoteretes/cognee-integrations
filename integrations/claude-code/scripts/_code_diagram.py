#!/usr/bin/env python3
"""Diagrams of the code graph, in a form the session's surface can show (SDK-1885).

The server draws a CODE search result as Mermaid on request
(``code_query={"diagram": "mermaid"}``). Whether a person then sees a picture
depends on where the session runs: the desktop app draws a ``mermaid`` block, a
terminal prints its source. This module decides what to hand the agent:

* ``chat_format`` picks ``mermaid`` or ``text`` from the surface
  (``CLAUDE_CODE_ENTRYPOINT``), or from ``COGNEE_DIAGRAM_FORMAT`` when set.
* ``text_map`` is the same graph as an outline a terminal can read. It is built
  from the server's Mermaid source, the one shape every CODE operation shares,
  so nothing here knows how each operation lays out its result.
* ``save_markdown`` writes the diagram to a Markdown file under the plugin's
  state directory, never the working tree, for a viewer that draws Mermaid.
* ``view`` puts those together as the ``diagram_view`` a search result carries.

Two callers show a diagram nobody asked for, both from the per-prompt hook
(``prompt_block``): a repository's architecture once (``first_look_block``:
after its first index, or the first prompt after this feature arrived), and a
symbol's direct neighbours when a prompt names it (``neighbourhood_block``).
Both key off "this checkout has a code graph on this server" and nothing else,
so any hook that knows the prompt and the working directory can call them.

Nothing here draws a graph: the picture is the server's, bounded by the server.
Stdlib only; no function raises.
"""

from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path

import _code_graph

ENV_FORMAT = "COGNEE_DIAGRAM_FORMAT"
ENV_ENTRYPOINT = "CLAUDE_CODE_ENTRYPOINT"

#: Surfaces seen to draw a ``mermaid`` block in chat. Only what somebody
#: checked by hand: no document lists them, so an unknown surface gets text.
MERMAID_SURFACES = frozenset({"claude-desktop"})

#: Runs nobody reads the reply of. The same values ``session-start.py`` skips
#: its index question for (``_HEADLESS_ENTRYPOINTS``; a test keeps them equal).
HEADLESS_ENTRYPOINTS = frozenset(
    {
        "sdk-cli",
        "sdk-ts",
        "sdk-py",
        "claude-code-github-action",
        "mcp",
        "remote_trigger",
        "remote_cowork_trigger",
    }
)

#: A text graph this small can also be redrawn as ASCII boxes without losing links.
ASCII_MAX_NODES = 12
#: Lines of a text map shown in chat; the file holds the whole graph.
MAP_MAX_LINES = 40
#: Targets named on one line of a text map; the rest are counted.
MAP_MAX_TARGETS = 6
#: Mermaid source a hook puts in the prompt's context; past it the text map goes in.
INLINE_MAX_CHARS = 6000
#: Neighbours a per-prompt diagram shows inline; past it only the file is named.
NEIGHBOURHOOD_MAX_NODES = 20
#: Empty answers before the unprompted architecture diagram is given up on.
FIRST_LOOK_MAX_ATTEMPTS = 5
#: Seconds between those attempts: an index still running is asked again later.
FIRST_LOOK_RETRY_SECONDS = 600.0

#: CODE operations whose result is a graph worth drawing (listings and
#: ``delta`` are not), and so the ones a search asks a diagram for.
DRAWABLE_OPERATIONS = frozenset(
    {"architecture", "insights", "impact_analysis", "find_path", "traverse", "explore"}
)

# Node shapes as the server's renderer writes them: (open, close) -> fact kind.
_SHAPES = (
    ("[[", "]]", "module"),
    ("([", "])", "symbol"),
    ("[(", ")]", "storage"),
    ("[/", "/]", "service"),
    ("[/", "\\]", "intent"),
    ("{{", "}}", "dependency"),
    ("{", "}", "insight"),
    (">", "]", "route"),
    ("[", "]", ""),
)
_NODE_RE = re.compile(
    r'^\s*(n\d+)(\[\[|\(\[|\[\(|\[/|\{\{|\{|>|\[)"(.*)"(\]\]|\]\)|\)\]|/\]|\\\]|\}\}|\}|\])\s*$'
)
_EDGE_RE = re.compile(r'^\s*(n\d+) (?:-- "(.*)" -->|-->) (n\d+)\s*$')
_CLASS_RE = re.compile(r"^\s*class ([n\d,]+) highlight\s*$")
_TITLE_RE = re.compile(r'^title: "(.*)"\s*$')
# Kinds a text map names beside a target; a symbol or a module needs no tag.
_TAGGED_KINDS = frozenset({"route", "storage", "service", "dependency", "insight", "intent"})


def chat_format(environ=None) -> str:
    """``mermaid`` when this session's surface draws it in chat, else ``text``."""
    env = os.environ if environ is None else environ
    choice = str(env.get(ENV_FORMAT) or "").strip().lower()
    if choice in ("mermaid", "text"):
        return choice
    surface = str(env.get(ENV_ENTRYPOINT) or "").strip()
    return "mermaid" if surface in MERMAID_SURFACES else "text"


def is_headless(environ=None) -> bool:
    """Whether nobody reads this run's reply (see ``HEADLESS_ENTRYPOINTS``)."""
    env = os.environ if environ is None else environ
    return str(env.get(ENV_ENTRYPOINT) or "").strip() in HEADLESS_ENTRYPOINTS


def _unescape(label: str) -> str:
    # The renderer's entity codes, undone in the reverse of its order.
    return (
        label.replace("#quot;", '"')
        .replace("#lt;", "<")
        .replace("#gt;", ">")
        .replace("#38;", "&")
        .replace("#35;", "#")
    )


def parse_mermaid(source: str) -> dict:
    """The title, nodes and edges of the server's Mermaid flowchart.

    Reads only what the server's renderer writes (one node or edge per line);
    a line it does not know is skipped, so a newer renderer costs detail, not
    the map.
    """
    title = ""
    nodes: dict = {}
    edges: list = []
    for line in str(source or "").splitlines():
        match = _NODE_RE.match(line)
        if match:
            alias, opened, label, closed = match.groups()
            kind = next((k for o, c, k in _SHAPES if o == opened and c == closed), "")
            nodes[alias] = {"label": _unescape(label), "kind": kind, "highlight": False}
            continue
        match = _EDGE_RE.match(line)
        if match:
            edges.append(
                {
                    "source": match.group(1),
                    "label": _unescape(match.group(2) or ""),
                    "target": match.group(3),
                }
            )
            continue
        match = _CLASS_RE.match(line)
        if match:
            for alias in match.group(1).split(","):
                if alias in nodes:
                    nodes[alias]["highlight"] = True
            continue
        match = _TITLE_RE.match(line)
        if match and not title:
            title = match.group(1).replace('\\"', '"').replace("\\\\", "\\")
    edges = [e for e in edges if e["source"] in nodes and e["target"] in nodes]
    return {"title": title, "nodes": nodes, "edges": edges}


def _named(node: dict, tagged: bool = False) -> str:
    name = node["label"]
    if tagged and node["kind"] in _TAGGED_KINDS:
        name = f"{name} [{node['kind']}]"
    return name


def text_map(source: str, max_lines: int = MAP_MAX_LINES) -> str:
    """The graph in ``source`` as an outline: each node and what it links to.

    One block per node that links somewhere, its targets grouped by relation; a
    highlighted node (the seed, focus or path of the search) is starred. Nodes
    nothing links to or from are listed last. "" when ``source`` has no node.
    """
    graph = parse_mermaid(source)
    nodes, edges = graph["nodes"], graph["edges"]
    if not nodes:
        return ""
    lines = []
    linked = set()
    by_source: dict = {}
    for edge in edges:
        by_source.setdefault(edge["source"], {}).setdefault(edge["label"], []).append(
            edge["target"]
        )
        linked.update((edge["source"], edge["target"]))
    for alias, node in nodes.items():
        relations = by_source.get(alias)
        if not relations:
            continue
        head = ("* " if node["highlight"] else "") + node["label"]
        lines.append(f"{head} [{node['kind']}]" if node["kind"] else head)
        for label, targets in relations.items():
            names = [_named(nodes[t], tagged=True) for t in targets]
            shown = ", ".join(names[:MAP_MAX_TARGETS])
            if len(names) > MAP_MAX_TARGETS:
                shown += f" (+{len(names) - MAP_MAX_TARGETS} more)"
            lines.append(f"  {label + ' ' if label else ''}-> {shown}")
    alone = [_named(node, tagged=True) for alias, node in nodes.items() if alias not in linked]
    if alone:
        shown = ", ".join(alone[:MAP_MAX_TARGETS])
        if len(alone) > MAP_MAX_TARGETS:
            shown += f" (+{len(alone) - MAP_MAX_TARGETS} more)"
        lines.append(f"Not linked: {shown}")
    if max_lines and len(lines) > max_lines:
        cut = len(lines) - max_lines
        lines = lines[:max_lines] + [f"... {cut} more line(s) in the file"]
    count = f"{len(nodes)} node(s), {len(edges)} link(s)"
    if any(node["highlight"] for node in nodes.values()):
        count += "; * marks what the search was about"
    return "\n".join([f"{graph['title'] or 'code graph'} ({count})", "", *lines])


def _fence(text: str) -> str:
    """A code fence longer than any run of backticks in ``text``."""
    longest = max((len(run) for run in re.findall(r"`+", text)), default=0)
    return "`" * max(3, longest + 1)


def mermaid_block(source: str) -> str:
    source = str(source or "").rstrip("\n")
    fence = _fence(source)
    return f"{fence}mermaid\n{source}\n{fence}"


def diagram_dir() -> Path:
    """Where diagram files and the first-look record live (beside the code-graph state)."""
    return _code_graph._STATE_DIR.parent / "diagrams"


def _slug(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "-", str(name or "")).strip("-.")[:80] or "diagram"


def _write_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def save_markdown(source: str, name: str, heading: str) -> str:
    """Write the diagram and its text map to ``<name>.md``; its path, or "" on failure.

    One file per name, replaced each time: the file is the latest picture of
    that search, not a history.
    """
    try:
        outline = text_map(source, max_lines=0)
        fence = _fence(outline)
        body = (
            f"# {heading}\n\n"
            "Drawn by Cognee from this repository's code graph. The server bounds the "
            "picture, so a large graph is not all here.\n\n"
            f"{mermaid_block(source)}\n\n"
            f"## As text\n\n{fence}text\n{outline}\n{fence}\n"
        )
        path = diagram_dir() / f"{_slug(name)}.md"
        _write_atomic(path, body)
        return str(path)
    except Exception:
        return ""


def view(raw, name: str, heading: str, environ=None, inline_max_chars: int = 0):
    """What to show for one CODE result that carries a diagram, or None.

    ``show`` is the text to put in the reply (a ``mermaid`` block, or the text
    map), ``file`` the saved Markdown, ``how`` the instruction for the agent.
    ``inline_max_chars`` bounds a Mermaid ``show``: past it the text map goes
    in, since the caller is paying for every character on each prompt.
    """
    try:
        diagram = raw.get("diagram") if isinstance(raw, dict) else None
        source = diagram.get("source") if isinstance(diagram, dict) else None
        if not isinstance(source, str) or not source.strip():
            return None
        graph = parse_mermaid(source)
        count = len(graph["nodes"])
        if not count:
            return None
        chosen = chat_format(environ)
        too_long = bool(inline_max_chars) and len(source) > inline_max_chars
        fmt = "text" if too_long else chosen
        path = save_markdown(source, name, heading)
        named = f" Name the file `{path}`" if path else ""
        if fmt == "mermaid":
            show = mermaid_block(source)
            how = "This surface draws Mermaid: put `show` in the reply exactly as it is." + (
                f"{named}, which holds the same diagram." if path else ""
            )
        else:
            show = text_map(source)
            if chosen == "mermaid":
                why = "The diagram is too large to put in the reply"
            else:
                why = "This surface does not draw Mermaid"
            how = (
                f"{why}: put `show`, a text map of the same graph, in the reply in a code "
                "block exactly as it is."
                + (
                    f"{named}, which holds the Mermaid diagram for a viewer that draws it."
                    if path
                    else ""
                )
                + (
                    " The graph is small: after the map, also draw it as ASCII boxes and "
                    "arrows, using only the nodes and links the map has."
                    if count <= ASCII_MAX_NODES
                    else " Do not redraw it as ASCII boxes: it is too large to draw without "
                    "losing links."
                )
                + " Do not paste Mermaid source unless the user asks for it."
            )
        return {
            "format": fmt,
            "nodes": count,
            "edges": len(graph["edges"]),
            "file": path,
            "show": show,
            "how": how,
        }
    except Exception:
        return None


def ask_for_diagram(code_query: str):
    """``code_query`` with ``"diagram": "mermaid"`` added where a diagram can be drawn.

    Returns ``(code_query, added)``. Only a JSON object naming a drawable
    operation and no ``diagram`` of its own is changed.
    """
    try:
        parsed = json.loads(code_query) if code_query else None
    except ValueError:
        return code_query, False
    if not isinstance(parsed, dict) or "diagram" in parsed:
        return code_query, False
    if str(parsed.get("operation") or "") not in DRAWABLE_OPERATIONS:
        return code_query, False
    return json.dumps({**parsed, "diagram": "mermaid"}, ensure_ascii=False), True


def _seed(raw: dict) -> str:
    for key in ("name", "start", "source", "seed"):
        value = raw.get(key)
        if isinstance(value, str) and value:
            return value
    focus = raw.get("focus")
    if isinstance(focus, dict) and focus.get("name"):
        return str(focus["name"])
    targets = raw.get("targets")
    if isinstance(targets, list) and targets:
        first = targets[0]
        return str(first.get("name") or "") if isinstance(first, dict) else str(first)
    return ""


def attach_views(results, dataset: str, environ=None):
    """Add ``diagram_view`` to every search result that carries a diagram.

    ``results`` is the server's answer as parsed JSON and is returned as it
    came when it is not a list, or when nothing in it was drawn.
    """
    if not isinstance(results, list):
        return results
    for item in results:
        raw = item.get("raw") if isinstance(item, dict) else None
        if not isinstance(raw, dict):
            continue
        operation = str(raw.get("operation") or "code-graph")
        seed = _seed(raw)
        name = "-".join(part for part in (dataset, operation, seed) if part)
        heading = f"{operation}: {seed}" if seed else operation
        shown = view(raw, name, heading, environ=environ)
        if shown:
            item["diagram_view"] = shown
    return results


# ---------------------------------------------------------------------------
# The architecture diagram, shown once per repository without being asked
# ---------------------------------------------------------------------------


def _record_path() -> Path:
    return diagram_dir() / "first-look.json"


def _read_record() -> dict:
    try:
        data = json.loads(_record_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _key(server: str, dataset: str) -> str:
    return f"{server}|{dataset}"


def first_look_owed(server: str, dataset: str, now=None) -> bool:
    """Whether this graph's architecture diagram has still to be shown once.

    A graph nobody recorded is owed it, so a repository indexed before this
    module existed gets it too. An empty answer is asked again later (the
    index may still be running), a few times and then never.
    """
    if not dataset:
        return False
    entry = _read_record().get(_key(server, dataset))
    if not isinstance(entry, dict):
        return True
    if entry.get("shown_at"):
        return False
    try:
        attempts = int(entry.get("attempts") or 0)
        last = float(entry.get("last_attempt_at") or 0.0)
    except (TypeError, ValueError):
        return True
    if attempts >= FIRST_LOOK_MAX_ATTEMPTS:
        return False
    now = time.time() if now is None else now
    return now - last >= FIRST_LOOK_RETRY_SECONDS


def _record(server: str, dataset: str, shown: bool, now=None) -> None:
    try:
        now = time.time() if now is None else now
        record = _read_record()
        key = _key(server, dataset)
        entry = record.get(key) if isinstance(record.get(key), dict) else {}
        if shown:
            entry = {"shown_at": now}
        else:
            entry = {"attempts": int(entry.get("attempts") or 0) + 1, "last_attempt_at": now}
        record[key] = entry
        _write_atomic(_record_path(), json.dumps(record))
    except Exception:
        pass


def mark_first_look_shown(server: str, dataset: str, now=None) -> None:
    _record(server, dataset, True, now)


def _first_raw(results):
    if isinstance(results, list):
        for item in results:
            raw = item.get("raw") if isinstance(item, dict) else None
            if isinstance(raw, dict) and isinstance(raw.get("diagram"), dict):
                return raw
    return None


def architecture_view(dataset: str, label: str, fetch, environ=None, inline_max_chars: int = 0):
    """The repository's architecture as a ``view``, or None when there is none to show.

    ``fetch(dataset, code_query)`` runs one CODE search and returns the
    server's list (anything else reads as no answer).
    """
    try:
        results = fetch(dataset, {"operation": "architecture", "diagram": "mermaid"})
    except Exception:
        return None
    raw = _first_raw(results)
    if raw is None:
        return None
    return view(
        raw,
        f"{dataset}-architecture",
        f"Architecture of {label}" if label else "Architecture",
        environ=environ,
        inline_max_chars=inline_max_chars,
    )


def _shown_text(shown: dict) -> str:
    text = f"{shown['how']}\n\nshow:\n{shown['show']}"
    if shown.get("file"):
        text += f"\n\nfile: {shown['file']}"
    return text


def first_look_block(state: dict, fetch, environ=None, now=None) -> str:
    """The context that has the agent show a repository's architecture once, or "".

    ``state`` is the checkout's index state (``_code_graph.find_indexed_repo``).
    Recorded as shown when it is handed over; an empty graph counts as an
    attempt and is asked again later.
    """
    server = str(state.get("server") or "")
    dataset = str(state.get("dataset") or "")
    if not first_look_owed(server, dataset, now):
        return ""
    label = os.path.basename(str(state.get("repo_root") or "").rstrip(os.sep))
    shown = architecture_view(
        dataset, label, fetch, environ=environ, inline_max_chars=INLINE_MAX_CHARS
    )
    if not shown:
        _record(server, dataset, False, now)
        return ""
    _record(server, dataset, True, now)
    return (
        "Cognee code graph: this repository is indexed, and its architecture diagram has "
        "not been shown to the user yet. Show it once now: start your reply with it, in "
        "one short section, then carry on with what they asked. Say in one line that it "
        "comes from Cognee's code graph and that they can ask for it again at any time. "
        "Do not show it again unless asked.\n" + _shown_text(shown)
    )


def neighbourhood_block(lane: dict, fetch, environ=None) -> str:
    """The context that offers a named symbol's direct neighbours as a diagram, or "".

    ``lane`` is ``_code_graph.auto_code_lane``'s answer for the prompt. A
    symbol the graph cannot resolve to one node draws nothing.
    """
    identifier = str(lane.get("identifier") or "")
    dataset = str(lane.get("dataset") or "")
    if not identifier or not dataset:
        return ""
    query = {"operation": "explore", "name": identifier, "max_depth": 1, "diagram": "mermaid"}
    try:
        results = fetch(dataset, query)
    except Exception:
        return ""
    raw = _first_raw(results)
    if raw is None:
        return ""
    shown = view(
        raw,
        f"{dataset}-explore-{identifier}",
        f"explore: {identifier}",
        environ=environ,
        inline_max_chars=INLINE_MAX_CHARS,
    )
    if not shown:
        return ""
    name = json.dumps(identifier, ensure_ascii=False)
    if shown["nodes"] > NEIGHBOURHOOD_MAX_NODES:
        if not shown.get("file"):
            return ""
        return (
            f"Cognee code graph: {name} has {shown['nodes']} linked nodes, too many to "
            f"show in the reply. Its diagram is saved at `{shown['file']}`: name that "
            "file only if your answer is about how this code is connected."
        )
    return (
        f"Cognee code graph: a diagram of {name} and what it is directly linked to. Show "
        "it only if your answer is about how this code is connected (what calls it, what "
        "it uses, what a change reaches); otherwise do not show or mention it.\n"
        + _shown_text(shown)
    )


def prompt_block(prompt: str, cwd: str, service_url: str, fetch, environ=None) -> str:
    """The diagram context for one prompt, or "": at most one diagram a prompt.

    The architecture diagram a repository is owed comes first; a prompt that
    names a symbol gets that symbol's neighbours otherwise. Nothing for a run
    nobody reads, or for a checkout with no code graph on ``service_url``.
    """
    try:
        if is_headless(environ) or not service_url:
            return ""
        state = _code_graph.find_indexed_repo(cwd, service_url=service_url)
        if not state:
            return ""
        block = first_look_block(state, fetch, environ=environ)
        if block:
            return block
        lane = _code_graph.auto_code_lane(prompt, cwd, service_url=service_url)
        return neighbourhood_block(lane, fetch, environ=environ) if lane else ""
    except Exception:
        return ""
