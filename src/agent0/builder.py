"""The builder: a chat agent whose tools write a draft spec and generated tools.

Nothing is saved until the draft validates, its tools resolve and one test run
succeeds. The draft lives in memory per session; ``save`` is the only path to
the store.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

from crewai import Agent
from crewai.tools import BaseTool
from pydantic import BaseModel, Field

from agent0 import llm as llm_mod
from agent0.compile_flow import FlowContext, run_flow
from agent0.config import Settings
from agent0.runtime import RunManager
from agent0.spec import AgentSpec, spec_from_dict
from agent0.store import Store
from agent0.tools import Registry

BUILDER_ID = "builder"

BUILDER_PROMPT = """You build agent0 specs.

A spec is YAML or JSON with `version: 1`, `id`, and `kind`.
- kind: chat -> fields: description, model {provider,name,temperature}, prompt, tools [names], limits {max_iterations, timeout_s}.
- kind: flow -> fields: nodes [{id, type, ...}] and edges [[from, to]]. Node types: input, model, tool, agent, http, code, branch, output. Node ids must match ^[a-z][a-z0-9_]*$.
- A flow needs at least one input node and one output node.
- Tools are referenced by name. If the tool does not exist, create it with create_tool first: it needs name, description, a JSON Schema for its arguments, and Python source defining `def run(**kwargs)`.

