"""Compile a chat spec into a CrewAI conversational agent.

Only this module and ``compile_flow`` touch CrewAI. Everything above speaks
specs, runs and frames.
"""

from __future__ import annotations

from typing import Any, Callable

from crewai import Agent

from agent0 import llm as llm_mod
from agent0.config import Settings
from agent0.spec import AgentSpec
from agent0.tools import Registry

LLMFactory = Callable[[AgentSpec], Any]


def default_llm_factory(settings: Settings) -> LLMFactory:
    def factory(spec: AgentSpec) -> Any:
        return llm_mod.resolve(spec.model, settings)

    return factory


def build_agent(spec: AgentSpec, registry: Registry, make_llm: LLMFactory) -> Agent:
    """One Agent per session; the flow session is created lazily by the caller."""
    tools, mcps = registry.resolve(spec.tools)
    kwargs: dict[str, Any] = {
        "role": spec.id,
        "goal": spec.description or "Fulfil the user's request using the tools available.",
        "backstory": spec.prompt,
        "llm": make_llm(spec),
        "tools": tools,
        "conversational": True,
        "max_iter": spec.limits.max_iterations,
        "verbose": False,
    }
    if mcps:
        kwargs["mcps"] = mcps
    return Agent(**kwargs)
