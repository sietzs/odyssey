"use client";

import { useEffect, useId, useRef, useState, type KeyboardEvent } from "react";
import { client, type WorkspaceSearchMatch } from "@/lib/api";
import { fileGlyph } from "@/lib/fileTree";

export function WorkspaceSearch({ workspaceId, open, close }: { workspaceId: string; open: (path: string, line: number) => void; close: () => void }) {
  const [query, setQuery] = useState("");
  const [matches, setMatches] = useState<WorkspaceSearchMatch[]>([]);
  const [active, setActive] = useState(0);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const input = useRef<HTMLInputElement>(null);
  const dialog = useRef<HTMLElement>(null);
  const request = useRef(0);
  const listId = useId();
  const activeId = matches[active] ? `${listId}-option-${active}` : undefined;

  useEffect(() => { input.current?.focus(); }, []);
  useEffect(() => { if (activeId) document.getElementById(activeId)?.scrollIntoView({ block: "nearest" }); }, [activeId, matches]);
  useEffect(() => {
    const requestId = ++request.current;
    const needle = query.trim();
    setMatches([]); setActive(0); setError(""); setBusy(Boolean(needle));
    if (!needle) return;
    const controller = new AbortController();
    const timer = window.setTimeout(() => {
      void client.searchWorkspace(workspaceId, needle, "**/*", controller.signal)
        .then((result) => { if (requestId === request.current) setMatches(result.matches); })
        .catch((reason) => { if (!controller.signal.aborted && requestId === request.current) setError(reason instanceof Error ? reason.message : "검색하지 못했습니다."); })
        .finally(() => { if (!controller.signal.aborted && requestId === request.current) setBusy(false); });
    }, 180);
    return () => { window.clearTimeout(timer); controller.abort(); };
  }, [query, workspaceId]);

  const choose = (match?: WorkspaceSearchMatch) => {
    if (!match) return;
    open(match.path, match.line); close();
  };
  const keydown = (event: KeyboardEvent<HTMLInputElement>) => {
    if (event.key === "Enter") { event.preventDefault(); choose(matches[active]); }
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
      <section ref={dialog} className="quick-open workspace-search panel-glass" role="dialog" aria-modal="true" aria-labelledby="workspace-search-title" onKeyDown={dialogKeydown}>
        <header><b id="workspace-search-title">작업공간 검색</b><kbd>Ctrl Shift F</kbd></header>
        <input ref={input} role="combobox" aria-label="작업공간 내용 검색" aria-autocomplete="list" aria-controls={listId} aria-expanded="true" aria-activedescendant={activeId} value={query} onChange={(event) => setQuery(event.target.value)} onKeyDown={keydown} placeholder="파일 내용 검색" />
        <div id={listId} className="quick-open-results" role="listbox" aria-label="작업공간 검색 결과" aria-busy={busy}>
          {matches.map((match, index) => <button id={`${listId}-option-${index}`} key={`${match.path}:${match.line}:${index}`} type="button" role="option" aria-selected={index === active} onMouseEnter={() => setActive(index)} onClick={() => choose(match)}>
            <span aria-hidden="true">{fileGlyph(match.path)}</span><span>{match.path}:{match.line}</span><small>{match.text}</small>
          </button>)}
          {!matches.length && <p>{busy ? "검색 중…" : error || (query ? "일치하는 내용이 없습니다." : "검색어를 입력하세요.")}</p>}
        </div>
      </section>
    </div>
  );
}
