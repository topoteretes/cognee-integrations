#!/usr/bin/env python3
"""PreToolUse(Edit|Write|MultiEdit) hook: the declared rules for the file about to be edited.

Fires before an edit of a source file inside a repository indexed by path and
returns ``additionalContext``: the architecture rules that govern the file
(``enola-intent.yaml`` and ``enola/constraints/*.yaml``), each with its reason,
the places elsewhere that use the file, and the code-analysis findings about
it. A rule is cheapest to keep before the edit is made; the review after a
commit only reports the breach.

The hook never blocks or alters the edit, never raises, and prints nothing
when there is nothing to say.

The findings (``_file_findings``, ``COGNEE_FILE_FINDINGS``) are the ones
``file-context.py`` prints on a Read, and are read from the session's copy
when the file was read before: no request then, else one ``insights`` request
inside what the rules left of the budget. Those about the code the edit
replaces (``old_string`` located in the file, against the line spans the
findings cite) come first under their own heading, also when a Read showed
them; the others only when the session has not been shown them. They need no
rule files, so a repository that declares none gets them too.

The rules, one request: the server's ``plan`` analysis (``POST /api/v1/code/analyze``,
enola's ``plan -json -no-radius -paths=<file>``), bounded by
``COGNEE_EDIT_GUIDANCE_BUDGET`` seconds in all. ``plan`` and not
``constraints_explain``: for a file, ``constraints explain`` names its
components but not their rules (those need one more call per component), and
it knows nothing about a file that is not in the snapshot yet, such as one a
``Write`` is about to create. ``plan`` answers both in one call. And not the
``rules_for_file`` CODE operation: that reads the set a ``plan`` run stored,
which the next ``plan`` run replaces, so a hook that plans one file at a time
would read back only what its own call just answered.

What the answer is read from (checked with enola 0.5.4):

* the rules and their reasons: the declaration files in the working tree, as
  they are now;
* the components of the file: its path against each component's ``match``,
  so a new file is placed too. A component selected by a code property
  (``where``) is resolved over the last index;
* the users of the file: the last index. enola says when the tree changed
  since, and that note is printed with them.

No re-index runs first: it is an enola pass over the whole repository, it
cannot fit the budget, and the server holds the dataset's lock while it runs,
so this hook's own request would wait behind it.

``-no-radius`` is always sent. The radius is the list of verdicts that would
appear or vanish if the file left every component: a question about moving a
file, not about editing it, and it costs a re-evaluation of every rule.

Gates, in order (``edit_guidance_skipped`` carries the reason when nothing is
printed):

* off: ``COGNEE_EDIT_GUIDANCE`` is false;
* no file path, or a sensitive path (the capture deny list);
* not a source file of a repository indexed by path;

then, for the rules only (the findings are still looked up):

* the repository declares no rules (no ``plan`` request is made);
* seen: this session already asked about the file and was answered;
* unavailable: the server refused the analysis earlier in this session (no
  analyze route, no ``plan`` analysis, path refused, ...);
* the server is known to be down, or the circuit breaker is open (no request
  of either kind).

A timeout or a server error leaves the file unmarked: the next edit of it asks
again.

Output: ``{"hookSpecificOutput": {"hookEventName": "PreToolUse",
"additionalContext": ...}}``, the documented PreToolUse shape. No permission
decision is ever given.
"""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, os.path.dirname(__file__))
from _injection_budget import fit_sections, injection_limit
from _plugin_common import (  # noqa: E402
    DEFINITIVE_FAILURE_STATES,
    _float_env,
    _session_key_path_safe,
    elapsed_ms,
    hook_log,
    is_observer_child,
    quiet_hook_output,
    read_connection_state,
    resolve_session_key_from_payload,
)

ENV_ENABLED = "COGNEE_EDIT_GUIDANCE"
ENV_BUDGET = "COGNEE_EDIT_GUIDANCE_BUDGET"

DEFAULT_BUDGET = 2.0
FEATURE = "edit guidance"
TOOLS = ("Edit", "Write", "MultiEdit")
#: Where enola reads declared rules from, relative to the repository root.
RULES_FILE = "enola-intent.yaml"
RULES_DIRECTORY = "enola/constraints"
#: Kept free in the injection limit for the two "not shown" lines.
_NOT_SHOWN_RESERVE = 160

#: Answers that will not change within a session: asked once, then remembered.
_UNAVAILABLE_CODES = frozenset(
    {
        "unsupported",
        "unknown_analysis",
        "path_refused",
        "unauthorized",
        "dataset_not_found",
        "shallow_clone",
        "repository_unavailable",
        "no_code_repository",
        "not_indexed",
        "multi_repository_dataset",
    }
)

