"""SQLite store: specs, tools, runs, frames, sessions, secrets, api keys.

One file, WAL, short transactions. A session's transcript is stored in the
``sessions.messages`` column (CrewAI ``ConversationMessage`` dumps), so history
survives an agent rebuild or a process restart.
"""

from __future__ import annotations

import json
import sqlite3
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Iterable

SCHEMA = """
CREATE TABLE IF NOT EXISTS agents (
    id          TEXT PRIMARY KEY,
    spec        TEXT NOT NULL,
    version     INTEGER NOT NULL DEFAULT 1,
    created_at  REAL NOT NULL,
    updated_at  REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS tools (
    name        TEXT PRIMARY KEY,
    description TEXT NOT NULL,
    params      TEXT NOT NULL,
    kind        TEXT NOT NULL,
    source      TEXT NOT NULL DEFAULT '',
    example     TEXT NOT NULL DEFAULT '{}',
    created_at  REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS runs (
    id          TEXT PRIMARY KEY,
    agent_id    TEXT NOT NULL,
    trigger     TEXT NOT NULL,
    status      TEXT NOT NULL,
    input       TEXT NOT NULL DEFAULT '',
    output      TEXT NOT NULL DEFAULT '',
    error       TEXT NOT NULL DEFAULT '',
    spec        TEXT NOT NULL DEFAULT '{}',
    started_at  REAL NOT NULL,
    ended_at    REAL
);
CREATE INDEX IF NOT EXISTS runs_agent ON runs(agent_id, started_at DESC);
CREATE TABLE IF NOT EXISTS run_events (
    run_id      TEXT NOT NULL,
    seq         INTEGER NOT NULL,
    event       TEXT NOT NULL,
    payload     TEXT NOT NULL,
    created_at  REAL NOT NULL,
    PRIMARY KEY (run_id, seq)
);
CREATE TABLE IF NOT EXISTS sessions (
    id          TEXT PRIMARY KEY,
    agent_id    TEXT NOT NULL,
    title       TEXT NOT NULL,
    messages    TEXT NOT NULL DEFAULT '[]',
    created_at  REAL NOT NULL,
    updated_at  REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS sessions_agent ON sessions(agent_id, updated_at DESC);
CREATE TABLE IF NOT EXISTS secrets (
    name        TEXT PRIMARY KEY,
    value       TEXT NOT NULL,
    scope       TEXT NOT NULL DEFAULT '',
    updated_at  REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS api_keys (
    id          TEXT PRIMARY KEY,
    agent_id    TEXT NOT NULL DEFAULT '',
    token_hash  TEXT NOT NULL,
    label       TEXT NOT NULL DEFAULT '',
    created_at  REAL NOT NULL
);
"""


def _now() -> float:
    return time.time()


def _dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, default=str)


