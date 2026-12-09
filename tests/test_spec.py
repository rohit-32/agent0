from __future__ import annotations

import pytest
from pydantic import ValidationError

from agent0.spec import spec_from_dict

CHAT = {
    "version": 1,
    "id": "support-triage",
    "kind": "chat",
    "description": "Triage tickets",
    "model": {"provider": "openai", "name": "gpt-4o-mini", "temperature": 0.2},
    "prompt": "You triage tickets.",
    "tools": ["http.get", "crm.upsert", "mcp:github"],
    "limits": {"max_iterations": 12, "timeout_s": 120},
}

FLOW = {
    "version": 1,
    "id": "lead-enrich",
    "kind": "flow",
    "nodes": [
        {"id": "in", "type": "input"},
        {"id": "look", "type": "http", "url": "https://api.example.com/x"},
        {"id": "judge", "type": "agent", "agent": "support-triage", "input": "{{look.body}}"},
        {"id": "pick", "type": "branch", "when": "{{judge.intent}}", "cases": {"sales": "enrich"}, "default": "out"},
        {"id": "enrich", "type": "tool", "tool": "crm.upsert"},
        {"id": "out", "type": "output"},
    ],
    "edges": [["in", "look"], ["look", "judge"], ["judge", "pick"], ["pick", "enrich"], ["pick", "out"]],
}


def test_chat_spec_roundtrips():
    spec = spec_from_dict(CHAT)
    assert spec.model.model_string == "openai/gpt-4o-mini"
    assert spec.limits.max_iterations == 12
    assert spec.tools[-1] == "mcp:github"


def test_unknown_field_is_rejected():
    with pytest.raises(ValidationError):
        spec_from_dict({**CHAT, "temperature": 1})


def test_chat_requires_prompt():
    with pytest.raises(ValidationError):
        spec_from_dict({**CHAT, "prompt": "  "})


def test_chat_rejects_nodes():
    with pytest.raises(ValidationError):
        spec_from_dict({**CHAT, "nodes": [{"id": "in", "type": "input"}]})


def test_flow_orders_nodes_topologically():
    spec = spec_from_dict(FLOW)
    order = [n.id for n in spec.topological()]
    assert order.index("in") < order.index("look") < order.index("judge") < order.index("pick")
    assert order.index("pick") < order.index("enrich")
    assert order.index("pick") < order.index("out")


def test_flow_entry_nodes():
    spec = spec_from_dict(FLOW)
    assert [n.id for n in spec.entry_nodes()] == ["in"]


def test_flow_rejects_unknown_edge():
    bad = {**FLOW, "edges": FLOW["edges"] + [["in", "ghost"]]}
    with pytest.raises(ValidationError):
        spec_from_dict(bad)


def test_flow_rejects_duplicate_ids():
    bad = {**FLOW, "nodes": FLOW["nodes"] + [{"id": "in", "type": "input"}]}
    with pytest.raises(ValidationError):
        spec_from_dict(bad)


def test_flow_needs_input_and_output():
    with pytest.raises(ValidationError):
        spec_from_dict({**FLOW, "nodes": [n for n in FLOW["nodes"] if n["type"] != "output"]})


def test_node_id_must_be_python_identifier():
    bad = {**FLOW, "nodes": [{"id": "look-up", "type": "input"}, *FLOW["nodes"][1:]]}
    with pytest.raises(ValidationError):
        spec_from_dict(bad)


def test_cycle_is_detected_not_flattened():
    nodes = [
        {"id": "in", "type": "input"},
        {"id": "a", "type": "code", "fn": "step_a"},
        {"id": "b", "type": "code", "fn": "step_b"},
        {"id": "out", "type": "output"},
    ]
    edges = [["in", "a"], ["a", "b"], ["b", "a"], ["b", "out"]]
    spec = spec_from_dict({"version": 1, "id": "loops", "kind": "flow", "nodes": nodes, "edges": edges})
    with pytest.raises(ValueError, match="cycle"):
        spec.topological()


def test_secret_names_must_be_upper_snake():
    bad = {**FLOW, "nodes": [FLOW["nodes"][0], {**FLOW["nodes"][1], "secrets": ["bad-name"]}, *FLOW["nodes"][2:]]}
    with pytest.raises(ValidationError):
        spec_from_dict(bad)


def test_version_is_pinned():
    with pytest.raises(ValidationError):
        spec_from_dict({**CHAT, "version": 2})


def test_cron_trigger_requires_five_fields():
    bad = {**FLOW, "trigger": {"type": "cron", "cron": "0 8 * *"}}
    with pytest.raises(ValidationError):
        spec_from_dict(bad)
