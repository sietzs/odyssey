"use client";

import { type KeyboardEvent, useEffect, useRef } from "react";
import type { EditorTab } from "@/hooks/useWorkspaceAgent";
import { fileGlyph } from "@/lib/fileTree";

type CodeEditorProps = {
  tabs: EditorTab[];
  opened?: EditorTab;
  source: string;
  setSource: (value: string) => void;
  dirty: boolean;
  select: (path: string) => void;
  close: (path?: string) => void;
  save: () => Promise<void>;
  onCursorChange: (line: number, column: number) => void;
  reveal?: { path: string; line: number; requestId: number };
};

export function CodeEditor({ tabs, opened, source, setSource, dirty, select, close, save, onCursorChange, reveal }: CodeEditorProps) {
  const gutter = useRef<HTMLPreElement>(null);
  const textarea = useRef<HTMLTextAreaElement>(null);

  const updateCursor = (textarea: HTMLTextAreaElement) => {
    const before = textarea.value.slice(0, textarea.selectionStart).split("\n");
    onCursorChange(before.length, (before.at(-1)?.length ?? 0) + 1);
  };

  useEffect(() => {
    const editor = textarea.current;
    if (!editor || !opened || reveal?.path !== opened.path) return;
    const index = editor.value.split("\n").slice(0, Math.max(0, reveal.line - 1)).reduce((total, line) => total + line.length + 1, 0);
    editor.focus(); editor.setSelectionRange(index, index); updateCursor(editor);
    editor.scrollTop = Math.max(0, (reveal.line - 3) * Number.parseFloat(getComputedStyle(editor).lineHeight));
  }, [opened?.path, reveal?.requestId]);

  if (!opened) return (
    <main className="editor empty-editor panel-glass">
      <div className="editor-myths" aria-hidden="true" />
      <div className="empty-chart">
        <span className="compass-rose" aria-hidden="true">✥</span>
        <small>THE CAPTAIN&apos;S DESK</small>
        <strong>항해도를 펼치세요</strong>
        <p>왼쪽에서 파일을 열거나 Navigator에게 작업을 요청하세요.</p>
        <span><kbd>Ctrl</kbd> + <kbd>S</kbd> 저장</span>
      </div>
    </main>
  );

  const keydown = (event: KeyboardEvent<HTMLTextAreaElement>) => {
    if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "s") {
      event.preventDefault();
      void save();
    }
    if (event.key === "Tab") {
      event.preventDefault();
      const textarea = event.currentTarget;
      const { selectionStart: start, selectionEnd: end } = textarea;
      setSource(source.slice(0, start) + "    " + source.slice(end));
      requestAnimationFrame(() => { textarea.setSelectionRange(start + 4, start + 4); updateCursor(textarea); });
    }
  };

  return (
    <main className="editor panel-glass">
      <div className="tabs">
        <div className="tab-strip" role="tablist" aria-label="열린 파일">
          {tabs.map((tab) => {
            const name = tab.path.split("/").pop() ?? tab.path;
            const tabDirty = tab.draft !== tab.content;
            return (
              <div key={tab.path} className={`tab ${tab.path === opened.path ? "active" : ""} ${tab.pinned ? "" : "preview"}`}>
                <button
                  type="button"
                  className="tab-select"
                  role="tab"
                  aria-selected={tab.path === opened.path}
                  title={tab.pinned ? tab.path : `${tab.path} (미리 보기)`}
                  onClick={() => select(tab.path)}
                  onAuxClick={(event) => {
                    if (event.button !== 1) return;
                    event.preventDefault();
                    close(tab.path);
                  }}
                >
                  <span aria-hidden="true">{fileGlyph(tab.path)}</span>
                  <span className="tab-name">{name}</span>
                  {tabDirty && <i title="저장하지 않은 변경" />}
                </button>
                <button className="tab-close" onClick={() => close(tab.path)} title="파일 닫기" aria-label={`${name} 닫기`}>×</button>
              </div>
            );
          })}
        </div>
        <button className="save-button" onClick={() => void save()} disabled={!dirty}>저장</button>
      </div>
      <div className="breadcrumbs">{opened.path.split("/").join("  ›  ")}</div>
      {opened.truncated && <div className="editor-warning">큰 파일의 일부만 표시되어 읽기 전용입니다.</div>}
      <div className="code-area">
        <pre ref={gutter} aria-hidden="true">{Array.from({ length: source.split("\n").length }, (_, index) => index + 1).join("\n")}</pre>
        <textarea
          ref={textarea}
          aria-label="코드 편집기"
          spellCheck={false}
          value={source}
          onChange={(event) => { setSource(event.target.value); updateCursor(event.currentTarget); }}
          onSelect={(event) => updateCursor(event.currentTarget)}
          onKeyUp={(event) => updateCursor(event.currentTarget)}
          onKeyDown={keydown}
          onScroll={(event) => { if (gutter.current) gutter.current.scrollTop = event.currentTarget.scrollTop; }}
          readOnly={opened.truncated}
        />
      </div>
    </main>
  );
}
