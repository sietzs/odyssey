"use client";

import { type ChangeEvent, type ClipboardEvent, type FormEvent, type KeyboardEvent, type ReactNode, Fragment, useEffect, useRef, useState } from "react";
import {
  client,
  type AgentSettings,
  type Artifact,
  type Message,
  type RunRequest,
  type Session,
  type SlashCommand,
  type Snapshot,
  type Upload,
  type Workspace,
} from "@/lib/api";
import { formatBytes, statusLabel, toolDetail, toolLabel } from "@/lib/fileTree";
import { SelectMenu } from "@/components/SelectMenu";
import { ChartArtifact } from "@/components/ChartArtifact";

const terminal = new Set(["succeeded", "failed", "cancelled", "interrupted"]);
const timeFormatter = new Intl.DateTimeFormat("ko-KR", {
  hour: "2-digit", minute: "2-digit", hour12: false,
});

function errorMessage(error: unknown, fallback: string) {
  return error instanceof Error ? error.message : fallback;
}

function messageTime(value?: string) {
  if (!value) return "";
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? "" : timeFormatter.format(date);
}

function elapsedTime(start?: string, end?: string) {
  const milliseconds = start && end ? new Date(end).getTime() - new Date(start).getTime() : NaN;
  if (!Number.isFinite(milliseconds)) return "";
  const seconds = Math.max(0, Math.floor(milliseconds / 1000));
  return seconds < 60 ? `${seconds}초` : `${Math.floor(seconds / 60)}분 ${seconds % 60}초`;
}

function publicContent(content: string) {
  return content
    .replace(/<(think|analysis)\b[^>]*>[\s\S]*?(?:<\/\1\s*>|$)/gi, "")
    .replace(/<\/?(?:think|analysis)\b[^>]*>/gi, "")
    .replace(/<(?:think|analysis)\b[^>]*$/i, "")
    .trim();
}

function InlineText({ text }: { text: string }) {
  const pattern = /(\*\*[^*]+\*\*|`[^`]+`|\[[^\]]+\]\(https?:\/\/[^)]+\))/g;
  return <>{text.split(pattern).filter(Boolean).map((part, index) => {
    if (part.startsWith("**") && part.endsWith("**")) return <strong key={index}>{part.slice(2, -2)}</strong>;
    if (part.startsWith("`") && part.endsWith("`")) return <code key={index}>{part.slice(1, -1)}</code>;
    const link = part.match(/^\[([^\]]+)\]\((https?:\/\/[^)]+)\)$/);
    if (link) return <a key={index} href={link[2]} target="_blank" rel="noreferrer">{link[1]}</a>;
    return part;
  })}</>;
}

function MessageContent({ content }: { content: string }) {
  return <div className="message-content">{publicContent(content).split("```").map((block, index) => index % 2 ? (
    <pre className="message-code" key={index}>{block.replace(/^\w+\n/, "")}</pre>
  ) : (
    <div key={index}>{block.split("\n").map((line, lineIndex) => <p key={lineIndex}>{line ? <InlineText text={line} /> : <br />}</p>)}</div>
  ))}</div>;
}

type AgentPanelProps = {
  workspace?: Workspace;
  sessions: Session[];
  session?: Session;
  setSession: (session: Session) => void;
  createSession: () => Promise<void>;
  deleteSession: (sessionId: string) => Promise<void>;
  history: Message[];
  runHistory: Snapshot[];
  snapshot?: Snapshot;
  setSnapshot: (snapshot: Snapshot) => void;
  selectedPath?: string;
  setNotice: (value: string) => void;
  afterUndo: (path: string) => Promise<void>;
};

