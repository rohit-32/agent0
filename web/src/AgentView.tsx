import { useCallback, useEffect, useRef, useState } from "react";
import { ApiError, del, get, post, put, relTime } from "./api";
import type { AgentDetail, RunEvent, RunRow, SessionSummary, Status } from "./types";
import { ChatRows, Composer, TraceList, useChatTurn } from "./chat";
import { FlowGraph, specToGraph, type NodeState } from "./graph";
import { RunsTable } from "./views";

function errMsg(e: unknown): string {
  return e instanceof ApiError ? e.message : String(e);
}

interface AgentViewProps {
  agentId: string;
  tab: string;
  onTab: (tab: string) => void;
  status: Status | null;
  agents: { id: string }[];
  notify: (m: string, e?: boolean) => void;
  onAuthError: (m: string) => void;
  onOpenAgent: (id: string, tab?: string) => void;
  onChanged: () => void;
  onDeleted: () => void;
}

export function AgentView(props: AgentViewProps) {
  const { agentId, tab, onTab, status, notify, onAuthError, onOpenAgent, onChanged, onDeleted } = props;
  const [detail, setDetail] = useState<AgentDetail | null>(null);
  const [error, setError] = useState("");
  const [confirmDelete, setConfirmDelete] = useState(false);

  const load = useCallback(async () => {
    try {
      setDetail(await get<AgentDetail>(`/v1/agents/${agentId}`));
      setError("");
    } catch (e) {
      setError(errMsg(e));
    }
  }, [agentId]);
  useEffect(() => {
    setDetail(null);
    load();
  }, [load]);

  const spec = detail?.spec;
  const tabs: [string, string][] =
    spec?.kind === "flow"
      ? [["graph", "Graph"], ["spec", "Spec"], ["test", "Test"], ["api", "API"], ["runs", "Runs"]]
      : [["chat", "Chat"], ["spec", "Spec"], ["api", "API"], ["runs", "Runs"]];
  const activeTab = tabs.some(([id]) => id === tab) ? tab : tabs[0][0];

  async function duplicate() {
    if (!detail) return;
    const base = `${agentId}-copy`;
    let id = base;
    let n = 2;
    const existing = new Set(props.agents.map((a) => a.id));
    while (existing.has(id)) id = `${base}-${n++}`;
    try {
      await post("/v1/agents", { spec: { ...detail.spec, id } });
      notify(`Duplicated as ${id}.`);
      onChanged();
      onOpenAgent(id, detail.spec.kind === "flow" ? "graph" : "chat");
    } catch (e) {
      notify(`Duplicate failed: ${errMsg(e)}`, true);
    }
  }

  async function remove() {
    try {
      await del(`/v1/agents/${agentId}`);
      notify(`Agent ${agentId} deleted.`);
      onDeleted();
    } catch (e) {
      notify(`Delete failed: ${errMsg(e)}`, true);
    }
  }

  if (error && !detail)
    return (
      <div className="empty">
        <h2>Could not load {agentId}</h2>
        <p>{error}</p>
        <button className="btn" onClick={load}>
          Retry
        </button>
      </div>
    );
  if (!detail || !spec) return <p className="skel">Loading agent…</p>;

  const modelStr = spec.model ? `${spec.model.provider}/${spec.model.name}` : status?.model.default_model || "default";

  return (
    <>
      <div className="pagehead">
        <div>
          <h1>{agentId}</h1>
          {spec.description ? <p className="sub">{spec.description}</p> : null}
        </div>
        <span className="sp" />
        <button className="btn" onClick={duplicate}>
          Duplicate
        </button>
        {confirmDelete ? (
          <>
            <button className="btn" style={{ color: "var(--error)", borderColor: "var(--error)" }} onClick={remove}>
              Confirm delete
            </button>
            <button className="btn ghost" onClick={() => setConfirmDelete(false)}>
              Keep
            </button>
          </>
        ) : (
          <button className="btn ghost" onClick={() => setConfirmDelete(true)}>
            Delete
          </button>
        )}
        <button
          className="btn primary"
          onClick={() => onTab(spec.kind === "flow" ? "test" : "chat")}
        >
          Run now
        </button>
      </div>
      <div className="tabs" role="tablist" aria-label="Agent sections">
        {tabs.map(([id, label]) => (
          <button key={id} role="tab" aria-selected={activeTab === id} onClick={() => onTab(id)}>
            {label}
          </button>
        ))}
      </div>

      {activeTab === "chat" && spec.kind === "chat" ? (
        <ChatTab agentId={agentId} detail={detail} status={status} onAuthError={onAuthError} />
      ) : null}
      {activeTab === "spec" ? <SpecTab agentId={agentId} detail={detail} status={status} onSaved={() => { load(); onChanged(); }} notify={notify} /> : null}
      {activeTab === "graph" && spec.kind === "flow" ? <GraphTab agentId={agentId} spec={spec} /> : null}
      {activeTab === "test" && spec.kind === "flow" ? <TestTab agentId={agentId} spec={spec} notify={notify} onAuthError={onAuthError} /> : null}
      {activeTab === "api" ? <ApiTab agentId={agentId} kind={spec.kind} modelStr={modelStr} status={status} /> : null}
      {activeTab === "runs" ? <RunsTable agentId={agentId} agents={props.agents as any} notify={notify} /> : null}
    </>
  );
}