_STATE_DIR = Path.home() / ".cognee-plugin" / "claude-code" / "edit-guidance"


# ---------------------------------------------------------------------------
# Gates. file_path_from, sensitive and server_known_bad are copies of the
# functions of the same name in file-context.py, which is a hook script with a
# hyphenated name and cannot be imported.
# ---------------------------------------------------------------------------


def enabled() -> bool:
    return os.environ.get(ENV_ENABLED, "true").strip().lower() not in ("0", "false", "no", "off")


def file_path_from(payload: dict) -> str:
    """The absolute path the tool is about to edit, or "" when there is none."""
    tool_input = payload.get("tool_input")
    if not isinstance(tool_input, dict):
        return ""
    raw = str(tool_input.get("file_path") or "").strip()
    if not raw:
        return ""
    cwd = str(payload.get("cwd") or "")
    path = raw if os.path.isabs(raw) else os.path.join(cwd, raw) if cwd else raw
    return os.path.normpath(path)


def sensitive(path: str) -> bool:
    try:
        from _capture_policy import _sensitive_path

        return bool(_sensitive_path(path))
    except Exception:
        return False


def server_known_bad() -> str:
    """ "unreachable"/"breaker_open"/... when a call would only add latency, else ""."""
    try:
        state = str(read_connection_state().get("state") or "")
        if state in DEFINITIVE_FAILURE_STATES:
            return state
    except Exception:
        pass
    try:
        from _cognee_client import breaker_open

        is_open, _retry = breaker_open()
        if is_open:
            return "breaker_open"
    except Exception:
        pass
    return ""


def indexed_file(file_path: str) -> dict:
    """``{"dataset", "repo_root", "rel"}`` for a source file of a repository
    indexed by path, else {}."""
    from _code_graph import CODE_EXTENSIONS, find_indexed_repo

    # Rules are about code facts; CODE_EXTENSIONS holds bare extensions ("py").
    if Path(file_path).suffix.lower().lstrip(".") not in CODE_EXTENSIONS:
        return {}
    # realpath of the directory, not of the file: a Write may create the file.
    real = os.path.join(os.path.realpath(os.path.dirname(file_path)), os.path.basename(file_path))
    state = find_indexed_repo(os.path.dirname(real))
    if state.get("spec_kind") != "path" or not state.get("dataset") or not state.get("repo_root"):
        return {}
    root = str(state["repo_root"])
    rel = os.path.relpath(real, root).replace(os.sep, "/")
    if rel.startswith(".."):
        return {}
    return {
        "dataset": str(state["dataset"]),
        "repo_root": root,
        "rel": rel,
        "last_index_at": state.get("last_index_at"),
    }


def declares_rules(repo_root: str) -> bool:
    """Whether the working tree has a file enola reads declared rules from."""
    if os.path.isfile(os.path.join(repo_root, RULES_FILE)):
        return True
    directory = Path(repo_root, *RULES_DIRECTORY.split("/"))
    return directory.is_dir() and any(directory.glob("*.yaml"))


# ---------------------------------------------------------------------------
# Session state: the files already answered for, and refusals to remember
# ---------------------------------------------------------------------------


def _state_path(session_key: str) -> Path:
    return _STATE_DIR / f"{session_key}.json"


def _read_state(session_key: str) -> dict:
    from _code_analysis import read_json

    state = read_json(_state_path(session_key))
    for name in ("seen", "unavailable"):
        if not isinstance(state.get(name), dict):
            state[name] = {}
    return state


def _remember(session_key: str, name: str, key: str, value) -> None:
    from _code_analysis import write_json

    state = _read_state(session_key)
    state[name][key] = value
    write_json(_state_path(session_key), state)


# ---------------------------------------------------------------------------
# The request
# ---------------------------------------------------------------------------


def _runtime() -> dict:
    from _plugin_common import _api_key, _local_api_url

    return {"service_url": _local_api_url(), "api_key": _api_key()}


def ask_plan(target: dict, timeout: float, opener=None) -> dict:
    """The ``plan`` answer for the file: ``{"ok": True, "result"}`` or a failure
    with ``code`` (``timeout`` when the budget ran out)."""
    import _code_analysis
    from _deadlines import bounded_call

    # bounded_call bounds the whole of it: analyze may ask /openapi.json first.
    try:
        return bounded_call(
            lambda: _code_analysis.analyze(
                _runtime(),
                FEATURE,
                "plan",
                {"paths": [target["rel"]], "no_radius": True},
                target["dataset"],
                timeout=timeout,
                opener=opener,
            ),
            timeout,
        )
    except TimeoutError:
        return {"ok": False, "code": "timeout", "message": "no answer inside the budget"}


# ---------------------------------------------------------------------------
# Rendering
# ---------------------------------------------------------------------------


