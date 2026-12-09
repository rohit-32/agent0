"""Tool registry: builtins, generated Python tools, and MCP aliases.

A generated tool is ``exec``'d in this process. That is a deliberate, accepted
trade for v1: agent0 is single-tenant and operators own the keys. Every entry
point routes through :func:`load_python_tool` so a sandbox can replace it later
without touching specs or callers.
"""

from __future__ import annotations

import ast
import json
from typing import Any, Callable

import httpx
from crewai.tools import BaseTool
from pydantic import BaseModel, Field, create_model

from agent0.config import Settings
from agent0.store import Store

JSON_TYPES: dict[str, Any] = {
    "string": str,
    "integer": int,
    "number": float,
    "boolean": bool,
    "object": dict,
    "array": list,
}


class ToolError(RuntimeError):
    pass


def args_model(name: str, params: dict[str, Any]) -> type[BaseModel]:
    """Build a pydantic args schema from a JSON Schema object."""
    properties = params.get("properties") or {}
    required = set(params.get("required") or [])
    if not properties:
        return create_model(f"{name}_args")
    fields: dict[str, Any] = {}
    for key, prop in properties.items():
        py_type = JSON_TYPES.get(prop.get("type", "string"), str)
        desc = prop.get("description", "")
        fields[key] = (py_type, Field(default=None, description=desc)) if key not in required else (
            py_type, Field(..., description=desc)
        )
    return create_model(f"{name}_args", **fields)


def _tool_class(name: str, description: str, params: dict[str, Any],
                run: Callable[..., Any]) -> type[BaseTool]:
    """Build a BaseTool subclass at run time.

    The base class declares ``name``, ``description`` and ``args_schema`` as
    pydantic fields, so the overrides must be annotated or pydantic refuses them.
    """
    return type(
        name,
        (BaseTool,),
        {
            "__module__": "agent0.tools",
            "__annotations__": {"name": str, "description": str, "args_schema": type[BaseModel]},
            "name": name,
            "description": description,
            "args_schema": args_model(name, params),
            "_run": staticmethod(run),
        },
    )


# ---- builtins -----------------------------------------------------------


class HttpGetInput(BaseModel):
    url: str = Field(..., description="Absolute URL to fetch.")
    method: str = Field(default="GET", description="GET, POST, PUT, PATCH or DELETE.")
    body: dict[str, Any] | None = Field(default=None, description="JSON body for write methods.")


class HttpGetTool(BaseTool):
    name: str = "http.get"
    description: str = "Call an HTTP endpoint and return the response body as text."
    args_schema: type[BaseModel] = HttpGetInput

    def _run(self, url: str, method: str = "GET", body: dict[str, Any] | None = None) -> str:
        if not url.startswith(("http://", "https://")):
            raise ToolError("url must start with http:// or https://")
        response = httpx.request(method.upper(), url, json=body, timeout=30, follow_redirects=True)
        text = response.text
        return text[:20000] + ("…[truncated]" if len(text) > 20000 else "")


class CodeRunInput(BaseModel):
    source: str = Field(..., description="Python source defining `def run(args: dict) -> Any`.")
    args: dict[str, Any] = Field(default_factory=dict, description="Arguments passed to run().")


class CodeRunTool(BaseTool):
    name: str = "code.run"
    description: str = "Run a Python snippet that defines `run(args)` and return its result."
    args_schema: type[BaseModel] = CodeRunInput

    def _run(self, source: str, args: dict[str, Any] | None = None) -> str:
        result = exec_function(source, "run", args or {})
        return result if isinstance(result, str) else json.dumps(result, default=str)


BUILTINS: dict[str, BaseTool] = {
    "http.get": HttpGetTool(),
    "code.run": CodeRunTool(),
}


# ---- python execution ---------------------------------------------------


def parse_source(source: str, entry: str) -> ast.Module:
    try:
        tree = ast.parse(source)
    except SyntaxError as exc:
        raise ToolError(f"syntax error on line {exc.lineno}: {exc.msg}") from exc
    if not any(isinstance(n, ast.FunctionDef) and n.name == entry for n in tree.body):
        raise ToolError(f"source must define `def {entry}(...)` at module level")
    return tree


def exec_function(source: str, entry: str, *args: Any, extra_globals: dict[str, Any] | None = None,
                  **kwargs: Any) -> Any:
    """Compile and call ``entry`` from ``source``. The single trust boundary.

    ``extra_globals`` is how a node's secrets reach the function: as module-level
    names, never as arguments, so a function signature stays honest.
    """
    parse_source(source, entry)
    namespace: dict[str, Any] = {"__name__": "agent0_tool"}
    if extra_globals:
        namespace.update(extra_globals)
    exec(compile(source, f"<agent0:{entry}>", "exec"), namespace)  # noqa: S102 - documented trade
    fn = namespace.get(entry)
    if not callable(fn):
        raise ToolError(f"{entry} is not callable")
    return fn(*args, **kwargs)


def load_python_tool(name: str, description: str, params: dict[str, Any], source: str,
                     example: dict[str, Any] | None = None) -> BaseTool:
    """Validate, test-call and build a generated tool."""
    parse_source(source, "run")
    if example is not None:
        exec_function(source, "run", **example)  # fail at registration, not mid-run
    cls = _tool_class(name, description, params, _generated_runner(source))
    return cls()


def _generated_runner(source: str) -> Callable[..., Any]:
    def run(**kwargs: Any) -> str:
        result = exec_function(source, "run", **kwargs)
        return result if isinstance(result, str) else json.dumps(result, default=str)

    return run


# ---- registry -----------------------------------------------------------


