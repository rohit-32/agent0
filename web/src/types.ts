export interface ModelStatus {
  default_model: string;
  provider: string;
  name: string;
  keys: Record<string, boolean>;
}

export interface Status {
  model: ModelStatus;
  auth: boolean;
  generated_tools_allowed: boolean;
  db: string;
  counts: { agents: number; tools: number };
}

export interface AgentSummary {
  id: string;
  kind: "chat" | "flow";
  description: string;
  model: { provider: string; name: string; temperature?: number | null } | null;
  tools: string[];
  version: number;
  updated_at: number;
  last_run: { id: string; status: string; started_at: number } | null;
}

export interface AgentDetail {
  id: string;
  version: number;
  spec: Record<string, any>;
  resolved_tools: string[];
  missing_tools: string[];
}

export interface SessionSummary {
  id: string;
  agent_id: string;
  title: string;
  created_at: number;
  updated_at: number;
}

export interface SessionDetail extends SessionSummary {
  messages: StoredMessage[];
}

export interface StoredMessage {
  role: string;
  content: any;
  name?: string | null;
  tool_calls?: any;
  [k: string]: any;
}

export interface RunRow {
  id: string;
  agent_id: string;
  trigger: string;
  status: string;
  input: string;
  output: string;
  error: string;
  started_at: number;
  ended_at: number | null;
}

export interface RunEvent {
  seq: number;
  event: string;
  payload: Record<string, any>;
  at?: number;
}

export interface ToolRow {
  name: string;
  description: string;
  kind: string;
  params: Record<string, any>;
  source: string;
  example: Record<string, any>;
  available: boolean;
  [k: string]: any;
}

export interface SecretRow {
  name: string;
  scope: string;
  updated_at: number;
}

export interface ApiKeyRow {
  id: string;
  agent_id: string;
  label: string;
  created_at: number;
}

export interface DraftStatus {
  spec: Record<string, any> | null;
  valid: boolean;
  missing_tools: string[];
  tested: boolean;
  error: string;
  can_save: boolean;
}
