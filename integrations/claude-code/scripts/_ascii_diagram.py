#!/usr/bin/env python3
"""Graphs drawn in plain ASCII, for a surface that cannot draw Mermaid (SDK-1885).

A terminal prints a Mermaid block as source. This module draws the same graph
as boxes and arrows a terminal can show. It has two layers:

* ``layout`` and ``read`` know nothing about code: ``layout`` draws any set of
  boxes (lines of text) and directed links between them, ``read`` parses such
  a drawing back into its boxes and links. A layered (Sugiyama-style) layout:
  cycles are broken, boxes are placed in layers with every link pointing down
  (an arrow turned back says where a cycle was), ordered to cross few links,
  and each link turns on a row of its own, so no two lines ever share a cell
  except where one crosses another straight through. Unconnected parts are
  packed side by side within ``MAX_WIDTH`` columns.
* ``drawing`` turns a parsed code-graph diagram into boxes: one per node for a
  graph of up to ``NODE_LEVEL_MAX`` nodes; past that, when the nodes are named
  by path, one per directory (``group_by_directory``). Any other large graph
  has no drawing.

``drawing`` reads every drawing back and returns "" when it does not read as
the boxes and links it was drawn from, so a layout bug costs the drawing (the
caller falls back to its text map), never a wrong picture.

Only ASCII: the hook prints its JSON with ``ensure_ascii``, where each
box-drawing character would take six characters of the prompt's budget.
Stdlib only; no function raises.
"""

from __future__ import annotations

import re

#: A graph this small is drawn one box per node.
NODE_LEVEL_MAX = 12
#: The most boxes one drawing holds; past it there is no drawing.
MAX_BOXES = 24
#: Columns a drawing may take.
MAX_WIDTH = 100
#: Characters inside a box, at most; a longer line is cut.
BOX_MAX_INNER = 26
#: Lines of attached names (routes, stores) inside a directory's box.
BOX_MAX_ITEM_LINES = 3
#: Deepest directory level nodes are grouped at.
MAX_GROUP_DEPTH = 4

#: Kinds that go inside the box of the directory linked to them, not in a box of their own.
ATTACHED_KINDS = frozenset({"route", "storage", "service", "dependency", "insight", "intent"})
_PLURAL = {
    "route": "routes",
    "storage": "storage",
    "service": "services",
    "dependency": "deps",
    "insight": "insights",
    "intent": "intents",
}

_BORDER = "-+v^"


def _ascii(text: str, indent: bool = False) -> str:
    """``text`` safe to put in a box: ASCII only, no character a drawing is made of.

    Trimmed both ends, or only at the end with ``indent`` (a box line's indent is kept).
    """
    text = re.sub(r"[\x00-\x1f\x7f]+", " ", str(text or ""))
    text = "".join(ch if ord(ch) < 128 else "?" for ch in text)
    text = text.replace("|", "!").replace("+", "&")
    return text.rstrip() if indent else text.strip()


def _cut(text: str, width: int) -> str:
    return text if len(text) <= width else text[: max(1, width - 2)] + ".."


# ---------------------------------------------------------------------------
# Layout: any boxes, any directed links
# ---------------------------------------------------------------------------


class _Unplaceable(Exception):
    """The layout cannot place its ports; the caller widens the boxes or gives up."""


def _components(ids: list, pairs: list) -> list:
    """Connected sets of ``ids``, largest first, each in ``ids`` order."""
    neighbours: dict = {i: set() for i in ids}
    for a, b in pairs:
        neighbours[a].add(b)
        neighbours[b].add(a)
    index = {i: n for n, i in enumerate(ids)}
    seen: set = set()
    found = []
    for start in ids:
        if start in seen:
            continue
        stack, members = [start], []
        seen.add(start)
        while stack:
            current = stack.pop()
            members.append(current)
            for nxt in neighbours[current]:
                if nxt not in seen:
                    seen.add(nxt)
                    stack.append(nxt)
        found.append(sorted(members, key=index.get))
    found.sort(key=lambda members: (-len(members), index[members[0]]))
    return found