class Registry:
    """Name -> BaseTool, plus MCP aliases. Rebuilt when tools change."""

    def __init__(self, store: Store, settings: Settings) -> None:
        self.store = store
        self.settings = settings
        self._tools: dict[str, BaseTool] = {}
        self._mcp: dict[str, dict[str, Any]] = {}
        self.reload()

    def reload(self) -> None:
        self._tools = dict(BUILTINS)
        browser = _browser_tool(self.settings)
        if browser is not None:
            self._tools["browser.act"] = browser
        if not self.settings.allow_generated_tools:
            return
        for row in self.store.list_tools():
            if row["kind"] != "generated":
                continue
            try:
                self._tools[row["name"]] = load_python_tool(
                    row["name"], row["description"], row["params"], row["source"], row["example"] or None
                )
            except Exception as exc:  # a broken tool must not take the process down
                self._tools[row["name"]] = _BrokenTool(row["name"], row["description"], str(exc))

    def get(self, name: str) -> BaseTool:
        tool = self._tools.get(name)
        if tool is None:
            raise ToolError(f"unknown tool {name!r}")
        return tool

    def has(self, name: str) -> bool:
        return name in self._tools

    def tool_source(self, name: str) -> str | None:
        """Python source of a generated tool, for flow ``code`` nodes."""
        row = self.store.get_tool(name)
        return row["source"] if row and row["kind"] == "generated" else None

    def names(self) -> list[str]:
        return sorted(self._tools)

    def catalog(self) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for row in self.store.list_tools():
            out.append({**row, "source": row["source"], "available": row["name"] in self._tools})
        for name, tool in BUILTINS.items():
            out.append({"name": name, "description": tool.description, "kind": "builtin",
                        "params": tool.args_schema.model_json_schema(), "source": "", "example": {},
                        "available": True})
        if "browser.act" in self._tools:
            t = self._tools["browser.act"]
            out.append({"name": "browser.act", "description": t.description, "kind": "builtin",
                        "params": t.args_schema.model_json_schema(), "source": "", "example": {},
                        "available": True})
        for alias, cfg in self._mcp.items():
            out.append({"name": f"mcp:{alias}", "description": cfg.get("description", "MCP server"),
                        "kind": "mcp", "params": {}, "source": "", "example": {}, "available": True})
        return sorted(out, key=lambda x: (x["kind"], x["name"]))

    def register_mcp(self, alias: str, config: dict[str, Any]) -> None:
        self._mcp[alias] = config

    def mcp_configs(self, references: list[str]) -> list[Any]:
        """Turn ``mcp:<alias>`` spec entries into CrewAI ``mcps`` values."""
        from crewai.mcp import MCPServerHTTP, MCPServerSSE, MCPServerStdio

        out: list[Any] = []
        for ref in references:
            if not ref.startswith("mcp:"):
                continue
            alias = ref[4:]
            cfg = self._mcp.get(alias)
            if cfg is None:
                raise ToolError(f"unknown MCP alias {alias!r}; register it in Settings")
            transport = cfg.get("transport", "http")
            if transport == "stdio":
                out.append(MCPServerStdio(command=cfg["command"], args=cfg.get("args", []),
                                          env=cfg.get("env") or None))
            elif transport == "sse":
                out.append(MCPServerSSE(url=cfg["url"], headers=cfg.get("headers") or None))
            else:
                out.append(MCPServerHTTP(url=cfg["url"], headers=cfg.get("headers") or None,
                                         streamable=cfg.get("streamable", True)))
        return out

    def resolve(self, names: list[str]) -> tuple[list[BaseTool], list[Any]]:
        tools = [self.get(n) for n in names if not n.startswith("mcp:")]
        mcps = self.mcp_configs(names)
        return tools, mcps

    def register_generated(self, name: str, description: str, params: dict[str, Any], source: str,
                           example: dict[str, Any]) -> BaseTool:
        if not self.settings.allow_generated_tools:
            raise ToolError("generated tools are disabled (AGENT0_ALLOW_GENERATED_TOOLS=0)")
        tool = load_python_tool(name, description, params, source, example)
        self.store.put_tool(name, description, params, "generated", source, example)
        self._tools[name] = tool
        return tool


class _BrokenTool(BaseTool):
    name: str = "broken"
    description: str = "A tool that failed to load."

    def __init__(self, name: str, description: str, error: str) -> None:
        super().__init__(name=name, description=f"{description} (failed to load: {error})")
        self._error = error

    def _run(self, **kwargs: Any) -> str:
        raise ToolError(f"tool failed to load: {self._error}")


def _browser_tool(settings: Settings) -> BaseTool | None:
    try:
        from playwright.sync_api import sync_playwright  # noqa: F401
    except ImportError:
        return None

    class BrowserActInput(BaseModel):
        url: str = Field(..., description="Page to open.")
        selector: str | None = Field(default=None, description="CSS selector to read. Omit for page text.")

    class BrowserActTool(BaseTool):
        name: str = "browser.act"
        description: str = "Open a page in headless Chromium and return its text, or one element's text."
        args_schema: type[BaseModel] = BrowserActInput

        def _run(self, url: str, selector: str | None = None) -> str:
            from playwright.sync_api import sync_playwright

            with sync_playwright() as p:
                browser = p.chromium.launch(headless=True,
                                            executable_path=settings.chrome_path or None)
                try:
                    page = browser.new_page()
                    page.goto(url, timeout=30000, wait_until="domcontentloaded")
                    text = page.locator(selector).first.inner_text() if selector else page.inner_text("body")
                    return text[:20000]
                finally:
                    browser.close()

    return BrowserActTool()
