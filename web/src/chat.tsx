import { useCallback, useEffect, useRef, useState } from "react";
import { Markdown } from "./md";
import { ApiError, get, post, streamPost, type SseEvent } from "./api";
import type { StoredMessage } from "./types";

export interface ChatRow {
  kind: "you" | "agent" | "tool" | "error";
  text?: string;
  name?: string;
  args?: any;
  out?: string;
  err?: boolean;
  streaming?: boolean;
  title?: string;
}

export interface FrameItem {
  st: "done" | "run" | "err" | "cancelled" | "";
  label: string;
  kind: string;
  note: string;
  dur?: string;
}

function contentText(content: any): string {
  if (typeof content === "string") return content;
  if (Array.isArray(content))
    return content
      .map((p) => (typeof p === "string" ? p : p?.text ?? p?.content ?? ""))
      .join("");
  return content == null ? "" : String(content);
}

export function historyToRows(messages: StoredMessage[]): ChatRow[] {
  const rows: ChatRow[] = [];
  for (const m of messages) {
    const text = contentText(m.content);
    if (m.role === "user") {
      if (text) rows.push({ kind: "you", text });
    } else if (m.role === "assistant") {
      if (text) rows.push({ kind: "agent", text });
    } else if (m.role === "tool") {
      rows.push({ kind: "tool", name: m.name || "tool", out: text });
    }
    // system and other roles are not rendered as transcript rows
  }
  return rows;
}

export function ChatRows({ rows }: { rows: ChatRow[] }) {
  if (!rows.length)
    return (
      <div className="row">
        <div className="agent-col">
          <div className="who">Agent</div>
          <div className="msg md">
            <p>Ask anything. Tools run as needed and show up here as rows you can open.</p>
          </div>
        </div>
        <div className="you-col" />
      </div>
    );
  return (
    <>
      {rows.map((r, i) => {
        if (r.kind === "tool")
          return (
            <div className="row tool" key={i}>
              <div className="agent-col">
                <div className="who">Tool</div>
                <div className="msg">
                  <details className={`tool${r.err ? " err" : ""}`}>
                    <summary>
                      <code>{r.name}</code>
                      <span className="meta">{r.err ? "failed" : r.out !== undefined && r.out !== "" ? "done" : "running"}</span>
                    </summary>
                    <pre>
                      {r.args !== undefined ? `args  ${typeof r.args === "string" ? r.args : JSON.stringify(r.args)}\n` : ""}
                      {`out   ${r.out ?? ""}`}
                    </pre>
                  </details>
                </div>
              </div>
              <div className="you-col" />
            </div>
          );
        if (r.kind === "error")
          return (
            <div className="row" key={i}>
              <div className="agent-col">
                <div className="who">Agent</div>
                <div className="msg">
                  <div className="err-row" role="alert">
                    <b>{r.title || "Failed"}</b>
                    <span>{r.text}</span>
                  </div>
                </div>
              </div>
              <div className="you-col" />
            </div>
          );
        if (r.kind === "you")
          return (
            <div className="row you" key={i}>
              <div className="agent-col" />
              <div className="you-col">
                <div className="who">You</div>
                <div className="msg plain">{r.text}</div>
              </div>
            </div>
          );
        return (
          <div className="row" key={i}>
            <div className="agent-col">
              <div className="who">Agent</div>
              <div className="msg">
                <Markdown text={r.text || ""} streaming={r.streaming} />
              </div>
            </div>
            <div className="you-col" />
          </div>
        );
      })}
    </>
  );
}

export function TraceList({ frames }: { frames: FrameItem[] }) {
  return (
    <>
      <ul className="trace flat">
        {frames.length ? (
          frames.map((f, i) => (
            <li key={i}>
              <span className={`st ${f.st}`} />
              <span>
                <b>{f.label}</b> <span className="cap">{f.kind}</span>
              </span>
              <span className="cap">{f.note}</span>
              <span className="dur">{f.dur || ""}</span>
            </li>
          ))
        ) : (
          <li>
            <span />
            <span className="cap">No frames yet.</span>
            <span />
            <span />
          </li>
        )}
      </ul>
      <p className="cap" style={{ padding: "10px 12px" }}>
        Frames are stored with a sequence number, so this trace replays from{" "}
        <code>/v1/runs/{"{id}"}/events</code> without re-running.
      </p>
    </>
  );
}

