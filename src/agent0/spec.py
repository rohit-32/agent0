"""The agent spec: the one durable artifact every surface reads and writes.

Unknown fields are rejected on purpose. A spec that round-trips through the
canvas, the builder, the compiler and the API must not carry surprises.
"""

from __future__ import annotations

import re
from typing import Annotated, Any, Literal, Union

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

SPEC_VERSION = 1
ID_RE = re.compile(r"^[a-z][a-z0-9_-]{1,62}$")
# Flow node ids become Python method names in the generated Flow class.
NODE_ID_RE = re.compile(r"^[a-z][a-z0-9_]{0,40}$")
TOOL_NAME_RE = re.compile(r"^[a-z][a-z0-9_.-]{1,62}$")

NODE_TYPES = ("input", "model", "tool", "agent", "http", "code", "branch", "output")


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ModelSpec(Strict):
    provider: str = "openai"
    name: str = "gpt-4o-mini"
    temperature: float | None = Field(default=None, ge=0.0, le=2.0)

    @property
    def model_string(self) -> str:
        return f"{self.provider}/{self.name}"


class Limits(Strict):
    max_iterations: int = Field(default=12, ge=1, le=60)
    timeout_s: int = Field(default=120, ge=1, le=3600)


class NodeBase(Strict):
    id: str
    settings: dict[str, Any] = Field(default_factory=dict)
    secrets: list[str] = Field(default_factory=list)

    @field_validator("id")
    @classmethod
    def _check_id(cls, value: str) -> str:
        if not NODE_ID_RE.match(value):
            raise ValueError(f"node id {value!r} must match {NODE_ID_RE.pattern}")
        return value

    @field_validator("secrets")
    @classmethod
    def _check_secrets(cls, value: list[str]) -> list[str]:
        for name in value:
            if not re.match(r"^[A-Z][A-Z0-9_]*$", name):
                raise ValueError(f"secret name {name!r} must be UPPER_SNAKE")
        return value


class InputNode(NodeBase):
    type: Literal["input"] = "input"
    payload: dict[str, Any] = Field(default_factory=dict)


class ModelNode(NodeBase):
    type: Literal["model"] = "model"
    prompt: str
    model: ModelSpec | None = None


class ToolNode(NodeBase):
    type: Literal["tool"] = "tool"
    tool: str
    args: dict[str, Any] = Field(default_factory=dict)

    @field_validator("tool")
    @classmethod
    def _check_tool(cls, value: str) -> str:
        if not TOOL_NAME_RE.match(value):
            raise ValueError(f"tool name {value!r} must match {TOOL_NAME_RE.pattern}")
        return value


class AgentNode(NodeBase):
    type: Literal["agent"] = "agent"
    agent: str
    input: str = ""

    @field_validator("agent")
    @classmethod
    def _check_agent(cls, value: str) -> str:
        if not ID_RE.match(value):
            raise ValueError(f"agent id {value!r} must match {ID_RE.pattern}")
        return value


class HttpNode(NodeBase):
    type: Literal["http"] = "http"
    url: str
    method: Literal["GET", "POST", "PUT", "PATCH", "DELETE"] = "GET"
    headers: dict[str, str] = Field(default_factory=dict)
    body: dict[str, Any] | None = None


class CodeNode(NodeBase):
    type: Literal["code"] = "code"
    fn: str

    @field_validator("fn")
    @classmethod
    def _check_fn(cls, value: str) -> str:
        if not TOOL_NAME_RE.match(value):
            raise ValueError(f"function name {value!r} must match {TOOL_NAME_RE.pattern}")
        return value


class BranchNode(NodeBase):
    type: Literal["branch"] = "branch"
    when: str
    cases: dict[str, str]
    default: str | None = None

    @model_validator(mode="after")
    def _check_targets(self) -> BranchNode:
        if not self.cases and self.default is None:
            raise ValueError("branch needs at least one case or a default")
        for key, target in self.cases.items():
            if not NODE_ID_RE.match(target):
                raise ValueError(f"branch case {key!r} target {target!r} is not a node id")
        return self


class OutputNode(NodeBase):
    type: Literal["output"] = "output"
    format: Literal["json", "text", "markdown"] = "json"