def _orient(ids: list, arrows: dict) -> list:
    """Each link as ``(upper, lower, head_down, head_up)``, with no cycle left.

    ``arrows`` is ``{(a, b): (a_to_b, b_to_a)}``. A depth-first search from the
    boxes nothing points at numbers every box after all it reaches; a link
    then points from the higher number down to the lower, so it keeps its
    direction unless it closes a cycle.
    """
    out: dict = {i: [] for i in ids}
    for (a, b), (ab, ba) in arrows.items():
        if ab:
            out[a].append(b)
        elif ba:
            out[b].append(a)
    indegree = {i: 0 for i in ids}
    for targets in out.values():
        for t in targets:
            indegree[t] += 1
    index = {i: n for n, i in enumerate(ids)}
    rank: dict = {}
    seen: set = set()
    for root in sorted(ids, key=lambda i: (indegree[i] > 0, index[i])):
        if root in seen:
            continue
        seen.add(root)
        stack = [(root, iter(out[root]))]
        while stack:
            current, it = stack[-1]
            nxt = next(it, None)
            if nxt is None:
                rank[current] = len(rank)
                stack.pop()
            elif nxt not in seen:
                seen.add(nxt)
                stack.append((nxt, iter(out[nxt])))
    oriented = []
    for (a, b), (ab, ba) in arrows.items():
        if rank[a] > rank[b]:
            oriented.append((a, b, ab, ba))
        else:
            oriented.append((b, a, ba, ab))
    return oriented


def _layers(ids: list, oriented: list) -> dict:
    """Longest-path layering: each box one layer below the lowest box linked above it."""
    preds: dict = {i: [] for i in ids}
    succs: dict = {i: [] for i in ids}
    for upper, lower, _, _ in oriented:
        preds[lower].append(upper)
        succs[upper].append(lower)
    remaining = {i: len(preds[i]) for i in ids}
    queue = [i for i in ids if not remaining[i]]
    layer = {i: 0 for i in ids}
    done = 0
    while queue:
        node = queue.pop()
        done += 1
        for nxt in succs[node]:
            layer[nxt] = max(layer[nxt], layer[node] + 1)
            remaining[nxt] -= 1
            if not remaining[nxt]:
                queue.append(nxt)
    if done != len(ids):
        raise _Unplaceable("cycle left after orientation")
    return layer


def _ports(x0: int, width: int, wanted: list, avoid: list) -> list:
    """A column on a box's border for each port, in order, each nearest its wanted column.

    ``wanted[i]`` is where port ``i`` would point straight at the box at its
    other end; ``avoid[i]`` the columns it may not take. Ports keep their order
    left to right, so links leaving one box do not cross each other there, and
    stay a column apart.
    """
    count = len(wanted)
    # Off the columns beside the corners while the box has room for that.
    columns = list(range(x0 + 2, x0 + width - 2))
    if len(columns) < count:
        columns = list(range(x0 + 1, x0 + width - 1))

    def room_after(column, first):
        # Whether ports ``first`` onward still fit right of ``column``, two apart.
        last = column
        for j in range(first, count):
            nxt = next((c for c in columns if c >= last + 2 and c not in avoid[j]), None)
            if nxt is None:
                return False
            last = nxt
        return True

    chosen: list = []
    for i in range(count):
        floor = chosen[-1] + 2 if chosen else -1
        usable = [c for c in columns if c >= floor and c not in avoid[i] and room_after(c, i + 1)]
        if not usable:
            raise _Unplaceable("box too narrow for its ports")
        chosen.append(min(usable, key=lambda c: (abs(c - wanted[i]), c)))
    return chosen