/* ---------------- Chat tab ---------------- */

function ChatTab({
  agentId,
  detail,
  status,
  onAuthError,
}: {
  agentId: string;
  detail: AgentDetail;
  status: Status | null;
  onAuthError: (m: string) => void;
}) {
  const [sessionId, setSessionId] = useState<string | null>(null);
  const [sessions, setSessions] = useState<SessionSummary[]>([]);
  const [rtab, setRtab] = useState<"trace" | "tools" | "model">("trace");
  const initRef = useRef<string | null>(null);

  const loadSessions = useCallback(async () => {
    try {
      setSessions(await get<SessionSummary[]>(`/v1/sessions?agent_id=${encodeURIComponent(agentId)}`));
    } catch {
      setSessions([]);
    }
  }, [agentId]);

  const chat = useChatTurn({
    endpoint: `/v1/agents/${agentId}/chat`,
    sessionId,
    onSessionId: (id) => setSessionId(id),
    onAuthError,
    onEvent: (ev) => {
      if (ev.event === "done" || ev.event === "error") loadSessions();
    },
  });

  // pick the most recent session once per agent
  useEffect(() => {
    if (initRef.current === agentId) return;
    initRef.current = agentId;
    (async () => {
      await loadSessions();
      try {
        const list = await get<SessionSummary[]>(`/v1/sessions?agent_id=${encodeURIComponent(agentId)}`);
        if (list.length) {
          setSessionId(list[0].id);
          await chat.loadHistory(list[0].id);
        }
      } catch {
        /* no sessions yet */
      }
    })();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [agentId]);

  async function pickSession(id: string) {
    if (chat.sending) return;
    setSessionId(id);
    await chat.loadHistory(id);
  }

  function newSession() {
    if (chat.sending) return;
    setSessionId(null);
    chat.setRows([]);
    chat.setFrames([
      { st: "run", label: "new session", kind: "flow", note: "started" },
      { st: "done", label: "new session", kind: "flow", note: "ok" },
    ]);
  }

  const spec = detail.spec;
  const provider = spec.model?.provider || status?.model.provider || "openai";
  const keyPresent = status ? status.model.keys[provider] : undefined;

  return (
    <div className="window" role="group" aria-label={`Chat with ${agentId}`}>
      <div className="win-head">
        <span className="win-title">{agentId}</span>
        <span className="chip">
          <span className="dot" />
          session {sessionId || "(new)"}
        </span>
        {chat.sending ? (
          <span className="chip warn">
            <span className="dot" />
            streaming
          </span>
        ) : null}
        <span className="sp" />
        <button className="btn ghost" onClick={newSession} disabled={chat.sending}>
          New session
        </button>
      </div>
      <div className="win-body">
        <aside className="pane left" aria-label="Sessions">
          <div className="pane-head">Sessions</div>
          <ul className="sessions">
            {sessions.map((s) => (
              <li key={s.id}>
                <button aria-current={s.id === sessionId} onClick={() => pickSession(s.id)}>
                  <span className="t">{s.title}</span>
                  <span className="w">
                    {s.id} · {relTime(s.updated_at)}
                  </span>
                </button>
              </li>
            ))}
            {!sessions.length ? <li className="chat-empty">No sessions yet. Send a message to start one.</li> : null}
          </ul>
        </aside>
        <section className="pane center">
          <div className="stream" ref={chat.streamRef} aria-live="polite">
            <ChatRows rows={chat.rows} />
          </div>
          <Composer placeholder={`Message ${agentId}`} sending={chat.sending} onSend={chat.send} onStop={chat.stop} />
        </section>
        <aside className="pane right" aria-label="Inspector">
          <div className="tabs mini" role="tablist">
            {(["trace", "tools", "model"] as const).map((id) => (
              <button key={id} role="tab" aria-selected={rtab === id} onClick={() => setRtab(id)} style={{ textTransform: "capitalize" }}>
                {id}
              </button>
            ))}
          </div>
          <div className="pane-body">
            {rtab === "trace" ? <TraceList frames={chat.frames} /> : null}
            {rtab === "tools" ? (
              <>
                <ul className="list" style={{ padding: "0 12px" }}>
                  {(spec.tools || []).map((name: string) => {
                    const resolved = detail.resolved_tools.includes(name);
                    return (
                      <li key={name}>
                        <code>{name}</code>
                        <span className="sp" />
                        {resolved ? (
                          <span className="chip ok"><span className="dot" />resolved</span>
                        ) : (
                          <span className="chip err"><span className="dot" />missing</span>
                        )}
                      </li>
                    );
                  })}
                  {!(spec.tools || []).length ? <li className="cap">No tools in this spec.</li> : null}
                </ul>
                <p className="cap" style={{ padding: "10px 12px" }}>
                  Tools come from the spec. Add one in Build and the agent picks it up on the next turn.
                </p>
              </>
            ) : null}
            {rtab === "model" ? (
              <div className="body" style={{ padding: 12 }}>
                <dl className="kv">
                  <dt>Model</dt>
                  <dd><code>{spec.model ? `${spec.model.provider}/${spec.model.name}` : status?.model.default_model}</code></dd>
                  <dt>Temperature</dt>
                  <dd className="num">{spec.model?.temperature ?? "server default"}</dd>
                  <dt>Max iterations</dt>
                  <dd className="num">{spec.limits?.max_iterations ?? 12}</dd>
                  <dt>Timeout</dt>
                  <dd className="num">{spec.limits?.timeout_s ?? 120}s</dd>
                  <dt>Session</dt>
                  <dd><code>{sessionId || "(new)"}</code></dd>
                  <dt>Provider key</dt>
                  <dd>
                    {keyPresent === undefined ? (
                      <span className="cap">unknown</span>
                    ) : keyPresent ? (
                      <span className="chip ok"><span className="dot" />present</span>
                    ) : (
                      <span className="chip err"><span className="dot" />missing</span>
                    )}
                  </dd>
                </dl>
              </div>
            ) : null}
          </div>
        </aside>
      </div>
    </div>
  );
}

/* ---------------- Spec tab ---------------- */

function SpecTab({
  agentId,
  detail,
  status,
  onSaved,
  notify,
}: {
  agentId: string;
  detail: AgentDetail;
  status: Status | null;
  onSaved: () => void;
  notify: (m: string, e?: boolean) => void;
}) {
  const [text, setText] = useState(JSON.stringify(detail.spec, null, 2));
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const spec = detail.spec;
  const provider = spec.model?.provider || status?.model.provider || "openai";
  const totalTools = (spec.tools || []).length;
  const resolved = detail.resolved_tools.filter((t) => t.startsWith("mcp:") || (spec.tools || []).includes(t)).length;

  async function save() {
    setBusy(true);
    try {
      const parsed = JSON.parse(text);
      await put("/v1/agents", { spec: parsed });
      notify("Spec saved.");
      setError("");
      onSaved();
    } catch (e) {
      setError(e instanceof SyntaxError ? `JSON: ${e.message}` : errMsg(e));
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="split">
      <div>
        <div className="panel">
          <header>
            Spec (JSON)
            <span className="sp" />
            <button className="copy" onClick={() => navigator.clipboard?.writeText(text).catch(() => {})}>
              Copy
            </button>
            <button className="btn primary" disabled={busy} onClick={save} style={{ marginLeft: 8 }}>
              Save spec
            </button>
          </header>
          <div className="body">
            <textarea
              className="spec-ed"
              aria-label={`Spec for ${agentId}`}
              spellCheck={false}
              value={text}
              onChange={(e) => setText(e.target.value)}
            />
            {error ? (
              <p className="err-text" role="alert" style={{ marginTop: 8 }}>{error}</p>
            ) : (
              <p className="cap" style={{ marginTop: 8 }}>
                Saving validates against the spec schema and tool registry, and rebuilds the agent. YAML specs from
                files are accepted by the API too; this editor speaks JSON.
              </p>
            )}
          </div>
        </div>
      </div>
      <div className="panel">
        <header>Validation</header>
        <div className="body">
          <dl className="kv">
            <dt>Schema</dt>
            <dd>
              <span className="chip ok"><span className="dot" />version {spec.version ?? 1} valid</span>
            </dd>
            <dt>Tools resolved</dt>
            <dd className="num">
              {resolved} of {totalTools}
            </dd>
            <dt>Missing tools</dt>
            <dd>{detail.missing_tools.length ? detail.missing_tools.join(", ") : <span className="cap">none</span>}</dd>
            <dt>Model key</dt>
            <dd>
              {status ? (
                status.model.keys[provider] ? (
                  <span className="chip ok"><span className="dot" />present</span>
                ) : (
                  <span className="chip err"><span className="dot" />missing</span>
                )
              ) : (
                <span className="cap">unknown</span>
              )}
            </dd>
            <dt>Stored version</dt>
            <dd className="num">{detail.version}</dd>
          </dl>
        </div>
        <header>Last change</header>
        <div className="body">
          <p className="cap" style={{ margin: 0 }}>
            Version {detail.version} in the store. Saved above, it becomes version {detail.version + 1}.
          </p>
        </div>
      </div>
    </div>
  );
}

/* ---------------- Graph tab ---------------- */

function GraphTab({ agentId, spec }: { agentId: string; spec: Record<string, any> }) {
  const [states, setStates] = useState<Record<string, NodeState>>({});
  const [trace, setTrace] = useState<{ id: string; type: string; st: NodeState; note: string }[]>([]);
  const [lastRun, setLastRun] = useState<RunRow | null>(null);

  useEffect(() => {
    let live = true;
    (async () => {
      try {
        const runs = await get<RunRow[]>(`/v1/runs?agent_id=${encodeURIComponent(agentId)}&limit=1`);
        const run = runs[0] || null;
        if (!live) return;
        setLastRun(run);
        if (!run) return;
        const events = await get<RunEvent[]>(`/v1/runs/${run.id}/events`);
        if (!live) return;
        const st: Record<string, NodeState> = {};
        const order: string[] = [];
        for (const ev of events) {
          const node = ev.payload?.node;
          if (!node) continue;
          if (!order.includes(node)) order.push(node);
          if (ev.event === "node_start") st[node] = "run";
          else if (ev.event === "node_end") st[node] = "done";
          else if (ev.event === "error" || ev.event === "tool_error") st[node] = "err";
        }
        // a finished ok run leaves started nodes done
        if (st[node0(order)] === "run" && run.status === "ok") order.forEach((n) => (st[n] = "done"));
        setStates(st);
        const typeById: Record<string, string> = Object.fromEntries((spec.nodes || []).map((n: any) => [n.id, n.type]));
        setTrace(
          order.map((id) => ({
            id,
            type: typeById[id] || "",
            st: st[id] || "",
            note: st[id] === "done" ? "ok" : st[id] === "run" ? "running" : st[id] === "err" ? "failed" : "queued",
          })),
        );
      } catch {
        /* graph still renders from the spec */
      }
    })();
    return () => {
      live = false;
    };
  }, [agentId, spec]);

  function node0(order: string[]): string {
    return order[0] || "";
  }

  const { nodes, edges, edgeLabels } = specToGraph(spec);
  return (
    <>
      <div className="canvas">
        <FlowGraph nodes={nodes} edges={edges} edgeLabels={edgeLabels} states={states} />
      </div>
      {trace.length ? (
        <ul className="trace" aria-label="Node trace" style={{ marginTop: 14 }}>
          {trace.map((t) => (
            <li key={t.id}>
              <span className={`st ${t.st === "done" ? "done" : t.st === "run" ? "run" : t.st === "err" ? "err" : ""}`} />
              <span>
                <b>{t.id}</b> <span className="cap">{t.type}</span>
              </span>
              <span className="cap">{t.note}</span>
              <span className="dur" />
            </li>
          ))}
        </ul>
      ) : null}
      <p className="cap" style={{ marginTop: 10 }}>
        {lastRun
          ? `Run ${lastRun.id}, triggered by ${lastRun.trigger}. This is a stored run. Configure nodes in Spec or Build.`
          : "No runs yet. Run the flow from the Test tab to see node states here."}
      </p>
    </>
  );
}

/* ---------------- Test tab ---------------- */

function TestTab({
  agentId,
  spec,
  notify,
  onAuthError,
}: {
  agentId: string;
  spec: Record<string, any>;
  notify: (m: string, e?: boolean) => void;
  onAuthError: (m: string) => void;
}) {
  const inputNode = (spec.nodes || []).find((n: any) => n.type === "input");
  const initial = inputNode?.payload && Object.keys(inputNode.payload).length ? JSON.stringify(inputNode.payload, null, 2) : "{}";
  const [text, setText] = useState(initial);
  const [result, setResult] = useState<any>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  async function run() {
    let input: any;
    try {
      input = JSON.parse(text);
    } catch (e) {
      setError(`Input is not valid JSON: ${(e as Error).message}`);
      return;
    }
    setBusy(true);
    setError("");
    setResult(null);
    try {
      const out = await post<any>(`/v1/agents/${agentId}/runs`, { input });
      setResult(out);
      if (out.status !== "ok") setError(out.error || `run ended ${out.status}`);
    } catch (e) {
      if (e instanceof ApiError && e.status === 401) onAuthError(e.message);
      setError(errMsg(e));
      notify(`Run failed: ${errMsg(e)}`, true);
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="split">
      <div className="panel">
        <header>Sample input</header>
        <div className="body">
          <textarea className="spec-ed" style={{ minHeight: 140 }} aria-label="Sample input JSON" spellCheck={false} value={text} onChange={(e) => setText(e.target.value)} />
        </div>
        <header>Result</header>
        <pre className="json">
          {result ? JSON.stringify(result, null, 2) : error ? error : "No run yet."}
        </pre>
      </div>
      <div className="panel">
        <header>Run</header>
        <div className="body">
          <button className="btn primary" disabled={busy} onClick={run}>
            {busy ? "Running…" : "Run with sample"}
          </button>
          <p className="cap" style={{ margin: "10px 0 0" }}>
            Runs the flow synchronously and returns the final state. Use Graph for the per-node trace of a stored run.
          </p>
          {error ? (
            <p className="err-text" role="alert" style={{ marginTop: 10 }}>{error}</p>
          ) : null}
        </div>
      </div>
    </div>
  );
}

/* ---------------- API tab ---------------- */

function ApiTab({ agentId, kind, modelStr, status }: { agentId: string; kind: string; modelStr: string; status: Status | null }) {
  const [keyCount, setKeyCount] = useState<number | null>(null);
  useEffect(() => {
    get<any[]>("/v1/api-keys")
      .then((keys) => setKeyCount(keys.length))
      .catch(() => setKeyCount(null));
  }, []);
  const origin = typeof window !== "undefined" ? window.location.origin : "http://localhost:8000";
  const chatCurl = `curl -N -X POST ${origin}/v1/agents/${agentId}/chat \\
  -H "Authorization: Bearer $AGENT0_API_KEY" \\
  -H "Content-Type: application/json" \\
  -d '{"message":"Where is order 4412?","session_id":"s_9f2"}'`;
  const runCurl = `curl -X POST ${origin}/v1/agents/${agentId}/runs \\
  -H "Authorization: Bearer $AGENT0_API_KEY" \\
  -H "Content-Type: application/json" \\
  -d '{"input":{"email":"a@acme.io"}}'`;
  return (
    <div className="split">
      <div className="panel">
        <header>
          {kind === "chat" ? "Chat, streaming" : "Run, synchronous"}
          <span className="sp" />
          <button className="copy" onClick={() => navigator.clipboard?.writeText(kind === "chat" ? chatCurl : runCurl).catch(() => {})}>
            Copy
          </button>
        </header>
        <pre>{kind === "chat" ? chatCurl : runCurl}</pre>
        {kind === "chat" ? (
          <>
            <header>Run, synchronous</header>
            <pre>{`POST /v1/agents/${agentId}/runs\n{"input":"...","timeout_s":60}\n\n→ 400 for chat agents; use /chat. OpenAI-compatible shim: POST /v1/chat/completions with model "${agentId}".`}</pre>
          </>
        ) : (
          <>
            <header>Webhook</header>
            <pre>{`POST /v1/hooks/${agentId}\n{"email":"a@acme.io"}\n\n→ {"run_id":"run_…"}  (async; replay frames from /v1/runs/{id}/events)`}</pre>
          </>
        )}
      </div>
      <div className="panel">
        <header>Endpoints</header>
        <ul className="list" style={{ padding: "0 12px" }}>
          {kind === "chat" ? (
            <li><code>POST /v1/agents/{agentId}/chat</code><span className="sp" /><span className="cap">SSE</span></li>
          ) : null}
          <li><code>POST /v1/agents/{agentId}/runs</code><span className="sp" /><span className="cap">JSON</span></li>
          <li><code>GET /v1/runs/{"{id}"}/events</code><span className="sp" /><span className="cap">replay</span></li>
          {kind === "flow" ? (
            <li><code>POST /v1/hooks/{agentId}</code><span className="sp" /><span className="cap">webhook</span></li>
          ) : null}
          <li><code>GET /v1/agents/{agentId}</code><span className="sp" /><span className="cap">spec</span></li>
        </ul>
        <header>Access</header>
        <div className="body">
          <dl className="kv">
            <dt>Model</dt>
            <dd><code>{modelStr}</code></dd>
            <dt>Auth</dt>
            <dd>{status?.auth ? "bearer required" : "open (no key set)"}</dd>
            <dt>Minted keys</dt>
            <dd className="num">{keyCount ?? "…"}</dd>
          </dl>
          <p className="cap" style={{ margin: "10px 0 0" }}>
            Send <code>Authorization: Bearer $AGENT0_API_KEY</code>. Mint per-agent keys in Settings.
          </p>
        </div>
      </div>
    </div>
  );
}
