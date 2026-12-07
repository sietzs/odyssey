import type { Approval, Artifact, Message, Run, Snapshot, ToolView } from "./api";

export type RunEvent = {
  run_id: string;
  seq: number;
  timestamp: string;
  type: string;
  payload: Record<string, unknown>;
};

export function applyRunEvent(snapshot: Snapshot, event: RunEvent): Snapshot {
  if (event.run_id !== snapshot.run.id || event.seq <= snapshot.snapshot_seq) return snapshot;
  const next = { ...snapshot, snapshot_seq: event.seq };
  const payload = event.payload;
  switch (event.type) {
    case "run.created":
    case "run.status":
      next.run = payload.run as Run;
      break;
    case "progress":
      next.progress = { ...(payload as { phase: string; message: string }), timestamp: event.timestamp };
      break;
    case "assistant.delta": {
      const id = String(payload.message_id || "stream");
      const existing = next.messages.find((message) => message.id === id);
      const message: Message = existing
        ? { ...existing, content: existing.content + String(payload.text || "") }
        : { id, role: "assistant", content: String(payload.text || ""), status: "streaming",
            created_at: event.timestamp, started_at: next.run.created_at };
      next.messages = existing ? next.messages.map((item) => item.id === id ? message : item) : [...next.messages, message];
      break;
    }
    case "assistant.completed":
    case "user.steered": {
      const message = { ...(payload.message as Message), created_at: event.timestamp, started_at: next.run.created_at };
      const messages = event.type === "assistant.completed"
        ? next.messages.filter((item) => item.status !== "streaming") : next.messages;
      next.messages = [...messages.filter((item) => item.id !== message.id), message];
      break;
    }
    case "tool.updated": {
      const tool = payload.tool as ToolView;
      next.tools = next.tools.some((item) => item.id === tool.id)
        ? next.tools.map((item) => item.id === tool.id ? tool : item) : [...next.tools, tool];
      break;
    }
    case "approval.requested":
    case "approval.resolved": {
      const approval = payload.approval as Approval;
      next.approvals = next.approvals.some((item) => item.id === approval.id)
        ? next.approvals.map((item) => item.id === approval.id ? approval : item) : [...next.approvals, approval];
      break;
    }
    case "artifact.created": {
      const artifact = payload.artifact as Artifact;
      next.artifacts = [...next.artifacts.filter((item) => item.id !== artifact.id), artifact];
      break;
    }
    case "run.error":
      next.error = payload.error as Snapshot["error"];
      break;
    case "run.finished":
      next.run = payload.run as Run;
      break;
  }
  return next;
}
