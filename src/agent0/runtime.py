"""Run lifecycle: sessions, streaming frames, persistence, cancellation.

``stream_turn`` returns a synchronous iterator, so it cannot be consumed on the
event loop. Each run pumps frames from a worker thread into a bounded queue and
the SSE generator drains the queue.
"""

from __future__ import annotations

import queue
import threading
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable, Iterator

from agent0.config import Settings
from agent0.spec import AgentSpec
from agent0.store import Store

# CrewAI frame channel/type -> our SSE event name.
EVENT_MAP: dict[tuple[str, str], str] = {
    ("llm", "llm_stream_chunk"): "delta",
    ("llm", "llm_thinking_chunk"): "thinking",
    ("llm", "llm_call_started"): "model_start",
    ("llm", "llm_call_completed"): "model_end",
    ("tools", "tool_usage_started"): "tool_call",
    ("tools", "tool_usage_finished"): "tool_result",
    ("tools", "tool_usage_error"): "tool_error",
    ("flow", "method_execution_started"): "node_start",
    ("flow", "method_execution_finished"): "node_end",
    ("flow", "conversation_turn_started"): "turn_start",
    ("flow", "conversation_turn_completed"): "turn_end",
    ("messages", "conversation_message_added"): "message",
}


def frame_to_event(frame: Any) -> tuple[str, dict[str, Any]] | None:
    channel = getattr(frame, "channel", "")
    ftype = getattr(frame, "type", "")
    name = EVENT_MAP.get((channel, ftype))
    if name is None:
        return None
    data = dict(getattr(frame, "data", {}) or {})
    payload: dict[str, Any] = {"channel": channel, "type": ftype}
    if name in {"delta", "thinking"}:
        payload["text"] = getattr(frame, "content", "") or data.get("chunk", "")
    elif name == "tool_call":
        payload["tool"] = data.get("tool_name") or data.get("name") or ""
        payload["args"] = data.get("tool_args") or data.get("args")
    elif name in {"tool_result", "tool_error"}:
        payload["tool"] = data.get("tool_name") or data.get("name") or ""
        payload["output"] = data.get("output") or data.get("result") or data.get("error")
    elif name in {"node_start", "node_end"}:
        payload["node"] = data.get("method_name") or data.get("method") or ""
    elif name == "message":
        payload["role"] = data.get("role", "")
        payload["text"] = data.get("content", "")
    return name, payload


@dataclass
class Run:
    id: str
    agent_id: str
    session_id: str | None
    queue: queue.Queue = field(default_factory=lambda: queue.Queue(maxsize=512))
    done: threading.Event = field(default_factory=threading.Event)
    cancel: threading.Event = field(default_factory=threading.Event)
    result: str = ""
    error: str | None = None
    status: str = "running"
    seq: int = 0


