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
.venv/bin/agent0 serve --port 8000
```

Frontend (dev server proxies `/v1` to the backend on :8000):

```bash
cd web && npm install && npm run dev   # http://127.0.0.1:5173
```

Production frontend bundle: `npm run build` in `web/` produces `web/dist/` to serve
statically in front of the API.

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
