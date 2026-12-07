export type Workspace = {
  id: string;
  label: string;
  display_path: string;
  trust_state: "trusted";
  created_at: string;
  pinned: boolean;
};

export type SSHConnection = { id?: string; label: string; host: string; user: string; port: number; remote_port: number; workspace: string; key_file: string; host_key: string };
export type SSHProfile = { connection: Partial<SSHConnection>; connections: SSHConnection[]; active_id: string | null; connected: boolean; available: boolean; remote: boolean; url: string };

export type Session = {
  id: string;
  workspace_id?: string | null;
  title: string;
  created_at: string;
  updated_at: string;
  summary?: string;
  summary_through_run_id?: string | null;
  summary_updated_at?: string | null;
};

export type RunStatus =
  | "queued"
  | "running"
  | "awaiting_approval"
  | "cancelling"
  | "succeeded"
  | "failed"
  | "cancelled"
  | "interrupted";

export type RunRequest = {
  workspace_id: string;
  prompt: string;
  mode: "plan" | "act";
  model_profile_id: string;
  reasoning_effort: "low" | "medium" | "xhigh";
  max_output_tokens: 32768;
  context_paths: string[];
  attachment_ids: string[];
};

export type SlashCommand = { name: string; description: string; source: "builtin" | "workspace" };

export type Upload = {
  id: string;
  name: string;
  kind: "image" | "audio" | "text" | "json" | "spreadsheet" | "presentation" | "document";
  mime_type: string;
  bytes: number;
  sha256: string;
  metadata: Record<string, unknown>;
  text_truncated: boolean;
  created_at: string;
};

export type Run = {
  id: string;
  session_id: string;
  status: RunStatus;
  mode: "plan" | "act";
  last_event_seq: number;
  created_at: string;
  updated_at: string;
  session_title?: string;
};

export type Message = {
  id: string;
  run_id?: string;
  role: "user" | "assistant";
  content: string;
  status: "streaming" | "complete" | "incomplete";
  created_at?: string;
  started_at?: string;
  attachments?: { id: string; name: string; kind?: string }[];
};

export type FileItem = { path: string; bytes: number; kind?: "file" | "folder" };
export type WorkspaceEntry = { path: string; kind: "file" | "folder" };
export type FileContent = {
  path: string;
  content: string;
  sha256: string;
  truncated: boolean;
};

export type ToolView = {
  id: string;
  name: string;
  args: Record<string, unknown>;
  status: "pending" | "awaiting_approval" | "running" | "succeeded" | "failed" | "denied";
  artifact_id: string | null;
  exit_code: number | null;
};

export type Artifact = {
  id: string;
  run_id: string;
  kind: string;
  name: string;
  bytes: number;
  sha256: string;
  created_at: string;
  mime_type?: string | null;
  storage_path?: string | null;
  patch_id?: string;
  undoable?: boolean;
  after_sha256?: string;
};

export type Approval = {
  id: string;
  tool_call_id: string;
  kind: "patch" | "command" | "artifact";
  summary: string;
  payload_hash: string;
  status: "pending" | "approved" | "denied" | "expired";
  expires_at: string;
  created_at?: string;
  decided_at?: string | null;
  details: {
    path?: string;
    format?: string;
    diff?: string;
    bytes?: number;
    argv?: string[];
    cwd?: string;
    timeout_s?: number;
  };
};

export type Snapshot = {
  run: Run;
  messages: Message[];
  snapshot_seq: number;
  tools: ToolView[];
  approvals: Approval[];
  artifacts: Artifact[];
  progress?: { phase: string; message: string; timestamp: string } | null;
  error?: { code: string; message: string; retryable: boolean };
};

export type PermissionMode = "always_ask" | "ask_risky" | "full_auto";
export type AgentSettings = {
  permission_mode: PermissionMode;
  system_prompt: string;
  updated_at: string;
};
export type TerminalProfile = { id: string; label: string };
export type TerminalResult = {
  stdout: string;
  stderr: string;
  exit_code: number;
  cwd: string;
  duration_ms: number;
  truncated: boolean;
};
export type WorkspaceSearchMatch = { path: string; line: number; text: string };

export class ApiError extends Error {
  constructor(readonly status: number, message: string) {
    super(message);
  }
}

async function api<T>(path: string, init: RequestInit = {}): Promise<T> {
  const response = await fetch(`/api/v1${path}`, {
    credentials: "same-origin",
    ...init,
    headers: {
      "Content-Type": "application/json",
      "X-Agent-Client": "local-ui",
      ...init.headers,
    },
  });
  if (!response.ok) {
    const body = await response.json().catch(() => null);
    throw new ApiError(response.status, body?.error?.message ?? "요청을 처리하지 못했습니다.");
  }
  return response.status === 204 ? (undefined as T) : (response.json() as Promise<T>);
}

