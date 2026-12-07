"use client";

import { useEffect, useRef, useState, type CSSProperties, type PointerEvent as ReactPointerEvent } from "react";
import { AgentPanel } from "@/components/AgentPanel";
import { CodeEditor } from "@/components/CodeEditor";
import { Explorer } from "@/components/Explorer";
import { OceanBackdrop, oceanMood } from "@/components/OceanBackdrop";
import { PathDialog } from "@/components/PathDialog";
import { RevealDialog } from "@/components/RevealDialog";
import { QuickOpen } from "@/components/QuickOpen";
import { SettingsDrawer } from "@/components/SettingsDrawer";
import { SSHModal } from "@/components/SSHModal";
import { TerminalPanel } from "@/components/TerminalPanel";
import { WorkspaceSwitcher } from "@/components/WorkspaceSwitcher";
import { WorkspaceSearch } from "@/components/WorkspaceSearch";
import { useWorkspaceAgent } from "@/hooks/useWorkspaceAgent";
import { defaultAppearance, editorFontStacks, programFontStacks, readAppearance, type AppearanceSettings } from "@/lib/appearance";

const minutesOf = (date: Date) => date.getHours() * 60 + date.getMinutes();
const tideAt = (minutes: number) => {
  if (minutes < 360 || minutes > 1380) return 1;
  if (minutes <= 720) return (minutes - 360) / 720;
  if (minutes <= 1080) return 0.5 + (minutes - 720) / 360 * 0.34;
  return 0.84 + (minutes - 1080) / 300 * 0.16;
};
const clockAt = (minutes: number) =>
  `${String(Math.floor(minutes / 60)).padStart(2, "0")}:${String(minutes % 60).padStart(2, "0")}`;
const defaultExplorerWidth = 248;
const defaultAgentWidth = 406;
const clamp = (value: number, minimum: number, maximum: number) => Math.max(minimum, Math.min(maximum, value));