def plan_target(output, rel: str) -> dict:
    """The entry of ``rel`` in a ``plan`` output, or {}."""
    targets = output.get("targets") if isinstance(output, dict) else None
    for target in targets if isinstance(targets, list) else []:
        if isinstance(target, dict) and target.get("target") == rel:
            return target
    return {}


def governing_rules(target: dict) -> list:
    """``{"rule", "statement", "because", "mode", "components"}`` per rule, in
    enola's order; a rule reached through several components is listed once."""
    rules: dict = {}
    for binding in target.get("components") or []:
        if not isinstance(binding, dict):
            continue
        component = str(binding.get("component") or "")
        for rule in binding.get("rules") or []:
            if not isinstance(rule, dict) or not rule.get("rule"):
                continue
            entry = rules.setdefault(
                str(rule["rule"]),
                {
                    "rule": str(rule["rule"]),
                    "statement": " ".join(str(rule.get("statement") or "").split()),
                    "because": " ".join(str(rule.get("because") or "").split()),
                    "mode": str(rule.get("mode") or ""),
                    "components": [],
                },
            )
            if component and component not in entry["components"]:
                entry["components"].append(component)
    return list(rules.values())


def rule_line(rule: dict) -> str:
    head = rule["rule"] + (" (%s)" % rule["mode"] if rule["mode"] else "")
    text = rule["statement"] or "applies to " + ", ".join(rule["components"])
    reason = " Why: " + rule["because"] if rule["because"] else ""
    return "  - %s: %s.%s" % (head, text.rstrip("."), reason)


def users_block(target: dict, snapshot) -> str:
    """What uses the file, from the last index, with enola's note on its age; "" for none."""
    radius = target.get("blast_radius")
    if not isinstance(radius, dict):
        return ""
    try:
        fan_in = int(radius.get("fan_in") or 0)
    except (TypeError, ValueError):
        return ""
    if fan_in <= 0:
        return ""
    names = [str(name) for name in radius.get("in") or [] if name]
    line = "Used from %d place(s) outside this file" % fan_in
    if names:
        line += ": " + ", ".join(names)
        if fan_in > len(names):
            line += " (+%d more)" % (fan_in - len(names))
    stale = str(snapshot.get("staleness") or "") if isinstance(snapshot, dict) else ""
    note = "(From the code graph's last index%s.)" % (
        "; changed since: " + " ".join(stale.split()) if stale else ""
    )
    return line + "\n" + note


def build_context(
    rel: str, output, findings=None, session_key: str = "", file_path: str = ""
) -> tuple:
    """``(context, stats)`` for a ``plan`` output (None when the rules were not
    asked for) and the findings view of ``_file_findings.for_edit``; "" when
    no rule governs the file and no finding is to be shown."""
    target = plan_target(output, rel)
    rules = governing_rules(target)
    stats = {"rules": len(rules), "shown": 0, "users": 0}
    found = findings["sections"] if findings else []
    if not rules and not found:
        return "", stats
    components = list(dict.fromkeys(c for rule in rules for c in rule["components"]))
    users = users_block(target, output.get("snapshot")) if rules else ""
    title = "Declared architecture rules that govern %s%s. Keep this edit inside them:" % (
        rel,
        " (component %s)" % ", ".join(components) if components else "",
    )
    lines = [rule_line(rule) for rule in rules]
    subject = " and ".join(name for name, on in (("rules", rules), ("findings", found)) if on)
    reserve = _NOT_SHOWN_RESERVE
    if found:
        import _file_findings

        reserve += _file_findings.NOT_SHOWN_RESERVE
    fitted, budget = fit_sections(
        [
            {
                "entries": ["## Cognee: %s for %s" % (subject, os.path.basename(rel))],
                "required": True,
            },
            # Above the findings: 4, with the findings about a broken rule.
            {"title": title, "entries": lines, "priority": 4, "separator": "\n"},
            *found,
            {"entries": [users], "priority": 1, "counted": False},
        ],
        injection_limit() - reserve,
        measure=lambda text: len(json.dumps(_output(text))) + 1,
    )
    stats["shown"] = len(set(lines) & set(budget["entries"]))
    if not budget["entries_kept"]:
        return "", stats
    if len(lines) > stats["shown"]:
        fitted += "\n… %d more rule(s) not shown (injection limit)" % (len(lines) - stats["shown"])
    if users and users in fitted:
        stats["users"] = int(target["blast_radius"]["fan_in"])
    elif users:
        fitted += "\n… what uses this file is not shown (injection limit)"
    if found:
        fitted, shown = _file_findings.close(
            findings, fitted, budget, session_key, file_path, "edit"
        )
        stats.update(shown, findings_edited=findings["edited"])
    return fitted, stats