Work in this order: understand the request, write the draft spec, create any missing tools, run test_run, then report what you built. Never claim a tool or a run succeeded unless the tool result says so. If something fails, read the error and fix the draft."""


@dataclass
class Draft:
    spec: dict[str, Any] | None = None
    tested: bool = False
    last_error: str = ""
    log: list[str] = field(default_factory=list)


class _Ctx:
    def __init__(self, services: "BuilderService", draft: Draft) -> None:
        self.services = services
        self.draft = draft


class ReadSpecTool(BaseTool):
    name: str = "read_spec"
    description: str = "Return the current draft spec."
    _ctx: Any = None

    def __init__(self, ctx: _Ctx) -> None:
        super().__init__()
        self._ctx = ctx

    def _run(self) -> str:
        if self._ctx.draft.spec is None:
            return "no draft yet"
        return json.dumps(self._ctx.draft.spec, indent=2)


class WriteSpecInput(BaseModel):
    spec: dict[str, Any] = Field(..., description="The complete draft spec as a JSON object.")


class WriteSpecTool(BaseTool):
    name: str = "write_spec"
    description: str = "Replace the draft spec. Returns validation errors, or 'valid'."
    args_schema: type[BaseModel] = WriteSpecInput
    _ctx: Any = None

    def __init__(self, ctx: _Ctx) -> None:
        super().__init__()
        self._ctx = ctx

    def _run(self, spec: dict[str, Any]) -> str:
        try:
            parsed = spec_from_dict(spec)
        except Exception as exc:
            self._ctx.draft.last_error = str(exc)
            return f"invalid: {exc}"
        missing = [t for t in parsed.tools if not t.startswith("mcp:")
                   and not self._ctx.services.registry.has(t)]
        self._ctx.draft.spec = parsed.model_dump(mode="json")
        self._ctx.draft.tested = False
        if missing:
            return f"valid spec, but these tools do not exist yet: {missing}"
        return "valid"


class ListToolsTool(BaseTool):
    name: str = "list_tools"
    description: str = "List every available tool name with its kind and description."
    _ctx: Any = None

    def __init__(self, ctx: _Ctx) -> None:
        super().__init__()
        self._ctx = ctx

    def _run(self) -> str:
        return json.dumps(
            [{"name": c["name"], "kind": c["kind"], "description": c["description"]}
             for c in self._ctx.services.registry.catalog()],
            indent=2,
        )


class CreateToolInput(BaseModel):
    name: str = Field(..., description="Tool name, lowercase with dots or underscores.")
    description: str = Field(..., description="What the tool does, for the model.")
    params: dict[str, Any] = Field(..., description="JSON Schema object for the arguments.")
    source: str = Field(..., description="Python source defining `def run(**kwargs)`.")
    example: dict[str, Any] = Field(default_factory=dict, description="Arguments for the registration test call.")


class CreateToolTool(BaseTool):
    name: str = "create_tool"
    description: str = "Register a generated tool. It is test-called immediately; a failure means it is not registered."
    args_schema: type[BaseModel] = CreateToolInput
    _ctx: Any = None

    def __init__(self, ctx: _Ctx) -> None:
        super().__init__()
        self._ctx = ctx

    def _run(self, name: str, description: str, params: dict[str, Any], source: str,
             example: dict[str, Any] | None = None) -> str:
        try:
            self._ctx.services.registry.register_generated(name, description, params, source, example or {})
        except Exception as exc:
            return f"failed: {type(exc).__name__}: {exc}"
        self._ctx.draft.tested = False
        return f"registered {name}"


class TestRunInput(BaseModel):
    input: dict[str, Any] = Field(default_factory=dict, description="Sample input for a flow.")


class RunDraftTool(BaseTool):
    name: str = "test_run"
    description: str = "Run the draft once. Flow drafts take a sample input; chat drafts take a message."
    args_schema: type[BaseModel] = TestRunInput
    _ctx: Any = None

    def __init__(self, ctx: _Ctx) -> None:
        super().__init__()
        self._ctx = ctx

    def _run(self, input: dict[str, Any] | None = None) -> str:
        draft = self._ctx.draft
        if draft.spec is None:
            return "no draft to run"
        spec = spec_from_dict(draft.spec)
        if spec.kind != "flow":
            return "chat drafts have no test run; save the spec and chat with it"
        frames: list[tuple[str, dict[str, Any]]] = []
        ctx = self._ctx.services.flow_context(spec, input or {}, lambda n, p: frames.append((n, p)))
        try:
            output = run_flow(spec, ctx, lambda n, p: frames.append((n, p)))
        except Exception as exc:
            draft.tested = False
            draft.last_error = f"{type(exc).__name__}: {exc}"
            return f"failed at {[p.get('node') for n, p in frames if n == 'node_start']}: {draft.last_error}"
        draft.tested = True
        draft.last_error = ""
        return json.dumps({"output": output, "nodes": [p.get("node") for n, p in frames if n == "node_end"]})


class BuilderService:
    def __init__(self, store: Store, registry: Registry, settings: Settings, runs: RunManager) -> None:
        self.store = store
        self.registry = registry
        self.settings = settings
        self.runs = runs
        self._drafts: dict[str, Draft] = {}
        self._agents: dict[str, Agent] = {}
        self.spec = spec_from_dict({
            "version": 1, "id": BUILDER_ID, "kind": "chat",
            "description": "Writes agent0 specs", "prompt": BUILDER_PROMPT,
            "tools": [], "limits": {"max_iterations": 20, "timeout_s": 300},
        })

    def draft(self, session_id: str) -> Draft:
        return self._drafts.setdefault(session_id, Draft())

    def flow_context(self, spec: AgentSpec, payload: dict[str, Any], emit: Any) -> FlowContext:
        return FlowContext(registry=self.registry, store=self.store,
                           make_llm=lambda model: llm_mod.resolve(model, self.settings),
                           run_agent=self.run_agent_sync, payload=payload)

    def run_agent_sync(self, agent_id: str, text: str) -> str:
        row = self.store.get_agent(agent_id)
        if row is None:
            raise RuntimeError(f"agent {agent_id!r} does not exist")
        spec = spec_from_dict(json.loads(row["spec"]))
        agent = self._plain_agent(spec)
        result = agent.kickoff(text)
        return getattr(result, "raw", None) or str(result)

    def _plain_agent(self, spec: AgentSpec) -> Agent:
        tools, mcps = self.registry.resolve(spec.tools)
        kwargs: dict[str, Any] = {
            "role": spec.id, "goal": spec.description or "Fulfil the request.",
            "backstory": spec.prompt, "llm": llm_mod.resolve(spec.model, self.settings),
            "tools": tools, "max_iter": spec.limits.max_iterations, "verbose": False,
        }
        if mcps:
            kwargs["mcps"] = mcps
        return Agent(**kwargs)

    def agent(self, session_id: str) -> Agent:
        agent = self._agents.get(session_id)
        if agent is None:
            ctx = _Ctx(self, self.draft(session_id))
            agent = Agent(
                role=BUILDER_ID,
                goal="Turn a description into a validated agent0 spec.",
                backstory=BUILDER_PROMPT,
                llm=llm_mod.resolve(None, self.settings, default=True),
                tools=[ReadSpecTool(ctx), WriteSpecTool(ctx), ListToolsTool(ctx),
                       CreateToolTool(ctx), RunDraftTool(ctx)],
                conversational=True, max_iter=20, verbose=False,
            )
            self._agents[session_id] = agent
        return agent

    def status(self, session_id: str) -> dict[str, Any]:
        draft = self.draft(session_id)
        valid = False
        error = draft.last_error
        missing: list[str] = []
        if draft.spec is not None:
            try:
                parsed = spec_from_dict(draft.spec)
                valid = True
                missing = [t for t in parsed.tools if not t.startswith("mcp:")
                           and not self.registry.has(t)]
            except Exception as exc:
                error = str(exc)
        return {
            "spec": draft.spec, "valid": valid, "missing_tools": missing,
            "tested": draft.tested, "error": error,
            "can_save": valid and not missing and (draft.tested or _is_chat(draft.spec)),
        }

    def save(self, session_id: str) -> str:
        status = self.status(session_id)
        if not status["can_save"]:
            raise ValueError(f"draft is not saveable: {status['error'] or status['missing_tools'] or 'run a test first'}")
        spec = spec_from_dict(self.draft(session_id).spec)
        self.store.put_agent(spec.id, spec.model_dump(mode="json"))
        self.runs.invalidate(spec.id)
        self._drafts.pop(session_id, None)
        self._agents.pop(session_id, None)
        return spec.id


def _is_chat(spec: dict[str, Any] | None) -> bool:
    return bool(spec) and spec.get("kind") == "chat"
