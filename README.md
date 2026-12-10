# agent0

Self-hosted agent builder: chat agents, flow automations, generated tools, and an
HTTP API, built on CrewAI. One Python service holds the specs in SQLite; the web
UI (Vite + React in `web/`) is a view over the same `/v1` API.

See `docs/plan.html` for the design and decisions, `docs/mock.html` for the UI mock.
Example specs are in `examples/`.

## Run

Backend (Python 3.10-3.13, SQLite file, no other services):

```bash
python3 -m venv .venv && .venv/bin/pip install -e .[dev]
cp .env.example .env   # set AGENT0_MODEL and the provider key(s)
```

Development (backend + Vite dev server, Ctrl-C stops both):

```bash
./start.sh            # UI http://127.0.0.1:5173 (proxies /v1 to :8000, hot reload)
```

Single process (the deployment shape): build the UI once, then one Python server
serves UI and API on the same port:

```bash
./start.sh --prod     # npm run build, then http://127.0.0.1:8000 serves everything
```

For a packaged build (wheel or single binary), copy the built UI into the package
before building: `cp -r web/dist src/agent0/webui`. The server auto-discovers, in
order: `$AGENT0_WEB_DIR`, the bundled `agent0/webui`, then `<repo>/web/dist`. With
none present it runs API-only.

## API sketch

- `POST /v1/agents` create/update a spec; `GET /v1/agents[/{id}]` read it back.
- `POST /v1/agents/{id}/chat` SSE chat turn (chat agents); `session_id` continues a conversation.
- `POST /v1/agents/{id}/runs` synchronous run (flow agents); stored frames replay from `GET /v1/runs/{id}/events`.
- `POST /v1/builder/chat` SSE builder that writes draft specs and generated tools; nothing saves until checks pass.
- `POST /v1/hooks/{id}` webhook trigger for flows. `POST /v1/chat/completions` OpenAI-compatible shim.

Auth is a bearer token from `AGENT0_API_KEY` (empty disables it); minted per-agent
keys are managed in Settings. Session transcripts persist in SQLite, so chat
history survives agent rebuilds and restarts.

## Tests

```bash
.venv/bin/python -m pytest
```
