"""Graphs drawn in plain ASCII for a terminal (SDK-1885).

``_ascii_diagram.layout`` draws any boxes and directed links; ``read`` parses
a drawing back. These tests pin:

  * any graph, of any shape, is drawn so that it reads back as exactly its
    boxes and links (random graphs, and each shape a layout gets wrong first:
    cycles, links both ways, long links, fan-out, separate parts);
  * the same graph is drawn the same way whatever order its links came in;
  * a code-graph diagram becomes boxes: one per node when small, one per
    directory when large and named by path, none otherwise;
  * a drawing is ASCII only, fits its width, and is "" rather than wrong.
"""

from __future__ import annotations

import random
from pathlib import Path

import pytest

FIXTURE = Path(__file__).resolve().parents[2] / "fixtures" / "code_graph"


@pytest.fixture
def ascii(suite, isolated_modules):
    if suite.name != "claude-code":
        pytest.skip("only the Claude Code plugin draws code-graph diagrams")
    return isolated_modules(suite, "_ascii_diagram")


@pytest.fixture
def parse(suite, isolated_modules):
    if suite.name != "claude-code":
        pytest.skip("only the Claude Code plugin draws code-graph diagrams")
    return isolated_modules(suite, "_code_diagram").parse_mermaid


def _boxes(count: int) -> dict:
    return {f"b{i}": [f"box{i}"] for i in range(count)}


def _named(boxes: dict, links) -> set:
    return {(boxes[a][0], boxes[b][0]) for a, b in links if a != b}


def _drawn(ascii, boxes: dict, links, max_width: int = 10**6) -> str:
    lines = ascii.layout(boxes, links, max_width=max_width)
    assert lines, "the layout gave up"
    text = "\n".join(lines)
    found = ascii.read(text)
    assert found is not None, text
    assert found["links"] == _named(boxes, links), text
    assert sorted(found["boxes"]) == sorted(lines_[0] for lines_ in boxes.values()), text
    return text


# -- Any graph -------------------------------------------------------------------------


@pytest.mark.parametrize("seed", range(0, 400, 1))
def test_a_random_graph_reads_back_as_its_boxes_and_links(ascii, seed):
    rnd = random.Random(seed)
    count = rnd.randint(2, 16)
    boxes = {
        f"b{i}": [f"box{i}" + "y" * rnd.randint(0, 20)]
        + ["x" * rnd.randint(0, 30) for _ in range(rnd.randint(0, 2))]
        for i in range(count)
    }
    links = {
        (f"b{rnd.randrange(count)}", f"b{rnd.randrange(count)}")
        for _ in range(rnd.randint(1, count * 2))
    }
    _drawn(ascii, boxes, links)


@pytest.mark.parametrize(
    ("count", "links"),
    [
        pytest.param(4, [("b0", "b1"), ("b1", "b2"), ("b2", "b3")], id="chain"),
        pytest.param(4, [("b0", "b1"), ("b0", "b2"), ("b1", "b3"), ("b2", "b3")], id="diamond"),
        pytest.param(3, [("b0", "b1"), ("b1", "b2"), ("b2", "b0")], id="cycle"),
        pytest.param(2, [("b0", "b1"), ("b1", "b0")], id="both-ways"),
        pytest.param(4, [("b0", "b1"), ("b1", "b2"), ("b2", "b3"), ("b0", "b3")], id="long-link"),
        pytest.param(9, [("b0", f"b{i}") for i in range(1, 9)], id="fan-out"),
        pytest.param(9, [(f"b{i}", "b0") for i in range(1, 9)], id="fan-in"),
        pytest.param(6, [("b0", "b1"), ("b2", "b3"), ("b4", "b5")], id="separate-parts"),
    ],
)
def test_each_shape_reads_back(ascii, count, links):
    _drawn(ascii, _boxes(count), links)


def test_a_cycle_keeps_every_arrow_as_it_points(ascii):
    text = _drawn(ascii, _boxes(3), [("b0", "b1"), ("b1", "b2"), ("b2", "b0")])
    # One link is drawn upward to break the cycle: its arrowhead points up.
    assert "^" in text and "v" in text


def test_a_link_both_ways_is_one_line_with_two_arrowheads(ascii):
    text = _drawn(ascii, _boxes(2), [("b0", "b1"), ("b1", "b0")])
    assert text.count("^") == 1 and text.count("v") == 1


def test_a_link_from_a_box_to_itself_is_not_drawn(ascii):
    lines = ascii.layout(_boxes(2), [("b0", "b0"), ("b0", "b1")])
    assert ascii.read("\n".join(lines))["links"] == {("box0", "box1")}


def test_the_same_graph_is_drawn_the_same_way_in_any_order(ascii):
    links = [("b0", "b1"), ("b0", "b2"), ("b2", "b3"), ("b1", "b3"), ("b3", "b4")]
    first = ascii.layout(_boxes(5), links)
    assert ascii.layout(_boxes(5), list(reversed(links))) == first
    assert ascii.layout(_boxes(5), set(links)) == first


def test_separate_parts_are_packed_within_the_width(ascii):
    links = [(f"b{2 * i}", f"b{2 * i + 1}") for i in range(6)]
    text = _drawn(ascii, _boxes(12), links, max_width=40)
    assert max(len(line) for line in text.splitlines()) <= 40


