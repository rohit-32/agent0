from __future__ import annotations

import os

import pytest

os.environ.setdefault("CREWAI_DISABLE_TELEMETRY", "true")
os.environ.setdefault("OTEL_SDK_DISABLED", "true")

from crewai.llms.base_llm import BaseLLM  # noqa: E402
from crewai.tools import BaseTool  # noqa: E402
from pydantic import BaseModel, Field  # noqa: E402

from agent0.compile_chat import build_agent  # noqa: E402
from agent0.config import Settings  # noqa: E402
from agent0.runtime import RunManager, frame_to_event  # noqa: E402
from agent0.spec import spec_from_dict  # noqa: E402
from agent0.store import Store  # noqa: E402
from agent0.tools import Registry  # noqa: E402

CHAT = {
    "version": 1,
    "id": "support-triage",
    "kind": "chat",
    "description": "Triage tickets",
    "prompt": "You triage tickets.",
    "tools": ["echo"],
    "limits": {"max_iterations": 4, "timeout_s": 30},
}


class StubLLM(BaseLLM):
    """Scripted LLM: one ReAct script entry per call, last entry repeats."""

    script: list[str] = []
    calls: list[list] = []

    def call(self, messages, tools=None, callbacks=None, available_functions=None,
             from_task=None, from_agent=None, response_model=None):
        self.calls.append(messages)
        return self.script[min(len(self.calls) - 1, len(self.script) - 1)]


class EchoInput(BaseModel):
    value: str = Field(..., description="Text to echo")


class EchoTool(BaseTool):
    name: str = "echo"
    description: str = "Echo the given text."
    args_schema: type[BaseModel] = EchoInput

    def _run(self, value: str) -> str:
        return f"echoed:{value}"


def make(tmp_path, script):
    settings = Settings(model="openai/gpt-4o-mini", db_path=tmp_path / "a.db", api_key="",
                        timeout_s=30, allow_generated_tools=True, chrome_path=None)
    store = Store(tmp_path / "a.db")
    registry = Registry(store, settings)
    registry._tools["echo"] = EchoTool()
    llm = StubLLM(model="stub/stub-1", script=script, calls=[])
    return settings, store, registry, llm


def drain(run, timeout=30):
    events = []
    while True:
        item = run.queue.get(timeout=timeout)
        if item is None:
            break
        events.append(item)
    run.done.wait(timeout=timeout)
    return events


def test_tool_call_round_trip_streams_and_persists(tmp_path):
    settings, store, registry, llm = make(tmp_path, [
        'Thought: echo it.\nAction: echo\nAction Input: {"value": "hi"}',
        "Thought: done\nFinal Answer: The tool said echoed:hi",
    ])
    spec = spec_from_dict(CHAT)
    runs = RunManager(store, settings)
    run = runs.start_chat_turn(spec, "say hi", "s1", lambda: build_agent(spec, registry, lambda _: llm))
    events = drain(run)

    names = [name for name, _ in events]
    assert "tool_call" in names and "tool_result" in names
    assert names[-1] == "done"
    assert run.status == "ok"
    assert run.result == "The tool said echoed:hi"

    stored = store.events(run.id)
    assert [e["event"] for e in stored] == names
    assert store.get_run(run.id)["status"] == "ok"
    assert store.list_sessions("support-triage")[0]["id"] == "s1"


def test_history_is_carried_into_the_next_turn(tmp_path):
    settings, store, registry, llm = make(tmp_path, [
        "Thought: ok\nFinal Answer: first",
        "Thought: ok\nFinal Answer: second",
    ])
    spec = spec_from_dict(CHAT)
    runs = RunManager(store, settings)
    factory = lambda: build_agent(spec, registry, lambda _: llm)  # noqa: E731
    run1 = runs.start_chat_turn(spec, "remember the word banana", "s1", factory)
    drain(run1)
    run2 = runs.start_chat_turn(spec, "what word?", "s1", factory)
    drain(run2)

    history = " ".join(str(m.get("content", "")) for m in llm.calls[-1] if isinstance(m, dict))
    assert "banana" in history
    assert run2.result == "second"


def test_sessions_do_not_share_history(tmp_path):
    settings, store, registry, llm = make(tmp_path, [
        "Thought: ok\nFinal Answer: a",
        "Thought: ok\nFinal Answer: b",
    ])
    spec = spec_from_dict(CHAT)
    runs = RunManager(store, settings)
    factory = lambda: build_agent(spec, registry, lambda _: llm)  # noqa: E731
    drain(runs.start_chat_turn(spec, "secret-alpha", "s1", factory))
    drain(runs.start_chat_turn(spec, "hello", "s2", factory))
    history = " ".join(str(m.get("content", "")) for m in llm.calls[-1] if isinstance(m, dict))
    assert "secret-alpha" not in history


def test_model_error_ends_the_run_with_an_error_frame(tmp_path):
    settings, store, registry, llm = make(tmp_path, ["Thought: ok\nFinal Answer: x"])
    spec = spec_from_dict(CHAT)

    class Exploding(StubLLM):
        def call(self, messages, tools=None, callbacks=None, available_functions=None,
                 from_task=None, from_agent=None, response_model=None):
            raise RuntimeError("provider exploded")

    bad = Exploding(model="stub/stub-1", script=[], calls=[])
    runs = RunManager(store, settings)
    run = runs.start_chat_turn(spec, "hi", "s1", lambda: build_agent(spec, registry, lambda _: bad))
    events = drain(run)
    assert events[-1][0] == "error"
    assert "provider exploded" in events[-1][1]["error"]
    assert run.status == "error"
    assert store.get_run(run.id)["status"] == "error"


def test_spec_change_rebuilds_the_session_agent(tmp_path):
    settings, store, registry, llm = make(tmp_path, ["Thought: ok\nFinal Answer: x"])
    spec = spec_from_dict(CHAT)
    runs = RunManager(store, settings)
    factory = lambda: build_agent(spec, registry, lambda _: llm)  # noqa: E731
    drain(runs.start_chat_turn(spec, "one", "s1", factory))
    changed = spec_from_dict({**CHAT, "prompt": "Different prompt."})
    drain(runs.start_chat_turn(changed, "two", "s1", lambda: build_agent(changed, registry, lambda _: llm)))
    system = next(m for m in llm.calls[-1] if isinstance(m, dict) and m.get("role") == "system")
    assert "Different prompt." in system["content"]


def test_frame_mapping_is_stable():
    class Frame:
        channel, type = "llm", "llm_stream_chunk"
        data = {"chunk": "hi"}
        content = "hi"

    assert frame_to_event(Frame()) == ("delta", {"channel": "llm", "type": "llm_stream_chunk", "text": "hi"})

    class Unknown:
        channel, type = "custom", "cc_env"
        data = {}
        content = ""

    assert frame_to_event(Unknown()) is None