export function WorkspaceShell() {
  const state = useWorkspaceAgent();
  const [selectedMinutes, setSelectedMinutes] = useState(720);
  const [settingsOpen, setSettingsOpen] = useState(false);
  const [sshOpen, setSSHOpen] = useState(false);
  const [terminalOpen, setTerminalOpen] = useState(false);
  const [quickOpen, setQuickOpen] = useState(false);
  const [searchOpen, setSearchOpen] = useState(false);
  const [reveal, setReveal] = useState<{ path: string; line: number; requestId: number }>();
  const [cursor, setCursor] = useState({ line: 1, column: 1 });
  const [explorerWidth, setExplorerWidth] = useState(defaultExplorerWidth);
  const [agentWidth, setAgentWidth] = useState(defaultAgentWidth);
  const [appearance, setAppearance] = useState<AppearanceSettings>(defaultAppearance);
  const workspaceGrid = useRef<HTMLDivElement>(null);
  const clockOffset = useRef(0);
  const dragState = useRef<{ side: "explorer" | "agent"; x: number; explorer: number; agent: number } | null>(null);
  const restoredPanes = useRef(false);
  const tide = tideAt(selectedMinutes);
  const modalOpen = state.pathDialogOpen || settingsOpen || sshOpen || quickOpen || searchOpen;
  const seaStyle = { "--sea-progress": `${Math.min(100, selectedMinutes / 1439 * 100)}%` } as CSSProperties;
  const gridStyle = {
    "--explorer-width": `${explorerWidth}px`,
    "--agent-width": `${agentWidth}px`,
  } as CSSProperties;
  const fonts = programFontStacks[appearance.uiFont];
  const appearanceStyle = {
    "--font-ui": fonts.ui,
    "--font-code": fonts.code,
    "--ui-font-delta": `${appearance.uiFontSize - defaultAppearance.uiFontSize}px`,
    "--ink": appearance.uiColor,
    "--editor-font": editorFontStacks[appearance.editorFont],
    "--editor-font-size": `${appearance.editorFontSize}px`,
    "--editor-ink": appearance.editorColor,
  } as CSSProperties;

  useEffect(() => {
    const syncClock = () => setSelectedMinutes((minutesOf(new Date()) + clockOffset.current + 1440) % 1440);
    syncClock();
    const timer = window.setInterval(syncClock, 1_000);
    return () => window.clearInterval(timer);
  }, []);

  useEffect(() => setAppearance(readAppearance()), []);

  const updateAppearance = (next: AppearanceSettings) => {
    setAppearance(next);
    localStorage.setItem("odyssey.appearance", JSON.stringify(next));
  };

  useEffect(() => {
    const storedExplorer = Number(localStorage.getItem("odyssey.explorerWidth"));
    const storedAgent = Number(localStorage.getItem("odyssey.agentWidth"));
    if (Number.isFinite(storedExplorer) && storedExplorer) setExplorerWidth(clamp(storedExplorer, 180, 420));
    if (Number.isFinite(storedAgent) && storedAgent) setAgentWidth(clamp(storedAgent, 300, 620));
    restoredPanes.current = true;
  }, []);

  useEffect(() => {
    if (!restoredPanes.current) return;
    localStorage.setItem("odyssey.explorerWidth", String(explorerWidth));
    localStorage.setItem("odyssey.agentWidth", String(agentWidth));
  }, [agentWidth, explorerWidth]);

  useEffect(() => {
    if (reveal?.path !== state.activePath) setCursor({ line: 1, column: 1 });
  }, [reveal?.path, state.activePath]);

  useEffect(() => {
    const shortcuts = (event: KeyboardEvent) => {
      if (!(event.ctrlKey || event.metaKey) || event.altKey) return;
      const target = event.target instanceof HTMLElement ? event.target : null;
      const editable = Boolean(target?.closest('input, textarea, select, [contenteditable="true"], [role="textbox"]'));
      const codeEditor = Boolean(target?.closest('[aria-label="코드 편집기"]'));
      const handled = (event.key.toLowerCase() === "p" && !event.shiftKey)
        || (event.key.toLowerCase() === "f" && event.shiftKey)
        || (event.key.toLowerCase() === "w" && !event.shiftKey)
        || ["PageUp", "PageDown"].includes(event.key);
      if ((editable && !codeEditor) || document.querySelector('[role="dialog"][aria-modal="true"]')) {
        if (handled) event.preventDefault();
        return;
      }
      if (event.key.toLowerCase() === "p" && !event.shiftKey) {
        event.preventDefault();
        if (state.workspace && !modalOpen) setQuickOpen(true);
        return;
      }
      if (event.key.toLowerCase() === "f" && event.shiftKey) {
        event.preventDefault();
        if (state.workspace && !modalOpen) setSearchOpen(true);
        return;
      }
      if (event.key.toLowerCase() === "w" && !event.shiftKey) {
        event.preventDefault();
        if (state.opened) state.closeFile(state.opened.path);
        return;
      }
      if (!["PageUp", "PageDown"].includes(event.key) || state.tabs.length < 2) return;
      event.preventDefault();
      const index = state.tabs.findIndex((tab) => tab.path === state.activePath);
      const direction = event.key === "PageDown" ? 1 : -1;
      state.selectFile(state.tabs[(index + direction + state.tabs.length) % state.tabs.length].path);
    };
    window.addEventListener("keydown", shortcuts);
    return () => window.removeEventListener("keydown", shortcuts);
  }, [modalOpen, state.activePath, state.opened, state.tabs, state.workspace, state.closeFile, state.selectFile]);

  const resizePane = (event: ReactPointerEvent<HTMLDivElement>) => {
    const drag = dragState.current;
    const grid = workspaceGrid.current;
    if (!drag || !grid) return;
    const delta = event.clientX - drag.x;
    const usable = grid.clientWidth - 50 - 24;
    if (drag.side === "explorer") {
      setExplorerWidth(clamp(drag.explorer + delta, 180, Math.max(180, usable - agentWidth - 340)));
    } else {
      setAgentWidth(clamp(drag.agent - delta, 300, Math.max(300, usable - explorerWidth - 340)));
    }
  };

  const startResize = (side: "explorer" | "agent", event: ReactPointerEvent<HTMLDivElement>) => {
    event.currentTarget.setPointerCapture(event.pointerId);
    dragState.current = { side, x: event.clientX, explorer: explorerWidth, agent: agentWidth };
    document.body.classList.add("resizing-panes");
  };

  const stopResize = (event: ReactPointerEvent<HTMLDivElement>) => {
    if (event.currentTarget.hasPointerCapture(event.pointerId)) event.currentTarget.releasePointerCapture(event.pointerId);
    dragState.current = null;
    document.body.classList.remove("resizing-panes");
  };

  if (!state.ready) return (
    <div className="boot">
      <OceanBackdrop timeOfDay={tide} clockMinutes={selectedMinutes} />
      <div className="boot-card"><span className="ship-wheel">✦</span><b>ODYSSEY</b><small>작업 공간을 여는 중…</small></div>
    </div>
  );

  if (!state.connected) return (
    <div className="boot">
      <OceanBackdrop timeOfDay={tide} clockMinutes={selectedMinutes} />
      <div className="boot-card error-screen"><b>작업 환경을 열 수 없음</b><span>{state.notice}</span></div>
    </div>
  );

  return (
    <div className={`odyssey-shell ${terminalOpen ? "terminal-open" : ""}`} style={appearanceStyle}>
      <OceanBackdrop timeOfDay={tide} clockMinutes={selectedMinutes} />
      <div className="shell-shade" aria-hidden="true" />

      <header className="topbar panel-glass">
        <div className="brand">
          <span className="brand-compass" aria-hidden="true">✦</span>
          <div><b>ODYSSEY</b><small>WORKSPACE</small></div>
        </div>

        <div className="workspace-picker">
          <WorkspaceSwitcher
            current={state.workspace}
            items={state.workspaces}
            choose={state.chooseWorkspace}
            hide={state.hideWorkspace}
            update={state.updateWorkspace}
            openFolder={() => void state.openFolder()}
            openPath={() => { if (!modalOpen) state.setPathDialogOpen(true); }}
          />
          <div className="workspace-actions">
            <button className="open-folder" onClick={() => void state.openFolder()} disabled={state.pickingFolder}>
              <span aria-hidden="true">▱</span>{state.pickingFolder ? "탐색기 여는 중…" : state.remote ? "원격 폴더 열기" : "탐색기로 열기"}
            </button>
            <button className="manual-path" onClick={() => { if (!modalOpen) state.setPathDialogOpen(true); }}>절대 경로</button>
            <button className="terminal-toggle" onClick={() => setTerminalOpen((open) => !open)} disabled={!state.workspace}>{terminalOpen ? "터미널 닫기" : "터미널"}</button>
          </div>
        </div>

        <div className="sea-control" style={seaStyle}>
          <div className="sea-readout"><span>{oceanMood(tide)}</span><b>{clockAt(selectedMinutes)}</b></div>
          <div className="sea-adjust">
            <input
              className="sea-time-slider"
              aria-label="바다 시간"
              type="range"
              min="0"
              max="1439"
              value={selectedMinutes}
              onChange={(event) => {
                const minutes = Number(event.target.value);
                clockOffset.current = minutes - minutesOf(new Date());
                setSelectedMinutes(minutes);
              }}
            />
          </div>
        </div>

        <div className="workspace-actions"><button type="button" disabled={modalOpen} onClick={() => setSSHOpen(true)} aria-label="SSH 서버 관리">SSH</button></div>
      </header>

      <div ref={workspaceGrid} className="workspace-grid" style={gridStyle}>
        <aside className="activity panel-glass" aria-label="활동 표시줄">
          <button title="빠른 파일 열기 (Ctrl+P)" aria-label="빠른 파일 열기" disabled={!state.workspace || modalOpen} onClick={() => setQuickOpen(true)}>▱</button>
          <button title="검색" aria-label="검색" disabled={!state.workspace || modalOpen} onClick={() => setSearchOpen(true)}>⌕</button>
          <span />
          <button title="설정" aria-label="설정" disabled={modalOpen} onClick={() => setSettingsOpen(true)}>⚙</button>
        </aside>
        <Explorer
          workspace={state.workspace}
          files={state.files}
          openedPath={state.opened?.path}
          openFile={(path) => void state.openFile(path)}
          pinFile={(path) => void state.pinFile(path)}
          refresh={() => void state.refreshFiles()}
          loadFolder={state.loadFolder}
          loadMoreFolder={state.loadMoreFolder}
          paging={state.paging}
          openFolder={() => void state.openFolder()}
          openPath={() => { if (!modalOpen) state.setPathDialogOpen(true); }}
          pickingFolder={state.pickingFolder}
          notify={state.setNotice}
          createEntry={state.createEntry}
          moveEntry={state.moveEntry}
          copyEntry={state.copyEntry}
          deleteEntry={state.deleteEntry}
          revealEntry={state.revealEntry}
        />
        <div
          className="pane-resizer explorer-resizer"
          role="separator"
          aria-label="탐색기 너비 조절"
          aria-orientation="vertical"
          aria-valuemin={180}
          aria-valuemax={420}
          aria-valuenow={explorerWidth}
          tabIndex={0}
          onPointerDown={(event) => startResize("explorer", event)}
          onPointerMove={resizePane}
          onPointerUp={stopResize}
          onPointerCancel={stopResize}
          onKeyDown={(event) => {
            if (!['ArrowLeft', 'ArrowRight', 'Home'].includes(event.key)) return;
            event.preventDefault();
            setExplorerWidth(event.key === 'Home' ? defaultExplorerWidth : clamp(explorerWidth + (event.key === 'ArrowRight' ? 16 : -16), 180, 420));
          }}
          onDoubleClick={() => setExplorerWidth(defaultExplorerWidth)}
        />
        <CodeEditor tabs={state.tabs} opened={state.opened} source={state.source} setSource={state.setSource} dirty={state.dirty} select={state.selectFile} close={state.closeFile} save={state.save} onCursorChange={(line, column) => setCursor({ line, column })} reveal={reveal} />
        <div
          className="pane-resizer agent-resizer"
          role="separator"
          aria-label="대화창 너비 조절"
          aria-orientation="vertical"
          aria-valuemin={300}
          aria-valuemax={620}
          aria-valuenow={agentWidth}
          tabIndex={0}
          onPointerDown={(event) => startResize("agent", event)}
          onPointerMove={resizePane}
          onPointerUp={stopResize}
          onPointerCancel={stopResize}
          onKeyDown={(event) => {
            if (!['ArrowLeft', 'ArrowRight', 'Home'].includes(event.key)) return;
            event.preventDefault();
            setAgentWidth(event.key === 'Home' ? defaultAgentWidth : clamp(agentWidth + (event.key === 'ArrowLeft' ? 16 : -16), 300, 620));
          }}
          onDoubleClick={() => setAgentWidth(defaultAgentWidth)}
        />
        <AgentPanel
          workspace={state.workspace}
          sessions={state.sessions}
          session={state.session}
          setSession={state.setSession}
          createSession={state.createSession}
          deleteSession={state.deleteSession}
          history={state.history}
          runHistory={state.runHistory}
          snapshot={state.snapshot}
          setSnapshot={state.setSnapshot}
          selectedPath={state.opened?.path}
          setNotice={state.setNotice}
          afterUndo={state.afterUndo}
        />
      </div>

      {terminalOpen && state.workspace && <TerminalPanel workspaceId={state.workspace.id} workspacePath={state.workspace.display_path} close={() => setTerminalOpen(false)} />}

      <footer className="statusbar">
        <span><i />{state.workspace ? state.workspace.label : "항구 미지정"}</span>
        <span aria-label="편집기 상태">{state.opened ? `Ln ${cursor.line}, Col ${cursor.column} · ${state.source.split("\n").length} lines · UTF-8` : "Ready on local waters"}</span>
      </footer>

      {state.notice && <div className="toast" role="status"><span>{state.notice}</span><button onClick={() => state.setNotice("")} aria-label="알림 닫기">×</button></div>}
      {state.pathDialogOpen && <PathDialog remote={state.remote} close={() => state.setPathDialogOpen(false)} create={state.addWorkspace} />}
      {state.revealState && <RevealDialog state={state.revealState} close={() => state.setRevealState(undefined)} />}
      {settingsOpen && <SettingsDrawer appearance={appearance} setAppearance={updateAppearance} close={() => setSettingsOpen(false)} />}
      {sshOpen && <SSHModal close={() => setSSHOpen(false)} />}
      {quickOpen && state.workspace && <QuickOpen files={state.files} open={(path) => void state.pinFile(path)} close={() => setQuickOpen(false)} />}
      {searchOpen && state.workspace && <WorkspaceSearch workspaceId={state.workspace.id} open={(path, line) => { setReveal({ path, line, requestId: Date.now() }); void state.pinFile(path); }} close={() => setSearchOpen(false)} />}
    </div>
  );
}
