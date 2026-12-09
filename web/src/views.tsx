import React, { useCallback, useEffect, useState } from "react";
import { ApiError, del, durLabel, get, post, relTime } from "./api";
import type {
  AgentSummary,
  ApiKeyRow,
  RunEvent,
  RunRow,
  SecretRow,
  Status,
  ToolRow,
} from "./types";
import { TraceList, type FrameItem } from "./chat";

export function StateChip({ status }: { status: string | null | undefined }) {
  if (status === "ok") return <span className="chip ok"><span className="dot" />healthy</span>;
  if (status === "error") return <span className="chip err"><span className="dot" />last run failed</span>;
  if (status === "running") return <span className="chip warn"><span className="dot" />running</span>;
  if (status === "cancelled") return <span className="chip warn"><span className="dot" />cancelled</span>;
  return <span className="chip"><span className="dot" />no runs yet</span>;
}

function errMsg(e: unknown): string {
  return e instanceof ApiError ? e.message : String(e);
}

/* ---------------- Agents ---------------- */

export function AgentsList({
  agents,
  loading,
  status,
  onOpen,
  onBuild,
  onSettings,
}: {
  agents: AgentSummary[] | null;
  loading: boolean;
  status: Status | null;
  onOpen: (id: string, tab?: string) => void;
  onBuild: () => void;
  onSettings: () => void;
}) {
  if (loading) return <p className="skel">Loading agents…</p>;
  if (!agents?.length) {
    const provider = status?.model.provider || "openai";
    const keyMissing = status ? !status.model.keys[provider] : false;
    return (
      <>
        <div className="pagehead">
          <div>
            <h1>Agents</h1>
            <p className="sub">No agents yet. Start by describing what you want, or write a spec by hand.</p>
          </div>
        </div>
        <div className="empty">
          <h2>Build your first agent</h2>
          <p>
            agent0 needs a model key before it can run anything.
            {keyMissing ? ` No key is set for ${provider} yet.` : ""} Two steps, then you can chat.
          </p>
          <ol>
            <li>
              Set <code>AGENT0_MODEL</code> and the provider key in the environment, then restart.
            </li>
            <li>Describe the agent in Build. The builder writes the spec and runs it once so you can see the trace.</li>
          </ol>
          <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
            <button className="btn primary" onClick={onBuild}>
              Open Build
            </button>
            <button className="btn" onClick={onSettings}>
              Check environment
            </button>
          </div>
        </div>
      </>
    );
  }
  const firstChat = agents.find((a) => a.kind === "chat");
  return (
    <>
      <div className="pagehead">
        <div>
          <h1>Agents</h1>
          <p className="sub">{agents.length} agents. Each one is a spec; chat, flow, and API are views of the same object.</p>
        </div>
        <span className="sp" />
        <button className="btn" onClick={onBuild}>
          New in Build
        </button>
        {firstChat ? (
          <button className="btn primary" onClick={() => onOpen(firstChat.id, "chat")}>
            Open chat
          </button>
        ) : null}
      </div>
      <div className="table-scroll">
        <table className="table">
          <thead>
            <tr>
              <th>Agent</th>
              <th>Kind</th>
              <th>Model</th>
              <th>Tools</th>
              <th>Last run</th>
              <th>State</th>
            </tr>
          </thead>
          <tbody>
            {agents.map((a) => (
              <tr
                key={a.id}
                className="clickable"
                tabIndex={0}
                onClick={() => onOpen(a.id, a.kind === "flow" ? "graph" : "chat")}
                onKeyDown={(e) => {
                  if (e.key === "Enter") onOpen(a.id, a.kind === "flow" ? "graph" : "chat");
                }}
              >
                <td>
                  <b>{a.id}</b>
                  {a.description ? <div className="cap">{a.description}</div> : null}
                </td>
                <td>{a.kind}</td>
                <td>
                  <code>
                    {a.model ? `${a.model.provider}/${a.model.name}` : status?.model.default_model || "default"}
                  </code>
                </td>
                <td className="num">{a.tools.length}</td>
                <td>{a.last_run ? relTime(a.last_run.started_at) : "never"}</td>
                <td>
                  <StateChip status={a.last_run?.status} />
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </>
  );
}

/* ---------------- Tools ---------------- */

export function ToolsView({
  notify,
  onBuild,
}: {
  notify: (msg: string, err?: boolean) => void;
  onBuild: () => void;
}) {
  const [tools, setTools] = useState<ToolRow[] | null>(null);
  const [error, setError] = useState("");
  const [form, setForm] = useState({
    name: "",
    description: "",
    params: '{"type":"object","properties":{}}',
    source: "def run(**kwargs):\n    return kwargs\n",
    example: "{}",
  });
  const [mcp, setMcp] = useState({ alias: "", config: '{"transport":"http","url":"http://localhost:8001/mcp"}' });
  const [busy, setBusy] = useState(false);

  const load = useCallback(async () => {
    try {
      setTools(await get<ToolRow[]>("/v1/tools"));
      setError("");
    } catch (e) {
      setError(errMsg(e));
    }
  }, []);
  useEffect(() => {
    load();
  }, [load]);

  async function createTool() {
    setBusy(true);
    try {
      const params = JSON.parse(form.params);
      const example = JSON.parse(form.example);
      await post("/v1/tools", { name: form.name, description: form.description, params, source: form.source, example });
      notify(`Tool ${form.name} registered.`);
      setForm({ ...form, name: "", description: "" });
      await load();
    } catch (e) {
      notify(`Create failed: ${errMsg(e)}`, true);
    } finally {
      setBusy(false);
    }
  }

  async function registerMcp() {
    setBusy(true);
    try {
      const config = JSON.parse(mcp.config);
      await post("/v1/mcp", { alias: mcp.alias, config });
      notify(`MCP server ${mcp.alias} registered.`);
      await load();
    } catch (e) {
      notify(`Register failed: ${errMsg(e)}`, true);
    } finally {
      setBusy(false);
    }
  }

  async function removeTool(name: string) {
    try {
      await del(`/v1/tools/${encodeURIComponent(name)}`);
      notify(`Tool ${name} deleted.`);
      await load();
    } catch (e) {
      notify(`Delete failed: ${errMsg(e)}`, true);
    }
  }

  return (
    <>
      <div className="pagehead">
        <div>
          <h1>Tools</h1>
          <p className="sub">
            Builtins ship with the server. Generated tools are Python functions the builder wrote and tested. MCP entries
            are servers discovered at agent build time.
          </p>
        </div>
        <span className="sp" />
        <button className="btn" onClick={onBuild}>
          Create in Build
        </button>
      </div>
      {error ? (
        <div className="alert" role="alert">
          <div>
            <b>Could not load tools</b>
            {error}
          </div>
        </div>
      ) : null}
      <div className="table-scroll">
        <table className="table">
          <thead>
            <tr>
              <th>Tool</th>
              <th>Kind</th>
              <th>Available</th>
              <th>Source</th>
              <th />
            </tr>
          </thead>
          <tbody>
            {(tools || []).map((t) => (
              <tr key={t.name}>
                <td>
                  <b>{t.name}</b>
                  {t.description ? <div className="cap">{t.description}</div> : null}
                </td>
                <td>{t.kind}</td>
                <td>{t.available ? <span className="chip ok"><span className="dot" />yes</span> : <span className="chip err"><span className="dot" />no</span>}</td>
                <td>
                  {t.source ? (
                    <details className="tool">
                      <summary>
                        source<span className="meta">{t.kind}</span>
                      </summary>
                      <pre>{`${t.source}\n\nschema ${JSON.stringify(t.params)}\n\nexample ${JSON.stringify(t.example)}`}</pre>
                    </details>
                  ) : (
                    <span className="cap">no source</span>
                  )}
                </td>
                <td>
                  {t.kind === "generated" ? (
                    <button className="btn ghost" onClick={() => removeTool(t.name)}>
                      Delete
                    </button>
                  ) : null}
                </td>
              </tr>
            ))}
            {tools && !tools.length ? (
              <tr>
                <td colSpan={5} className="cap">No tools registered.</td>
              </tr>
            ) : null}
          </tbody>
        </table>
      </div>
      <p className="cap" style={{ marginTop: 8 }}>
        Generated tools run in the server process with full privileges. That is the accepted trade for v1.
      </p>

      <div className="split" style={{ marginTop: 16 }}>
        <div className="panel">
          <header>New generated tool</header>
          <div className="body form-grid">
            <div className="field">
              <label htmlFor="tool-name">Name</label>
              <input id="tool-name" value={form.name} placeholder="lowercase.name" onChange={(e) => setForm({ ...form, name: e.target.value })} />
            </div>
            <div className="field">
              <label htmlFor="tool-desc">Description (for the model)</label>
              <input id="tool-desc" value={form.description} onChange={(e) => setForm({ ...form, description: e.target.value })} />
            </div>
            <div className="field">
              <label htmlFor="tool-params">Arguments (JSON Schema)</label>
              <textarea id="tool-params" className="mono" rows={3} value={form.params} onChange={(e) => setForm({ ...form, params: e.target.value })} />
            </div>
            <div className="field">
              <label htmlFor="tool-source">Source — defines <code>def run(**kwargs)</code></label>
              <textarea id="tool-source" className="mono" rows={6} value={form.source} onChange={(e) => setForm({ ...form, source: e.target.value })} />
            </div>
            <div className="field">
              <label htmlFor="tool-example">Example arguments (JSON, used for the registration test call)</label>
              <textarea id="tool-example" className="mono" rows={2} value={form.example} onChange={(e) => setForm({ ...form, example: e.target.value })} />
            </div>
            <div className="row-actions">
              <button className="btn primary" disabled={busy || !form.name} onClick={createTool}>
                Register tool
              </button>
            </div>
          </div>
        </div>
        <div className="panel">
          <header>Register MCP server</header>
          <div className="body form-grid">
            <div className="field">
              <label htmlFor="mcp-alias">Alias (referenced as <code>mcp:alias</code>)</label>
              <input id="mcp-alias" value={mcp.alias} placeholder="github" onChange={(e) => setMcp({ ...mcp, alias: e.target.value })} />
            </div>
            <div className="field">
              <label htmlFor="mcp-config">Config (JSON)</label>
              <textarea id="mcp-config" className="mono" rows={4} value={mcp.config} onChange={(e) => setMcp({ ...mcp, config: e.target.value })} />
            </div>
            <div className="row-actions">
              <button className="btn primary" disabled={busy || !mcp.alias} onClick={registerMcp}>
                Register MCP
              </button>
            </div>
            <p className="cap" style={{ margin: 0 }}>
              MCP servers are discovered at agent build time, not listed per tool here beyond their alias entry.
            </p>
          </div>
        </div>
      </div>
    </>
  );
}

/* ---------------- Runs ---------------- */

function eventToFrame(ev: RunEvent): FrameItem {
  const p = ev.payload || {};
  const label =
    (typeof p.node === "string" && p.node) ||
    (typeof p.tool === "string" && p.tool) ||
    ev.event;
  const note =
    ev.event === "done"
      ? "ok"
      : ev.event === "error"
        ? String(p.error || "error").slice(0, 60)
        : ev.event;
  const st: FrameItem["st"] =
    ev.event === "error" || ev.event === "tool_error" ? "err" : ev.event.endsWith("_started") || ev.event === "running" ? "run" : "done";
  return { st, label, kind: String(p.channel || p.type || ev.event), note };
}

export function RunDetail({ runId, onClose }: { runId: string; onClose?: () => void }) {
  const [run, setRun] = useState<RunRow | null>(null);
  const [frames, setFrames] = useState<FrameItem[]>([]);
  const [error, setError] = useState("");
  useEffect(() => {
    let live = true;
    (async () => {
      try {
        const [r, events] = await Promise.all([
          get<RunRow>(`/v1/runs/${runId}`),
          get<RunEvent[]>(`/v1/runs/${runId}/events`),
        ]);
        if (!live) return;
        setRun(r);
        setFrames(events.map(eventToFrame));
      } catch (e) {
        if (live) setError(errMsg(e));
      }
    })();
    return () => {
      live = false;
    };
  }, [runId]);

  if (error) return <p className="err-text" style={{ padding: 12 }}>{error}</p>;
  if (!run) return <p className="skel">Loading run…</p>;
  return (
    <div className="panel detail-panel">
      <header>
        Run <code>{run.id}</code>
        <span className="sp" />
        <StateChip status={run.status} />
        {onClose ? (
          <button className="btn ghost" onClick={onClose}>
            Close
          </button>
        ) : null}
      </header>
      <div className="body">
        <dl className="kv">
          <dt>Agent</dt>
          <dd><code>{run.agent_id}</code></dd>
          <dt>Trigger</dt>
          <dd>{run.trigger}</dd>
          <dt>Started</dt>
          <dd>{new Date(run.started_at * 1000).toLocaleString()} ({relTime(run.started_at)})</dd>
          <dt>Duration</dt>
          <dd className="num">{durLabel(run.started_at, run.ended_at)}</dd>
        </dl>
        {run.input ? (
          <>
            <h4 style={{ margin: "14px 0 4px" }} className="cap">INPUT</h4>
            <pre className="json">{run.input}</pre>
          </>
        ) : null}
        {run.output ? (
          <>
            <h4 style={{ margin: "14px 0 4px" }} className="cap">OUTPUT</h4>
            <pre className="json">{run.output}</pre>
          </>
        ) : null}
        {run.error ? (
          <>
            <h4 style={{ margin: "14px 0 4px" }} className="cap">ERROR</h4>
            <pre className="json">{run.error}</pre>
          </>
        ) : null}
      </div>
      <div>
        <TraceList frames={frames} />
      </div>
    </div>
  );
}

export function RunsTable({
  agentId,
  agents,
  notify,
}: {
  agentId?: string;
  agents: AgentSummary[];
  notify: (m: string, e?: boolean) => void;
}) {
  const [runs, setRuns] = useState<RunRow[] | null>(null);
  const [filterAgent, setFilterAgent] = useState(agentId || "");
  const [filterState, setFilterState] = useState("");
  const [selected, setSelected] = useState<string | null>(null);

  const load = useCallback(async () => {
    try {
      const q = filterAgent ? `?agent_id=${encodeURIComponent(filterAgent)}&limit=100` : "?limit=100";
      setRuns(await get<RunRow[]>(`/v1/runs${q}`));
    } catch (e) {
      notify(`Could not load runs: ${errMsg(e)}`, true);
      setRuns([]);
    }
  }, [filterAgent, notify]);
  useEffect(() => {
    load();
  }, [load]);

  const visible = (runs || []).filter((r) => !filterState || r.status === filterState);
  return (
    <>
      {!agentId ? (
        <div className="pagehead">
          <div>
            <h1>Runs</h1>
            <p className="sub">
              Every trigger lands here: chat turns, API runs, webhooks, cron. Frames are stored, so a trace replays
              without re-running.
            </p>
          </div>
          <span className="sp" />
          <select className="btn" aria-label="Filter by agent" value={filterAgent} onChange={(e) => setFilterAgent(e.target.value)}>
            <option value="">All agents</option>
            {agents.map((a) => (
              <option key={a.id} value={a.id}>
                {a.id}
              </option>
            ))}
          </select>
          <select className="btn" aria-label="Filter by state" value={filterState} onChange={(e) => setFilterState(e.target.value)}>
            <option value="">All states</option>
            <option value="ok">ok</option>
            <option value="error">failed</option>
            <option value="running">running</option>
            <option value="cancelled">cancelled</option>
          </select>
        </div>
      ) : (
        <div className="row-actions" style={{ marginBottom: 12 }}>
          <span className="sp" />
          <select className="btn" aria-label="Filter by state" value={filterState} onChange={(e) => setFilterState(e.target.value)}>
            <option value="">All states</option>
            <option value="ok">ok</option>
            <option value="error">failed</option>
            <option value="running">running</option>
            <option value="cancelled">cancelled</option>
          </select>
        </div>
      )}
      <div className="table-scroll">
        <table className="table">
          <thead>
            <tr>
              <th>Run</th>
              {!agentId ? <th>Agent</th> : null}
              <th>Trigger</th>
              <th>Started</th>
              <th>Duration</th>
              <th>State</th>
            </tr>
          </thead>
          <tbody>
            {visible.map((r) => (
              <tr
                key={r.id}
                className={`clickable${selected === r.id ? " selected" : ""}`}
                tabIndex={0}
                onClick={() => setSelected(selected === r.id ? null : r.id)}
                onKeyDown={(e) => {
                  if (e.key === "Enter") setSelected(selected === r.id ? null : r.id);
                }}
              >
                <td><code>{r.id}</code></td>
                {!agentId ? <td>{r.agent_id}</td> : null}
                <td>{r.trigger}</td>
                <td>{relTime(r.started_at)}</td>
                <td className="num">{durLabel(r.started_at, r.ended_at)}</td>
                <td>
                  <StateChip status={r.status} />
                </td>
              </tr>
            ))}
            {runs && !visible.length ? (
              <tr>
                <td colSpan={agentId ? 5 : 6} className="cap">
                  No runs yet. Use Run now, chat, or POST to /runs.
                </td>
              </tr>
            ) : null}
          </tbody>
        </table>
      </div>
      {selected ? <RunDetail runId={selected} onClose={() => setSelected(null)} /> : null}
    </>
  );
}

/* ---------------- Settings ---------------- */

export function SettingsView({
  status,
  token,
  onSaveToken,
  notify,
}: {
  status: Status | null;
  token: string;
  onSaveToken: (t: string) => void;
  notify: (m: string, e?: boolean) => void;
}) {
  const [tokenDraft, setTokenDraft] = useState(token);
  const [secrets, setSecrets] = useState<SecretRow[]>([]);
  const [secretForm, setSecretForm] = useState({ name: "", value: "", scope: "" });
  const [keys, setKeys] = useState<ApiKeyRow[]>([]);
  const [keyForm, setKeyForm] = useState({ agent_id: "", label: "" });
  const [minted, setMinted] = useState("");

  const loadExtra = useCallback(async () => {
    try {
      setSecrets(await get<SecretRow[]>("/v1/secrets"));
    } catch (e) {
      notify(`Secrets: ${errMsg(e)}`, true);
    }
    try {
      setKeys(await get<ApiKeyRow[]>("/v1/api-keys"));
    } catch {
      setKeys([]);
    }
  }, [notify]);
  useEffect(() => {
    loadExtra();
  }, [loadExtra]);

  const model = status?.model;
  const rows: [string, React.ReactNode, string][] = [
    ["AGENT0_MODEL", model ? <code>{model.default_model}</code> : <span className="cap">…</span>, "default model for new agents"],
    [
      "Provider key",
      model ? (
        model.keys[model.provider] ? (
          <span className="chip ok"><span className="dot" />set</span>
        ) : (
          <span className="chip err"><span className="dot" />missing</span>
        )
      ) : (
        <span className="cap">…</span>
      ),
      `${model?.provider || ""} key, never shown`,
    ],
    ["AGENT0_DB", status ? <code>{status.db}</code> : <span className="cap">…</span>, "specs, runs, frames, conversation state"],
    [
      "AGENT0_API_KEY",
      status ? (
        status.auth ? <span className="chip ok"><span className="dot" />required</span> : <span className="chip"><span className="dot" />open</span>
      ) : (
        <span className="cap">…</span>
      ),
      "bearer key for /v1 (or use a minted key below)",
    ],
    [
      "Generated tools",
      status ? (status.generated_tools_allowed ? "allowed, in process" : "disabled") : <span className="cap">…</span>,
      "builder-written Python tools",
    ],
  ];

  async function addSecret() {
    try {
      await post("/v1/secrets", secretForm);
      notify(`Secret ${secretForm.name} saved.`);
      setSecretForm({ name: "", value: "", scope: "" });
      await loadExtra();
    } catch (e) {
      notify(`Save failed: ${errMsg(e)}`, true);
    }
  }
  async function removeSecret(name: string) {
    try {
      await del(`/v1/secrets/${encodeURIComponent(name)}`);
      await loadExtra();
    } catch (e) {
      notify(`Delete failed: ${errMsg(e)}`, true);
    }
  }
  async function mintKey() {
    try {
      const q = new URLSearchParams({ agent_id: keyForm.agent_id, label: keyForm.label });
      const out = await post<{ id: string; token: string }>(`/v1/api-keys?${q.toString()}`);
      setMinted(out.token);
      await loadExtra();
    } catch (e) {
      notify(`Mint failed: ${errMsg(e)}`, true);
    }
  }
  async function removeKey(id: string) {
    try {
      await del(`/v1/api-keys/${encodeURIComponent(id)}`);
      await loadExtra();
    } catch (e) {
      notify(`Delete failed: ${errMsg(e)}`, true);
    }
  }

  return (
    <>
      <div className="pagehead">
        <div>
          <h1>Settings</h1>
          <p className="sub">agent0 reads configuration from the environment. Change it, restart the service, reload this page.</p>
        </div>
      </div>
      <div className="table-scroll">
        <table className="table">
          <thead>
            <tr>
              <th>Variable</th>
              <th>Value</th>
              <th>Notes</th>
            </tr>
          </thead>
          <tbody>
            {rows.map(([k, v, n]) => (
              <tr key={k}>
                <td><code>{k}</code></td>
                <td>{v}</td>
                <td className="cap">{n}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      <div className="split" style={{ marginTop: 16 }}>
        <div className="panel">
          <header>Runtime</header>
          <div className="body">
            <dl className="kv">
              <dt>CrewAI</dt>
              <dd className="num">1.15.51 (pinned)</dd>
              <dt>Agents</dt>
              <dd className="num">{status?.counts.agents ?? "…"}</dd>
              <dt>Tools</dt>
              <dd className="num">{status?.counts.tools ?? "…"}</dd>
              <dt>Workers</dt>
              <dd className="num">1</dd>
            </dl>
            <h4 style={{ margin: "16px 0 6px" }} className="cap">MODEL PROVIDER KEYS</h4>
            {model ? (
              <ul className="list">
                {Object.entries(model.keys).map(([p, present]) => (
                  <li key={p}>
                    <code>{p.toUpperCase()}_API_KEY</code>
                    <span className="sp" />
                    {present ? (
                      <span className="chip ok"><span className="dot" />set</span>
                    ) : (
                      <span className="chip"><span className="dot" />missing</span>
                    )}
                  </li>
                ))}
              </ul>
            ) : (
              <p className="cap">…</p>
            )}
          </div>
          <header>API token for this browser</header>
          <div className="body form-grid">
            <div className="field">
              <label htmlFor="api-token">Bearer token (stored locally, sent to /v1)</label>
              <input
                id="api-token"
                type="password"
                value={tokenDraft}
                placeholder="ag_live_… or AGENT0_API_KEY"
                onChange={(e) => setTokenDraft(e.target.value)}
              />
            </div>
            <div className="row-actions">
              <button
                className="btn primary"
                onClick={() => {
                  onSaveToken(tokenDraft.trim());
                  notify(tokenDraft.trim() ? "Token saved for this browser." : "Token cleared.");
                }}
              >
                Save token
              </button>
            </div>
            <p className="cap" style={{ margin: 0 }}>
              Leave empty when the server runs without auth. A 401 from the API means this needs the server key.
            </p>
          </div>
        </div>

        <div style={{ display: "grid", gap: 16 }}>
          <div className="panel">
            <header>Secrets</header>
            <div className="body">
              {secrets.length ? (
                <ul className="list">
                  {secrets.map((s) => (
                    <li key={s.name}>
                      <code>{s.name}</code>
                      {s.scope ? <span className="cap">scope {s.scope}</span> : null}
                      <span className="sp" />
                      <span className="cap">{relTime(s.updated_at)}</span>
                      <button className="btn ghost" onClick={() => removeSecret(s.name)}>
                        Delete
                      </button>
                    </li>
                  ))}
                </ul>
              ) : (
                <p className="cap" style={{ marginTop: 0 }}>No secrets stored. Flow nodes reference secrets by name.</p>
              )}
              <div className="keyadd">
                <input aria-label="Secret name" placeholder="NAME" value={secretForm.name} onChange={(e) => setSecretForm({ ...secretForm, name: e.target.value })} />
                <input aria-label="Secret value" type="password" placeholder="value" value={secretForm.value} onChange={(e) => setSecretForm({ ...secretForm, value: e.target.value })} />
                <input aria-label="Secret scope" placeholder="scope (optional)" value={secretForm.scope} onChange={(e) => setSecretForm({ ...secretForm, scope: e.target.value })} />
              </div>
              <div className="row-actions" style={{ marginTop: 8 }}>
                <button className="btn" disabled={!secretForm.name || !secretForm.value} onClick={addSecret}>
                  Add secret
                </button>
              </div>
              <p className="cap">Names must be UPPER_SNAKE. Values are never shown again.</p>
            </div>
          </div>

          <div className="panel">
            <header>API keys</header>
            <div className="body">
              {keys.length ? (
                <ul className="list">
                  {keys.map((k) => (
                    <li key={k.id}>
                      <code>{k.id}</code>
                      <span className="cap">{k.agent_id || "all agents"}{k.label ? ` · ${k.label}` : ""}</span>
                      <span className="sp" />
                      <span className="cap">{relTime(k.created_at)}</span>
                      <button className="btn ghost" onClick={() => removeKey(k.id)}>
                        Delete
                      </button>
                    </li>
                  ))}
                </ul>
              ) : (
                <p className="cap" style={{ marginTop: 0 }}>No minted keys. The env key (if set) still applies.</p>
              )}
              <div className="keyadd">
                <input aria-label="Key agent" placeholder="agent id (optional)" value={keyForm.agent_id} onChange={(e) => setKeyForm({ ...keyForm, agent_id: e.target.value })} />
                <input aria-label="Key label" placeholder="label" value={keyForm.label} onChange={(e) => setKeyForm({ ...keyForm, label: e.target.value })} />
                <button className="btn" onClick={mintKey}>
                  Mint key
                </button>
              </div>
              {minted ? (
                <div style={{ marginTop: 10 }}>
                  <p className="cap" style={{ margin: "0 0 4px" }}>New key (shown once):</p>
                  <div className="row-actions">
                    <code>{minted}</code>
                    <button className="copy" onClick={() => navigator.clipboard?.writeText(minted).catch(() => {})}>
                      Copy
                    </button>
                  </div>
                </div>
              ) : null}
            </div>
          </div>
        </div>
      </div>
    </>
  );
}
