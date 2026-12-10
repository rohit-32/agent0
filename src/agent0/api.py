"""HTTP surface. Specs in, runs and frames out, plus SSE for anything live."""

from __future__ import annotations

import asyncio
import hashlib
import json
import secrets
from contextlib import asynccontextmanager
from typing import Any, AsyncIterator

from pathlib import Path

from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from agent0 import llm as llm_mod
from agent0.builder import BuilderService
from agent0.compile_chat import build_agent
from agent0.compile_flow import FlowContext, run_flow
from agent0.config import Settings, load, silence_crewai_console
from agent0.runtime import RunManager, new_session_id
from agent0.spec import AgentSpec, spec_from_dict
from agent0.store import Store
from agent0.tools import Registry

SSE_HEADERS = {"Cache-Control": "no-cache", "X-Accel-Buffering": "no"}


class AgentBody(BaseModel):
    spec: dict[str, Any]


class RunBody(BaseModel):
    input: Any = ""
    timeout_s: int | None = None


class ChatBody(BaseModel):
    message: str
    session_id: str | None = None


class BuildChatBody(BaseModel):
    message: str
    session_id: str | None = None


class ToolBody(BaseModel):
    name: str
    description: str
    params: dict[str, Any] = Field(default_factory=dict)
    source: str
    example: dict[str, Any] = Field(default_factory=dict)


class SecretBody(BaseModel):
    name: str
    value: str
    scope: str = ""


class McpBody(BaseModel):
    alias: str
    config: dict[str, Any]


class CompletionBody(BaseModel):
    model: str | None = None
    messages: list[dict[str, Any]]
    stream: bool = False


class Services:
    def __init__(self, settings: Settings | None = None) -> None:
        silence_crewai_console()
        self.settings = settings or load()
        self.store = Store(self.settings.db_path)
        self.registry = Registry(self.store, self.settings)
        self.runs = RunManager(self.store, self.settings)
        self.builder = BuilderService(self.store, self.registry, self.settings, self.runs)

    def spec(self, agent_id: str) -> AgentSpec:
        row = self.store.get_agent(agent_id)
        if row is None:
            raise HTTPException(status_code=404, detail=f"agent {agent_id!r} not found")
        try:
            return spec_from_dict(json.loads(row["spec"]))
        except Exception as exc:
            raise HTTPException(status_code=500, detail=f"stored spec is invalid: {exc}") from exc

    def chat_agent(self, spec: AgentSpec):
        return build_agent(spec, self.registry, lambda s: llm_mod.resolve(s.model, self.settings))

    def flow_context(self, spec: AgentSpec, payload: dict[str, Any], emit) -> FlowContext:
        return FlowContext(registry=self.registry, store=self.store,
                           make_llm=lambda model: llm_mod.resolve(model, self.settings),
                           run_agent=self.builder.run_agent_sync, payload=payload)


def _sse(event: str, payload: dict[str, Any]) -> str:
    return f"event: {event}\ndata: {json.dumps(payload, ensure_ascii=False, default=str)}\n\n"


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _web_dist(settings: Settings) -> Path | None:
    """Built web UI directory, so one process can serve API and UI.

    Explicit ``AGENT0_WEB_DIR`` is authoritative (missing index = UI off);
    otherwise a copy bundled into the package (``agent0/webui``, for
    wheels/binaries), then ``<repo>/web/dist``.
    """
    if settings.web_dir is not None:
        return settings.web_dir if (settings.web_dir / "index.html").is_file() else None
    here = Path(__file__).resolve().parent
    for candidate in (here / "webui", here.parents[1] / "web" / "dist"):
        if (candidate / "index.html").is_file():
            return candidate
    return None


