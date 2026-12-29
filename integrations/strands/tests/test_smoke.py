def test_imports():
    from cognee_integration_strands import (
        cognee_tools,
        recall,
        remember,
        render_results,
        run_cognee_task,
    )

    assert remember is not None
    assert recall is not None
    assert render_results is not None
    assert cognee_tools is not None
    assert run_cognee_task is not None


def test_cognee_tools_returns_remember_and_recall():
    from cognee_integration_strands import cognee_tools

    tools = cognee_tools()
    assert len(tools) == 2

    sessioned = cognee_tools("test-session")
    assert len(sessioned) == 2


def test_render_results_handles_each_source():
    from types import SimpleNamespace

    from cognee_integration_strands import render_results

    results = [
        SimpleNamespace(source="graph", text="graph hit"),
        SimpleNamespace(source="session", answer="ans", question="q"),
        SimpleNamespace(source="session_context", content="ctx"),
        SimpleNamespace(source="trace", memory_context="trace blob"),
    ]
    assert render_results(results) == ["graph hit", "ans", "ctx", "trace blob"]
    assert render_results(None) == []
    assert render_results([]) == []


def test_render_results_reads_every_source_cognee_returns():
    """Built from cognee's own response types, so a renamed field or a new source fails here."""
    from typing import get_args

    from cognee.modules.recall.types import RecallResponse as types
    from cognee_integration_strands.tools import _TEXT_FIELDS, render_results

    union = get_args(types.RecallResponse)[0]
    models = {get_args(m.model_fields["source"].annotation)[0]: m for m in get_args(union)}
    assert set(models) == set(_TEXT_FIELDS)
    for source, fields in _TEXT_FIELDS.items():
        assert set(fields) <= set(models[source].model_fields), source
        item = models[source].model_construct(source=source, **{fields[0]: "the text"})
        assert render_results([item]) == ["the text"], source
