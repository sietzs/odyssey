"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { pickBrowserFolder, showBrowserFolder } from "@/lib/browserFolders";
import type { RevealState } from "@/components/RevealDialog";
import { applyRunEvent, type RunEvent } from "@/lib/runEvents";
import {
  client,
  type FileContent,
  type FileItem,
  type Message,
  type Run,
  type Session,
  type Snapshot,
  type Workspace,
} from "@/lib/api";

const terminal = new Set(["succeeded", "failed", "cancelled", "interrupted"]);
const maxTabs = 10;
const tabLimitNotice = "탭은 최대 10개까지 열 수 있습니다. 기존 탭을 닫아 주세요.";

export type EditorTab = FileContent & { draft: string; pinned: boolean };

function errorMessage(error: unknown, fallback: string) {
  return error instanceof Error ? error.message : fallback;
}

export function useWorkspaceAgent() {
  const [ready, setReady] = useState(false);
  const [connected, setConnected] = useState(false);
  const [remote, setRemote] = useState(false);
  const [workspaces, setWorkspaces] = useState<Workspace[]>([]);
  const [workspace, setWorkspace] = useState<Workspace>();
  const [sessions, setSessions] = useState<Session[]>([]);
  const [session, setSession] = useState<Session>();
  const [history, setHistory] = useState<Message[]>([]);
  const [runHistory, setRunHistory] = useState<Snapshot[]>([]);
  const [files, setFiles] = useState<FileItem[]>([]);
  const [tabs, setTabs] = useState<EditorTab[]>([]);
  const [activePath, setActivePath] = useState("");
  const [snapshot, setSnapshot] = useState<Snapshot>();
  const [notice, setNotice] = useState("");
  // 폴더별 목록 진행 상황: 서버에 항목이 total 개 있고 그중 loaded 개를 받았다 (loaded < total 이면 '더 보기')
  const [paging, setPaging] = useState<Record<string, { total: number; loaded: number }>>({});
  const pagingRef = useRef(paging);
  pagingRef.current = paging;
  const [pathDialogOpen, setPathDialogOpen] = useState(false);
  const [pickingFolder, setPickingFolder] = useState(false);
  const [revealState, setRevealState] = useState<RevealState>();
  const loadedWorkspace = useRef("");
  const loadedFolders = useRef(new Set([""]));
  const loadingFolders = useRef(new Set<string>());
  const workspaceGeneration = useRef(0);
  const sessionGeneration = useRef(0);
  const openRequest = useRef(0);
  const tabsRef = useRef(tabs);
  tabsRef.current = tabs;
  const opened = tabs.find((tab) => tab.path === activePath);
  const source = opened?.draft ?? "";
  const dirty = Boolean(opened && opened.draft !== opened.content);
  const hasDirtyTabs = tabs.some((tab) => tab.draft !== tab.content);
  const liveState = useRef({ workspace, opened, dirty: false });
  liveState.current = { workspace, opened, dirty };
  const liveSession = useRef(session);
  liveSession.current = session;

  useEffect(() => {
    const warn = (event: BeforeUnloadEvent) => {
      if (!hasDirtyTabs) return;
      event.preventDefault();
      event.returnValue = "";
    };
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [hasDirtyTabs]);

  const refreshFiles = useCallback(async (workspaceId?: string) => {
    const id = workspaceId ?? liveState.current.workspace?.id;
    if (!id) return;
    const generation = workspaceGeneration.current;
    const requestedFolders = [...loadedFolders.current];
    const results = await Promise.allSettled(requestedFolders.map(async (path) => {
      const response = await client.files(id, path);
      return { path, items: response.items, total: response.total ?? response.items.length };
    }));
    if (generation !== workspaceGeneration.current || liveState.current.workspace?.id !== id) return;
    const refreshed = new Map<string, FileItem[]>();
    const unavailable = new Set<string>();
    results.forEach((result, index) => {
      if (result.status === "fulfilled") refreshed.set(result.value.path, result.value.items);
      else unavailable.add(requestedFolders[index]);
    });
    unavailable.delete("");
    unavailable.forEach((path) => loadedFolders.current.delete(path));
    // 새로 받은 것은 첫 페이지뿐이므로 '더 보기' 진행 상황도 그에 맞춘다
    setPaging((current) => {
      const next = { ...current };
      results.forEach((result) => {
        if (result.status === "fulfilled") next[result.value.path] = { total: result.value.total, loaded: result.value.items.length };
      });
      return next;
    });
    setFiles((items) => {
      const files = new Map(items.map((item) => [item.path, item]));
      const parentPath = (path: string) => path.split("/").slice(0, -1).join("/");
      refreshed.forEach((_, path) => {
        files.forEach((item, itemPath) => {
          if (parentPath(item.path) === path) files.delete(itemPath);
        });
      });
      unavailable.forEach((path) => {
        files.forEach((_, itemPath) => {
          if (itemPath === path || itemPath.startsWith(`${path}/`)) files.delete(itemPath);
        });
      });
      refreshed.forEach((children) => children.forEach((item) => files.set(item.path, item)));
      return [...files.values()];
    });
  }, []);

  const loadFolder = useCallback(async (path: string) => {
    const id = liveState.current.workspace?.id;
    const loadingKey = `${id}\0${path}`;
    if (!id || loadedFolders.current.has(path) || loadingFolders.current.has(loadingKey)) return;
    const generation = workspaceGeneration.current;
    loadingFolders.current.add(loadingKey);
    try {
      const result = await client.files(id, path);
      if (generation !== workspaceGeneration.current || liveState.current.workspace?.id !== id) return;
      loadedFolders.current.add(path);
      // 파일이 아주 많은 폴더는 서버가 앞부분만 보낸다 → 탐색기의 '더 보기'로 이어서 받는다
      setPaging((p) => ({ ...p, [path]: { total: result.total ?? result.items.length, loaded: result.items.length } }));
      setFiles((items) => {
        const merged = new Map(items.map((item) => [item.path, item]));
        result.items.forEach((item) => merged.set(item.path, item));
        return [...merged.values()];
      });
    } finally {
      loadingFolders.current.delete(loadingKey);
    }
  }, []);

  // 파일이 아주 많은 폴더의 다음 항목들을 이어서 받는다 ('더 보기')
  const loadMoreFolder = useCallback(async (path: string) => {
    const id = liveState.current.workspace?.id;
    if (!id) return;
    const generation = workspaceGeneration.current;
    const offset = pagingRef.current[path]?.loaded ?? 0;
    const result = await client.files(id, path, offset);
    if (generation !== workspaceGeneration.current || liveState.current.workspace?.id !== id) return;
    setFiles((items) => {
      const merged = new Map(items.map((item) => [item.path, item]));
      result.items.forEach((item) => merged.set(item.path, item));
      return [...merged.values()];
    });
    setPaging((p) => ({ ...p, [path]: { total: result.total ?? offset + result.items.length, loaded: offset + result.items.length } }));
  }, []);

  useEffect(() => {
    void (async () => {
      try {
        await client.localAuth();
        setRemote((await client.sshSettings()).remote);
        setConnected(true);
        const { items } = await client.workspaces();
        setWorkspaces(items);
        setWorkspace(items[0]);
      } catch (error) {
        setNotice(errorMessage(error, "작업 환경에 연결할 수 없습니다."));
      } finally {
        setReady(true);
      }
    })();
  }, []);

  useEffect(() => {
    if (!workspace || loadedWorkspace.current === workspace.id) return;
    loadedWorkspace.current = workspace.id;
    loadedFolders.current = new Set([""]);
    setPaging({});
    const generation = ++workspaceGeneration.current;
    const workspaceId = workspace.id;
    openRequest.current += 1;
    tabsRef.current = [];
    setFiles([]);
    setTabs([]);
    setActivePath("");
    setSnapshot(undefined);
    setSessions([]);
    setSession(undefined);
    setHistory([]);
    setRunHistory([]);
    setNotice("");
    void (async () => {
      try {
        const [fileResult, sessionResult] = await Promise.all([client.files(workspaceId, ""), client.sessions()]);
        if (generation !== workspaceGeneration.current || liveState.current.workspace?.id !== workspaceId) return;
        const next = sessionResult.items[0] ?? (await client.createSession("새 항해", workspaceId));
        if (generation !== workspaceGeneration.current || liveState.current.workspace?.id !== workspaceId) return;
        setFiles(fileResult.items);
        setPaging({ "": { total: fileResult.total ?? fileResult.items.length, loaded: fileResult.items.length } });
        setSessions(sessionResult.items.length ? sessionResult.items : [next]);
        setSession(next);
      } catch (error) {
        if (generation === workspaceGeneration.current && liveState.current.workspace?.id === workspaceId) {
          setNotice(errorMessage(error, "작업 폴더를 열 수 없습니다."));
        }
      }
    })();
  }, [workspace]);

  useEffect(() => {
    if (!session) return;
    const generation = ++sessionGeneration.current;
    const sessionId = session.id;
    let active = true;
    setSnapshot(undefined);
    setHistory([]);
    setRunHistory([]);
    void client
      .sessionDetail(sessionId)
      .then(async ({ runs, messages, snapshots }) => {
        if (!active || generation !== sessionGeneration.current || liveSession.current?.id !== sessionId) return;
        setHistory(messages);
        setRunHistory(snapshots);
        if (snapshots[0]) {
          setSnapshot(snapshots[0]);
        } else if (runs[0]) {
          const next = await client.snapshot(runs[0].id);
          if (active && generation === sessionGeneration.current && liveSession.current?.id === sessionId) setSnapshot(next);
        }
      })
      .catch(() => undefined);
    return () => { active = false; };
  }, [session?.id]);

  useEffect(() => {
    if (!session || !snapshot || !terminal.has(snapshot.run.status)) return;
    const generation = sessionGeneration.current;
    const sessionId = session.id;
    void client
      .sessionDetail(sessionId)
      .then((detail) => {
        if (generation === sessionGeneration.current && liveSession.current?.id === sessionId) {
          setHistory(detail.messages);
          setRunHistory(detail.snapshots);
        }
      })
      .catch(() => undefined);
  }, [session?.id, snapshot?.run.id, snapshot?.run.status]);

  useEffect(() => {
    const run = snapshot?.run;
    if (!run || terminal.has(run.status)) return;
    let active = true;
    let inFlight = false;
    let finished = false;
    let completed = false;
    let finalAttempts = 0;
    let finalRetryTimer: number | undefined;
    const stream = new EventSource(`/api/v1/runs/${run.id}/events?after_seq=${snapshot.snapshot_seq}`);
    const pull = async (force = false) => {
      if (!active || completed) return;
      if (inFlight) { finished ||= force; return; }
      if (force) finalAttempts += 1;
      inFlight = true;
      try {
        const next = await client.snapshot(run.id);
        if (!active) return;
        setSnapshot((current) => current?.run.id === run.id && current.snapshot_seq > next.snapshot_seq ? current : next);
        if (terminal.has(next.run.status)) {
          const generation = workspaceGeneration.current;
          const workspaceId = liveState.current.workspace?.id;
          completed = true;
          stream.close();
          await refreshFiles(workspaceId);
          if (!workspaceId || generation !== workspaceGeneration.current || liveState.current.workspace?.id !== workspaceId) return;
          const current = liveState.current;
          if (current.opened && !current.dirty) {
            const latest = await client.file(workspaceId, current.opened.path);
            if (generation !== workspaceGeneration.current || liveState.current.workspace?.id !== workspaceId) return;
            setTabs((items) => generation === workspaceGeneration.current && liveState.current.workspace?.id === workspaceId
              ? items.map((tab) => tab.path === latest.path && tab.draft === tab.content
                ? { ...latest, draft: latest.content, pinned: tab.pinned }
                : tab)
              : items);
          }
        } else if (force && finalAttempts < 3) {
          finalRetryTimer = window.setTimeout(() => {
            finalRetryTimer = undefined;
            void pull(true);
          }, finalAttempts * 150);
        }
      } catch {
        if (force && active && finalAttempts < 3) {
          finalRetryTimer = window.setTimeout(() => {
            finalRetryTimer = undefined;
            void pull(true);
          }, finalAttempts * 150);
        }
      } finally {
        inFlight = false;
        if (!active || completed) return;
        if (finalRetryTimer !== undefined) return;
        if (finished) { finished = false; void pull(true); }
      }
    };
    stream.addEventListener("run.event", (raw) => {
      const event = JSON.parse((raw as MessageEvent<string>).data) as RunEvent;
      if (!active || event.run_id !== run.id) return;
      // Final snapshot remains authoritative; all intermediate state comes from SSE.
      const terminalStatus = event.type === "run.status" && terminal.has((event.payload.run as Run).status);
      if (event.type !== "run.finished" && !terminalStatus) {
        setSnapshot((current) => current ? applyRunEvent(current, event) : current);
        return;
      }
      if (inFlight) finished = true;
      else void pull(true);
    });
    return () => {
      active = false;
      if (finalRetryTimer !== undefined) window.clearTimeout(finalRetryTimer);
      stream.close();
    };
  }, [refreshFiles, snapshot?.run.id, snapshot?.run.status]);

  const openFile = async (path: string, pinned = false) => {
    if (!workspace) return;
    const workspaceId = workspace.id;
    const generation = workspaceGeneration.current;
    const request = ++openRequest.current;
    const existing = tabsRef.current.find((tab) => tab.path === path);
    if (existing) {
      if (pinned && !existing.pinned) {
        const updated = tabsRef.current.map((tab) => tab.path === path ? { ...tab, pinned: true } : tab);
        tabsRef.current = updated;
        setTabs(updated);
      }
      setActivePath(path);
      setNotice("");
      return;
    }
    if (tabsRef.current.length >= maxTabs && (pinned || !tabsRef.current.some((tab) => !tab.pinned))) {
      setNotice(tabLimitNotice);
      return;
    }
    try {
      const next = await client.file(workspaceId, path);
      if (generation !== workspaceGeneration.current || liveState.current.workspace?.id !== workspaceId) return;
      if (!pinned && request !== openRequest.current) return;
      const current = tabsRef.current;
      const loaded = current.find((tab) => tab.path === path);
      let updated: EditorTab[];
      if (loaded) {
        updated = pinned ? current.map((tab) => tab.path === path ? { ...tab, pinned: true } : tab) : current;
      } else {
        const tab = { ...next, draft: next.content, pinned };
        const preview = current.findIndex((item) => !item.pinned);
        if (pinned && current.length >= maxTabs) {
          setNotice(tabLimitNotice);
          return;
        }
        if (!pinned && preview >= 0) {
          updated = [...current];
          updated[preview] = tab;
        } else {
          if (current.length >= maxTabs) {
            setNotice(tabLimitNotice);
            return;
          }
          updated = [...current, tab];
        }
      }
      tabsRef.current = updated;
      setTabs(updated);
      if (request === openRequest.current) setActivePath(path);
      setNotice("");
    } catch (error) {
      if (generation === workspaceGeneration.current && liveState.current.workspace?.id === workspaceId) {
        setNotice(errorMessage(error, "파일을 열 수 없습니다."));
      }
    }
  };

  const pinFile = (path: string) => openFile(path, true);

  const selectFile = (path: string) => {
    if (tabsRef.current.some((tab) => tab.path === path)) setActivePath(path);
  };

  const setSource = (value: string) => {
    const updated = tabsRef.current.map((tab) => tab.path === activePath
      ? { ...tab, draft: value, pinned: true }
      : tab);
    tabsRef.current = updated;
    setTabs(updated);
  };

  const save = async () => {
    if (!workspace || !opened || !dirty) return;
    const savedSource = opened.draft;
    try {
      const result = await client.saveFile(workspace.id, opened.path, savedSource, opened.sha256);
      const updated = tabsRef.current.map((tab) => tab.path === opened.path
        ? { ...tab, content: savedSource, sha256: result.sha256 }
        : tab);
      tabsRef.current = updated;
      setTabs(updated);
      setNotice("항해 일지에 저장했습니다.");
    } catch (error) {
      setNotice(errorMessage(error, "파일을 저장할 수 없습니다."));
    }
  };

  const closeFile = (path = activePath) => {
    const current = tabsRef.current;
    const index = current.findIndex((tab) => tab.path === path);
    if (index < 0) return;
    const closing = current[index];
    if (closing.draft !== closing.content) {
      setNotice("저장하지 않은 변경이 있어 파일을 닫지 않았습니다.");
      return;
    }
    const remaining = current.filter((tab) => tab.path !== path);
    tabsRef.current = remaining;
    setTabs(remaining);
    if (activePath === path) setActivePath(remaining[Math.min(index, remaining.length - 1)]?.path ?? "");
  };

  const createEntry = async (path: string, kind: "file" | "folder") => {
    if (!workspace) return;
    await client.createEntry(workspace.id, path, kind);
    await refreshFiles();
    setNotice(kind === "file" ? "새 파일을 만들었습니다." : "새 폴더를 만들었습니다.");
  };

  const moveEntry = async (sourcePath: string, destinationPath: string) => {
    if (!workspace) return;
    const affected = tabsRef.current.filter((tab) => tab.path === sourcePath || tab.path.startsWith(`${sourcePath}/`));
    if (affected.some((tab) => tab.draft !== tab.content)) {
      throw new Error("저장하지 않은 변경이 있는 파일은 이동하거나 이름을 바꿀 수 없습니다.");
    }
    await client.moveEntry(workspace.id, sourcePath, destinationPath);
    const remap = (path: string) => path === sourcePath ? destinationPath
      : path.startsWith(`${sourcePath}/`) ? `${destinationPath}${path.slice(sourcePath.length)}` : path;
    const updated = tabsRef.current.map((tab) => ({ ...tab, path: remap(tab.path) }));
    tabsRef.current = updated;
    setTabs(updated);
    setActivePath((path) => remap(path));
    await refreshFiles();
    setNotice("항목을 이동했습니다.");
  };

  const copyEntry = async (sourcePath: string, destinationPath: string) => {
    if (!workspace) return;
    await client.copyEntry(workspace.id, sourcePath, destinationPath);
    await refreshFiles();
    setNotice("항목을 복사했습니다.");
  };

  const deleteEntry = async (path: string) => {
    if (!workspace) return;
    const affected = tabsRef.current.filter((tab) => tab.path === path || tab.path.startsWith(`${path}/`));
    if (affected.some((tab) => tab.draft !== tab.content)) {
      throw new Error("저장하지 않은 변경이 있는 파일은 삭제할 수 없습니다.");
    }
    await client.deleteEntry(workspace.id, path);
    const remaining = tabsRef.current.filter((tab) => tab.path !== path && !tab.path.startsWith(`${path}/`));
    tabsRef.current = remaining;
    setTabs(remaining);
    if (activePath === path || activePath.startsWith(`${path}/`)) setActivePath(remaining[0]?.path ?? "");
    await refreshFiles();
    setNotice("항목을 삭제했습니다.");
  };

  const revealEntry = async (path: string) => {
    if (!workspace) return;
    setRevealState({ status: "loading" });
    try {
      const parent = files.find((item) => item.path === path)?.kind === "folder" ? path : path.split("/").slice(0, -1).join("/");
      if (await showBrowserFolder(workspace.display_path, parent)) {
        setRevealState(undefined);
        setNotice("Windows 폴더 선택창에서 위치를 확인했습니다.");
      } else {
        await client.revealEntry(workspace.id, path || ".");
        setRevealState(undefined);
        setNotice("파일 탐색기에서 위치를 열었습니다.");
      }
    } catch (error) {
      if (error instanceof DOMException && error.name === "AbortError") { setRevealState(undefined); return; }
      setRevealState({ status: "error", message: errorMessage(error, "폴더 위치를 열지 못했습니다.") });
    }
  };

  const chooseWorkspace = (id: string) => {
    if (hasDirtyTabs) {
      setNotice("작업 폴더를 바꾸기 전에 열린 파일들을 저장하거나 되돌려 주세요.");
      return;
    }
    const next = workspaces.find((item) => item.id === id);
    if (next) {
      loadedWorkspace.current = "";
      setWorkspace(next);
    }
  };

  const addWorkspace = async (path: string, label = "") => {
    if (hasDirtyTabs) {
      // 예전에는 안내만 띄우고 조용히 끝나 '절대 경로' 대화상자가 아무 반응 없는 것처럼 보였다.
      // 오류로 던져서 대화상자(PathDialog)와 폴더 선택 흐름 모두 이유를 화면에 표시하게 한다.
      throw new Error("저장하지 않은 파일이 있습니다. 작업 폴더를 바꾸기 전에 열린 파일들을 저장하거나 되돌려 주세요.");
    }
    const fallback = path.trim().replace(/^["']|["']$/g, "").replace(/[\\/]+$/, "").split(/[\\/]/).pop() || "workspace";
    const next = await client.createWorkspace(path, label || fallback);
    setWorkspaces((items) => [next, ...items.filter((item) => item.id !== next.id)].sort((left, right) => Number(right.pinned) - Number(left.pinned)));
    loadedWorkspace.current = "";
    setWorkspace(next);
    setPathDialogOpen(false);
  };

  const hideWorkspace = async (id: string) => {
    if (id === workspace?.id && hasDirtyTabs) {
      setNotice("목록에서 숨기기 전에 열린 파일들을 저장하거나 변경을 되돌려 주세요.");
      return;
    }
    try {
      await client.hideWorkspace(id);
      const remaining = workspaces.filter((item) => item.id !== id);
      setWorkspaces(remaining);
      if (id === workspace?.id) {
        loadedWorkspace.current = "";
        setWorkspace(remaining[0]);
        if (!remaining.length) {
          setFiles([]); setTabs([]); setActivePath(""); setSessions([]);
          setSession(undefined); setHistory([]); setRunHistory([]); setSnapshot(undefined);
        }
      }
      setNotice("최근 작업 폴더 목록에서 숨겼습니다. 실제 폴더와 기록은 그대로 유지됩니다.");
    } catch (error) {
      setNotice(errorMessage(error, "작업 폴더를 숨기지 못했습니다."));
    }
  };

  const updateWorkspace = async (id: string, changes: { label?: string; pinned?: boolean }) => {
    try {
      const updated = await client.updateWorkspace(id, changes);
      setWorkspaces((items) =>
        items
          .map((item) => (item.id === id ? updated : item))
          .sort((left, right) => Number(right.pinned) - Number(left.pinned)),
      );
      setWorkspace((current) => (current?.id === id ? updated : current));
      setNotice(changes.label ? "프로젝트 이름을 변경했습니다." : updated.pinned ? "프로젝트를 고정했습니다." : "프로젝트 고정을 해제했습니다.");
    } catch (error) {
      setNotice(errorMessage(error, "프로젝트 설정을 변경하지 못했습니다."));
    }
  };

  const openFolder = async () => {
    if (pickingFolder) return;
    if (hasDirtyTabs) { setNotice("열린 파일을 저장한 뒤 폴더를 선택해 주세요."); return; }
    if (remote) { setPathDialogOpen(true); return; }
    setPickingFolder(true);
    setNotice("");
    const opening = "작업 폴더를 여는 중";
    try {
      // The progress dialog appears after the folder is chosen: resolving it against the
      // mounted paths is the slow part, and errors there show in a dialog, not a toast.
      const selected = await pickBrowserFolder(() => setRevealState({ status: "loading", title: opening }));
      if (!selected.cancelled && selected.path) await addWorkspace(selected.path, selected.label);
      setRevealState(undefined);
    } catch (error) {
      if (error instanceof DOMException && error.name === "AbortError") { setRevealState(undefined); return; }
      setRevealState({
        status: "error",
        title: "작업 폴더를 열지 못했습니다",
        message: errorMessage(error, "폴더 선택기를 열 수 없습니다. 경로를 직접 입력해 주세요."),
      });
    } finally {
      setPickingFolder(false);
    }
  };

  const createSession = async () => {
    if (!workspace) return;
    const next = await client.createSession("새 항해", workspace.id);
    setSessions((items) => [next, ...items]);
    setSession(next);
    setHistory([]);
    setRunHistory([]);
    setSnapshot(undefined);
  };

  const deleteSession = async (sessionId: string) => {
    if (!workspace) return;
    await client.deleteSession(sessionId);
    const remaining = sessions.filter((item) => item.id !== sessionId);
    const next = remaining[0] ?? await client.createSession("새 항해", workspace.id);
    setSessions(remaining.length ? remaining : [next]);
    setSession(next);
    setHistory([]);
    setRunHistory([]);
    setSnapshot(undefined);
    setNotice("대화 세션을 삭제했습니다.");
  };

  const afterUndo = async (path: string) => {
    await refreshFiles();
    if (!workspace) return;
    const tab = tabs.find((item) => item.path === path);
    if (!tab) return;
    if (tab.draft !== tab.content) {
      setNotice("되돌리기는 적용됐지만 저장하지 않은 편집 내용은 유지했습니다.");
      return;
    }
    const latest = await client.file(workspace.id, path).catch(() => undefined);
    if (latest) setTabs((items) => items.map((item) => item.path === path
      ? { ...latest, draft: latest.content, pinned: item.pinned }
      : item));
  };

  const selectSession = (next: Session) => {
    setSessions((items) => items.map((item) => item.id === next.id ? next : item));
    setSession(next);
  };

  return {
    ready,
    connected,
    workspaces,
    workspace,
    sessions,
    session,
    history,
    runHistory,
    files,
    tabs,
    activePath,
    opened,
    source,
    snapshot,
    notice,
    pathDialogOpen,
    pickingFolder,
    revealState,
    setRevealState,
    remote,
    dirty,
    setSource,
    setSnapshot,
    setNotice,
    setPathDialogOpen,
    setSession: selectSession,
    refreshFiles,
    loadFolder,
    loadMoreFolder,
    paging,
    openFile,
    pinFile,
    selectFile,
    closeFile,
    createEntry,
    moveEntry,
    copyEntry,
    deleteEntry,
    revealEntry,
    save,
    chooseWorkspace,
    addWorkspace,
    hideWorkspace,
    updateWorkspace,
    openFolder,
    createSession,
    deleteSession,
    afterUndo,
  };
}