class RunManager:
    def __init__(self, store: Store, settings: Settings) -> None:
        self.store = store
        self.settings = settings
        self._runs: dict[str, Run] = {}
        self._agents: dict[str, tuple[str, Any]] = {}
        self._lock = threading.Lock()

    # ---- session cache -------------------------------------------------

    def session_agent(self, spec: AgentSpec, session_id: str, make_agent: Callable[[], Any]) -> Any:
        """One Agent per session; CrewAI rejects overlapping turns on one Agent."""
        key = f"{spec.id}:{session_id}"
        with self._lock:
            entry = self._agents.get(key)
            if entry is None or entry[0] != _fingerprint(spec):
                entry = (_fingerprint(spec), make_agent())
                self._agents[key] = entry
            return entry[1]

    def invalidate(self, agent_id: str | None = None) -> None:
        with self._lock:
            for key in [k for k in self._agents if agent_id is None or k.startswith(f"{agent_id}:")]:
                self._agents.pop(key, None)

    # ---- streaming -----------------------------------------------------

    def start_chat_turn(self, spec: AgentSpec, message: str, session_id: str,
                        make_agent: Callable[[], Any], trigger: str = "chat") -> Run:
        run = Run(id=self.store.start_run(spec.id, trigger, message, spec.model_dump(mode="json")),
                  agent_id=spec.id, session_id=session_id)
        with self._lock:
            self._runs[run.id] = run
        self.store.put_session(session_id, spec.id, message[:60] or "New session")
        agent = self.session_agent(spec, session_id, make_agent)
        flow = agent.as_flow()
        try:
            _restore_transcript(flow, self.store.get_messages(session_id), session_id)
        except Exception:
            pass  # a corrupt stored transcript must not kill the turn

        def pump() -> None:
            try:
                stream = flow.stream_turn(message, session_id=session_id)
                with stream as session:
                    for frame in session.events:
                        if run.cancel.is_set():
                            break
                        mapped = frame_to_event(frame)
                        if mapped is None:
                            continue
                        self._emit(run, *mapped)
                    try:
                        run.result = _text(stream.result)
                    except Exception:
                        run.result = run.result or ""
            except Exception as exc:
                run.error = f"{type(exc).__name__}: {exc}"
            finally:
                # Save the transcript from CrewAI's own state, so a rebuilt agent
                # or a restarted process sees the same history.
                try:
                    self.store.set_messages(session_id, _dump_transcript(flow))
                except Exception:
                    pass
                run.status = "error" if run.error else ("cancelled" if run.cancel.is_set() else "ok")
                self.store.finish_run(run.id, run.status, run.result, run.error or "")
                self._emit(run, "done" if not run.error else "error",
                           {"output": run.result} if not run.error else {"error": run.error})
                run.done.set()
                run.queue.put(None)

        threading.Thread(target=pump, name=f"run-{run.id}", daemon=True).start()
        return run

    def start_flow_run(self, spec: AgentSpec, payload: dict[str, Any], execute: Callable[[Run, dict[str, Any]], str],
                       trigger: str = "api") -> Run:
        run = Run(id=self.store.start_run(spec.id, trigger, str(payload), spec.model_dump(mode="json")),
                  agent_id=spec.id, session_id=None)
        with self._lock:
            self._runs[run.id] = run

        def pump() -> None:
            try:
                run.result = execute(run, payload)
            except Exception as exc:
                run.error = f"{type(exc).__name__}: {exc}"
            finally:
                run.status = "error" if run.error else ("cancelled" if run.cancel.is_set() else "ok")
                self.store.finish_run(run.id, run.status, run.result, run.error or "")
                self._emit(run, "done" if not run.error else "error",
                           {"output": run.result} if not run.error else {"error": run.error})
                run.done.set()
                run.queue.put(None)

        threading.Thread(target=pump, name=f"run-{run.id}", daemon=True).start()
        return run

    def _emit(self, run: Run, event: str, payload: dict[str, Any]) -> None:
        self.store.append_event(run.id, run.seq, event, payload)
        run.seq += 1
        try:
            run.queue.put_nowait((event, payload))
        except queue.Full:
            # A slow reader must not stall the agent. Frames are on disk; the
            # client can replay them from /runs/{id}/events.
            pass

    def cancel(self, run_id: str) -> bool:
        with self._lock:
            run = self._runs.get(run_id)
        if run is None or run.done.is_set():
            return False
        run.cancel.set()
        return True

    def get(self, run_id: str) -> Run | None:
        with self._lock:
            return self._runs.get(run_id)

    def replay(self, run_id: str) -> Iterator[tuple[int, str, dict[str, Any]]]:
        for row in self.store.events(run_id):
            yield row["seq"], row["event"], row["payload"]

    def drop(self, run_id: str) -> None:
        with self._lock:
            self._runs.pop(run_id, None)

    def shutdown(self, timeout: float = 10.0) -> None:
        """Cancel and join in-flight runs so the store can close behind them."""
        with self._lock:
            runs = list(self._runs.values())
        for run in runs:
            run.cancel.set()
        for run in runs:
            run.done.wait(timeout=timeout)


def _fingerprint(spec: AgentSpec) -> str:
    import hashlib
    import json

    blob = json.dumps(spec.model_dump(mode="json"), sort_keys=True)
    return hashlib.sha256(blob.encode()).hexdigest()


def _text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    for attr in ("raw", "text", "output", "result"):
        inner = getattr(value, attr, None)
        if isinstance(inner, str):
            return inner
    return str(value)


def _dump_transcript(flow: Any) -> list[dict[str, Any]]:
    return [m.model_dump() if hasattr(m, "model_dump") else dict(m) for m in getattr(flow.state, "messages", [])]


def _restore_transcript(flow: Any, messages: list[dict[str, Any]], session_id: str) -> None:
    """Seed a rebuilt flow with the stored transcript.

    CrewAI binds an Agent conversation to one session and refuses a turn whose
    id differs from the one its state already carries, so the id is set too.
    """
    if not messages:
        return
    from crewai.flow.conversational import ConversationMessage

    flow.state.messages = [ConversationMessage.model_validate(m) for m in messages]
    flow.state.id = session_id


def new_session_id() -> str:
    return f"s_{uuid.uuid4().hex[:10]}"
