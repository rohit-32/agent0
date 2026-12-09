import { useCallback, useEffect, useState } from "react";
import { getToken, setToken, get } from "./api";
import type { AgentSummary, Status } from "./types";
import { AgentsList, RunsTable, SettingsView, ToolsView } from "./views";
import { AgentView } from "./AgentView";
import { BuildView } from "./BuildView";

type View =
  | { name: "agents" }
  | { name: "agent"; id: string; tab: string }
  | { name: "build" }
  | { name: "tools" }
  | { name: "runs" }
  | { name: "settings" };

type Theme = "auto" | "light" | "dark";

function initialTheme(): Theme {
  const saved = localStorage.getItem("agent0_theme");
  return saved === "light" || saved === "dark" ? saved : "auto";
}

export default function App() {
  const [view, setView] = useState<View>({ name: "agents" });
  const [status, setStatus] = useState<Status | null>(null);
  const [agents, setAgents] = useState<AgentSummary[] | null>(null);
  const [agentsLoading, setAgentsLoading] = useState(true);
  const [token, setTokenState] = useState(getToken());
  const [theme, setTheme] = useState<Theme>(initialTheme);
  const [toast, setToast] = useState<{ msg: string; err?: boolean; id: number } | null>(null);
  const [authBanner, setAuthBanner] = useState("");

  useEffect(() => {
    document.documentElement.dataset.theme = theme;
    localStorage.setItem("agent0_theme", theme);
  }, [theme]);

  const notify = useCallback((msg: string, err?: boolean) => {
    setToast({ msg, err, id: Date.now() });
  }, []);

  useEffect(() => {
    if (!toast) return;
    const t = setTimeout(() => setToast(null), 6000);
    return () => clearTimeout(t);
  }, [toast]);

  const onAuthError = useCallback((msg: string) => {
    setAuthBanner(msg || "The API rejected this request as unauthenticated.");
  }, []);

  const refreshStatus = useCallback(async () => {
    try {
      setStatus(await get<Status>("/v1/status"));
    } catch (e: any) {
      if (e?.status === 401) onAuthError(e.message || "unauthenticated");
      setStatus(null);
    }
  }, [onAuthError]);

  const refreshAgents = useCallback(async () => {
    setAgentsLoading(true);
    try {
      setAgents(await get<AgentSummary[]>("/v1/agents"));
    } catch (e: any) {
      if (e?.status === 401) onAuthError(e.message || "unauthenticated");
      setAgents([]);
    } finally {
      setAgentsLoading(false);
    }
  }, [onAuthError]);

  useEffect(() => {
    refreshStatus();
    refreshAgents();
  }, [refreshStatus, refreshAgents]);

  function saveToken(t: string) {
    setToken(t);
    setTokenState(t);
    setAuthBanner("");
    refreshStatus();
    refreshAgents();
  }

  const openAgent = useCallback((id: string, tab?: string) => {
    setView({ name: "agent", id, tab: tab || "chat" });
  }, []);

  const navItems: [View["name"], string, number | null][] = [
    ["agents", "Agents", agents ? agents.length : null],
    ["build", "Build", null],
    ["tools", "Tools", status?.counts.tools ?? null],
    ["runs", "Runs", null],
    ["settings", "Settings", null],
  ];

  const crumbs =
    view.name === "agents" ? (
      "Agents"
    ) : view.name === "agent" ? (
      <>
        <a
          href="#"
          onClick={(e) => {
            e.preventDefault();
            setView({ name: "agents" });
          }}
        >
          Agents
        </a>{" "}
        / <b>{view.id}</b>
      </>
    ) : (
      view.name[0].toUpperCase() + view.name.slice(1)
    );

  const model = status?.model;
  const providerKeyMissing = model ? !model.keys[model.provider] : false;

  return (
    <>
      <header className="topbar">
        <span className="brand">
          <i />
          agent0
        </span>
        <nav className="crumbs" aria-label="Breadcrumb">
          {crumbs}
        </nav>
        <span className="sp" />
        <span className={`chip hide-sm ${!model ? "" : providerKeyMissing ? "err" : "ok"}`}>
          <span className="dot" />
          {!model ? "connecting…" : providerKeyMissing ? `${model.provider}: no key set` : model.default_model}
        </span>
        <button
          className="btn ghost"
          onClick={() => setTheme((t) => (t === "auto" ? "light" : t === "light" ? "dark" : "auto"))}
          aria-label="Toggle theme"
        >
          Theme: {theme}
        </button>
      </header>

      <div className="shell">
        <nav className="nav" aria-label="Workspace">
          <span className="label">Workspace</span>
          {navItems.map(([name, label, n]) => (
            <a
              key={name}
              href="#"
              aria-current={view.name === name || (name === "agents" && view.name === "agent") ? "page" : undefined}
              onClick={(e) => {
                e.preventDefault();
                if (name === "agents") setView({ name: "agents" });
                else setView({ name } as View);
              }}
            >
              {label}
              {n !== null ? <b>{n}</b> : null}
            </a>
          ))}
          <span className="label">Docs</span>
          <a href="/plan.html" target="_blank" rel="noreferrer">
            Build plan
          </a>
          <a href="/mock.html" target="_blank" rel="noreferrer">
            UI mock
          </a>
        </nav>

        <main className={view.name === "build" ? "build-view" : undefined} key={`${view.name}-${view.name === "agent" ? view.id : ""}`}>
          {authBanner ? (
            <div className="alert" role="alert">
              <div>
                <b>API key needed</b>
                {authBanner} Paste the server bearer token in Settings, then reload data from there.
              </div>
              <span className="sp" />
              <button className="btn" onClick={() => setView({ name: "settings" })}>
                Open Settings
              </button>
              <button className="btn ghost" onClick={() => setAuthBanner("")} aria-label="Dismiss">
                Close
              </button>
            </div>
          ) : null}
          {model && providerKeyMissing && view.name !== "settings" ? (
            <div className="alert" role="alert">
              <div>
                <b>No model key set for {model.provider}</b>
                Set <code>{model.provider.toUpperCase()}_API_KEY</code> in the server environment and restart, or point
                agents at a provider with a key.
              </div>
            </div>
          ) : null}

          {view.name === "agents" ? (
            <AgentsList
              agents={agents}
              loading={agentsLoading}
              status={status}
              onOpen={openAgent}
              onBuild={() => setView({ name: "build" })}
              onSettings={() => setView({ name: "settings" })}
            />
          ) : null}
          {view.name === "agent" ? (
            <AgentView
              agentId={view.id}
              tab={view.tab}
              onTab={(tab) => setView({ name: "agent", id: view.id, tab })}
              status={status}
              agents={agents || []}
              notify={notify}
              onAuthError={onAuthError}
              onOpenAgent={openAgent}
              onChanged={() => {
                refreshAgents();
                refreshStatus();
              }}
              onDeleted={() => {
                refreshAgents();
                refreshStatus();
                setView({ name: "agents" });
              }}
            />
          ) : null}
          {view.name === "build" ? (
            <BuildView
              notify={notify}
              onAuthError={onAuthError}
              onSavedAgent={(id, tab) => {
                refreshAgents();
                refreshStatus();
                openAgent(id, tab);
              }}
              statusModel={model && !providerKeyMissing ? model.default_model : null}
            />
          ) : null}
          {view.name === "tools" ? <ToolsView notify={notify} onBuild={() => setView({ name: "build" })} /> : null}
          {view.name === "runs" ? <RunsTable agents={agents || []} notify={notify} /> : null}
          {view.name === "settings" ? (
            <SettingsView status={status} token={token} onSaveToken={saveToken} notify={notify} />
          ) : null}
        </main>
      </div>

      {toast ? (
        <div className={`toast${toast.err ? " err" : ""}`} role="status">
          {toast.msg}
        </div>
      ) : null}
    </>
  );
}
