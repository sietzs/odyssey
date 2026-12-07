"use client";

import { useEffect, useRef, useState, type FormEvent, type KeyboardEvent, type PointerEvent as ReactPointerEvent } from "react";
import { SelectMenu } from "@/components/SelectMenu";
import { ApiError, client, type TerminalProfile } from "@/lib/api";

const defaultHeight = 240;
const minHeight = 140;
const clampHeight = (height: number) => Math.max(minHeight, Math.min(window.innerHeight * .45, height));

export function TerminalPanel({ workspaceId, workspacePath, close }: { workspaceId: string; workspacePath: string; close: () => void }) {
  const [profiles, setProfiles] = useState<TerminalProfile[]>([]);
  const [profile, setProfile] = useState("");
  const [command, setCommand] = useState("");
  const [history, setHistory] = useState<string[]>([]);
  const [historyIndex, setHistoryIndex] = useState(-1);
  const [output, setOutput] = useState("");
  const [error, setError] = useState("");
  const [running, setRunning] = useState(false);
  const [height, setHeight] = useState(defaultHeight);
  const [maxHeight, setMaxHeight] = useState(defaultHeight);
  const [status, setStatus] = useState<{ cwd: string; exit: number | null; duration: number; truncated: boolean }>({ cwd: ".", exit: null, duration: 0, truncated: false });
  const request = useRef<AbortController | null>(null);
  const activeExecution = useRef<string | null>(null);
  const drag = useRef<{ y: number; height: number } | null>(null);
  const restoredHeight = useRef(false);

  useEffect(() => {
    setStatus({ cwd: ".", exit: null, duration: 0, truncated: false });
    setOutput(""); setHistory([]); setHistoryIndex(-1);
    const fitHeight = () => {
      const maximum = Math.max(minHeight, Math.round(window.innerHeight * .45));
      setMaxHeight(maximum); setHeight((current) => Math.min(maximum, current));
    };
    fitHeight(); window.addEventListener("resize", fitHeight);
    const stored = Number(localStorage.getItem("odyssey.terminalHeight"));
    if (Number.isFinite(stored) && stored) setHeight(clampHeight(stored));
    restoredHeight.current = true;
    void client.terminalProfiles().then(({ items }) => {
      setProfiles(items);
      setProfile((current) => current || items[0]?.id || "");
    }).catch((reason) => setError(reason instanceof Error ? reason.message : "터미널 프로필을 불러오지 못했습니다."));
    return () => {
      if (activeExecution.current) void client.cancelTerminal(workspaceId, activeExecution.current).catch(() => undefined);
      request.current?.abort(); window.removeEventListener("resize", fitHeight); document.body.classList.remove("resizing-terminal");
    };
  }, [workspaceId, workspacePath]);

  useEffect(() => {
    if (restoredHeight.current) localStorage.setItem("odyssey.terminalHeight", String(Math.round(height)));
  }, [height]);

  const cancel = () => {
    if (activeExecution.current) void client.cancelTerminal(workspaceId, activeExecution.current).catch((reason) => {
      if (!(reason instanceof ApiError && reason.status === 404)) setError(reason instanceof Error ? reason.message : "서버 실행을 취소하지 못했습니다.");
    });
    request.current?.abort();
  };

  const execute = async (event: FormEvent) => {
    event.preventDefault();
    const nextCommand = command.trim();
    if (!nextCommand || !profile || running) return;
    const controller = new AbortController();
    const executionId = crypto.randomUUID();
    request.current = controller;
    activeExecution.current = executionId;
    setRunning(true); setError(""); setCommand(""); setHistory((items) => [...items, nextCommand]); setHistoryIndex(-1);
    setOutput((current) => `${current}${current ? "\n" : ""}${status.cwd}> ${nextCommand}\n`);
    try {
      const result = await client.executeTerminal(workspaceId, { profile, command: nextCommand, cwd: status.cwd, timeout_seconds: 60, execution_id: executionId }, controller.signal);
      setOutput((current) => `${current}${result.stdout}${result.stderr ? `${result.stdout && !result.stdout.endsWith("\n") ? "\n" : ""}[stderr]\n${result.stderr}` : ""}`);
      setStatus({ cwd: result.cwd, exit: result.exit_code, duration: result.duration_ms, truncated: result.truncated });
    } catch (reason) {
      if (controller.signal.aborted) setOutput((current) => `${current}^C\n[실행 취소 요청됨]\n`);
      else setError(reason instanceof Error ? reason.message : "명령을 실행하지 못했습니다.");
    } finally {
      if (request.current === controller) request.current = null;
      if (activeExecution.current === executionId) activeExecution.current = null;
      setRunning(false);
    }
  };

  const keydown = (event: KeyboardEvent<HTMLInputElement>) => {
    if (event.ctrlKey && event.key.toLowerCase() === "c" && running) { event.preventDefault(); cancel(); return; }
    if (event.key === "ArrowUp" && history.length) {
      event.preventDefault();
      const next = historyIndex < 0 ? history.length - 1 : Math.max(0, historyIndex - 1);
      setHistoryIndex(next); setCommand(history[next]);
    } else if (event.key === "ArrowDown" && historyIndex >= 0) {
      event.preventDefault();
      const next = historyIndex + 1;
      setHistoryIndex(next < history.length ? next : -1); setCommand(next < history.length ? history[next] : "");
    }
  };

  const resize = (event: ReactPointerEvent<HTMLDivElement>) => {
    if (drag.current) setHeight(clampHeight(drag.current.height + drag.current.y - event.clientY));
  };
  const stopResize = (event: ReactPointerEvent<HTMLDivElement>) => {
    if (event.currentTarget.hasPointerCapture(event.pointerId)) event.currentTarget.releasePointerCapture(event.pointerId);
    drag.current = null; document.body.classList.remove("resizing-terminal");
  };
  const shownCwd = status.cwd === "." ? workspacePath : status.cwd;

  return (
    <section className="terminal-panel panel-glass" style={{ height }} aria-label="터미널">
      <div className="terminal-resizer" role="separator" aria-label="터미널 높이 조절" aria-orientation="horizontal" aria-valuemin={minHeight} aria-valuemax={maxHeight} aria-valuenow={Math.round(height)} tabIndex={0}
        onPointerDown={(event) => { event.currentTarget.setPointerCapture(event.pointerId); drag.current = { y: event.clientY, height }; document.body.classList.add("resizing-terminal"); }}
        onPointerMove={resize} onPointerUp={stopResize} onPointerCancel={stopResize}
        onKeyDown={(event) => { if (!["ArrowUp", "ArrowDown", "Home"].includes(event.key)) return; event.preventDefault(); setHeight(event.key === "Home" ? defaultHeight : clampHeight(height + (event.key === "ArrowUp" ? 16 : -16))); }}
        onDoubleClick={() => setHeight(defaultHeight)} />
      <header>
        <b>TERMINAL</b>
        <SelectMenu ariaLabel="터미널 프로필" value={profile} options={profiles.map((item) => ({ value: item.id, label: item.label }))} onChange={setProfile} disabled={!profiles.length || running} placement="up" />
        <span title={shownCwd}>{shownCwd}</span>
        <small>EXIT {status.exit ?? "—"} · {status.duration}ms{status.truncated ? " · TRUNCATED" : ""}</small>
        <button type="button" onClick={() => { setOutput(""); setError(""); }}>Clear</button>
        <button type="button" onClick={close} aria-label="터미널 닫기">×</button>
      </header>
      <pre aria-label="터미널 출력">{output || "명령을 입력하세요."}</pre>
      <form onSubmit={execute}>
        <span aria-hidden="true">›</span>
        <input aria-label="터미널 명령" autoFocus autoComplete="off" value={command} onChange={(event) => setCommand(event.target.value)} onKeyDown={keydown} placeholder={profile ? "명령 입력" : "프로필을 불러오는 중…"} disabled={!profile} />
        {running ? <button type="button" onClick={cancel}>중지</button> : <button disabled={!command.trim() || !profile}>실행</button>}
      </form>
      {error && <div className="terminal-error" role="status">{error}</div>}
    </section>
  );
}