class Store:
    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(self.path, check_same_thread=False, timeout=30)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA foreign_keys=ON")
            self._conn.executescript(SCHEMA)
            # CREATE TABLE IF NOT EXISTS never adds columns to an existing
            # sessions table, so migrate explicitly.
            cols = {r["name"] for r in self._conn.execute("PRAGMA table_info(sessions)")}
            if "messages" not in cols:
                self._conn.execute("ALTER TABLE sessions ADD COLUMN messages TEXT NOT NULL DEFAULT '[]'")
            self._conn.commit()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    # ---- agents --------------------------------------------------------

    def put_agent(self, agent_id: str, spec: dict[str, Any]) -> int:
        now = _now()
        with self._lock:
            row = self._conn.execute("SELECT version FROM agents WHERE id=?", (agent_id,)).fetchone()
            version = (row["version"] + 1) if row else 1
            self._conn.execute(
                "INSERT INTO agents(id, spec, version, created_at, updated_at) VALUES(?,?,?,?,?)"
                " ON CONFLICT(id) DO UPDATE SET spec=excluded.spec, version=excluded.version, updated_at=excluded.updated_at",
                (agent_id, _dumps(spec), version, now, now),
            )
            self._conn.commit()
        return version

    def get_agent(self, agent_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM agents WHERE id=?", (agent_id,)).fetchone()
        return dict(row) if row else None

    def list_agents(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute("SELECT * FROM agents ORDER BY updated_at DESC").fetchall()
        return [dict(r) for r in rows]

    def delete_agent(self, agent_id: str) -> bool:
        with self._lock:
            cur = self._conn.execute("DELETE FROM agents WHERE id=?", (agent_id,))
            self._conn.commit()
        return cur.rowcount > 0

    # ---- tools ---------------------------------------------------------

    def put_tool(self, name: str, description: str, params: dict[str, Any], kind: str,
                 source: str = "", example: dict[str, Any] | None = None) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT INTO tools(name, description, params, kind, source, example, created_at)"
                " VALUES(?,?,?,?,?,?,?) ON CONFLICT(name) DO UPDATE SET description=excluded.description,"
                " params=excluded.params, kind=excluded.kind, source=excluded.source, example=excluded.example",
                (name, description, _dumps(params), kind, source, _dumps(example or {}), _now()),
            )
            self._conn.commit()

    def get_tool(self, name: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM tools WHERE name=?", (name,)).fetchone()
        if not row:
            return None
        out = dict(row)
        out["params"] = json.loads(out["params"])
        out["example"] = json.loads(out["example"])
        return out

    def list_tools(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute("SELECT * FROM tools ORDER BY kind, name").fetchall()
        out = []
        for row in rows:
            item = dict(row)
            item["params"] = json.loads(item["params"])
            item["example"] = json.loads(item["example"])
            out.append(item)
        return out

    def delete_tool(self, name: str) -> bool:
        with self._lock:
            cur = self._conn.execute("DELETE FROM tools WHERE name=?", (name,))
            self._conn.commit()
        return cur.rowcount > 0

    # ---- runs and frames ----------------------------------------------

    def start_run(self, agent_id: str, trigger: str, payload: str, spec: dict[str, Any]) -> str:
        run_id = f"run_{uuid.uuid4().hex[:12]}"
        with self._lock:
            self._conn.execute(
                "INSERT INTO runs(id, agent_id, trigger, status, input, spec, started_at) VALUES(?,?,?,?,?,?,?)",
                (run_id, agent_id, trigger, "running", payload, _dumps(spec), _now()),
            )
            self._conn.commit()
        return run_id

    def finish_run(self, run_id: str, status: str, output: str = "", error: str = "") -> None:
        with self._lock:
            self._conn.execute(
                "UPDATE runs SET status=?, output=?, error=?, ended_at=? WHERE id=?",
                (status, output, error, _now(), run_id),
            )
            self._conn.commit()

    def get_run(self, run_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
        return dict(row) if row else None

    def list_runs(self, agent_id: str | None = None, limit: int = 50) -> list[dict[str, Any]]:
        with self._lock:
            if agent_id:
                rows = self._conn.execute(
                    "SELECT * FROM runs WHERE agent_id=? ORDER BY started_at DESC LIMIT ?", (agent_id, limit)
                ).fetchall()
            else:
                rows = self._conn.execute("SELECT * FROM runs ORDER BY started_at DESC LIMIT ?", (limit,)).fetchall()
        return [dict(r) for r in rows]

    def append_event(self, run_id: str, seq: int, event: str, payload: dict[str, Any]) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT OR REPLACE INTO run_events(run_id, seq, event, payload, created_at) VALUES(?,?,?,?,?)",
                (run_id, seq, event, _dumps(payload), _now()),
            )
            self._conn.commit()

    def events(self, run_id: str, after: int = -1) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT seq, event, payload, created_at FROM run_events WHERE run_id=? AND seq>? ORDER BY seq",
                (run_id, after),
            ).fetchall()
        return [
            {"seq": r["seq"], "event": r["event"], "payload": json.loads(r["payload"]), "at": r["created_at"]}
            for r in rows
        ]

    # ---- sessions ------------------------------------------------------

    def put_session(self, session_id: str, agent_id: str, title: str) -> None:
        now = _now()
        with self._lock:
            self._conn.execute(
                "INSERT INTO sessions(id, agent_id, title, created_at, updated_at) VALUES(?,?,?,?,?)"
                " ON CONFLICT(id) DO UPDATE SET title=excluded.title, updated_at=excluded.updated_at",
                (session_id, agent_id, title, now, now),
            )
            self._conn.commit()

    def touch_session(self, session_id: str) -> None:
        with self._lock:
            self._conn.execute("UPDATE sessions SET updated_at=? WHERE id=?", (_now(), session_id))
            self._conn.commit()

    def set_messages(self, session_id: str, messages: list[dict[str, Any]]) -> None:
        with self._lock:
            self._conn.execute(
                "UPDATE sessions SET messages=?, updated_at=? WHERE id=?", (_dumps(messages), _now(), session_id)
            )
            self._conn.commit()

    def get_messages(self, session_id: str) -> list[dict[str, Any]]:
        with self._lock:
            row = self._conn.execute("SELECT messages FROM sessions WHERE id=?", (session_id,)).fetchone()
        return json.loads(row["messages"]) if row else []

    def list_sessions(self, agent_id: str | None = None) -> list[dict[str, Any]]:
        # Transcripts are excluded here; fetch one session (with messages)
        # through get_session when its history is actually needed.
        cols = "id, agent_id, title, created_at, updated_at"
        with self._lock:
            if agent_id:
                rows = self._conn.execute(
                    f"SELECT {cols} FROM sessions WHERE agent_id=? ORDER BY updated_at DESC", (agent_id,)
                ).fetchall()
            else:
                rows = self._conn.execute(f"SELECT {cols} FROM sessions ORDER BY updated_at DESC").fetchall()
        return [dict(r) for r in rows]

    def get_session(self, session_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM sessions WHERE id=?", (session_id,)).fetchone()
        if row is None:
            return None
        out = dict(row)
        out["messages"] = json.loads(out["messages"])
        return out

    # ---- secrets -------------------------------------------------------

    def put_secret(self, name: str, value: str, scope: str = "") -> None:
        with self._lock:
            self._conn.execute(
                "INSERT INTO secrets(name, value, scope, updated_at) VALUES(?,?,?,?)"
                " ON CONFLICT(name) DO UPDATE SET value=excluded.value, scope=excluded.scope, updated_at=excluded.updated_at",
                (name, value, scope, _now()),
            )
            self._conn.commit()

    def get_secret(self, name: str) -> str | None:
        with self._lock:
            row = self._conn.execute("SELECT value FROM secrets WHERE name=?", (name,)).fetchone()
        return row["value"] if row else None

    def list_secret_names(self, scope: str | None = None) -> list[dict[str, Any]]:
        with self._lock:
            if scope is None:
                rows = self._conn.execute("SELECT name, scope, updated_at FROM secrets ORDER BY name").fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT name, scope, updated_at FROM secrets WHERE scope=? ORDER BY name", (scope,)
                ).fetchall()
        return [dict(r) for r in rows]

    def delete_secret(self, name: str) -> bool:
        with self._lock:
            cur = self._conn.execute("DELETE FROM secrets WHERE name=?", (name,))
            self._conn.commit()
        return cur.rowcount > 0

    # ---- api keys ------------------------------------------------------

    def put_api_key(self, token_hash: str, agent_id: str = "", label: str = "") -> str:
        key_id = f"key_{uuid.uuid4().hex[:10]}"
        with self._lock:
            self._conn.execute(
                "INSERT INTO api_keys(id, agent_id, token_hash, label, created_at) VALUES(?,?,?,?,?)",
                (key_id, agent_id, token_hash, label, _now()),
            )
            self._conn.commit()
        return key_id

    def find_api_key(self, token_hash: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM api_keys WHERE token_hash=?", (token_hash,)).fetchone()
        return dict(row) if row else None

    def list_api_keys(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute("SELECT id, agent_id, label, created_at FROM api_keys ORDER BY created_at DESC").fetchall()
        return [dict(r) for r in rows]

    def delete_api_key(self, key_id: str) -> bool:
        with self._lock:
            cur = self._conn.execute("DELETE FROM api_keys WHERE id=?", (key_id,))
            self._conn.commit()
        return cur.rowcount > 0

    # ---- bulk ----------------------------------------------------------

    def truncate(self, tables: Iterable[str] = ("agents", "tools", "runs", "run_events", "sessions")) -> None:
        with self._lock:
            for table in tables:
                self._conn.execute(f"DELETE FROM {table}")
            self._conn.commit()