interface UseChatTurnOpts {
  endpoint: string; // e.g. /v1/agents/{id}/chat or /v1/builder/chat
  sessionId: string | null;
  onSessionId?: (id: string) => void;
  onEvent?: (ev: SseEvent) => void;
  onAuthError?: (msg: string) => void;
}

export function useChatTurn({ endpoint, sessionId, onSessionId, onEvent, onAuthError }: UseChatTurnOpts) {
  const [rows, setRows] = useState<ChatRow[]>([]);
  const [frames, setFrames] = useState<FrameItem[]>([]);
  const [sending, setSending] = useState(false);
  const [runId, setRunId] = useState<string | null>(null);
  const abortRef = useRef<AbortController | null>(null);
  const sessionRef = useRef(sessionId);
  sessionRef.current = sessionId;

  const streamRef = useRef<HTMLDivElement | null>(null);
  useEffect(() => {
    const el = streamRef.current;
    if (el) el.scrollTop = el.scrollHeight;
  }, [rows, frames]);

  const patchStreaming = useCallback((fn: (r: ChatRow) => ChatRow) => {
    setRows((prev) => {
      const next = [...prev];
      for (let i = next.length - 1; i >= 0; i--) {
        if (next[i].kind === "agent" && next[i].streaming) {
          next[i] = fn({ ...next[i] });
          break;
        }
      }
      return next;
    });
  }, []);

  const fillTool = useCallback((name: string, out: string, err: boolean) => {
    setRows((prev) => {
      const next = [...prev];
      for (let i = next.length - 1; i >= 0; i--) {
        if (next[i].kind === "tool" && !next[i].err && (next[i].out === undefined || next[i].out === "") && (!name || next[i].name === name)) {
          next[i] = { ...next[i], out, err };
          return next;
        }
      }
      next.push({ kind: "tool", name: name || "tool", out, err });
      return next;
    });
  }, []);

  const send = useCallback(
    async (message: string) => {
      const text = message.trim();
      if (!text || sending) return;
      setSending(true);
      setRows((prev) => [
        ...prev,
        { kind: "you", text },
        { kind: "agent", text: "", streaming: true },
      ]);
      setFrames((prev) => [...prev, { st: "run", label: "turn", kind: "flow", note: "running" }]);
      const controller = new AbortController();
      abortRef.current = controller;
      try {
        for await (const ev of streamPost(
          endpoint,
          { message: text, session_id: sessionRef.current },
          controller.signal,
        )) {
          onEvent?.(ev);
          const d = ev.data;
          switch (ev.event) {
            case "run":
              if (d.run_id) setRunId(d.run_id);
              if (d.session_id) onSessionId?.(d.session_id);
              break;
            case "delta":
              patchStreaming((r) => ({ ...r, text: (r.text || "") + (d.text || "") }));
              break;
            case "thinking":
              setFrames((p) => [...p.slice(-99), { st: "run", label: "thinking", kind: "llm", note: "" }]);
              break;
            case "model_start":
              setFrames((p) => [...p.slice(-99), { st: "run", label: "model call", kind: "llm", note: "started" }]);
              break;
            case "model_end":
              setFrames((p) => [...p.slice(-99), { st: "done", label: "model call", kind: "llm", note: "ok" }]);
              break;
            case "tool_call":
              setRows((p) => [...p, { kind: "tool", name: d.tool || "tool", args: d.args, out: "" }]);
              setFrames((p) => [...p.slice(-99), { st: "run", label: d.tool || "tool", kind: "tool", note: "started" }]);
              break;
            case "tool_result":
              fillTool(d.tool || "", typeof d.output === "string" ? d.output : JSON.stringify(d.output ?? ""), false);
              setFrames((p) => [...p.slice(-99), { st: "done", label: d.tool || "tool", kind: "tool", note: "ok" }]);
              break;
            case "tool_error":
              fillTool(
                d.tool || "",
                typeof d.output === "string" ? d.output : JSON.stringify(d.output ?? "error"),
                true,
              );
              setFrames((p) => [...p.slice(-99), { st: "err", label: d.tool || "tool", kind: "tool", note: "error" }]);
              break;
            case "node_start":
              setFrames((p) => [...p.slice(-99), { st: "run", label: d.node || "node", kind: "flow", note: "started" }]);
              break;
            case "node_end":
              setFrames((p) => [...p.slice(-99), { st: "done", label: d.node || "node", kind: "flow", note: "ok" }]);
              break;
            case "done":
              patchStreaming((r) => ({
                ...r,
                streaming: false,
                text: r.text || (typeof d.output === "string" ? d.output : ""),
              }));
              setFrames((p) => [...p.slice(-99), { st: "done", label: "turn", kind: "flow", note: "ok" }]);
              break;
            case "error":
              patchStreaming((r) => ({ ...r, streaming: false }));
              setRows((p) => [
                ...p,
                { kind: "error", title: "Failed", text: String(d.error || "the run failed") },
              ]);
              setFrames((p) => [...p.slice(-99), { st: "err", label: "turn", kind: "flow", note: "error" }]);
              break;
            default:
              break;
          }
        }
      } catch (e) {
        patchStreaming((r) => ({ ...r, streaming: false }));
        const aborted = (e as Error)?.name === "AbortError";
        const msg = aborted
          ? "Stream stopped."
          : e instanceof ApiError
            ? e.message
            : String(e);
        if (e instanceof ApiError && e.status === 401) onAuthError?.(msg);
        else if (!aborted)
          setRows((p) => [...p, { kind: "error", title: "Failed", text: msg }]);
        setFrames((p) => [...p.slice(-99), { st: aborted ? "cancelled" : "err", label: "turn", kind: "flow", note: aborted ? "cancelled" : "error" }]);
      } finally {
        patchStreaming((r) => ({ ...r, streaming: false }));
        setSending(false);
        abortRef.current = null;
      }
    },
    [endpoint, sending, onEvent, onSessionId, onAuthError, patchStreaming, fillTool],
  );

  const stop = useCallback(async () => {
    abortRef.current?.abort();
    if (runId) {
      try {
        await post(`/v1/runs/${runId}/cancel`);
      } catch {
        /* already finished */
      }
    }
  }, [runId]);

  const loadHistory = useCallback(async (sid: string | null) => {
    setRows([]);
    setFrames([]);
    if (!sid) return;
    try {
      const session = await get<any>(`/v1/sessions/${sid}`);
      setRows(historyToRows(session.messages || []));
    } catch {
      setRows([]);
    }
  }, []);

  return { rows, setRows, frames, setFrames, sending, send, stop, streamRef, loadHistory, runId };
}

export function Composer({
  placeholder,
  sending,
  onSend,
  onStop,
  disabled,
}: {
  placeholder: string;
  sending: boolean;
  onSend: (text: string) => void;
  onStop: () => void;
  disabled?: boolean;
}) {
  const [value, setValue] = useState("");
  const ref = useRef<HTMLTextAreaElement | null>(null);
  return (
    <>
      <div className="composer">
        <textarea
          ref={ref}
          value={value}
          placeholder={placeholder}
          aria-label="Message"
          disabled={disabled || sending}
          onChange={(e) => setValue(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Enter" && !e.shiftKey) {
              e.preventDefault();
              const text = value;
              setValue("");
              onSend(text);
            }
          }}
        />
        {sending ? (
          <button className="btn" onClick={onStop}>
            Stop
          </button>
        ) : (
          <button
            className="btn primary"
            disabled={!value.trim() || disabled}
            onClick={() => {
              const text = value;
              setValue("");
              onSend(text);
            }}
          >
            Send
          </button>
        )}
      </div>
      <div className="hint">Enter sends, Shift+Enter adds a line. Closing the tab cancels the stream.</div>
    </>
  );
}
