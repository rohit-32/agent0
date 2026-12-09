from __future__ import annotations

import pytest

from agent0.config import Settings
from agent0.store import Store
from agent0.tools import Registry, ToolError, exec_function, load_python_tool

OK_SOURCE = 'def run(email: str) -> dict:\n    return {"id": "c_" + email.split("@")[0]}\n'


def make_registry(tmp_path, allow=True):
    settings = Settings(model="openai/gpt-4o-mini", db_path=tmp_path / "a.db", api_key="",
                        timeout_s=30, allow_generated_tools=allow, chrome_path=None)
    return Registry(Store(tmp_path / "a.db"), settings)


def test_builtins_are_registered(tmp_path):
    reg = make_registry(tmp_path)
    assert {"http.get", "code.run"} <= set(reg.names())


def test_generated_tool_runs_through_crewai_schema(tmp_path):
    reg = make_registry(tmp_path)
    tool = reg.register_generated(
        "crm.upsert", "Upsert contact",
        {"type": "object", "properties": {"email": {"type": "string"}}, "required": ["email"]},
        OK_SOURCE, {"email": "a@acme.io"},
    )
    assert tool.name == "crm.upsert"
    assert "email" in tool.args_schema.model_json_schema()["properties"]
    assert tool.run(email="b@x.io") == '{"id": "c_b"}'


def test_syntax_error_is_reported_with_line(tmp_path):
    with pytest.raises(ToolError, match="syntax error on line 1"):
        load_python_tool("bad", "d", {}, "def run(:\n    pass", None)


def test_missing_entry_point_is_rejected():
    with pytest.raises(ToolError, match="must define `def run"):
        load_python_tool("bad", "d", {}, "x = 1", None)


def test_example_failure_happens_at_registration():
    with pytest.raises(ZeroDivisionError):
        load_python_tool("bad", "d", {}, "def run(x):\n    return 1 / 0", {"x": 1})


def test_stored_tool_survives_reload(tmp_path):
    reg = make_registry(tmp_path)
    reg.register_generated("crm.upsert", "d", {}, OK_SOURCE, {"email": "a@b.io"})
    reg.reload()
    assert reg.has("crm.upsert")


def test_broken_stored_tool_does_not_break_the_registry(tmp_path):
    reg = make_registry(tmp_path)
    reg.store.put_tool("broken", "d", {}, "generated", "def run(", "{}")
    reg.reload()
    assert reg.has("broken")
    with pytest.raises(ToolError, match="failed to load"):
        reg.get("broken").run(x=1)


def test_generated_tools_can_be_disabled(tmp_path):
    reg = make_registry(tmp_path, allow=False)
    with pytest.raises(ToolError, match="disabled"):
        reg.register_generated("x", "d", {}, OK_SOURCE, {"email": "a@b.io"})


def test_mcp_reference_becomes_a_server_config(tmp_path):
    reg = make_registry(tmp_path)
    reg.register_mcp("github", {"transport": "http", "url": "https://mcp.example.com/mcp"})
    tools, mcps = reg.resolve(["http.get", "mcp:github"])
    assert [t.name for t in tools] == ["http.get"]
    assert type(mcps[0]).__name__ == "MCPServerHTTP"


def test_unknown_mcp_alias_is_an_error(tmp_path):
    reg = make_registry(tmp_path)
    with pytest.raises(ToolError, match="unknown MCP alias"):
        reg.resolve(["mcp:nope"])


def test_unknown_tool_is_an_error(tmp_path):
    with pytest.raises(ToolError, match="unknown tool"):
        make_registry(tmp_path).get("nope")


def test_exec_function_passes_arguments():
    assert exec_function("def run(a, b):\n    return a + b", "run", 2, 3) == 5
