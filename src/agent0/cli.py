"""Command line: serve, validate specs, run a flow once."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import yaml

from agent0.config import load, silence_crewai_console
from agent0.spec import spec_from_dict


def _read(path: str) -> dict:
    text = Path(path).read_text(encoding="utf-8")
    data = yaml.safe_load(text)
    if not isinstance(data, dict):
        raise SystemExit(f"{path}: spec must be a mapping")
    return data


def cmd_validate(args: argparse.Namespace) -> int:
    for path in args.paths:
        try:
            spec = spec_from_dict(_read(path))
        except Exception as exc:
            print(f"{path}: invalid\n{exc}", file=sys.stderr)
            return 1
        print(f"{path}: ok ({spec.kind}, {len(spec.tools)} tools, {len(spec.nodes)} nodes)")
    return 0


def cmd_serve(args: argparse.Namespace) -> int:
    import uvicorn

    uvicorn.run("agent0.api:get_app", factory=True, host=args.host, port=args.port,
                reload=args.reload, log_level="info")
    return 0


def cmd_run(args: argparse.Namespace) -> int:
    silence_crewai_console()
    from agent0.api import Services
    from agent0.compile_flow import FlowContext, run_flow

    services = Services(load())
    spec = spec_from_dict(_read(args.spec))
    if spec.kind != "flow":
        print("only flow specs can be run from the CLI; chat agents use /chat", file=sys.stderr)
        return 1
    payload = json.loads(args.input) if args.input else {}
    ctx = FlowContext(registry=services.registry, store=services.store,
                      make_llm=lambda model: __import__("agent0.llm", fromlist=["resolve"]).resolve(model, services.settings),
                      run_agent=services.builder.run_agent_sync, payload=payload)
    frames: list[tuple[str, dict]] = []
    output = run_flow(spec, ctx, lambda name, data: frames.append((name, data)))
    for name, data in frames:
        if name == "node_end":
            print(f"  {data.get('node')}{' -> ' + data['route'] if data.get('route') else ''}")
    print(output)
    services.store.close()
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="agent0")
    sub = parser.add_subparsers(dest="command", required=True)

    serve = sub.add_parser("serve", help="run the HTTP API and UI")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8000)
    serve.add_argument("--reload", action="store_true")
    serve.set_defaults(func=cmd_serve)

    validate = sub.add_parser("validate", help="validate spec files")
    validate.add_argument("paths", nargs="+")
    validate.set_defaults(func=cmd_validate)

    run = sub.add_parser("run", help="run a flow spec once")
    run.add_argument("spec")
    run.add_argument("--input", default="", help="JSON payload for the input node")
    run.set_defaults(func=cmd_run)

    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
