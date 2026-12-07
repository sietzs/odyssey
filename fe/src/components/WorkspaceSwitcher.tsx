"use client";

import { useState, type FocusEvent, type KeyboardEvent, type MouseEvent } from "react";
import type { Workspace } from "@/lib/api";

type WorkspaceSwitcherProps = {
  current?: Workspace;
  items: Workspace[];
  choose: (id: string) => void;
  hide: (id: string) => void;
  update: (id: string, changes: { label?: string; pinned?: boolean }) => void;
  openFolder: () => void;
  openPath: () => void;
};

export function WorkspaceSwitcher({ current, items, choose, hide, update, openFolder, openPath }: WorkspaceSwitcherProps) {
  const [renaming, setRenaming] = useState("");
  const [draft, setDraft] = useState("");

  if (!current) return <div className="workspace-switcher empty">프로젝트를 추가하세요</div>;

  const close = (target: HTMLElement) => target.closest("details")?.removeAttribute("open");
  const select = (event: MouseEvent<HTMLButtonElement>, id: string) => {
    choose(id);
    close(event.currentTarget);
  };
  const hideItem = (event: MouseEvent<HTMLButtonElement>, id: string) => {
    hide(id);
    close(event.currentTarget);
  };
  const beginRename = (event: MouseEvent<HTMLButtonElement>, item: Workspace) => {
    event.preventDefault();
    setRenaming(item.id);
    setDraft(item.label);
  };
  const saveRename = (id: string) => {
    const label = draft.trim();
    if (label) update(id, { label });
    setRenaming("");
  };
  const closeOnBlur = (event: FocusEvent<HTMLDetailsElement>) => {
    if (!event.currentTarget.contains(event.relatedTarget)) {
      setRenaming("");
      event.currentTarget.removeAttribute("open");
    }
  };
  const closeOnEscape = (event: KeyboardEvent<HTMLDetailsElement>) => {
    if (event.key === "Escape") {
      setRenaming("");
      event.currentTarget.removeAttribute("open");
    }
  };

  return (
    <details className="workspace-switcher" onBlur={closeOnBlur} onKeyDown={closeOnEscape}>
      <summary aria-label="프로젝트">
        <span className="project-mark" aria-hidden="true">⌂</span>
        <span className="project-current"><b>{current.label}</b><small>{current.display_path}</small></span>
        <span className="ui-chevron" aria-hidden="true" />
      </summary>
      <div className="workspace-menu" role="menu" aria-label="프로젝트 관리">
        <header><span>PROJECTS</span><small>{items.length} LOCAL</small></header>
        <div className="project-create-actions">
          <button role="menuitem" onClick={(event) => { openFolder(); close(event.currentTarget); }}>▱ 탐색기로 추가</button>
          <button role="menuitem" onClick={(event) => { openPath(); close(event.currentTarget); }}>＋ 경로로 추가</button>
        </div>
        <div className="project-list">
          {items.map((item) => (
            <div className={`project-option ${item.pinned ? "pinned" : ""}`} key={item.id}>
              {renaming === item.id ? (
                <form className="project-rename" onSubmit={(event) => { event.preventDefault(); saveRename(item.id); }}>
                  <input aria-label={`${item.label} 프로젝트 이름`} autoFocus value={draft} maxLength={120} onChange={(event) => setDraft(event.target.value)} />
                  <button type="submit" aria-label="프로젝트 이름 저장">✓</button>
                  <button type="button" aria-label="프로젝트 이름 변경 취소" onClick={() => setRenaming("")}>×</button>
                </form>
              ) : (
                <>
                  <button
                    className={`project-choice ${item.id === current.id ? "active" : ""}`}
                    role="menuitemradio"
                    aria-checked={item.id === current.id}
                    onClick={(event) => select(event, item.id)}
                    title={item.display_path}
                  >
                    <span aria-hidden="true">{item.id === current.id ? "◆" : "◇"}</span>
                    <span><b>{item.label}</b><small>{item.display_path}</small></span>
                  </button>
                  <div className="project-tools">
                    <button role="menuitem" aria-label={`${item.label} ${item.pinned ? "고정 해제" : "고정"}`} title={item.pinned ? "고정 해제" : "목록 상단에 고정"} onClick={() => update(item.id, { pinned: !item.pinned })}>{item.pinned ? "★" : "☆"}</button>
                    <button role="menuitem" aria-label={`${item.label} 이름 변경`} title="이름 변경" onClick={(event) => beginRename(event, item)}>✎</button>
                    <button role="menuitem" aria-label={`${item.label} 최근 목록에서 숨기기`} title="목록에서 숨기기" onClick={(event) => hideItem(event, item.id)}>×</button>
                  </div>
                </>
              )}
            </div>
          ))}
        </div>
        <footer>고정·이름·대화 기록은 이 PC의 SQLite에 보관됩니다.</footer>
      </div>
    </details>
  );
}
