"""Compile a flow spec into a generated CrewAI Flow class.

Node ids are validated as Python identifiers by ``spec.py``, so each node
becomes a method and the ``start``/``listen``/``router`` decorators are applied
to plain closures. A branch node is a router that returns ``route:<target>``;
its targets listen for that label. CrewAI refuses a listener whose condition is
its own method name, which is why the label carries a prefix.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any, Callable
from uuid import uuid4

import httpx
from crewai.flow.flow import Flow, listen, or_, router, start
from pydantic import BaseModel, Field

from agent0.spec import AgentSpec, BranchNode, CodeNode, HttpNode, ModelNode, Node, OutputNode, ToolNode
from agent0.tools import exec_function

PLACEHOLDER = re.compile(r"\{\{\s*([a-z][a-z0-9_.]*)\s*\}\}")
SECRET_REF = re.compile(r"\{\{\s*secret:([A-Z][A-Z0-9_]*)\s*\}\}")
ROUTE_PREFIX = "route:"


class NodeState(BaseModel):
    id: str = Field(default_factory=lambda: str(uuid4()))
    nodes: dict[str, Any] = Field(default_factory=dict)


@dataclass
class FlowContext:
    """Per-run dependencies. The flow class is built per run so it can close over this."""

    registry: Any
    store: Any
    make_llm: Callable[[Any], Any]
    run_agent: Callable[[str, str], str]
    payload: dict[str, Any] = field(default_factory=dict)

    def secrets_for(self, node: Node) -> dict[str, str]:
        out: dict[str, str] = {}
        for name in node.secrets:
            value = self.store.get_secret(name)
            if value is None:
                raise RuntimeError(f"node {node.id} needs secret {name}, which is not set")
            out[name] = value
        return out


def render(template: str, state: dict[str, Any], secrets: dict[str, str] | None = None) -> str:
    """Replace ``{{node.field}}`` from state and ``{{secret:NAME}}`` from the node's secrets."""
    def secret_sub(match: re.Match[str]) -> str:
        if not secrets or match.group(1) not in secrets:
            raise RuntimeError(f"secret {match.group(1)} is not available to this node")
        return secrets[match.group(1)]

    def state_sub(match: re.Match[str]) -> str:
        value: Any = state
        for part in match.group(1).split("."):
            if isinstance(value, dict) and part in value:
                value = value[part]
            else:
                return match.group(0)
        return value if isinstance(value, str) else json.dumps(value, default=str)

    return PLACEHOLDER.sub(state_sub, SECRET_REF.sub(secret_sub, template))


def _text(value: Any) -> str:
    return value if isinstance(value, str) else json.dumps(value, default=str)


def execute_node(ctx: FlowContext, node: Node, state: dict[str, Any]) -> Any:
    secrets = ctx.secrets_for(node)
    if isinstance(node, HttpNode):
        response = httpx.request(
            node.method,
            render(node.url, state, secrets),
            headers={k: render(v, state, secrets) for k, v in node.headers.items()} or None,
            json=node.body,
            timeout=float(node.settings.get("timeout_s", 30)),
        )
        response.raise_for_status()
        try:
            return response.json()
        except ValueError:
            return response.text[:20000]
    if isinstance(node, ToolNode):
        args = {k: render(v, state, secrets) if isinstance(v, str) else v for k, v in node.args.items()}
        return ctx.registry.get(node.tool).run(**args)
    if isinstance(node, ModelNode):
        return ctx.make_llm(node.model).call(render(node.prompt, state, secrets))
    if isinstance(node, CodeNode):
        source = ctx.registry.tool_source(node.fn)
        if source is None:
            raise RuntimeError(f"node {node.id} uses function {node.fn}, which is not registered")
        return exec_function(source, "run", state, extra_globals=secrets)
    raise RuntimeError(f"node type {node.type} is not executable")


def _output_value(node: OutputNode, state: dict[str, Any], sources: list[str]) -> Any:
    # A snapshot, not ``state`` itself: the caller stores this under the output
    # node's id, which would otherwise put the dict inside itself.
    if node.format == "json":
        return dict(state)
    value = state.get(sources[0]) if sources else state
    return _text(value)


def build_flow_class(spec: AgentSpec, ctx: FlowContext,
                     emit: Callable[[str, dict[str, Any]], None]) -> type[Flow]:
    incoming: dict[str, list[str]] = {n.id: [] for n in spec.nodes}
    for src, dst in spec.edges:
        incoming[dst].append(src)
    is_branch = {n.id: isinstance(n, BranchNode) for n in spec.nodes}

    def triggers(node_id: str) -> list[str]:
        out = [ROUTE_PREFIX + node_id if is_branch[src] else src for src in incoming[node_id]]
        return list(dict.fromkeys(out))

    def make(node: Node) -> Callable[..., Any]:
        def method(self: Flow, *_args: Any) -> Any:
            state = dict(self.state.nodes)
            emit("node_start", {"node": node.id, "type": node.type})
            if isinstance(node, BranchNode):
                value = render(node.when, state, ctx.secrets_for(node))
                target = node.cases.get(value, node.default)
                if target is None:
                    raise RuntimeError(
                        f"branch {node.id}: {value!r} matched no case and the branch has no default"
                    )
                emit("node_end", {"node": node.id, "route": target})
                return ROUTE_PREFIX + target
            if node.type == "input":
                output: Any = {**node.payload, **ctx.payload}
            elif isinstance(node, OutputNode):
                output = _output_value(node, state, incoming[node.id])
            elif node.type == "agent":
                secrets = ctx.secrets_for(node)
                text = render(node.input, state, secrets) if node.input else json.dumps(state, default=str)
                output = ctx.run_agent(node.agent, text)
            else:
                output = execute_node(ctx, node, state)
            state[node.id] = output
            self.state.nodes = state
            emit("node_end", {"node": node.id})
            return output

        method.__name__ = node.id
        method.__doc__ = f"{node.type} node {node.id}"
        return method

    namespace: dict[str, Any] = {"__module__": "agent0.compile_flow", "__doc__": f"Generated flow for {spec.id}"}
    for node in spec.nodes:
        fn = make(node)
        trig = triggers(node.id)
        if not trig:
            if node.type == "branch":
                raise RuntimeError(f"branch {node.id} has no incoming edge, so it can never run")
            decorated: Any = start()(fn)
        elif node.type == "branch":
            decorated = router(trig[0])(fn) if len(trig) == 1 else router(or_(*trig))(fn)
        else:
            decorated = listen(trig[0])(fn) if len(trig) == 1 else listen(or_(*trig))(fn)
        namespace[node.id] = decorated
    return type(f"Flow_{spec.id.replace('-', '_')}", (Flow[NodeState],), namespace)


def run_flow(spec: AgentSpec, ctx: FlowContext, emit: Callable[[str, dict[str, Any]], None]) -> str:
    """Execute a flow and return its output node's value as text."""
    flow = build_flow_class(spec, ctx, emit)()
    flow.kickoff(inputs={"payload": ctx.payload})
    out = next(n for n in spec.nodes if n.type == "output")
    return _text(flow.state.nodes.get(out.id))