def create_app(services: Services | None = None) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        yield
        # A run thread still writing to sqlite would crash on shutdown.
        await asyncio.to_thread(svc.runs.shutdown)
        svc.store.close()

    app = FastAPI(title="agent0", version="0.1.0", lifespan=lifespan)
    app.state.services = services or Services()
    svc: Services = app.state.services

    app.add_middleware(
        CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"],
    )

    def require_key(authorization: str | None = Header(default=None)) -> None:
        if not svc.settings.api_key and not svc.store.list_api_keys():
            return
        token = ""
        if authorization and authorization.lower().startswith("bearer "):
            token = authorization[7:].strip()
        if not token:
            raise HTTPException(status_code=401, detail="missing bearer token")
        if svc.settings.api_key and secrets.compare_digest(token, svc.settings.api_key):
            return
        if svc.store.find_api_key(_hash(token)):
            return
        raise HTTPException(status_code=401, detail="invalid token")

    auth = [Depends(require_key)]

    # ---- health and status --------------------------------------------

    @app.get("/healthz")
    def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/v1/status", dependencies=auth)
    def status() -> dict[str, Any]:
        return {
            "model": llm_mod.status(svc.settings),
            "auth": bool(svc.settings.api_key or svc.store.list_api_keys()),
            "generated_tools_allowed": svc.settings.allow_generated_tools,
            "db": str(svc.settings.db_path),
            "counts": {"agents": len(svc.store.list_agents()), "tools": len(svc.registry.names())},
        }

    # ---- agents --------------------------------------------------------

    @app.get("/v1/agents", dependencies=auth)
    def list_agents() -> list[dict[str, Any]]:
        out = []
        for row in svc.store.list_agents():
            spec = json.loads(row["spec"])
            last = svc.store.list_runs(row["id"], limit=1)
            out.append({
                "id": row["id"], "kind": spec.get("kind"), "description": spec.get("description", ""),
                "model": spec.get("model"), "tools": spec.get("tools", []), "version": row["version"],
                "updated_at": row["updated_at"],
                "last_run": {"id": last[0]["id"], "status": last[0]["status"], "started_at": last[0]["started_at"]} if last else None,
            })
        return out

    @app.get("/v1/agents/{agent_id}", dependencies=auth)
    def get_agent(agent_id: str) -> dict[str, Any]:
        row = svc.store.get_agent(agent_id)
        if row is None:
            raise HTTPException(status_code=404, detail="agent not found")
        spec = json.loads(row["spec"])
        return {"id": agent_id, "version": row["version"], "spec": spec,
                "resolved_tools": [t for t in spec.get("tools", []) if t.startswith("mcp:") or svc.registry.has(t)],
                "missing_tools": [t for t in spec.get("tools", []) if not t.startswith("mcp:") and not svc.registry.has(t)]}

    @app.post("/v1/agents", dependencies=auth)
    def put_agent(body: AgentBody) -> dict[str, Any]:
        try:
            spec = spec_from_dict(body.spec)
        except Exception as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        missing = [t for t in spec.tools if not t.startswith("mcp:") and not svc.registry.has(t)]
        if missing:
            raise HTTPException(status_code=422, detail=f"unknown tools: {missing}")
        version = svc.store.put_agent(spec.id, spec.model_dump(mode="json"))
        svc.runs.invalidate(spec.id)
        return {"id": spec.id, "version": version}

    @app.delete("/v1/agents/{agent_id}", dependencies=auth)
    def delete_agent(agent_id: str) -> dict[str, bool]:
        if not svc.store.delete_agent(agent_id):
            raise HTTPException(status_code=404, detail="agent not found")
        svc.runs.invalidate(agent_id)
        return {"deleted": True}

    # ---- runs ----------------------------------------------------------

    @app.post("/v1/agents/{agent_id}/runs", dependencies=auth)
    async def create_run(agent_id: str, body: RunBody) -> dict[str, Any]:
        spec = svc.spec(agent_id)
        if spec.kind != "flow":
            raise HTTPException(status_code=400, detail="chat agents run through /chat; flows through /runs")
        payload = body.input if isinstance(body.input, dict) else {"value": body.input}

        def execute(run, data):
            ctx = svc.flow_context(spec, data, lambda n, p: svc.runs._emit(run, n, p))
            return run_flow(spec, ctx, lambda n, p: svc.runs._emit(run, n, p))

        run = svc.runs.start_flow_run(spec, payload, execute, trigger="api")
        timeout = body.timeout_s or spec.limits.timeout_s
        try:
            await asyncio.wait_for(asyncio.to_thread(run.done.wait, timeout + 5), timeout=timeout + 5)
        except asyncio.TimeoutError:
            svc.runs.cancel(run.id)
            raise HTTPException(status_code=504, detail="run timed out") from None
        return {"run_id": run.id, "status": run.status, "output": run.result, "error": run.error}

    @app.get("/v1/runs", dependencies=auth)
    def list_runs(agent_id: str | None = None, limit: int = 50) -> list[dict[str, Any]]:
        return svc.store.list_runs(agent_id, min(limit, 200))

    @app.get("/v1/runs/{run_id}", dependencies=auth)
    def get_run(run_id: str) -> dict[str, Any]:
        run = svc.store.get_run(run_id)
        if run is None:
            raise HTTPException(status_code=404, detail="run not found")
        return run

    @app.post("/v1/runs/{run_id}/cancel", dependencies=auth)
    def cancel_run(run_id: str) -> dict[str, bool]:
        return {"cancelled": svc.runs.cancel(run_id)}

    @app.get("/v1/runs/{run_id}/events", dependencies=auth)
    async def replay_events(run_id: str, after: int = -1) -> StreamingResponse:
        if svc.store.get_run(run_id) is None:
            raise HTTPException(status_code=404, detail="run not found")

        async def gen() -> AsyncIterator[str]:
            # The cursor lives on the frame, not inside the payload, so every
            # replayed event carries its sequence number back to the client.
            for seq, event, payload in svc.runs.replay(run_id):
                if seq <= after:
                    continue
                yield _sse(event, {"seq": seq, **payload})

        return StreamingResponse(gen(), media_type="text/event-stream", headers=SSE_HEADERS)

    # ---- chat ----------------------------------------------------------

    @app.post("/v1/agents/{agent_id}/chat", dependencies=auth)
    async def chat(agent_id: str, body: ChatBody, request: Request) -> StreamingResponse:
        spec = svc.spec(agent_id)
        if spec.kind != "chat":
            raise HTTPException(status_code=400, detail="flow agents have no chat; use /runs")
        if not body.message.strip():
            raise HTTPException(status_code=422, detail="message is empty")
        session_id = body.session_id or new_session_id()
        run = svc.runs.start_chat_turn(spec, body.message, session_id,
                                       lambda: svc.chat_agent(spec), trigger="chat")

        async def gen() -> AsyncIterator[str]:
            yield _sse("run", {"run_id": run.id, "session_id": session_id})
            loop = asyncio.get_running_loop()
            while True:
                item = await loop.run_in_executor(None, run.queue.get)
                if item is None:
                    break
                if await request.is_disconnected():
                    svc.runs.cancel(run.id)
                    break
                yield _sse(item[0], item[1])

        return StreamingResponse(gen(), media_type="text/event-stream", headers=SSE_HEADERS)

    @app.get("/v1/sessions", dependencies=auth)
    def list_sessions(agent_id: str | None = None) -> list[dict[str, Any]]:
        return svc.store.list_sessions(agent_id)

    @app.get("/v1/sessions/{session_id}", dependencies=auth)
    def get_session(session_id: str) -> dict[str, Any]:
        session = svc.store.get_session(session_id)
        if session is None:
            raise HTTPException(status_code=404, detail="session not found")
        return session

    # ---- builder -------------------------------------------------------

    @app.post("/v1/builder/chat", dependencies=auth)
    async def builder_chat(body: BuildChatBody, request: Request) -> StreamingResponse:
        if not body.message.strip():
            raise HTTPException(status_code=422, detail="message is empty")
        session_id = body.session_id or new_session_id()
        agent = svc.builder.agent(session_id)
        run = svc.runs.start_chat_turn(svc.builder.spec, body.message, session_id,
                                       lambda: agent, trigger="builder")

        async def gen() -> AsyncIterator[str]:
            yield _sse("run", {"run_id": run.id, "session_id": session_id})
            loop = asyncio.get_running_loop()
            while True:
                item = await loop.run_in_executor(None, run.queue.get)
                if item is None:
                    break
                if await request.is_disconnected():
                    svc.runs.cancel(run.id)
                    break
                yield _sse(item[0], item[1])
            yield _sse("draft", svc.builder.status(session_id))

        return StreamingResponse(gen(), media_type="text/event-stream", headers=SSE_HEADERS)

    @app.get("/v1/builder/{session_id}/draft", dependencies=auth)
    def builder_draft(session_id: str) -> dict[str, Any]:
        return svc.builder.status(session_id)

    @app.post("/v1/builder/{session_id}/save", dependencies=auth)
    def builder_save(session_id: str) -> dict[str, Any]:
        try:
            agent_id = svc.builder.save(session_id)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return {"id": agent_id}

    @app.delete("/v1/builder/{session_id}/draft", dependencies=auth)
    def builder_reset(session_id: str) -> dict[str, Any]:
        svc.builder._drafts.pop(session_id, None)
        svc.builder._agents.pop(session_id, None)
        return svc.builder.status(session_id)

    # ---- tools ---------------------------------------------------------

    @app.get("/v1/tools", dependencies=auth)
    def list_tools() -> list[dict[str, Any]]:
        return svc.registry.catalog()

    @app.post("/v1/tools", dependencies=auth)
    def create_tool(body: ToolBody) -> dict[str, Any]:
        try:
            svc.registry.register_generated(body.name, body.description, body.params, body.source, body.example)
        except Exception as exc:
            raise HTTPException(status_code=422, detail=f"{type(exc).__name__}: {exc}") from exc
        svc.runs.invalidate()
        return {"name": body.name}

    @app.delete("/v1/tools/{name}", dependencies=auth)
    def delete_tool(name: str) -> dict[str, bool]:
        if not svc.store.delete_tool(name):
            raise HTTPException(status_code=404, detail="tool not found")
        svc.registry.reload()
        svc.runs.invalidate()
        return {"deleted": True}

    @app.post("/v1/mcp", dependencies=auth)
    def register_mcp(body: McpBody) -> dict[str, str]:
        svc.registry.register_mcp(body.alias, body.config)
        svc.runs.invalidate()
        return {"alias": body.alias}

    # ---- secrets -------------------------------------------------------

    @app.get("/v1/secrets", dependencies=auth)
    def list_secrets() -> list[dict[str, Any]]:
        return svc.store.list_secret_names()

    @app.post("/v1/secrets", dependencies=auth)
    def put_secret(body: SecretBody) -> dict[str, str]:
        if not body.name.isupper() or not body.name.replace("_", "").isalnum():
            raise HTTPException(status_code=422, detail="secret name must be UPPER_SNAKE")
        svc.store.put_secret(body.name, body.value, body.scope)
        return {"name": body.name}

    @app.delete("/v1/secrets/{name}", dependencies=auth)
    def delete_secret(name: str) -> dict[str, bool]:
        if not svc.store.delete_secret(name):
            raise HTTPException(status_code=404, detail="secret not found")
        return {"deleted": True}

    # ---- api keys ------------------------------------------------------

    @app.get("/v1/api-keys", dependencies=auth)
    def list_keys() -> list[dict[str, Any]]:
        return svc.store.list_api_keys()

    @app.post("/v1/api-keys", dependencies=auth)
    def create_key(agent_id: str = "", label: str = "") -> dict[str, str]:
        token = f"ag_live_{secrets.token_urlsafe(24)}"
        key_id = svc.store.put_api_key(_hash(token), agent_id, label)
        return {"id": key_id, "token": token}

    @app.delete("/v1/api-keys/{key_id}", dependencies=auth)
    def delete_key(key_id: str) -> dict[str, bool]:
        if not svc.store.delete_api_key(key_id):
            raise HTTPException(status_code=404, detail="key not found")
        return {"deleted": True}

    # ---- triggers ------------------------------------------------------

    @app.post("/v1/hooks/{agent_id}", dependencies=auth)
    async def webhook(agent_id: str, body: dict[str, Any]) -> dict[str, Any]:
        spec = svc.spec(agent_id)
        if spec.kind != "flow":
            raise HTTPException(status_code=400, detail="hooks run flows only")

        def execute(run, data):
            ctx = svc.flow_context(spec, data, lambda n, p: svc.runs._emit(run, n, p))
            return run_flow(spec, ctx, lambda n, p: svc.runs._emit(run, n, p))

        run = svc.runs.start_flow_run(spec, body, execute, trigger="webhook")
        return {"run_id": run.id}

    # ---- OpenAI-compatible shim ---------------------------------------

    @app.post("/v1/chat/completions", dependencies=auth)
    async def completions(body: CompletionBody, request: Request) -> Any:
        agent_id = body.model or "default"
        try:
            spec = svc.spec(agent_id)
        except HTTPException:
            agents = svc.store.list_agents()
            chat_agents = [a for a in agents if json.loads(a["spec"]).get("kind") == "chat"]
            if not chat_agents:
                raise HTTPException(status_code=404, detail="no chat agent available") from None
            spec = spec_from_dict(json.loads(chat_agents[0]["spec"]))
        text = "\n".join(str(m.get("content", "")) for m in body.messages if m.get("role") == "user")
        session_id = new_session_id()
        run = svc.runs.start_chat_turn(spec, text, session_id, lambda: svc.chat_agent(spec), trigger="api")

        if not body.stream:
            await asyncio.to_thread(run.done.wait, spec.limits.timeout_s + 5)
            return {
                "id": run.id, "object": "chat.completion", "model": spec.id,
                "choices": [{"index": 0, "message": {"role": "assistant", "content": run.result},
                             "finish_reason": "stop" if not run.error else "error"}],
                "error": run.error or None,
            }

        async def gen() -> AsyncIterator[str]:
            loop = asyncio.get_running_loop()
            yield _sse("run", {"run_id": run.id})
            while True:
                item = await loop.run_in_executor(None, run.queue.get)
                if item is None:
                    break
                if await request.is_disconnected():
                    svc.runs.cancel(run.id)
                    break
                if item[0] == "delta":
                    chunk = {"id": run.id, "object": "chat.completion.chunk", "model": spec.id,
                             "choices": [{"index": 0, "delta": {"content": item[1].get("text", "")}}]}
                    yield f"data: {json.dumps(chunk, ensure_ascii=False)}\n\n"
            yield "data: [DONE]\n\n"

        return StreamingResponse(gen(), media_type="text/event-stream", headers=SSE_HEADERS)

    # ---- web UI (static build, served by this process) -----------------
    # Registered last so every /v1 route wins over the catch-all. The shell
    # and its assets are public; the API behind them still requires a key.

    dist = _web_dist(svc.settings)
    if dist is not None:
        assets = dist / "assets"
        if assets.is_dir():
            app.mount("/assets", StaticFiles(directory=assets), name="web-assets")

        @app.get("/{path:path}", include_in_schema=False)
        def serve_web(path: str):
            if path == "healthz" or path == "v1" or path.startswith("v1/"):
                raise HTTPException(status_code=404, detail="not found")
            candidate = (dist / path).resolve()
            if candidate.is_relative_to(dist) and candidate.is_file():
                return FileResponse(candidate)
            return FileResponse(dist / "index.html")

    return app


def get_app() -> FastAPI:
    """ASGI factory: importing this module must not open the database."""
    return create_app()