function mutation<T>(path: string, body: unknown) {
  return api<T>(path, {
    method: "POST",
    headers: { "Idempotency-Key": crypto.randomUUID() },
    body: JSON.stringify(body),
  });
}

async function upload(sessionId: string, file: File): Promise<Upload> {
  const body = new FormData();
  body.append("file", file);
  const response = await fetch(`/api/v1/sessions/${sessionId}/uploads`, {
    method: "POST",
    credentials: "same-origin",
    headers: { "X-Agent-Client": "local-ui", "Idempotency-Key": crypto.randomUUID() },
    body,
  });
  if (!response.ok) {
    const error = await response.json().catch(() => null);
    throw new ApiError(response.status, error?.error?.message ?? "파일을 업로드하지 못했습니다.");
  }
  return response.json() as Promise<Upload>;
}

export const client = {
  sshSettings: () => api<SSHProfile>("/settings/ssh"),
  sshConfig: (mounted = false) => api<{ text: string; path: string }>(`/settings/ssh/config?mounted=${mounted}`),
  saveSSHConfig: (text: string) => api<SSHProfile>("/settings/ssh/config", { method: "PUT", body: JSON.stringify({ text }) }),
  saveSSH: (connection: SSHConnection) => api<SSHConnection>(`/settings/ssh/connections${connection.id ? `/${encodeURIComponent(connection.id)}` : ""}`, { method: connection.id ? "PUT" : "POST", body: JSON.stringify(connection) }),
  deleteSSH: (id: string) => api<SSHProfile>(`/settings/ssh/connections/${encodeURIComponent(id)}`, { method: "DELETE" }),
  sshHostKey: (connection: SSHConnection) => api<{ host_key: string; fingerprint: string }>("/settings/ssh/host-key", { method: "POST", body: JSON.stringify(connection) }),
  sshTest: (connection: SSHConnection, password: string) => api<{ authenticated: boolean; message: string }>("/settings/ssh/test", { method: "POST", body: JSON.stringify({ ...connection, password }) }),
  sshConnect: (connection: SSHConnection, password: string) => api<SSHProfile>("/settings/ssh/connect", { method: "POST", body: JSON.stringify({ ...connection, password }) }),
  sshDisconnect: () => api<SSHProfile>("/settings/ssh/disconnect", { method: "POST", body: "{}" }),
  modelSettings: () => api<{ model: string; models: string[] }>("/settings/model"),
  selectModel: (model: string) => api<{ model: string; models: string[] }>("/settings/model", { method: "PUT", body: JSON.stringify({ model }) }),
  localAuth: () => api<void>("/auth/local", { method: "POST" }),
  remoteFolders: (path = "") => api<{ path: string; parent: string; items: { name: string; path: string }[] }>(`/system/remote-folders?path=${encodeURIComponent(path)}`),
  pickFolder: () => api<{ cancelled: boolean; path?: string; label?: string }>("/system/pick-folder", { method: "POST" }),
  resolveFolder: (name: string, token: string) => api<{ path: string; label: string }>("/system/resolve-folder", { method: "POST", body: JSON.stringify({ name, token }) }),
  workspaces: () => api<{ items: Workspace[] }>("/workspaces"),
  createWorkspace: (path: string, label: string) => mutation<Workspace>("/workspaces", { path, label, trust: true }),
  updateWorkspace: (workspaceId: string, changes: { label?: string; pinned?: boolean }) =>
    api<Workspace>(`/workspaces/${workspaceId}`, { method: "PATCH", body: JSON.stringify(changes) }),
  hideWorkspace: (workspaceId: string) => api<void>(`/workspaces/${workspaceId}`, { method: "DELETE" }),
  files: (workspaceId: string, path = "", offset = 0) => api<{ items: FileItem[]; total?: number; truncated?: boolean }>(`/workspaces/${workspaceId}/entries?path=${encodeURIComponent(path)}${offset ? `&offset=${offset}` : ""}`),
  file: (workspaceId: string, path: string) => api<FileContent>(`/workspaces/${workspaceId}/file?path=${encodeURIComponent(path)}`),
  saveFile: (workspaceId: string, path: string, content: string, expectedSha256: string) =>
    api<{ path: string; sha256: string }>(`/workspaces/${workspaceId}/file?path=${encodeURIComponent(path)}`, {
      method: "PUT",
      body: JSON.stringify({ content, expected_sha256: expectedSha256 }),
    }),
  createEntry: (workspaceId: string, path: string, kind: WorkspaceEntry["kind"]) =>
    mutation<WorkspaceEntry>(`/workspaces/${workspaceId}/entries`, { path, kind }),
  moveEntry: (workspaceId: string, source: string, destination: string) =>
    api<WorkspaceEntry>(`/workspaces/${workspaceId}/entries`, {
      method: "PATCH",
      body: JSON.stringify({ source, destination }),
    }),
  copyEntry: (workspaceId: string, source: string, destination: string) =>
    mutation<WorkspaceEntry>(`/workspaces/${workspaceId}/entries/copy`, { source, destination }),
  deleteEntry: (workspaceId: string, path: string) =>
    api<void>(`/workspaces/${workspaceId}/entries?path=${encodeURIComponent(path)}`, { method: "DELETE" }),
  revealEntry: (workspaceId: string, path: string) =>
    mutation<{ revealed: boolean; path: string }>(`/workspaces/${workspaceId}/entries/reveal`, { path }),
  searchWorkspace: (workspaceId: string, query: string, pattern = "**/*", signal?: AbortSignal) =>
    api<{ matches: WorkspaceSearchMatch[]; truncated: boolean }>(`/workspaces/${workspaceId}/search?q=${encodeURIComponent(query)}&pattern=${encodeURIComponent(pattern)}`, { signal }),
  terminalProfiles: () => api<{ items: TerminalProfile[] }>("/terminal/profiles"),
  executeTerminal: (workspaceId: string, request: { profile: string; command: string; cwd: string; timeout_seconds: number; execution_id?: string }, signal?: AbortSignal) =>
    api<TerminalResult>(`/workspaces/${workspaceId}/terminal/execute`, {
      method: "POST",
      headers: { "Idempotency-Key": crypto.randomUUID() },
      body: JSON.stringify(request),
      signal,
    }),
  cancelTerminal: (workspaceId: string, executionId: string) =>
    api<{ cancelled: true; execution_id: string }>(`/workspaces/${workspaceId}/terminal/executions/${executionId}/cancel`, { method: "POST" }),
  commands: (workspaceId: string) => api<{ items: SlashCommand[] }>(`/workspaces/${workspaceId}/commands`),
  sessions: () => api<{ items: Session[] }>("/sessions"),
  createSession: (title: string, workspaceId?: string) => mutation<Session>("/sessions", { title, workspace_id: workspaceId }),
  sessionDetail: (sessionId: string) => api<{ session: Session; runs: Run[]; messages: Message[]; snapshots: Snapshot[] }>(`/sessions/${sessionId}`),
  deleteSession: (sessionId: string) => api<void>(`/sessions/${sessionId}`, { method: "DELETE" }),
  createRun: (sessionId: string, request: RunRequest) => mutation<Run>(`/sessions/${sessionId}/runs`, request),
  steerRun: (runId: string, message: string) => mutation<{ accepted: boolean; run_id: string; message_id: string }>(`/runs/${runId}/steer`, { message }),
  upload: (sessionId: string, file: File) => upload(sessionId, file),
  uploads: (sessionId: string) => api<{ items: Upload[] }>(`/sessions/${sessionId}/uploads`),
  deleteUpload: (sessionId: string, uploadId: string) =>
    api<void>(`/sessions/${sessionId}/uploads/${uploadId}`, { method: "DELETE" }),
  snapshot: (runId: string) => api<Snapshot>(`/runs/${runId}`),
  cancel: (runId: string) => mutation<Run>(`/runs/${runId}/cancel`, {}),
  decideApproval: (approvalId: string, decision: "approve" | "deny", payloadHash: string) =>
    mutation<Approval>(`/approvals/${approvalId}/decision`, { decision, payload_hash: payloadHash }),
  undoPatch: (patchId: string, path: string, sha256: string) =>
    mutation<{ patch_id: string; status: "undone"; files: { path: string; sha256: string }[] }>(`/patches/${patchId}/undo`, {
      expected_files: [{ path, sha256 }],
    }),
  artifactUrl: (artifactId: string) => `/api/v1/artifacts/${artifactId}/content`,
  agentSettings: () => api<AgentSettings>("/settings/agent"),
  updateAgentSettings: (settings: Pick<AgentSettings, "permission_mode" | "system_prompt">) =>
    api<AgentSettings>("/settings/agent", { method: "PUT", body: JSON.stringify(settings) }),
};