def _output(context: str) -> dict:
    return {
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "additionalContext": context,
        }
    }


# ---------------------------------------------------------------------------
# The hook
# ---------------------------------------------------------------------------


def _rules(session_key: str, file_path: str, target: dict, deadline: float, opener) -> tuple:
    """``(plan output, "", {})`` for the file, or ``(None, reason, detail)``
    when the rules are not asked for or were not answered."""
    if not declares_rules(target["repo_root"]):
        return None, "no_rules", {}
    state = _read_state(session_key)
    if file_path in state["seen"]:
        return None, "seen", {}
    if target["dataset"] in state["unavailable"]:
        return None, "unavailable", {"code": state["unavailable"][target["dataset"]]}
    bad = server_known_bad()
    if bad:
        return None, bad, {}
    started = time.monotonic()
    answer = ask_plan(target, deadline - started, opener)
    if not answer["ok"]:
        code = str(answer.get("code") or "")
        if code in _UNAVAILABLE_CODES:
            _remember(session_key, "unavailable", target["dataset"], code)
        elif code == "invalid_argument":
            # The server will not take this path: the same answer every time.
            _remember(session_key, "seen", file_path, time.time())
        return None, "request_failed", {"code": code, "elapsed_ms": elapsed_ms(started)}
    result = answer["result"]
    output = result.get("output")
    if result.get("exit_code") != 0 or not isinstance(output, dict):
        return None, "no_report", {"exit_code": result.get("exit_code")}
    _remember(session_key, "seen", file_path, time.time())
    if not governing_rules(plan_target(output, target["rel"])):
        reason = "no_rule_governs" if output.get("constraints_declared") else "no_rules"
        return None, reason, {"elapsed_ms": elapsed_ms(started)}
    return output, "", {}


def _findings(payload: dict, session_key: str, file_path: str, target: dict, deadline, opener):
    """The findings view for this edit (``_file_findings.for_edit``), or None."""
    import _file_findings

    if not _file_findings.explainers():
        return None
    if server_known_bad():
        return None
    found = _file_findings.load(session_key, file_path, target, deadline, opener)
    if found is None:
        return None
    tool_input = payload.get("tool_input") if isinstance(payload.get("tool_input"), dict) else {}
    ranges = _file_findings.edit_ranges(str(payload.get("tool_name") or ""), tool_input, file_path)
    stale = _file_findings.edited_since_index(file_path, target.get("last_index_at"))
    return _file_findings.for_edit(
        found, ranges, session_key, file_path, _file_findings.STALE_NOTE if stale else ""
    )


def run(payload: dict, opener=None) -> str:
    """The context to inject before this edit, or "" (every gate logs its reason)."""
    started = time.monotonic()

    def skipped(reason: str, **detail) -> str:
        hook_log("edit_guidance_skipped", {"reason": reason, **detail})
        return ""

    if not enabled():
        return skipped("disabled")
    file_path = file_path_from(payload)
    if not file_path:
        return skipped("no_file_path")
    if sensitive(file_path):
        return skipped("sensitive_path")
    session_key, _source = resolve_session_key_from_payload(payload)
    if not session_key or not _session_key_path_safe(session_key):
        return skipped("no_session_key")
    target = indexed_file(file_path)
    if not target:
        return skipped("not_indexed")

    deadline = started + _float_env(ENV_BUDGET, DEFAULT_BUDGET)
    output, reason, detail = _rules(session_key, file_path, target, deadline, opener)
    findings = None
    try:
        findings = _findings(payload, session_key, file_path, target, deadline, opener)
    except Exception as exc:
        hook_log("edit_guidance_error", {"stage": "findings", "error": str(exc)[:200]})
    context, stats = build_context(target["rel"], output or {}, findings, session_key, file_path)
    if not context:
        return skipped(reason or "empty", **detail)
    hook_log(
        "edit_guidance_injected",
        {**stats, "chars": len(context), "elapsed_ms": elapsed_ms(started)},
    )
    return context


def main() -> None:
    if is_observer_child():
        return
    payload_raw = sys.stdin.read()
    if not payload_raw.strip():
        return
    try:
        payload = json.loads(payload_raw)
    except json.JSONDecodeError:
        hook_log("invalid_payload_json")
        return
    if not isinstance(payload, dict) or str(payload.get("tool_name") or "") not in TOOLS:
        return
    context = ""
    try:
        # Everything but the final JSON line goes to the plugin log: a stray
        # print or warning on stdout would corrupt the hook output.
        with quiet_hook_output("edit-guidance"):
            context = run(payload)
    except Exception as exc:
        hook_log("edit_guidance_error", {"error": str(exc)[:200]})
    if context:
        print(json.dumps(_output(context)))


if __name__ == "__main__":
    main()
