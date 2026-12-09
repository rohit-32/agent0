from __future__ import annotations

import json

import pytest

from agent0.builder import BuilderService, CreateToolTool, RunDraftTool, WriteSpecTool, _Ctx
from agent0.config import Settings
from agent0.runtime import RunManager
from agent0.store import Store
from agent0.tools import Registry

FLOW = {
    "version": 1, "id": "price-diff", "kind": "flow",
    "nodes": [
        {"id": "in", "type": "input", "payload": {"price": 29}},
        {"id": "cmp", "type": "code", "fn": "diff_price"},
        {"id": "out", "type": "output", "format": "text"},
    ],
    "edges": [["in", "cmp"], ["cmp", "out"]],
}

CHAT = {"version": 1, "id": "greeter", "kind": "chat", "prompt": "Say hello.", "tools": []}


def make(tmp_path):
    settings = Settings(model="openai/gpt-4o-mini", db_path=tmp_path / "a.db", api_key="",
                        timeout_s=30, allow_generated_tools=True, chrome_path=None)
    store = Store(tmp_path / "a.db")
    registry = Registry(store, settings)
    service = BuilderService(store, registry, settings, RunManager(store, settings))
    return service, store, registry


@pytest.fixture()
def env(tmp_path):
    return make(tmp_path)


@pytest.fixture()
def service(env):
    return env[0]


@pytest.fixture()
def store(env):
    return env[1]


@pytest.fixture()
def registry(env):
    return env[2]


def tools_for(service, session_id):
    ctx = _Ctx(service, service.draft(session_id))
    return {"write": WriteSpecTool(ctx), "create": CreateToolTool(ctx), "test": RunDraftTool(ctx)}


def test_write_spec_reports_validation_errors(service):
    write = tools_for(service, "s1")["write"]
    out = write._run(spec={**CHAT, "prompt": ""})
    assert out.startswith("invalid:")
    assert service.status("s1")["valid"] is False


def test_write_spec_flags_missing_tools(service):
    write = tools_for(service, "s1")["write"]
    out = write._run(spec={**CHAT, "tools": ["crm.upsert"]})
    assert "do not exist yet" in out
    assert service.status("s1")["missing_tools"] == ["crm.upsert"]
    assert service.status("s1")["can_save"] is False


def test_create_tool_failure_does_not_register(service, registry):
    create = tools_for(service, "s1")["create"]
    out = create._run(name="bad", description="d", params={}, source="def run():\n    return 1 / 0", example={})
    assert out.startswith("failed:")
    assert not registry.has("bad")


def test_create_tool_success_is_registered(service, registry):
    create = tools_for(service, "s1")["create"]
    out = create._run(name="crm.upsert", description="d",
                      params={"type": "object", "properties": {"email": {"type": "string"}}, "required": ["email"]},
                      source='def run(email: str) -> str:\n    return "c_" + email\n', example={"email": "a@b.io"})
    assert out == "registered crm.upsert"
    assert registry.has("crm.upsert")


def test_flow_draft_cannot_save_until_tested(service, store, registry):
    t = tools_for(service, "s1")
    store.put_tool("diff_price", "d", {}, "generated",
                   'def run(state: dict) -> str:\n    return f"{state[\'in\'][\'price\']}"\n', {})
    registry.reload()
    assert t["write"]._run(spec=FLOW) == "valid"
    assert service.status("s1")["can_save"] is False

    out = t["test"]._run(input={})
    assert "29" in out
    assert service.status("s1")["can_save"] is True


def test_failing_test_run_blocks_save(service, store, registry):
    t = tools_for(service, "s1")
    store.put_tool("diff_price", "d", {}, "generated", "def run(state):\n    return 1 / 0\n", {})
    registry.reload()
    t["write"]._run(spec=FLOW)
    out = t["test"]._run(input={})
    assert out.startswith("failed at")
    assert service.status("s1")["can_save"] is False
    with pytest.raises(ValueError, match="not saveable"):
        service.save("s1")


def test_chat_draft_saves_without_a_test_run(service, store):
    t = tools_for(service, "s1")
    assert t["write"]._run(spec=CHAT) == "valid"
    assert service.status("s1")["can_save"] is True
    assert service.save("s1") == "greeter"
    assert json.loads(store.get_agent("greeter")["spec"])["prompt"] == "Say hello."
    assert service.status("s1")["spec"] is None  # draft cleared after save
