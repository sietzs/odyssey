"use client";

import {
  useEffect,
  useMemo,
  useRef,
  useState,
  type KeyboardEvent,
  type MouseEvent,
} from "react";
import { createPortal } from "react-dom";
import { FileActionDialog, type FileAction } from "@/components/FileActionDialog";
import type { FileItem, Workspace } from "@/lib/api";
import { buildTree, fileGlyph, type TreeNode } from "@/lib/fileTree";

type ExplorerProps = {
  workspace?: Workspace;
  files: FileItem[];
  openedPath?: string;
  openFile: (path: string) => void;
  pinFile: (path: string) => void;
  refresh: () => void;
  loadFolder: (path: string) => Promise<void>;
  loadMoreFolder: (path: string) => Promise<void>;
  paging: Record<string, { total: number; loaded: number }>;
  openFolder: () => void;
  openPath: () => void;
  pickingFolder: boolean;
  notify: (message: string) => void;
  createEntry: (path: string, kind: "file" | "folder") => Promise<void>;
  moveEntry: (source: string, destination: string) => Promise<void>;
  copyEntry: (source: string, destination: string) => Promise<void>;
  deleteEntry: (path: string) => Promise<void>;
  revealEntry: (path: string) => Promise<void>;
};

type ContextMenuState = {
  node: TreeNode;
  trigger: HTMLElement;
  x: number;
  y: number;
};

type ActionDialogState = {
  action: FileAction;
  node: TreeNode;
};

type OpenContextMenu = (
  node: TreeNode,
  event: MouseEvent<HTMLElement> | KeyboardEvent<HTMLElement>,
) => void;

/** 파일이 아주 많은 폴더에서 아직 안 받은 항목이 있을 때 보이는 '더 보기' 줄 */
function MoreRow({ path, depth, paging, loadMoreFolder, notify }: {
  path: string;
  depth: number;
  paging: Record<string, { total: number; loaded: number }>;
  loadMoreFolder: (path: string) => Promise<void>;
  notify: (message: string) => void;
}) {
  const [busy, setBusy] = useState(false);
  const state = paging[path];
  if (!state || state.loaded >= state.total) return null;
  return (
    <button
      className="file-row more-row"
      style={{ paddingLeft: 12 + depth * 14 }}
      disabled={busy}
      onClick={() => {
        setBusy(true);
        void loadMoreFolder(path)
          .catch((error) => notify(error instanceof Error ? error.message : "항목을 더 불러오지 못했습니다."))
          .finally(() => setBusy(false));
      }}
      title="이 폴더에는 항목이 많아 일부만 표시했습니다. 눌러서 다음 항목을 불러옵니다."
    >
      <span>{busy ? "불러오는 중…" : `… 더 보기 (${state.loaded.toLocaleString()} / ${state.total.toLocaleString()})`}</span>
    </button>
  );
}

function Tree({ nodes, openedPath, openFile, pinFile, openContextMenu, loadFolder, loadMoreFolder, paging, notify, depth = 0 }: {
  nodes: TreeNode[];
  openedPath?: string;
  openFile: (path: string) => void;
  pinFile: (path: string) => void;
  openContextMenu: OpenContextMenu;
  loadFolder: (path: string) => Promise<void>;
  loadMoreFolder: (path: string) => Promise<void>;
  paging: Record<string, { total: number; loaded: number }>;
  notify: (message: string) => void;
  depth?: number;
}) {
  return <>{nodes.map((node) => node.file ? (
    <button
      key={node.path}
      className={`file-row ${openedPath === node.path ? "selected" : ""}`}
      style={{ paddingLeft: 12 + depth * 14 }}
      onClick={() => openFile(node.path)}
      onDoubleClick={() => pinFile(node.path)}
      onContextMenu={(event) => openContextMenu(node, event)}
      onKeyDown={(event) => openContextMenu(node, event)}
      title={node.path}
    >
      <span className="file-glyph">{fileGlyph(node.name)}</span>
      <span>{node.name}</span>
    </button>
  ) : (
    <details key={node.path} onToggle={(event) => {
      if (!event.currentTarget.open || event.target !== event.currentTarget) return;
      const details = event.currentTarget;
      details.dataset.loading = "true";
      void loadFolder(node.path)
        .catch((error) => notify(error instanceof Error ? error.message : "폴더를 불러오지 못했습니다."))
        .finally(() => { delete details.dataset.loading; });
    }}>
      <summary
        style={{ paddingLeft: 8 + depth * 14 }}
        onContextMenu={(event) => openContextMenu(node, event)}
        onKeyDown={(event) => openContextMenu(node, event)}
      >
        <span className="ui-chevron" aria-hidden="true" />{node.name}
      </summary>
      <Tree
        nodes={node.children}
        openedPath={openedPath}
        openFile={openFile}
        pinFile={pinFile}
        openContextMenu={openContextMenu}
        loadFolder={loadFolder}
        loadMoreFolder={loadMoreFolder}
        paging={paging}
        notify={notify}
        depth={depth + 1}
      />
      <MoreRow path={node.path} depth={depth + 1} paging={paging} loadMoreFolder={loadMoreFolder} notify={notify} />
    </details>
  ))}</>;
}