export function AgentPanel({ workspace, sessions, session, setSession, createSession, deleteSession, history, runHistory, snapshot, setSnapshot, selectedPath, setNotice, afterUndo }: AgentPanelProps) {
  const [prompt, setPrompt] = useState("");
  const [effort, setEffort] = useState<RunRequest["reasoning_effort"]>(() => {
    const saved = localStorage.getItem("agent.effort.v2");
    return saved === "low" || saved === "medium" || saved === "xhigh" ? saved : "xhigh";
  });
  useEffect(() => { localStorage.setItem("agent.effort.v2", effort); }, [effort]);
  const [modelSettings, setModelSettings] = useState<{ model: string; models: string[] }>();
  const [changingModel, setChangingModel] = useState(false);
  useEffect(() => { void client.modelSettings().then(setModelSettings).catch((error) => setNotice(error instanceof Error ? error.message : "모델 설정을 불러오지 못했습니다.")); }, [setNotice]);
  const [pending, setPending] = useState(false);
  const [optimisticMessage, setOptimisticMessage] = useState<Message>();
  const [deciding, setDeciding] = useState("");
  const [undoing, setUndoing] = useState("");
  const [attachments, setAttachments] = useState<Upload[]>([]);
  const [uploads, setUploads] = useState<Upload[]>([]);
  const [uploading, setUploading] = useState(false);
  const [deletingUpload, setDeletingUpload] = useState("");
  const [deleteTarget, setDeleteTarget] = useState<Session>();
  const [deletingSession, setDeletingSession] = useState(false);

  const [showLatest, setShowLatest] = useState(false);
  const [showToolDetails, setShowToolDetails] = useState(false);
  const [copiedId, setCopiedId] = useState("");
  const [clock, setClock] = useState(Date.now());
  const [agentSettings, setAgentSettings] = useState<AgentSettings>();
  const [commands, setCommands] = useState<SlashCommand[]>([]);
  const commandQuery = /^\/([A-Za-z0-9_-]*)$/.exec(prompt)?.[1];
  const commandMatches = commandQuery === undefined ? [] : commands.filter((item) => item.name.startsWith(commandQuery.toLowerCase()));
  const fileInput = useRef<HTMLInputElement>(null);
  const conversation = useRef<HTMLDivElement>(null);
  const followLatest = useRef(true);
  const sendAttempt = useRef(0);
  const activeSessionId = useRef(session?.id);
  activeSessionId.current = session?.id;
  const running = Boolean(snapshot && !terminal.has(snapshot.run.status));
  const busy = running || pending;
  const activeTool = [...(snapshot?.tools ?? [])].reverse().find((tool) => ["pending", "running", "awaiting_approval"].includes(tool.status));
  const activity = pending
    ? "요청을 전송하고 있습니다."
    : activeTool
    ? `${toolLabel(activeTool.name)}${activeTool.status === "awaiting_approval" ? " 승인 대기" : " 중"}`
    : snapshot?.progress?.message ?? "작업을 준비하고 있습니다.";
  const toolCount = snapshot?.tools.length ?? 0;
  const activityLabel = busy ? activity : `작업 과정 ${toolCount}개`;
  const toolDetailsId = snapshot ? `run-tools-${snapshot.run.id}` : "pending-run-tools";
  const archivedSnapshots = runHistory
    .filter((item) => item.run.id !== snapshot?.run.id)
    .sort((a, b) => a.run.created_at.localeCompare(b.run.created_at));
  const archivedRunIds = new Set(archivedSnapshots.map((item) => item.run.id));
  const previousMessages = history.filter((item) => (!snapshot || item.run_id !== snapshot.run.id) && (!item.run_id || !archivedRunIds.has(item.run_id)));
  const runMessages = snapshot?.messages ?? [];
  const persistedMessages = [...previousMessages, ...runMessages];
  const pendingMessages = optimisticMessage && !persistedMessages.some((item) => item.id === optimisticMessage.id)
    ? [optimisticMessage]
    : [];
  const messages = [
    ...persistedMessages,
    ...pendingMessages,
  ];
  // Keep every run chronological: the process block sits right under the prompt
  // that started the run, and mid-run instructions and replies follow it in the
  // order they happened, so the newest item is always at the bottom.
  const promptEnd = (items: Message[]) => items[0]?.role === "user" ? 1 : 0;
  const runPromptEnd = promptEnd(runMessages);
  const leadingMessages = snapshot
    ? runMessages.slice(0, runPromptEnd)
    : [...previousMessages, ...pendingMessages];
  const restMessages = snapshot
    ? [...runMessages.slice(runPromptEnd), ...pendingMessages]
    : [];
  const pendingApprovals = snapshot?.approvals.filter((approval) => approval.status === "pending") ?? [];
  const resolvedApprovals = snapshot?.approvals.filter((approval) => approval.status !== "pending") ?? [];

  // "approved" only means the user allowed the action; the card must not look
  // successful when the approved tool then failed. A refusal is the other case:
  // the command never started, so it must not read as a failed run.
  const approvalOutcome = (approval: Snapshot["approvals"][number], tools: Snapshot["tools"]) => {
    const tool = tools.find((item) => item.id === approval.tool_call_id);
    const failed = approval.status === "approved" && tool?.status === "failed";
    const label = approval.status === "pending" ? "승인하면 현재 작업 폴더에 반영됩니다."
      : failed ? "승인됨 · 실행 실패"
      : approval.status === "approved" ? (tool?.status === "succeeded" ? "승인됨 · 실행 완료" : "승인됨 · 실행 중")
      : approval.status === "denied" ? "거절됨 · 실행 차단됨" : "만료됨";
    return { className: failed ? "approved tool-failed" : approval.status, label };
  };

  const renderApproval = (approval: Snapshot["approvals"][number]) => {
    const outcome = approvalOutcome(approval, snapshot?.tools ?? []);
    return (
    <section className={`approval-card ${outcome.className}`} key={approval.id}>
      <header>
        <span>{approval.kind === "patch" ? "FILE CHANGE" : approval.kind === "artifact" ? "REPORT OUTPUT" : "COMMAND"}</span>
        <b>{approval.summary}</b>
      </header>
      {approval.details.diff && <pre>{approval.details.diff}</pre>}
      {approval.details.argv && <code>{approval.details.argv.map((item) => JSON.stringify(item)).join(" ")}</code>}
      {approval.details.path && !approval.details.diff && <code>{approval.details.path}</code>}
      <small>{outcome.label}</small>
      {approval.status === "pending" && <footer>
        <button disabled={Boolean(deciding)} onClick={() => void decide(approval.id, "deny", approval.payload_hash)}>거절</button>
        <button className="approve" disabled={Boolean(deciding)} onClick={() => void decide(approval.id, "approve", approval.payload_hash)}>{deciding === approval.id ? "처리 중…" : "승인 및 실행"}</button>
      </footer>}
    </section>
    );
  };

  const copyMessage = async (item: Message) => {
    try {
      await navigator.clipboard.writeText(publicContent(item.content));
      setCopiedId(item.id);
      window.setTimeout(() => setCopiedId((id) => (id === item.id ? "" : id)), 1500);
    } catch {
      setNotice("메시지를 복사할 수 없습니다.");
    }
  };

  const renderMessages = (items: Message[]) => items.map((item) => {
    const content = publicContent(item.content);
    if (!content && item.role === "assistant") return null;
    const answeredAt = messageTime(item.created_at);
    const elapsed = elapsedTime(item.started_at, item.created_at);
    return <article key={item.id} className={`${item.role} ${item.status}`}>
      <label>
        <span>{item.role === "user" ? "선장" : "항해사"}</span>
        {item.role === "assistant" && answeredAt && (
          <time dateTime={item.created_at}>{answeredAt}{elapsed && ` · ${elapsed}`}</time>
        )}
      </label>
      <button type="button" className="message-copy" aria-label="메시지 복사" title="메시지 복사" onClick={() => void copyMessage(item)}>
        <span aria-hidden="true">{copiedId === item.id ? "✓" : "⧉"}</span>
      </button>
      <MessageContent content={content} />
      {item.role === "user" && item.attachments?.length ? <div className="message-attachments">{item.attachments.map((file) => <span key={file.id} className="message-attachment" title={file.name}>📎 {file.name}</span>)}</div> : null}
    </article>;
  });

  const renderArtifacts = (items: Artifact[], active = false) => <>
    {(() => {
      // Same file edited several times → one card, always the latest revision.
      const latest = new Map<string, Artifact>();
      for (const item of items) if (item.kind === "diff") latest.set(item.name, item);
      return [...latest.values()].map((item) => (
        <div className="changed-file" key={item.id}>
          <span>M</span><span>{item.name}</span>
          {active && item.undoable && <button disabled={Boolean(undoing)} onClick={() => void undo(item)}>{undoing === item.id ? "되돌리는 중…" : "되돌리기"}</button>}
        </div>
      ));
    })()}
    {items.filter((item) => item.kind === "chart").map((item) => <ChartArtifact artifact={item} key={item.id} />)}
    {items.filter((item) => item.kind !== "diff" && item.kind !== "chart").map((item) => (
      <a className="artifact-file" key={item.id} href={client.artifactUrl(item.id)} target="_blank" rel="noreferrer">
        <span>↓</span><span>{item.name}</span><small>{formatBytes(item.bytes)}</small>
      </a>
    ))}
  </>;

  // While a run is working, its live status belongs at the bottom where new
  // output appears; once finished it folds under the prompt like archived runs.
  const processBlock = (busy || toolCount > 0) && <>
    <button
      type="button"
      className="agent-activity"
      aria-expanded={showToolDetails}
      aria-controls={toolDetailsId}
      aria-live="polite"
      onClick={() => setShowToolDetails((open) => !open)}
    >
      <span aria-hidden="true">✎</span>
      <b>{activityLabel}</b>
      {busy && <time>{elapsedTime(optimisticMessage?.started_at ?? snapshot?.run.created_at, new Date(clock).toISOString())}</time>}
      <span className="ui-chevron" aria-hidden="true" />
    </button>
    {showToolDetails && toolCount > 0 && <div className="tool-accordion" id={toolDetailsId}>
      {snapshot?.tools.map((tool) => (
        <div className={`tool-card ${tool.status}`} key={tool.id}>
          <span aria-hidden="true">{tool.status === "running" ? "◌" : tool.status === "succeeded" ? "✓" : tool.status === "awaiting_approval" ? "?" : tool.status === "denied" ? "✕" : "!"}</span>
          <div><b>{toolLabel(tool.name)}</b><small>{toolDetail(tool.name, tool.args)}</small></div>
          {tool.status === "denied" ? <code>실행 차단됨</code> : tool.exit_code !== null && <code>exit {tool.exit_code}</code>}
        </div>
      ))}
    </div>}
  </>;

  // Replies, decided approvals and produced files of the active run in the order
  // they happened, so the newest item is always the lowest one.
  const runTimeline = () => {
    const time = (value?: string | null) => (value ? Date.parse(value) : NaN);
    const entries: { at: number; key: string; node: ReactNode }[] = restMessages.map((item) => ({
      at: time(item.created_at), key: `message-${item.id}`, node: renderMessages([item]),
    }));
    const extras = [
      ...resolvedApprovals.map((item) => ({ at: time(item.created_at), key: `approval-${item.id}`, node: renderApproval(item) as ReactNode })),
      ...(() => {
        // One live card per file: re-edits replace the card instead of stacking.
        const latest = new Map<string, Artifact>();
        for (const item of snapshot?.artifacts ?? []) if (item.kind === "diff") latest.set(item.name, item);
        const others = (snapshot?.artifacts ?? []).filter((item) => item.kind !== "diff");
        return [...latest.values(), ...others].map((item) => ({ at: time(item.created_at), key: `artifact-${item.id}`, node: renderArtifacts([item], true) as ReactNode }));
      })(),
    ].sort((a, b) => (Number.isNaN(a.at) ? Infinity : a.at) - (Number.isNaN(b.at) ? Infinity : b.at));
    for (const extra of extras) {
      const index = Number.isNaN(extra.at) ? -1 : entries.findIndex((entry) => entry.at > extra.at);
      entries.splice(index === -1 ? entries.length : index, 0, extra);
    }
    return entries.map((entry) => <Fragment key={entry.key}>{entry.node}</Fragment>);
  };

  useEffect(() => {
    if (!busy) return;
    setClock(Date.now());
    const timer = window.setInterval(() => setClock(Date.now()), 1000);
    return () => window.clearInterval(timer);
  }, [busy, snapshot?.run.id]);

  useEffect(() => setShowToolDetails(false), [snapshot?.run.id]);

  const send = async () => {
    if (!workspace || !session || !prompt.trim() || pending || changingModel) return;
    const attempt = ++sendAttempt.current;
    const submittedSessionId = session.id;
    const submitted = prompt.trim();
    const submittedAt = new Date().toISOString();
    const optimistic: Message = { id: `pending-${crypto.randomUUID()}`, role: "user", content: submitted, status: "complete", created_at: submittedAt, started_at: submittedAt, attachments: attachments.map((item) => ({ id: item.id, name: item.name, kind: item.kind })) };
    let accepted = false;
    setPending(true);
    setShowToolDetails(false);
    setOptimisticMessage(optimistic);
    setPrompt("");
    followLatest.current = true;
    setShowLatest(false);
    setNotice("");
    const request: RunRequest = {
      workspace_id: workspace.id,
      prompt: submitted,
      mode: "act",
      model_profile_id: "active-provider",
      reasoning_effort: effort,
      max_output_tokens: 32768,
      context_paths: selectedPath ? [selectedPath] : [],
      attachment_ids: attachments.map((item) => item.id),
    };
    try {
      if (running && snapshot) {
        const steered = await client.steerRun(snapshot.run.id, submitted);
        accepted = true;
        if (attempt !== sendAttempt.current || activeSessionId.current !== submittedSessionId) return;
        setOptimisticMessage((message) => message ? { ...message, id: steered.message_id, run_id: steered.run_id } : message);
        setAttachments([]);
        const next = await client.snapshot(snapshot.run.id);
        if (attempt !== sendAttempt.current || activeSessionId.current !== submittedSessionId) return;
        setSnapshot(next);
        setOptimisticMessage(undefined);
        return;
      }
      const run = await client.createRun(session.id, request);
      accepted = true;
      if (attempt !== sendAttempt.current || activeSessionId.current !== submittedSessionId) return;
      if (run.session_title && run.session_title !== session.title) {
        setSession({ ...session, title: run.session_title, updated_at: run.updated_at });
      }
      setSnapshot({
        run,
        messages: [{ ...optimistic, run_id: run.id }],
        snapshot_seq: run.last_event_seq,
        tools: [],
        approvals: [],
        artifacts: [],
      });
      setOptimisticMessage(undefined);
      const next = await client.snapshot(run.id);
      if (attempt !== sendAttempt.current || activeSessionId.current !== submittedSessionId) return;
      setSnapshot(next);
      setOptimisticMessage(undefined);
      setAttachments([]);
    } catch (error) {
      if (attempt !== sendAttempt.current || activeSessionId.current !== submittedSessionId) return;
      if (accepted) {
        setNotice("요청은 전달됐지만 최신 작업 상태를 불러오지 못했습니다.");
      } else {
        setOptimisticMessage(undefined);
        setPrompt((current) => current || submitted);
        setNotice(errorMessage(error, "작업을 시작할 수 없습니다."));
      }
    } finally {
      if (attempt === sendAttempt.current && activeSessionId.current === submittedSessionId) {
        setPending(false);
      }
    }
  };

  const decide = async (approvalId: string, decision: "approve" | "deny", payloadHash: string) => {
    if (!snapshot || deciding) return;
    setDeciding(approvalId);
    setNotice("");
    try {
      await client.decideApproval(approvalId, decision, payloadHash);
      setSnapshot(await client.snapshot(snapshot.run.id));
    } catch (error) {
      setNotice(errorMessage(error, "승인 결정을 처리할 수 없습니다."));
    } finally {
      setDeciding("");
    }
  };

  const undo = async (artifact: Artifact) => {
    if (!snapshot || !artifact.patch_id || !artifact.after_sha256 || undoing) return;
    setUndoing(artifact.id);
    setNotice("");
    try {
      await client.undoPatch(artifact.patch_id, artifact.name, artifact.after_sha256);
      await afterUndo(artifact.name);
      setSnapshot(await client.snapshot(snapshot.run.id));
      setNotice(`${artifact.name} 변경을 되돌렸습니다.`);
    } catch (error) {
      setNotice(errorMessage(error, "변경을 되돌릴 수 없습니다."));
    } finally {
      setUndoing("");
    }
  };

  const cancel = async () => {
    if (!snapshot) return;
    try {
      await client.cancel(snapshot.run.id);
      setSnapshot(await client.snapshot(snapshot.run.id));
    } catch (error) {
      setNotice(errorMessage(error, "작업을 중단할 수 없습니다."));
    }
  };

  const keydown = (event: KeyboardEvent<HTMLTextAreaElement>) => {
    if ((event.key === "Tab" || event.key === "Enter") && commandMatches.length && !event.nativeEvent.isComposing) {
      event.preventDefault();
      setPrompt(`/${commandMatches[0].name} `);
      return;
    }
    if (event.key === "Enter" && !event.shiftKey && !event.nativeEvent.isComposing) {
      event.preventDefault();
      void send();
    }
  };

  useEffect(() => {
    let current = true;
    setAttachments([]); setUploads([]);
    if (session) void client.uploads(session.id).then(({ items }) => {
      if (current) setUploads(items);
    }).catch(() => undefined);
    return () => { current = false; };
  }, [session?.id]);
  useEffect(() => { void client.agentSettings().then(setAgentSettings).catch(() => undefined); }, []);
  useEffect(() => {
    setCommands([]);
    if (workspace) void client.commands(workspace.id).then(({ items }) => setCommands(items)).catch(() => undefined);
  }, [workspace?.id]);
  useEffect(() => {
    sendAttempt.current += 1;
    setPending(false);
    setOptimisticMessage(undefined);
    followLatest.current = true;
    setShowLatest(false);
  }, [session?.id]);
  useEffect(() => {
    if (optimisticMessage && persistedMessages.some((item) => item.id === optimisticMessage.id)) {
      setOptimisticMessage(undefined);
    }
  }, [history.length, runHistory.length, optimisticMessage?.id, snapshot?.snapshot_seq]);
  useEffect(() => {
    if (!followLatest.current || !conversation.current) return;
    const frame = requestAnimationFrame(() => {
      if (conversation.current) conversation.current.scrollTop = conversation.current.scrollHeight;
    });
    return () => cancelAnimationFrame(frame);
  }, [history.length, optimisticMessage?.id, snapshot?.snapshot_seq]);

  const attachFiles = async (files: File[]) => {
    const list = files.slice(0, 10 - attachments.length);
    if (!session || !list.length) return;
    setUploading(true); setNotice("");
    try {
      for (const file of list) {
        const added = await client.upload(session.id, file);
        setUploads((items) => [added, ...items.filter((item) => item.id !== added.id)]);
        setAttachments((items) => items.some((item) => item.id === added.id) || items.length >= 10 ? items : [...items, added]);
      }
    } catch (error) { setNotice(errorMessage(error, "파일을 업로드하지 못했습니다.")); }
    finally { setUploading(false); }
  };

  const attach = async (event: ChangeEvent<HTMLInputElement>) => {
    const files = Array.from(event.target.files ?? []);
    event.target.value = "";
    await attachFiles(files);
  };

  const paste = (event: ClipboardEvent<HTMLFormElement>) => {
    const files = Array.from(event.clipboardData?.items ?? [])
      .filter((item) => item.kind === "file")
      .map((item) => item.getAsFile())
      .filter((file): file is File => Boolean(file));
    if (!files.length) return;
    event.preventDefault();
    void attachFiles(files);
  };

  const deleteUpload = async (upload: Upload) => {
    if (!session || pending || running || deletingUpload) return;
    setDeletingUpload(upload.id); setNotice("");
    try {
      await client.deleteUpload(session.id, upload.id);
      setUploads((items) => items.filter((item) => item.id !== upload.id));
      setAttachments((items) => items.filter((item) => item.id !== upload.id));
    } catch (error) { setNotice(errorMessage(error, "첨부 파일을 삭제하지 못했습니다.")); }
    finally { setDeletingUpload(""); }
  };

  return (
    <aside className="agent-panel panel-glass">
      <div className="agent-head">
        <div className="agent-identity"><b>항해사</b><span>{workspace?.label ?? "항구를 지정하세요"}</span></div>
        <div className="agent-head-actions">
          {sessions.length > 0 && <div className="session-toolbar">
            <SelectMenu className="session-select" ariaLabel="대화 선택" value={session?.id ?? ""} options={sessions.map((item) => ({
              value: item.id,
              label: item.title,
              actionLabel: "삭제",
              actionDisabled: running,
              onAction: () => setDeleteTarget(item),
            }))} onChange={(value) => {
              const next = sessions.find((item) => item.id === value);
              if (next) setSession(next);
            }} />
          </div>}
          <button onClick={() => void createSession()} disabled={!workspace} title="새 대화" aria-label="새 대화">＋</button>
        </div>
      </div>

      <div className="conversation-wrap">
      <div
        ref={conversation}
        className="conversation"
        aria-live="polite"
        onScroll={(event) => {
          const element = event.currentTarget;
          const nearBottom = element.scrollHeight - element.scrollTop - element.clientHeight < 72;
          followLatest.current = nearBottom;
          setShowLatest(!nearBottom);
        }}
      >
        {snapshot || messages.length || archivedSnapshots.length ? <>
          {renderMessages(previousMessages)}

          {archivedSnapshots.map((archived) => <section className="history-run" key={archived.run.id}>
            {renderMessages(archived.messages.slice(0, promptEnd(archived.messages)))}
            <details className="history-process">
              <summary>
                <span aria-hidden="true">✎</span>
                <b>작업 과정 {archived.tools.length}개</b>
                <small>{statusLabel(archived.run)}</small>
                <span className="ui-chevron" aria-hidden="true" />
              </summary>
              <div className="history-process-body">
                {archived.tools.map((tool) => <div className={`tool-card ${tool.status}`} key={tool.id}>
                  <span aria-hidden="true">{tool.status === "succeeded" ? "✓" : tool.status === "awaiting_approval" ? "?" : tool.status === "denied" ? "✕" : "!"}</span>
                  <div><b>{toolLabel(tool.name)}</b><small>{toolDetail(tool.name, tool.args)}</small></div>
                  {tool.status === "denied" ? <code>실행 차단됨</code> : tool.exit_code !== null && <code>exit {tool.exit_code}</code>}
                </div>)}
                {archived.approvals.map((approval) => <section className={`approval-card ${approvalOutcome(approval, archived.tools).className}`} key={approval.id}>
                  <header><span>{approval.kind === "patch" ? "FILE CHANGE" : approval.kind === "artifact" ? "REPORT OUTPUT" : "COMMAND"}</span><b>{approval.summary}</b></header>
                  {approval.details.diff && <pre>{approval.details.diff}</pre>}
                  {approval.details.argv && <code>{approval.details.argv.map((item) => JSON.stringify(item)).join(" ")}</code>}
                  {approval.details.path && !approval.details.diff && <code>{approval.details.path}</code>}
                  <small>{approvalOutcome(approval, archived.tools).label}</small>
                </section>)}
                {archived.error && <div className="run-error"><b>{archived.error.code}</b><span>{archived.error.message}</span></div>}
                {renderArtifacts(archived.artifacts)}
              </div>
            </details>
            {renderMessages(archived.messages.slice(promptEnd(archived.messages)))}
          </section>)}

          {(snapshot || pending) && <div className="run-meta">
            {pending ? <div className="run-status queued"><i />요청 전송 중</div> : snapshot && <div className={`run-status ${snapshot.run.status}`}><i />{statusLabel(snapshot.run)}</div>}
          </div>}

          {renderMessages(leadingMessages)}

          {!busy && processBlock}

          {runTimeline()}

          {snapshot?.error && <div className="run-error"><b>{snapshot.error.code}</b><span>{snapshot.error.message}</span></div>}

          {busy && processBlock}

          {pendingApprovals.map(renderApproval)}
        </> : (
          <div className="agent-empty">
            <span className="wheel-mark" aria-hidden="true">✦</span>
            <strong>명령을 기다리는 중</strong>
            <p>코딩·웹 검색·일반 질문과<br />문서·표·슬라이드·차트를 지원합니다.</p>
            {selectedPath && <span>현재 항해도: {selectedPath}</span>}
          </div>
        )}
      </div>
      {showLatest && <button className="jump-latest" type="button" onClick={() => {
        followLatest.current = true;
        setShowLatest(false);
        conversation.current?.scrollTo({ top: conversation.current.scrollHeight, behavior: "smooth" });
      }}>최신 답변으로 ↓</button>}
      </div>

      <form className="prompt-box" onSubmit={(event: FormEvent) => { event.preventDefault(); void send(); }} onPaste={paste}>
        {attachments.length > 0 && <div className="attachment-strip">{attachments.map((item) => <span key={item.id}>
          <i>{item.kind === "image" ? "◫" : item.kind === "audio" ? "♪" : "▤"}</i>{item.name}
          <button type="button" onClick={() => setAttachments((items) => items.filter((entry) => entry.id !== item.id))} aria-label={`${item.name} 첨부 제거`}>×</button>
        </span>)}</div>}
        {commandMatches.length > 0 && <ul className="command-menu" role="listbox" aria-label="슬래시 명령">
          {commandMatches.map((item) => <li key={item.name} role="option" aria-selected={item === commandMatches[0]}>
            <button type="button" onMouseDown={(event) => { event.preventDefault(); setPrompt(`/${item.name} `); }}>
              <b>/{item.name}</b><span>{item.description}</span>{item.source === "workspace" && <small>.odyssey/commands</small>}
            </button>
          </li>)}
        </ul>}
        <textarea
          aria-label="에이전트 요청"
          value={prompt}
          onChange={(event) => setPrompt(event.target.value)}
          onKeyDown={keydown}
          placeholder={workspace ? running ? "현재 작업에 추가 지시를 입력하세요" : "질문하거나 수행할 작업을 입력하세요 (/goal 목표 로 완료까지 자동 진행)" : "먼저 작업 폴더를 여세요"}
          disabled={!workspace || !session || pending}
        />
        <div>
          {selectedPath && <span className="context-chip"># {selectedPath.split("/").pop()}</span>}
          <div className="prompt-actions">
            <div className="prompt-controls">
              <input ref={fileInput} className="file-input" type="file" multiple aria-label="파일 첨부" accept="image/*,audio/*,.txt,.md,.csv,.json,.jsonl,.xlsx,.pptx,.docx" onChange={(event) => void attach(event)} />
              <button type="button" className="attach-button" onClick={() => fileInput.current?.click()} disabled={!session || running || uploading || attachments.length >= 10} title="파일 첨부" aria-label="파일 첨부">{uploading ? "…" : "+"}</button>
              <SelectMenu className="model-select" ariaLabel="모델 선택" title={modelSettings?.model} value={modelSettings?.model ?? ""} options={(modelSettings?.models ?? []).map((model) => ({ value: model, label: model === "qwen3.8-flash-next" ? "Qwen Flash" : model === "qwen3.8-27b" ? "Qwen 27B" : model }))} onChange={async (model) => {
                setChangingModel(true);
                try { setModelSettings(await client.selectModel(model)); setNotice("모델을 변경했습니다."); }
                catch (error) { setNotice(error instanceof Error ? error.message : "모델을 변경하지 못했습니다."); }
                finally { setChangingModel(false); }
              }} disabled={busy || changingModel || !modelSettings} placement="up" />
              <SelectMenu className="effort-select" ariaLabel="추론 강도" title="추론은 항상 활성화됩니다" value={effort} options={[{ value: "low", label: "Low" }, { value: "medium", label: "Medium" }, { value: "xhigh", label: "XHigh" }]} onChange={(value) => setEffort(value as RunRequest["reasoning_effort"])} disabled={busy || changingModel} placement="up" />
              {agentSettings && <SelectMenu className="permission-select" ariaLabel="실행 권한" value={agentSettings.permission_mode} options={[{ value: "always_ask", label: "매번 승인" }, { value: "ask_risky", label: "일부 승인" }, { value: "full_auto", label: "완전 자동" }]} onChange={async (value) => {
                try {
                  const next = await client.updateAgentSettings({ ...agentSettings, permission_mode: value as AgentSettings["permission_mode"] });
                  setAgentSettings(next); setNotice("실행 권한을 변경했습니다.");
                } catch (error) { setNotice(errorMessage(error, "실행 권한을 변경하지 못했습니다.")); }
              }} disabled={running} placement="up" />}
            </div>
            <div className="run-actions">
              {running && <button type="button" className="send stop" onClick={() => void cancel()} aria-label="작업 중단"><span className="stop-glyph" aria-hidden="true" /></button>}
              <button className="send" disabled={!prompt.trim() || pending || changingModel || !session} aria-label={running ? "추가 지시 보내기" : "요청 보내기"}>↑</button>
            </div>
          </div>
        </div>
      </form>

      {deleteTarget && <div className="modal-backdrop">
        <section className="folder-dialog file-action-dialog" role="dialog" aria-modal="true" aria-labelledby="delete-session-title">
          <header><div><span>DELETE SESSION</span><h2 id="delete-session-title">대화를 삭제할까요?</h2></div><button type="button" aria-label="삭제 확인 닫기" onClick={() => setDeleteTarget(undefined)}>×</button></header>
          <form onSubmit={(event) => {
            event.preventDefault();
            setDeletingSession(true);
            void deleteSession(deleteTarget.id)
              .then(() => setDeleteTarget(undefined))
              .catch((error) => setNotice(errorMessage(error, "대화 세션을 삭제하지 못했습니다.")))
              .finally(() => setDeletingSession(false));
          }}>
            <p className="dialog-copy"><b>{deleteTarget.title}</b> 대화와 실행 기록을 삭제합니다. 이 작업은 되돌릴 수 없습니다.</p>
            <footer><button type="button" onClick={() => setDeleteTarget(undefined)}>취소</button><button className="danger" disabled={deletingSession}>{deletingSession ? "삭제 중…" : "삭제"}</button></footer>
          </form>
        </section>
      </div>}
    </aside>
  );
}
