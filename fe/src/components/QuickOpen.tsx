"use client";

import { useEffect, useId, useMemo, useRef, useState, type KeyboardEvent } from "react";
import type { FileItem } from "@/lib/api";
import { fileGlyph } from "@/lib/fileTree";

export function QuickOpen({ files, open, close }: { files: FileItem[]; open: (path: string) => void; close: () => void }) {
  const [query, setQuery] = useState("");
  const [active, setActive] = useState(0);
  const input = useRef<HTMLInputElement>(null);
  const dialog = useRef<HTMLElement>(null);
  const listId = useId();
  const matches = useMemo(() => {
    const needle = query.trim().toLowerCase();
    return files.filter((item) => item.kind !== "folder" && (!needle || item.path.toLowerCase().includes(needle))).slice(0, 50);
  }, [files, query]);
  const activeId = matches[active] ? `${listId}-option-${active}` : undefined;

  useEffect(() => { input.current?.focus(); }, []);
  useEffect(() => { setActive(0); }, [query]);
  useEffect(() => { if (activeId) document.getElementById(activeId)?.scrollIntoView({ block: "nearest" }); }, [activeId, matches]);

  const choose = (path?: string) => {
    if (!path) return;
    open(path); close();
  };
  const keydown = (event: KeyboardEvent<HTMLInputElement>) => {
    if (event.key === "Enter") { event.preventDefault(); choose(matches[active]?.path); }
    else if (event.key === "ArrowDown" || event.key === "ArrowUp") {
      event.preventDefault();
      setActive((index) => matches.length ? (index + (event.key === "ArrowDown" ? 1 : -1) + matches.length) % matches.length : 0);
    }
  };
  const dialogKeydown = (event: KeyboardEvent<HTMLElement>) => {
    if (event.key === "Escape") { event.preventDefault(); close(); return; }
    if (event.key !== "Tab" || !dialog.current) return;
    const focusable = Array.from(dialog.current.querySelectorAll<HTMLElement>('input, button:not([disabled])'));
    const first = focusable[0];
    const last = focusable.at(-1);
    if (!first || !last) return;
    if (event.shiftKey && document.activeElement === first) { event.preventDefault(); last.focus(); }
    else if (!event.shiftKey && document.activeElement === last) { event.preventDefault(); first.focus(); }
  };

  return (
    <div className="quick-open-backdrop" onMouseDown={(event) => { if (event.target === event.currentTarget) close(); }}>
      <section ref={dialog} className="quick-open panel-glass" role="dialog" aria-modal="true" aria-labelledby="quick-open-title" onKeyDown={dialogKeydown}>
        <header><b id="quick-open-title">빠른 파일 열기</b><kbd>Ctrl P</kbd></header>
        <input ref={input} role="combobox" aria-label="파일 이름 검색" aria-autocomplete="list" aria-controls={listId} aria-expanded="true" aria-activedescendant={activeId} value={query} onChange={(event) => setQuery(event.target.value)} onKeyDown={keydown} placeholder="파일 이름 또는 경로 입력" />
        <div id={listId} className="quick-open-results" role="listbox" aria-label="파일 검색 결과">
          {matches.map((item, index) => <button id={`${listId}-option-${index}`} key={item.path} type="button" role="option" aria-selected={index === active} onMouseEnter={() => setActive(index)} onClick={() => choose(item.path)}>
            <span aria-hidden="true">{fileGlyph(item.path)}</span><span>{item.path.split("/").pop()}</span><small>{item.path}</small>
          </button>)}
          {!matches.length && <p>일치하는 파일이 없습니다.</p>}
        </div>
      </section>
    </div>
  );
}