Node = Annotated[
    Union[InputNode, ModelNode, ToolNode, AgentNode, HttpNode, CodeNode, BranchNode, OutputNode],
    Field(discriminator="type"),
]


class Trigger(Strict):
    type: Literal["cron", "webhook"] = "cron"
    cron: str | None = None

    @model_validator(mode="after")
    def _check_cron(self) -> Trigger:
        if self.type == "cron" and not (self.cron and len(self.cron.split()) == 5):
            raise ValueError("cron trigger needs a 5-field cron expression")
        return self


class AgentSpec(Strict):
    """A chat agent or a flow, discriminated by ``kind``."""

    version: int = SPEC_VERSION
    id: str
    kind: Literal["chat", "flow"] = "chat"
    description: str = ""
    model: ModelSpec = Field(default_factory=ModelSpec)
    prompt: str = ""
    tools: list[str] = Field(default_factory=list)
    limits: Limits = Field(default_factory=Limits)
    nodes: list[Node] = Field(default_factory=list)
    edges: list[tuple[str, str]] = Field(default_factory=list)
    trigger: Trigger | None = None

    @field_validator("id")
    @classmethod
    def _check_id(cls, value: str) -> str:
        if not ID_RE.match(value):
            raise ValueError(f"agent id {value!r} must match {ID_RE.pattern}")
        return value

    @field_validator("version")
    @classmethod
    def _check_version(cls, value: int) -> int:
        if value != SPEC_VERSION:
            raise ValueError(f"unsupported spec version {value}; this build reads {SPEC_VERSION}")
        return value

    @field_validator("tools")
    @classmethod
    def _check_tools(cls, value: list[str]) -> list[str]:
        for name in value:
            if name.startswith("mcp:"):
                continue
            if not TOOL_NAME_RE.match(name):
                raise ValueError(f"tool reference {name!r} must match {TOOL_NAME_RE.pattern} or be mcp:<alias>")
        return value

    @model_validator(mode="after")
    def _check_shape(self) -> AgentSpec:
        if self.kind == "chat":
            if not self.prompt.strip():
                raise ValueError("chat agents need a prompt")
            if self.nodes or self.edges:
                raise ValueError("chat agents must not define nodes or edges")
            return self
        if not self.nodes:
            raise ValueError("flow agents need at least one node")
        ids = [n.id for n in self.nodes]
        dupes = {i for i in ids if ids.count(i) > 1}
        if dupes:
            raise ValueError(f"duplicate node ids: {sorted(dupes)}")
        known = set(ids)
        for src, dst in self.edges:
            if src not in known or dst not in known:
                raise ValueError(f"edge {src}->{dst} references an unknown node")
        if not any(n.type == "input" for n in self.nodes):
            raise ValueError("flow needs an input node")
        if not any(n.type == "output" for n in self.nodes):
            raise ValueError("flow needs an output node")
        return self

    # ---- graph helpers -------------------------------------------------

    def node(self, node_id: str) -> Node:
        for n in self.nodes:
            if n.id == node_id:
                return n
        raise KeyError(node_id)

    def successors(self, node_id: str) -> list[str]:
        return [dst for src, dst in self.edges if src == node_id]

    def entry_nodes(self) -> list[Node]:
        incoming = {dst for _, dst in self.edges}
        return [n for n in self.nodes if n.id not in incoming] or [self.nodes[0]]

    def topological(self) -> list[Node]:
        """Nodes in dependency order. Cycles raise, they are not silently broken."""
        order: list[Node] = []
        state: dict[str, int] = {}
        by_id = {n.id: n for n in self.nodes}

        def visit(node_id: str, trail: list[str]) -> None:
            if state.get(node_id) == 2:
                return
            if state.get(node_id) == 1:
                raise ValueError(f"cycle in flow: {' -> '.join(trail + [node_id])}")
            state[node_id] = 1
            for nxt in self.successors(node_id):
                visit(nxt, trail + [node_id])
            state[node_id] = 2
            order.append(by_id[node_id])

        for n in self.nodes:
            visit(n.id, [])
        return list(reversed(order))


def spec_from_dict(data: dict[str, Any]) -> AgentSpec:
    return AgentSpec.model_validate(data)


def spec_to_dict(spec: AgentSpec) -> dict[str, Any]:
    return spec.model_dump(mode="json", exclude_defaults=False)
