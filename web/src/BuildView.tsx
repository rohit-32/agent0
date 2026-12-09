import { useCallback, useEffect, useRef, useState } from "react";
import { del, get, post } from "./api";
import type { DraftStatus } from "./types";
import { ChatRows, Composer, useChatTurn } from "./chat";
import { FlowGraph, specToGraph } from "./graph";

const BUILDER_SESSION_KEY = "agent0_builder_session";

function newBuilderSession(): string {
  return `s_b_${Date.now().toString(36)}${Math.random().toString(36).slice(2, 8)}`;
}

function errMsg(e: unknown): string {
  return e instanceof Error ? e.message : String(e);
}

export function BuildView({
  notify,
  onAuthError,
  onSavedAgent,
  statusModel,
}: {
  notify: (m: string, e?: boolean) => void;
  onAuthError: (m: string) => void;
  onSavedAgent: (id: string, tab: string) => void;
  statusModel: string | null;
}) {
  const [sessionId, setSessionId] = useState<string>(() => {
    const saved = localStorage.getItem(BUILDER_SESSION_KEY);
    if (saved) return saved;
    const fresh = newBuilderSession();
    localStorage.setItem(BUILDER_SESSION_KEY, fresh);
    return fresh;
  });
  const [tab, setTab] = useState<"chat" | "graph" | "spec" | "checks">("chat");
  const [draft, setDraft] = useState<DraftStatus | null>(null);
  const [selectedNode, setSelectedNode] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const initRef = useRef(false);

  const refreshDraft = useCallback(async (sid: string) => {
    try {
      setDraft(await get<DraftStatus>(`/v1/builder/${sid}/draft`));
    } catch {
      /* draft endpoint unreachable; chat will surface errors */
    }
  }, []);

  const chat = useChatTurn({
    endpoint: "/v1/builder/chat",
    sessionId,
    onSessionId: (id) => {
      setSessionId(id);
      localStorage.setItem(BUILDER_SESSION_KEY, id);
    },
    onAuthError,
    onEvent: (ev) => {
      if (ev.event === "draft") setDraft(ev.data as DraftStatus);
      if (ev.event === "done" || ev.event === "error") refreshDraft(sessionId);
    },
  });

  useEffect(() => {
    if (initRef.current) return;
    initRef.current = true;
    refreshDraft(sessionId);
    chat.loadHistory(sessionId);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [sessionId]);

  async function resetDraft() {
    try {
      const fresh = newBuilderSession();
      await del(`/v1/builder/${sessionId}/draft`);
      localStorage.setItem(BUILDER_SESSION_KEY, fresh);
      setSessionId(fresh);
      setDraft(null);
      setSelectedNode(null);
      chat.setRows([]);
      chat.setFrames([]);
      notify("Draft reset. Start a new description.");
    } catch (e) {
      notify(`Reset failed: ${errMsg(e)}`, true);
    }
  }

  async function save() {
    setSaving(true);
    try {
      const out = await post<{ id: string }>(`/v1/builder/${sessionId}/save`);
      notify(`Saved agent ${out.id}.`);
      const kind = draft?.spec?.kind;
      onSavedAgent(out.id, kind === "flow" ? "graph" : "chat");
    } catch (e) {
      notify(`Save failed: ${errMsg(e)}`, true);
    } finally {
      setSaving(false);
    }
  }

  const spec = draft?.spec || null;
  const nodeCount = spec?.nodes?.length || 0;
  const canSave = !!draft?.can_save;
  const chip = canSave
    ? <span className="chip ok"><span className="dot" />ready to save</span>
    : <span className="chip warn"><span className="dot" />draft</span>;

  const { nodes, edges, edgeLabels } = specToGraph(spec);
  const selectedSpecNode = selectedNode ? (spec?.nodes || []).find((n: any) => n.id === selectedNode) : null;

  const checks: { label: string; st: "ok" | "err" | "todo"; note: string }[] = [
    {
      label: "Schema",
      st: !spec ? "todo" : draft?.valid ? "ok" : "err",
      note: !spec ? "no draft yet" : draft?.valid ? "valid" : draft?.error || "invalid",
    },
    {
      label: "Tools resolve",
      st: !spec ? "todo" : draft && draft.missing_tools.length === 0 ? "ok" : "err",
      note: !spec ? "no draft yet" : draft && draft.missing_tools.length === 0 ? "all pass" : `missing: ${(draft?.missing_tools || []).join(", ")}`,
    },
    {
      label: "Test run",
      st: !spec ? "todo" : spec.kind === "chat" ? "ok" : draft?.tested ? "ok" : "todo",
      note: !spec ? "no draft yet" : spec.kind === "chat" ? "chat drafts save without one" : draft?.tested ? "passed" : "not run",
    },
    {
      label: "Trigger",
      st: !spec ? "todo" : spec.kind === "chat" ? "ok" : spec.trigger ? "ok" : "todo",
      note: !spec ? "no draft yet" : spec.kind === "chat" ? "n/a for chat" : spec.trigger ? `${spec.trigger.type} ${spec.trigger.cron || ""}`.trim() : "none",
    },
  ];

  return (
    <>
      <div className="pagehead">
        <div>
          <h1>Build</h1>
          <p className="sub">
            Describe the agent. The builder writes the spec, adds nodes to the graph, and runs it once before anything is
            saved.
          </p>
        </div>
        <span className="sp" />
        {chip}
        <button className="btn" onClick={resetDraft} disabled={chat.sending}>
          Reset draft
        </button>
        <button className="btn primary" disabled={!canSave || saving} onClick={save}>
          {saving ? "Saving…" : "Save agent"}
        </button>
      </div>
      {!statusModel ? (
        <div className="alert" role="alert">
          <div>
            <b>No model key set</b>
            Set <code>AGENT0_MODEL</code> and the provider key, then restart. The builder cannot test anything until a
            provider responds.
          </div>
        </div>
      ) : null}

      <div className="build">
        <div className="tabs" role="tablist" aria-label="Build sections">
          {(
            [
              ["chat", "Chat", ""],
              ["graph", "Graph", nodeCount ? String(nodeCount) : ""],
              ["spec", "Spec", ""],
              ["checks", "Checks", ""],
            ] as [typeof tab, string, string][]
          ).map(([id, label, n]) => (
            <button key={id} role="tab" aria-selected={tab === id} onClick={() => setTab(id)}>
              {label}
              {n ? <b>{n}</b> : null}
            </button>
          ))}
        </div>
        <div className="build-body">
          {tab === "chat" ? (
            <>
              <div className="stream" ref={chat.streamRef} aria-live="polite">
                <ChatRows rows={chat.rows} />
              </div>
              <Composer
                placeholder="Describe the agent, or ask for a change"
                sending={chat.sending}
                onSend={chat.send}
                onStop={chat.stop}
              />
              <div className="hint" style={{ paddingBottom: 10 }}>
                Nothing is saved until the spec validates, every tool passes its test, and one test run succeeds.
              </div>
            </>
          ) : null}

          {tab === "graph" ? (
            spec && spec.kind === "flow" ? (
              <div className="graph-split">
                <div className="build-scroll">
                  <div className="vtrigger">
                    {spec.trigger ? (
                      <>
                        trigger <code>{spec.trigger.cron || spec.trigger.type}</code>
                      </>
                    ) : (
                      "trigger none yet"
                    )}
                  </div>
                  <div className="canvas" style={{ border: 0, padding: 0 }}>
                    <FlowGraph
                      nodes={nodes}
                      edges={edges}
                      edgeLabels={edgeLabels}
                      selected={selectedNode}
                      onSelect={(id) => setSelectedNode(id === selectedNode ? null : id)}
                    />
                  </div>
                  <p className="cap">
                    Draft graph from the builder spec. Select a node to inspect it. Edit the spec in the Spec tab or by
                    asking the builder for a change.
                  </p>
                </div>
                <aside className="insp" aria-label="Node inspector">
                  <div className="insp-head">
                    <b>Node</b>
                    <span className="sp" />
                    {selectedSpecNode ? (
                      <button className="btn ghost" onClick={() => setSelectedNode(null)}>
                        Close
                      </button>
                    ) : null}
                  </div>
                  <div className="insp-body">
                    {selectedSpecNode ? (
                      <>
                        <dl className="kv">
                          <dt>Id</dt>
                          <dd><code>{selectedSpecNode.id}</code></dd>
                          <dt>Type</dt>
                          <dd>
                            <span className="chip"><span className="dot" />{selectedSpecNode.type}</span>
                          </dd>
                          {selectedSpecNode.secrets?.length ? (
                            <>
                              <dt>Secrets</dt>
                              <dd>{selectedSpecNode.secrets.join(", ")}</dd>
                            </>
                          ) : null}
                        </dl>
                        <h4>Node spec</h4>
                        <pre className="json">{JSON.stringify(selectedSpecNode, null, 2)}</pre>
                      </>
                    ) : (
                      <p className="cap">Select a node to see its spec and secret references.</p>
                    )}
                  </div>
                </aside>
              </div>
            ) : (
              <div className="build-scroll">
                {spec ? (
                  <>
                    <p className="cap">
                      This draft is a <b>chat</b> agent (<code>{spec.id}</code>). Graphs appear for flow drafts.
                    </p>
                    <pre className="json">{JSON.stringify(spec, null, 2)}</pre>
                  </>
                ) : (
                  <p className="cap">No draft yet. Describe the agent in Chat and nodes appear here as the builder writes the spec.</p>
                )}
              </div>
            )
          ) : null}

          {tab === "spec" ? (
            <div className="build-scroll">
              {spec ? (
                <pre className="json">{JSON.stringify(spec, null, 2)}</pre>
              ) : (
                <p className="cap">No draft yet. The builder spec appears here once it writes one.</p>
              )}
            </div>
          ) : null}

          {tab === "checks" ? (
            <div className="build-scroll">
              <ul className="list">
                {checks.map((c) => (
                  <li key={c.label}>
                    {c.label}
                    <span className="sp" />
                    {c.st === "ok" ? (
                      <span className="chip ok"><span className="dot" />{c.note}</span>
                    ) : c.st === "err" ? (
                      <span className="chip err"><span className="dot" />{c.note}</span>
                    ) : (
                      <span className="chip"><span className="dot" />{c.note}</span>
                    )}
                  </li>
                ))}
              </ul>
              {draft?.error ? <p className="err-text" style={{ marginTop: 10 }}>{draft.error}</p> : null}
              <p className="cap" style={{ marginTop: 10 }}>
                Save stays disabled until every row is green.
              </p>
            </div>
          ) : null}
        </div>
      </div>
    </>
  );
}
