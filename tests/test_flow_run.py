from __future__ import annotations

import os

import pytest

os.environ.setdefault("CREWAI_DISABLE_TELEMETRY", "true")
os.environ.setdefault("OTEL_SDK_DISABLED", "true")

from agent0.compile_flow import FlowContext, render, run_flow  # noqa: E402
from agent0.config import Settings  # noqa: E402
from agent0.spec import spec_from_dict  # noqa: E402
from agent0.store import Store  # noqa: E402
from agent0.tools import Registry  # noqa: E402

BRANCH_FLOW = {
    "version": 1,
    "id": "lead-enrich",
    "kind": "flow",
    "nodes": [
        {"id": "in", "type": "input", "payload": {"intent": "sales"}},
        {"id": "pick", "type": "branch", "when": "{{in.intent}}", "cases": {"sales": "enrich"}, "default": "out"},
        {"id": "enrich", "type": "tool", "tool": "crm.upsert", "args": {"email": "{{in.email}}"}},
        {"id": "out", "type": "output"},
    ],
    "edges": [["in", "pick"], ["pick", "enrich"], ["pick", "out"], ["enrich", "out"]],
}

CODE_FLOW = {
    "version": 1,
    "id": "price-diff",
    "kind": "flow",
    "nodes": [
        {"id": "in", "type": "input", "payload": {"price": 29}},
        {"id": "cmp", "type": "code", "fn": "diff_price", "secrets": ["LAST_PRICE"]},
        {"id": "out", "type": "output", "format": "text"},
    ],
    "edges": [["in", "cmp"], ["cmp", "out"]],
}


def make_ctx(tmp_path):
    settings = Settings(model="openai/gpt-4o-mini", db_path=tmp_path / "a.db", api_key="",
                        timeout_s=30, allow_generated_tools=True, chrome_path=None)
    store = Store(tmp_path / "a.db")
    registry = Registry(store, settings)
    return store, registry


def collect():
    events = []
    return events, lambda name, payload: events.append((name, payload))


def test_branch_routes_to_the_matching_case(tmp_path):
    store, registry = make_ctx(tmp_path)
    registry.register_generated(
        "crm.upsert", "d",
        {"type": "object", "properties": {"email": {"type": "string"}}, "required": ["email"]},
        'def run(email: str) -> dict:\n    return {"id": "c_" + email.split("@")[0]}\n',
        {"email": "a@acme.io"},
    )
    spec = spec_from_dict(BRANCH_FLOW)
    events, emit = collect()
    ctx = FlowContext(registry=registry, store=store, make_llm=lambda m: None,
                      run_agent=lambda a, t: "", payload={"email": "ada@acme.io"})
    output = run_flow(spec, ctx, emit)
    nodes = next(p for n, p in events if n == "node_end" and p.get("node") == "enrich")
    assert nodes == {"node": "enrich"}
    assert "c_ada" in output
    assert ("node_end", {"node": "pick", "route": "enrich"}) in events


def test_branch_default_route_skips_the_case(tmp_path):
    store, registry = make_ctx(tmp_path)
    spec = spec_from_dict(BRANCH_FLOW)
    events, emit = collect()
    ctx = FlowContext(registry=registry, store=store, make_llm=lambda m: None,
                      run_agent=lambda a, t: "", payload={"intent": "support", "email": "x@y.io"})
    run_flow(spec, ctx, emit)
    assert ("node_end", {"node": "pick", "route": "out"}) in events
    assert not any(n == "node_end" and p.get("node") == "enrich" for n, p in events)


def test_unmatched_branch_without_default_fails_loudly(tmp_path):
    store, registry = make_ctx(tmp_path)
    spec = spec_from_dict({**BRANCH_FLOW, "nodes": [
        {"id": "in", "type": "input", "payload": {"intent": "sales"}},
        {"id": "pick", "type": "branch", "when": "{{in.intent}}", "cases": {"sales": "out"}},
        {"id": "out", "type": "output"},
    ], "edges": [["in", "pick"], ["pick", "out"]]})
    ctx = FlowContext(registry=registry, store=store, make_llm=lambda m: None,
                      run_agent=lambda a, t: "", payload={"intent": "other"})
    with pytest.raises(Exception, match="matched no case"):
        run_flow(spec, ctx, lambda *_: None)


def test_code_node_gets_state_and_secrets(tmp_path):
    store, registry = make_ctx(tmp_path)
    # A tool that reads a secret cannot be test-called at registration: the
    # secret belongs to the node, not the tool. Store it without an example.
    store.put_tool("diff_price", "d", {}, "generated",
                   'def run(state: dict) -> str:\n    return f"{LAST_PRICE}->{state[\'in\'][\'price\']}"\n', {})
    registry.reload()
    store.put_secret("LAST_PRICE", "25")
    spec = spec_from_dict(CODE_FLOW)
    ctx = FlowContext(registry=registry, store=store, make_llm=lambda m: None, run_agent=lambda a, t: "")
    assert run_flow(spec, ctx, lambda *_: None) == "25->29"


def test_missing_secret_is_an_error_not_an_empty_string(tmp_path):
    store, registry = make_ctx(tmp_path)
    store.put_tool("diff_price", "d", {}, "generated", "def run(state: dict) -> str:\n    return LAST_PRICE\n", {})
    registry.reload()
    spec = spec_from_dict(CODE_FLOW)
    ctx = FlowContext(registry=registry, store=store, make_llm=lambda m: None, run_agent=lambda a, t: "")
    with pytest.raises(Exception, match="LAST_PRICE"):
        run_flow(spec, ctx, lambda *_: None)


def test_agent_node_calls_the_referenced_agent(tmp_path):
    store, registry = make_ctx(tmp_path)
    spec = spec_from_dict({
        "version": 1, "id": "handoff", "kind": "flow",
        "nodes": [
            {"id": "in", "type": "input", "payload": {"body": "hello"}},
            {"id": "judge", "type": "agent", "agent": "support-triage", "input": "{{in.body}}"},
            {"id": "out", "type": "output", "format": "text"},
        ],
        "edges": [["in", "judge"], ["judge", "out"]],
    })
    seen = []
    ctx = FlowContext(registry=registry, store=store, make_llm=lambda m: None,
                      run_agent=lambda a, t: seen.append((a, t)) or "triaged")
    assert run_flow(spec, ctx, lambda *_: None) == "triaged"
    assert seen == [("support-triage", "hello")]


def test_render_leaves_unknown_paths_literal():
    assert render("{{a.b}}", {"a": {"b": "x"}}) == "x"
    assert render("{{a.c}}", {"a": {"b": "x"}}) == "{{a.c}}"
    assert render("{{a}}", {"a": 3}) == "3"


def test_render_refuses_a_secret_the_node_does_not_have():
    with pytest.raises(RuntimeError, match="not available"):
        render("{{secret:OTHER}}", {}, {"MINE": "x"})