function absolutePath(root: string, relative: string) {
  const separator = root.includes("\\") ? "\\" : "/";
  const base = root.replace(/[\\/]+$/, "") || separator;
  return `${base.endsWith(separator) ? base : base + separator}${relative.replaceAll("/", separator)}`;
}

const parentPath = (path: string) => path.split("/").slice(0, -1).join("/");
const joinPath = (parent: string, name: string) => parent ? `${parent}/${name}` : name;
const leafName = (path: string) => path.split("/").pop() ?? path;

export function Explorer({
  workspace,
  files,
  openedPath,
  openFile,
  pinFile,
  refresh,
  loadFolder,
  loadMoreFolder,
  paging,
  openFolder,
  openPath,
  pickingFolder,
  notify,
  createEntry,
  moveEntry,
  copyEntry,
  deleteEntry,
  revealEntry,
}: ExplorerProps) {
  const tree = useMemo(() => buildTree(files), [files]);
  const [menu, setMenu] = useState<ContextMenuState>();
  const [clipboard, setClipboard] = useState<{ path: string; operation: "copy" | "cut" }>();
  const [dialog, setDialog] = useState<ActionDialogState>();
  const [dialogPending, setDialogPending] = useState(false);
  const [dialogError, setDialogError] = useState("");
  const [rootOpen, setRootOpen] = useState(true);
  const menuRef = useRef<HTMLDivElement>(null);

  useEffect(() => setRootOpen(true), [workspace?.id]);

  useEffect(() => {
    if (!menu) return;
    menuRef.current?.querySelector<HTMLButtonElement>("button")?.focus();
    const outside = (event: PointerEvent) => {
      if (!menuRef.current?.contains(event.target as Node)) setMenu(undefined);
    };
    const escape = (event: globalThis.KeyboardEvent) => {
      if (event.key !== "Escape") return;
      event.preventDefault();
      const trigger = menu.trigger;
      setMenu(undefined);
      requestAnimationFrame(() => trigger.focus());
    };
    document.addEventListener("pointerdown", outside);
    document.addEventListener("keydown", escape);
    return () => {
      document.removeEventListener("pointerdown", outside);
      document.removeEventListener("keydown", escape);
    };
  }, [menu]);

  const openContextMenu: OpenContextMenu = (node, event) => {
    const keyboard = event.type === "keydown";
    if (keyboard && !(
      (event as KeyboardEvent<HTMLElement>).key === "ContextMenu" || (
        (event as KeyboardEvent<HTMLElement>).shiftKey
        && (event as KeyboardEvent<HTMLElement>).key === "F10"
      )
    )) return;
    event.preventDefault();
    const trigger = event.currentTarget;
    const rect = trigger.getBoundingClientRect();
    const x = keyboard ? rect.left + 18 : (event as MouseEvent<HTMLElement>).clientX;
    const y = keyboard ? rect.bottom : (event as MouseEvent<HTMLElement>).clientY;
    setMenu({
      node,
      trigger,
      x: Math.max(8, Math.min(x, window.innerWidth - 216)),
      y: Math.max(8, Math.min(y, window.innerHeight - 390)),
    });
  };

  const startAction = (action: FileAction) => {
    if (!menu) return;
    setDialog({ action, node: menu.node });
    setDialogError("");
    setMenu(undefined);
  };

  const submitAction = async (value: string) => {
    if (!dialog) return;
    setDialogPending(true);
    setDialogError("");
    const { action, node } = dialog;
    try {
      if (action === "new_file" || action === "new_folder") {
        const directory = node.file ? parentPath(node.path) : node.path;
        await createEntry(joinPath(directory, value), action === "new_file" ? "file" : "folder");
      } else if (action === "rename") {
        await moveEntry(node.path, joinPath(parentPath(node.path), value));
      } else {
        await deleteEntry(node.path);
      }
      setDialog(undefined);
    } catch (error) {
      setDialogError(error instanceof Error ? error.message : "파일 작업을 완료하지 못했습니다.");
    } finally {
      setDialogPending(false);
    }
  };

  const pasteEntry = async (target: TreeNode) => {
    if (!clipboard) return;
    const directory = target.file ? parentPath(target.path) : target.path;
    const destination = joinPath(directory, leafName(clipboard.path));
    setMenu(undefined);
    try {
      if (clipboard.operation === "copy") await copyEntry(clipboard.path, destination);
      else {
        await moveEntry(clipboard.path, destination);
        setClipboard(undefined);
      }
    } catch (error) {
      notify(error instanceof Error ? error.message : "붙여넣지 못했습니다.");
    }
  };

  const copyPath = async (path: string) => {
    try {
      await navigator.clipboard.writeText(path);
      notify("경로를 클립보드에 복사했습니다.");
    } catch {
      notify("클립보드에 경로를 복사하지 못했습니다.");
    } finally {
      setMenu(undefined);
    }
  };

  return (
    <aside className="explorer panel-glass">
      <div className="panel-title">
        <span>SHIP&apos;S LOG</span>
        <button onClick={refresh} disabled={!workspace} title="새로 고침" aria-label="파일 새로 고침">↻</button>
      </div>
      {workspace ? <>
        <button
          className="folder-heading"
          aria-expanded={rootOpen}
          onClick={() => setRootOpen((open) => !open)}
          onContextMenu={(event) => openContextMenu({ name: workspace.label, path: "", children: [] }, event)}
          onKeyDown={(event) => openContextMenu({ name: workspace.label, path: "", children: [] }, event)}
        ><span className="ui-chevron" aria-hidden="true" /><b>{workspace.label}</b></button>
        <nav className="file-tree" aria-label="파일 탐색기" hidden={!rootOpen}>
          {tree.length ? (
            <>
              <Tree
                nodes={tree}
                openedPath={openedPath}
                openFile={openFile}
                pinFile={pinFile}
                openContextMenu={openContextMenu}
                loadFolder={loadFolder}
                loadMoreFolder={loadMoreFolder}
                paging={paging}
                notify={notify}
              />
              <MoreRow path="" depth={0} paging={paging} loadMoreFolder={loadMoreFolder} notify={notify} />
            </>
          ) : <p className="tree-empty">표시할 파일이 없습니다.</p>}
        </nav>
      </> : (
        <div className="explorer-empty">
          <div className="compass-mark" aria-hidden="true">✦</div>
          <strong>열린 작업 폴더 없음</strong>
          <p>코드를 탐색하고 에이전트가 작업할 항구를 지정하세요.</p>
          <button className="primary" onClick={openFolder} disabled={pickingFolder}>{pickingFolder ? "선택 중…" : "폴더 열기"}</button>
          <button className="path-entry" onClick={openPath}>절대 경로 입력</button>
        </div>
      )}
      {menu && workspace && createPortal(
        <div
          ref={menuRef}
          className="explorer-context-menu"
          role="menu"
          aria-label={`${menu.node.name} 작업`}
          style={{ left: menu.x, top: menu.y }}
          onKeyDown={(event) => {
            if (!["ArrowDown", "ArrowUp", "Home", "End"].includes(event.key)) return;
            event.preventDefault();
            const items = [...event.currentTarget.querySelectorAll<HTMLButtonElement>("button")];
            const current = items.indexOf(document.activeElement as HTMLButtonElement);
            const next = event.key === "Home" ? 0 : event.key === "End" ? items.length - 1
              : (current + (event.key === "ArrowDown" ? 1 : -1) + items.length) % items.length;
            items[next]?.focus();
          }}
          onBlur={(event) => {
            if (!event.currentTarget.contains(event.relatedTarget as Node | null)) {
              setMenu(undefined);
            }
          }}
        >
          {menu.node.file && (
            <button role="menuitem" onClick={() => {
              openFile(menu.node.path);
              setMenu(undefined);
            }}>파일 열기</button>
          )}
          <button role="menuitem" onClick={() => startAction("new_file")}>새 파일</button>
          <button role="menuitem" onClick={() => startAction("new_folder")}>새 폴더</button>
          {menu.node.path && <div className="context-separator" />}
          {menu.node.path && <button role="menuitem" onClick={() => { setClipboard({ path: menu.node.path, operation: "cut" }); setMenu(undefined); notify("잘라낼 항목을 선택했습니다."); }}>잘라내기</button>}
          {menu.node.path && <button role="menuitem" onClick={() => { setClipboard({ path: menu.node.path, operation: "copy" }); setMenu(undefined); notify("복사할 항목을 선택했습니다."); }}>복사</button>}
          {clipboard && <button role="menuitem" onClick={() => void pasteEntry(menu.node)}>붙여넣기</button>}
          {menu.node.path && <button role="menuitem" onClick={() => startAction("rename")}>이름 바꾸기</button>}
          {menu.node.path && <button className="danger" role="menuitem" onClick={() => startAction("delete")}>삭제</button>}
          <div className="context-separator" />
          {menu.node.path && <button role="menuitem" onClick={() => { setMenu(undefined); void revealEntry(menu.node.path); }}>폴더 위치 보기</button>}
          <button
            role="menuitem"
            onClick={() => void copyPath(absolutePath(workspace.display_path, menu.node.path))}
          >절대 경로 복사</button>
          <button
            role="menuitem"
            onClick={() => void copyPath(menu.node.path)}
          >작업공간 상대 경로 복사</button>
        </div>,
        document.body,
      )}
      {dialog && createPortal(
        <FileActionDialog
          action={dialog.action}
          targetName={dialog.node.name}
          initialValue={dialog.action === "rename" ? dialog.node.name : ""}
          pending={dialogPending}
          error={dialogError}
          onCancel={() => setDialog(undefined)}
          onConfirm={submitAction}
        />,
        document.body,
      )}
    </aside>
  );
}