def test_a_part_wider_than_the_width_is_not_drawn(ascii):
    assert ascii.layout(_boxes(9), [("b0", f"b{i}") for i in range(1, 9)], max_width=30) == []


def test_text_in_a_box_cannot_be_read_as_part_of_the_drawing(ascii):
    boxes = {"a": ["a|b+c", "café → x"], "b": ["d"]}
    text = "\n".join(ascii.layout(boxes, [("a", "b")]))
    assert text.isascii()
    assert ascii.read(text)["links"] == {("a!b&c", "d")}


def test_a_broken_line_reads_as_nothing(ascii):
    text = "\n".join(ascii.layout(_boxes(2), [("b0", "b1")]))
    lines = text.splitlines()
    row = next(i for i, line in enumerate(lines) if line.strip() == "|")
    lines[row] = lines[row].replace("|", " ")
    assert ascii.read("\n".join(lines)) is None


# -- Code-graph diagrams --------------------------------------------------------------


SMALL = """---
title: "architecture"
---
flowchart LR
    n0[["api"]]
    n1[["services"]]
    n2>"POST /orders"]
    n0 -- "imports x3" --> n1
    n2 -- "handled_by" --> n0
    class n0 highlight
"""


def _repo(paths: dict, links: list, routes: dict = None) -> str:
    aliases = {path: f"n{i}" for i, path in enumerate(paths)}
    lines = ["flowchart LR"] + [f'    {aliases[p]}[["{p}"]]' for p in paths]
    for i, (route, path) in enumerate((routes or {}).items()):
        alias = f"n{len(paths) + i}"
        lines += [f'    {alias}>"{route}"]', f'    {alias} -- "handled_by" --> {aliases[path]}']
    lines += [f'    {aliases[a]} -- "imports x2" --> {aliases[b]}' for a, b in links]
    return "\n".join(lines) + "\n"


SERVICE = _repo(
    [
        "src/api/orders",
        "src/api/users",
        "src/services/orders",
        "src/services/users",
        "src/services/billing",
        "src/storage/db",
        "src/storage/cache",
        "src/workers/email",
        "src/workers/reports",
        "src/cli/main",
        "src/cli/admin",
        "tests/api",
        "tests/services",
    ],
    [
        ("src/api/orders", "src/services/orders"),
        ("src/api/users", "src/services/users"),
        ("src/services/orders", "src/services/billing"),
        ("src/services/orders", "src/storage/db"),
        ("src/services/users", "src/storage/cache"),
        ("src/workers/email", "src/services/users"),
        ("src/cli/admin", "src/storage/db"),
        ("tests/api", "src/api/orders"),
    ],
    {"POST /orders": "src/api/orders", "GET /users": "src/api/users"},
)


def test_a_small_graph_is_drawn_one_box_per_node(ascii, parse):
    text = ascii.drawing(parse(SMALL), "architecture")
    assert text.splitlines()[0] == "architecture (3 node(s))"
    found = ascii.read(text)
    assert found["links"] == {("* api", "services"), ("POST /orders", "* api")}
    assert "[route]" in text and "* marks what the search was about." in text


def test_a_large_graph_named_by_path_is_drawn_by_directory(ascii, parse):
    text = ascii.drawing(parse(SERVICE), "architecture: shop")
    assert text.isascii()
    assert text.splitlines()[0] == "architecture: shop (15 node(s) in 7 directories)"
    found = ascii.read(text)
    assert set(found["boxes"]) == {
        "src/api/",
        "src/services/",
        "src/storage/",
        "src/workers/",
        "src/cli/",
        "tests/api/",
    }
    assert found["links"] == {
        ("src/api/", "src/services/"),
        ("src/services/", "src/storage/"),
        ("src/workers/", "src/services/"),
        ("src/cli/", "src/storage/"),
        ("tests/api/", "src/api/"),
    }
    # A route goes inside the box of the directory that handles it; a directory
    # with no link and nothing attached is named under the drawing.
    assert "|routes: GET /users" in text and "|  POST /orders" in text
    assert "No links to other directories: tests/services/." in text


def test_a_large_graph_not_named_by_path_has_no_drawing(ascii):
    nodes = {
        f"n{i}": {"label": f"sym_{i}", "kind": "symbol", "highlight": False} for i in range(20)
    }
    edges = [{"source": "n0", "target": f"n{i}", "label": "calls"} for i in range(1, 20)]
    assert ascii.drawing({"title": "", "nodes": nodes, "edges": edges}) == ""


def test_a_graph_with_no_link_has_no_drawing(ascii, parse):
    assert ascii.drawing(parse('flowchart LR\n    n0[["a"]]\n    n1[["b"]]\n')) == ""


def test_a_graph_too_wide_for_a_terminal_has_no_drawing(ascii, parse):
    # This repository's own graph: its many links across directories (most of
    # them imports the server resolved to the wrong file) do not fit 100 columns.
    graph = parse((FIXTURE / "architecture-cognee-integrations.mmd").read_text(encoding="utf-8"))
    assert len(graph["nodes"]) == 80
    assert ascii.drawing(graph, graph["title"]) == ""