def _near(columns) -> set:
    """``columns`` and the columns either side of each."""
    return {c + d for c in columns for d in (-1, 0, 1)}


class _Layered:
    """One connected set of boxes, laid out in layers; ``lines()`` draws it.

    The phases run in order, each a method: split long links into one-layer
    steps (``_split``), order each layer (``_order``), give every box a column
    (``_place``), give every link its ports (``_ports``) and its row in the gap
    (``_tracks``), then paint (``lines``). Any phase may raise ``_Unplaceable``.
    """

    def __init__(self, texts: dict, ids: list, arrows: dict, widen: int = 0):
        self.texts = texts
        self.real = set(ids)
        self.widen = widen
        oriented = _orient(ids, arrows)
        self.level_of = _layers(ids, oriented)
        self.width = {n: max(len(line) for line in texts[n]) + 2 for n in ids}
        self.segments: list = []  # (upper, lower, head_down, head_up)
        self._split(oriented)
        self._order()
        self._place()
        self._ports()
        self._tracks()

    # -- structure ---------------------------------------------------------------------

    def _split(self, oriented: list) -> None:
        """A link across several layers becomes steps through a line of width 1 per layer."""
        for number, (upper, lower, down, up) in enumerate(oriented):
            chain = [upper]
            for level in range(self.level_of[upper] + 1, self.level_of[lower]):
                dummy = ("dummy", number, level)
                self.level_of[dummy] = level
                self.width[dummy] = 1
                chain.append(dummy)
            chain.append(lower)
            last = len(chain) - 2
            for i in range(len(chain) - 1):
                self.segments.append((chain[i], chain[i + 1], down and i == last, up and i == 0))
        self.depth = max(self.level_of.values()) + 1
        self.rows: list = [[] for _ in range(self.depth)]
        for node in self.level_of:
            self.rows[self.level_of[node]].append(node)
        self.ups: dict = {n: [] for n in self.level_of}
        self.downs: dict = {n: [] for n in self.level_of}
        for upper, lower, _, _ in self.segments:
            self.downs[upper].append(lower)
            self.ups[lower].append(upper)
        # Room for the ports: two columns each, plus one, inside the corners' columns.
        for node in self.real:
            ports = max(len(self.ups[node]), len(self.downs[node]))
            self.width[node] = max(self.width[node], 2 * ports + 5 + self.widen)

    def _order(self) -> None:
        """Order within layers: barycentre sweeps, down then up."""
        position = {n: i for row in self.rows for i, n in enumerate(row)}
        for sweep in range(8):
            downward = sweep % 2 == 0
            ref = self.ups if downward else self.downs
            levels = range(1, self.depth) if downward else range(self.depth - 2, -1, -1)
            for level in levels:
                row = self.rows[level]

                def centre(n, ref=ref):
                    linked = [position[m] for m in ref[n]]
                    return sum(linked) / len(linked) if linked else position[n]

                row.sort(key=lambda n: (centre(n), position[n]))
                for i, n in enumerate(row):
                    position[n] = i

    # -- columns -----------------------------------------------------------------------

    def _gap(self, a, b) -> int:
        # A long link's line keeps more room on a retry, away from the next one.
        if a not in self.real or b not in self.real:
            return 2 + self.widen // 4
        return 3

    def _middle(self, nodes) -> int:
        centres = [self.x[m] + self.width[m] // 2 for m in nodes]
        return round(sum(centres) / len(centres))

    def _place(self) -> None:
        """Each box under the middle of what it hangs from, then each box above
        moved right toward the middle of what hangs from it, where there is room."""
        self.x: dict = {}
        for level, row in enumerate(self.rows):
            end, previous = None, None
            for n in row:
                want = 0
                if level and self.ups[n]:
                    want = self._middle(self.ups[n]) - self.width[n] // 2
                if end is not None:
                    want = max(want, end + self._gap(previous, n))
                self.x[n] = max(0, want)
                end, previous = self.x[n] + self.width[n], n
        for level in range(self.depth - 2, -1, -1):
            row = self.rows[level]
            for i in range(len(row) - 1, -1, -1):
                n = row[i]
                if not self.downs[n]:
                    continue
                want = self._middle(self.downs[n]) - self.width[n] // 2
                if i + 1 < len(row):
                    after = row[i + 1]
                    want = min(want, self.x[after] - self._gap(n, after) - self.width[n])
                self.x[n] = max(self.x[n], want)
        self._separate_passing_lines()

    def _separate_passing_lines(self) -> None:
        """A long link's line passing a layer is a fixed column: one passing below
        another link's line, closer than two columns, moves right with what follows it."""
        upper_of = {s[1]: s[0] for s in self.segments}
        for level in range(self.depth - 1):
            above = {n: self.x[n] for n in self.rows[level] if n not in self.real}
            row = self.rows[level + 1]
            for i, n in enumerate(row):
                if n in self.real:
                    continue
                clash = [
                    c for m, c in above.items() if m != upper_of.get(n) and abs(c - self.x[n]) < 2
                ]
                if clash:
                    shift = max(clash) + 2 - self.x[n]
                    for m in row[i:]:
                        self.x[m] += shift

    # -- links -------------------------------------------------------------------------

    def _gap_segments(self, level: int) -> list:
        return [s for s in self.segments if self.level_of[s[0]] == level]

    def _ports(self) -> None:
        """Ports, gap by gap: the upper layer's first, then the lower layer's.

        A line passing a layer is its own port on both sides. In a gap, two
        links' columns are two apart at least: a corner then has no other
        link's line beside it, so which way it turns can be read (``read``).
        """
        self.out_col: dict = {}
        self.in_col: dict = {}
        x, width, real = self.x, self.width, self.real
        for level in range(self.depth - 1):
            here = self._gap_segments(level)
            passing_below = {x[n] for n in self.rows[level + 1] if n not in real}
            for n in self.rows[level]:
                mine = sorted(
                    (s for s in here if s[0] == n), key=lambda s: x[s[1]] + width[s[1]] // 2
                )
                if n not in real:
                    self.out_col.update((s, x[n]) for s in mine)
                    continue
                avoid = [
                    _near(passing_below - ({x[s[1]]} if s[1] not in real else set())) for s in mine
                ]
                wanted = [x[s[1]] + width[s[1]] // 2 for s in mine]
                self.out_col.update(zip(mine, _ports(x[n], width[n], wanted, avoid)))
            taken = {self.out_col[s] for s in here}
            for n in self.rows[level + 1]:
                mine = sorted((s for s in here if s[1] == n), key=lambda s: self.out_col[s])
                if n not in real:
                    self.in_col.update((s, x[n]) for s in mine)
                    continue
                avoid = [_near(taken - {self.out_col[s]}) for s in mine]
                wanted = [self.out_col[s] for s in mine]
                self.in_col.update(zip(mine, _ports(x[n], width[n], wanted, avoid)))
            self._check_spacing(here)

    def _check_spacing(self, here: list) -> None:
        used = sorted(
            [(self.out_col[s], s) for s in here]
            + [(self.in_col[s], s) for s in here if self.in_col[s] != self.out_col[s]]
        )
        for (a, first), (b, second) in zip(used, used[1:]):
            if b - a < 2 and first != second:
                raise _Unplaceable("two links too close in a gap")

    def _tracks(self) -> None:
        """Rows: a layer as tall as its tallest box; a gap one row per turning link, plus two.

        Rightward links from the right first, then leftward from the left: a
        link's horizontal then crosses as few of the others' verticals as it can.
        """
        self.height = {n: len(self.texts[n]) + 2 for n in self.real}
        self.layer_height = [
            max([self.height[n] for n in row if n in self.real] or [1]) for row in self.rows
        ]
        self.track: dict = {}
        self.top = [0]
        for level in range(self.depth - 1):
            turning = [s for s in self._gap_segments(level) if self.out_col[s] != self.in_col[s]]
            rightward = sorted(
                (s for s in turning if self.in_col[s] > self.out_col[s]),
                key=lambda s: -self.out_col[s],
            )
            leftward = sorted(
                (s for s in turning if self.in_col[s] < self.out_col[s]),
                key=lambda s: self.out_col[s],
            )
            for i, s in enumerate(rightward + leftward):
                self.track[s] = i + 1
            self.top.append(self.top[-1] + self.layer_height[level] + len(turning) + 2)

    # -- painting ----------------------------------------------------------------------

    def lines(self) -> list:
        total_width = max(self.x[n] + self.width[n] for n in self.level_of)
        grid = [[" "] * total_width for _ in range(self.top[-1] + self.layer_height[-1])]
        self._paint_boxes(grid)
        self._paint_links(grid)
        return ["".join(row).rstrip() for row in grid]

    def _paint_boxes(self, grid: list) -> None:
        for n in self.real:
            r0, c0 = self.top[self.level_of[n]], self.x[n]
            r1, c1 = r0 + self.height[n] - 1, c0 + self.width[n] - 1
            for r, c in ((r0, c0), (r0, c1), (r1, c0), (r1, c1)):
                grid[r][c] = "+"
            for c in range(c0 + 1, c1):
                grid[r0][c] = grid[r1][c] = "-"
            for r in range(r0 + 1, r1):
                grid[r][c0] = grid[r][c1] = "|"
                for i, ch in enumerate(self.texts[n][r - r0 - 1]):
                    grid[r][c0 + 1 + i] = ch
        for n, level in self.level_of.items():
            if n not in self.real:
                for r in range(self.top[level], self.top[level] + self.layer_height[level]):
                    grid[r][self.x[n]] = "|"

    def _paint_links(self, grid: list) -> None:
        """Horizontals first, then verticals over them, then corners.

        A crossing reads as the vertical line, straight through the horizontal one.
        """
        spans = []
        for s in self.segments:
            upper, lower, down, up = s
            level = self.level_of[upper]
            start, end = self.top[level] + self.layer_height[level], self.top[level + 1]
            oc, ic = self.out_col[s], self.in_col[s]
            if upper in self.real:
                bottom = self.top[level] + self.height[upper] - 1
                grid[bottom][oc] = "^" if up else "+"
                for r in range(bottom + 1, start):
                    grid[r][oc] = "|"
            if lower in self.real:
                grid[end][ic] = "v" if down else "+"
            turn = start + self.track[s] if oc != ic else None
            spans.append((start, end, oc, ic, turn))
            if turn is not None:
                step = 1 if ic > oc else -1
                for c in range(oc + step, ic, step):
                    grid[turn][c] = "-"
        for start, end, oc, ic, turn in spans:
            for r in range(start, end if turn is None else turn):
                grid[r][oc] = "|"
            if turn is not None:
                for r in range(turn + 1, end):
                    grid[r][ic] = "|"
        for start, end, oc, ic, turn in spans:
            if turn is not None:
                grid[turn][oc] = grid[turn][ic] = "+"


def _layout(texts: dict, ids: list, arrows: dict, widen: int = 0) -> list:
    """One connected set of boxes drawn as lines of text."""
    return _Layered(texts, ids, arrows, widen).lines()


def _pack(blocks: list, max_width: int) -> list:
    """Blocks of lines placed side by side, top-aligned, in rows no wider than ``max_width``."""
    out: list = []
    sep = 4
    row: list = []
    used = 0

    def flush():
        height = max(len(lines) for lines, _ in row)
        for r in range(height):
            cells = [(lines[r] if r < len(lines) else "").ljust(width) for lines, width in row]
            out.append((" " * sep).join(cells).rstrip())
        out.append("")

    for lines in blocks:
        width = max((len(line) for line in lines), default=0)
        if row and used + sep + width > max_width:
            flush()
            row, used = [], 0
        row.append((lines, width))
        used = width if len(row) == 1 else used + sep + width
    if row:
        flush()
    while out and not out[-1]:
        out.pop()
    return out


def layout(boxes: dict, links, max_width: int = MAX_WIDTH) -> list:
    """``boxes`` (``{id: [lines]}``, the first line its name) and ``links`` as lines of text.

    ``links`` are ``(from_id, to_id)`` pairs; a link both ways is one line with
    two arrowheads, and a link from a box to itself is not drawn. Each line of
    a box is cut to ``BOX_MAX_INNER``. [] when a part is wider than
    ``max_width`` or its ports cannot be placed.
    """
    texts = {}
    for key, lines in boxes.items():
        lines = [
            _cut(_ascii(line, indent=True), BOX_MAX_INNER)
            for line in lines
            if str(line or "").strip()
        ]
        texts[key] = lines or ["?"]
    ids = list(texts)
    index = {i: n for n, i in enumerate(ids)}
    arrows: dict = {}
    # Sorted, so the same graph is drawn the same way whatever order its links came in.
    known = [(a, b) for a, b in links if a in texts and b in texts and a != b]
    for a, b in sorted(known, key=lambda pair: (index[pair[0]], index[pair[1]])):
        key = (a, b) if index[a] < index[b] else (b, a)
        ab, ba = arrows.get(key, (False, False))
        arrows[key] = (ab or (a, b) == key, ba or (a, b) != key)
    blocks = []
    for members in _components(ids, list(arrows)):
        inside = set(members)
        mine = {pair: heads for pair, heads in arrows.items() if pair[0] in inside}
        lines = None
        for widen in (0, 4, 8, 16, 32):
            try:
                lines = _layout(texts, members, mine, widen)
                break
            except _Unplaceable:
                continue
        if lines is None or max(len(line) for line in lines) > max_width:
            return []
        blocks.append(lines)
    return _pack(blocks, max_width)


def read(text: str):
    """``{"boxes": [names], "links": {(from, to)}}`` read off a drawing, or None.

    A box is a ``+--+`` rectangle and its name the first line inside it. A link
    leaves a box's bottom edge at ``+`` or ``^``, runs along ``|`` and ``-``
    (straight through a line it crosses), turns at ``+`` and ends on the top
    edge of a box below at ``v`` or ``+``; ``v`` and ``^`` are its arrowheads.
    None when a line breaks off, ends nowhere, or has no arrowhead.
    """
    lines = str(text or "").splitlines()
    width = max((len(line) for line in lines), default=0) + 1
    grid = [line.ljust(width) for line in lines]

    def at(r, c):
        if 0 <= r < len(grid) and 0 <= c < width:
            return grid[r][c]
        return " "

    boxes = []
    for r, row in enumerate(grid):
        for c, ch in enumerate(row):
            if ch != "+" or at(r, c + 1) not in _BORDER or at(r + 1, c) != "|":
                continue
            if at(r, c - 1) in _BORDER and at(r, c - 1) != " ":
                continue  # on a border or a line, not a box's corner
            right, j = None, c + 1
            while at(r, j) in _BORDER:
                if at(r, j) == "+" and at(r + 1, j) == "|":
                    right = j
                    break
                j += 1
            if right is None:
                continue
            i = r + 1
            while at(i, c) == "|" and at(i, right) == "|":
                i += 1
            if at(i, c) != "+" or at(i, right) != "+":
                continue
            name = grid[r + 1][c + 1 : right].strip()
            boxes.append({"top": r, "bottom": i, "left": c, "right": right, "name": name})

    tops = {(box["top"], c): box for box in boxes for c in range(box["left"] + 1, box["right"])}
    links = set()
    for box in boxes:
        for c in range(box["left"] + 1, box["right"]):
            mark = at(box["bottom"], c)
            if mark not in "+^":
                continue
            r, col, dr, dc = box["bottom"] + 1, c, 1, 0
            end = None
            for _ in range(len(grid) * width):
                if dr and (r, col) in tops:
                    if at(r, col) not in "v+":
                        return None
                    end = (tops[(r, col)], at(r, col) == "v")
                    break
                ch = at(r, col)
                if ch == "+" and dr:
                    left, right = at(r, col - 1) in "-+", at(r, col + 1) in "-+"
                    if left == right:
                        return None
                    dr, dc = 0, (-1 if left else 1)
                elif ch == "+":
                    dr, dc = 1, 0
                elif ch != "|" and not (ch == "-" and dc):
                    return None
                r, col = r + dr, col + dc
            if end is None:
                return None
            lower, head_down = end
            head_up = mark == "^"
            if not (head_down or head_up):
                return None
            if head_down:
                links.add((box["name"], lower["name"]))
            if head_up:
                links.add((lower["name"], box["name"]))
    return {"boxes": [box["name"] for box in boxes], "links": links}


# ---------------------------------------------------------------------------
# Code-graph diagrams as boxes
# ---------------------------------------------------------------------------


def _path(label: str) -> list:
    return [part for part in str(label or "").split("/") if part]


def _unique_names(names: dict) -> dict:
    """``names`` cut to fit a box and made distinct: a repeated name gets `` (2)``."""
    seen: dict = {}
    out = {}
    for key, name in names.items():
        name = _cut(_ascii(name) or "?", BOX_MAX_INNER - 4)
        seen[name] = seen.get(name, 0) + 1
        out[key] = name if seen[name] == 1 else f"{name} ({seen[name]})"
    return out


def node_boxes(graph: dict) -> tuple:
    """``(boxes, links)``: one box per node (name, then kind), one link per linked pair."""
    nodes = graph["nodes"]
    names = _unique_names({a: n["label"] for a, n in nodes.items()})
    boxes = {}
    for alias, node in nodes.items():
        head = ("* " if node.get("highlight") else "") + names[alias]
        boxes[alias] = [head, f"[{node['kind']}]" if node["kind"] else ""]
    links = {(e["source"], e["target"]) for e in graph["edges"]}
    return boxes, links


def group_depth(labels: list) -> int:
    """The shallowest directory level at which no one group holds over half the paths."""
    paths = [p for p in (_path(label) for label in labels) if p]
    for depth in range(1, MAX_GROUP_DEPTH + 1):
        counts: dict = {}
        for parts in paths:
            key = "/".join(parts[:depth])
            counts[key] = counts.get(key, 0) + 1
        if len(counts) >= 2 and max(counts.values()) * 2 <= len(paths):
            return depth
    return MAX_GROUP_DEPTH


def _items_lines(items: dict) -> list:
    """Attached names by kind, one per line (``routes: /a``, ``  /b``).

    Past ``BOX_MAX_ITEM_LINES`` the last line says how many more there are.
    """
    lines = []
    for kind in sorted(items):
        names = sorted(_ascii(name) for name in items[kind])
        lines.append(f"{_PLURAL.get(kind, kind)}: {names[0]}")
        lines.extend(f"  {name}" for name in names[1:])
    if len(lines) > BOX_MAX_ITEM_LINES:
        # One name per line, so the lines left out are the names left out.
        rest = len(lines) - (BOX_MAX_ITEM_LINES - 1)
        lines = lines[: BOX_MAX_ITEM_LINES - 1] + [f"({rest} more)"]
    return lines


def group_by_directory(graph: dict):
    """``(boxes, links, unlinked)``: one box per directory, or None when nodes are not paths.

    The depth is the shallowest at which no directory holds over half the
    nodes. A box names its directory, how many nodes it holds and the routes,
    stores and services linked to it (``ATTACHED_KINDS``); links inside a
    directory are not drawn. ``unlinked`` names the directories with no link
    and nothing attached, which get no box.
    """
    nodes = graph["nodes"]
    grouped = [a for a, n in nodes.items() if n["kind"] not in ATTACHED_KINDS]
    if not grouped or sum(1 for a in grouped if "/" in str(nodes[a]["label"])) * 2 < len(grouped):
        return None
    depth = group_depth([nodes[a]["label"] for a in grouped])
    group = {}
    for alias in grouped:
        parts = _path(nodes[alias]["label"])
        group[alias] = "/".join(parts[:depth]) if parts else str(nodes[alias]["label"])
    keys = sorted(set(group.values()))
    links: set = set()
    items: dict = {key: {} for key in keys}
    for edge in graph["edges"]:
        source, target = edge["source"], edge["target"]
        if source in group and target in group:
            if group[source] != group[target]:
                links.add((group[source], group[target]))
        elif source in group or target in group:
            owner, other = (source, target) if source in group else (target, source)
            items[group[owner]].setdefault(nodes[other]["kind"], set()).add(nodes[other]["label"])
    linked = {key for pair in links for key in pair}
    names = _unique_names({key: key for key in keys})
    boxes = {}
    unlinked = []
    for key in keys:
        members = [a for a in grouped if group[a] == key]
        if key not in linked and not items[key]:
            unlinked.append(names[key] + "/")
            continue
        head = ("* " if any(nodes[a].get("highlight") for a in members) else "") + names[key] + "/"
        size = f"{len(members)} nodes" if len(members) > 1 else ""
        boxes[key] = [head, size, *_items_lines(items[key])]
    return boxes, links, unlinked


def _names(items: list, limit: int = 12) -> str:
    shown = ", ".join(items[:limit])
    return shown + (f" (+{len(items) - limit} more)" if len(items) > limit else "")


def drawing(graph: dict, title: str = "", note: str = "", max_width: int = MAX_WIDTH) -> str:
    """``graph`` (``parse_mermaid``'s) as a checked ASCII drawing with a short key, or "".

    "" when the graph has no link to draw, is too large and not named by path,
    needs more than ``MAX_BOXES`` boxes or ``max_width`` columns, or when its
    drawing does not read back as the boxes and links it was drawn from.
    """
    try:
        nodes = graph.get("nodes") or {}
        unlinked: list = []
        grouped = len(nodes) > NODE_LEVEL_MAX
        if grouped:
            found = group_by_directory(graph)
            if found is None:
                return ""
            boxes, links, unlinked = found
        else:
            boxes, links = node_boxes(graph)
        links = {(a, b) for a, b in links if a in boxes and b in boxes and a != b}
        if not links or len(boxes) > MAX_BOXES:
            return ""
        lines = layout(boxes, links, max_width)
        if not lines:
            return ""
        body = "\n".join(lines)
        name = {key: _cut(_ascii(lines_[0]), BOX_MAX_INNER) for key, lines_ in boxes.items()}
        found = read(body)
        expected = {(name[a], name[b]) for a, b in links}
        if found is None or found["links"] != expected:
            return ""
        if sorted(found["boxes"]) != sorted(name.values()):
            return ""
        size = f"{len(nodes)} node(s)"
        if grouped:
            size += f" in {len(boxes) + len(unlinked)} directories"
        if note:
            size += f"; {note}"
        key = []
        if grouped:
            key.append("A box is a directory; only links between directories are drawn.")
        if unlinked:
            key.append(f"No links to other directories: {_names(unlinked)}.")
        if any(lines_[0].startswith("* ") for lines_ in boxes.values()):
            key.append("* marks what the search was about.")
        head = _ascii(title) or "code graph"
        return "\n".join([f"{head} ({size})", "", body, *([""] + key if key else [])])
    except Exception:
        return ""
