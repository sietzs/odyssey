"use client";

import { type FormEvent, useEffect, useState } from "react";
import { client } from "@/lib/api";

function errorMessage(error: unknown, fallback: string) {
  return error instanceof Error ? error.message : fallback;
}

// The path is typed as the host spells it, so the example follows the host.
// Read after mount: navigator does not exist while the page is server-rendered.
function hostPathExample() {
  const agent = typeof navigator === "undefined" ? "" : navigator.userAgent;
  if (/Windows/i.test(agent)) return "C:\\Users\\me\\projects\\my-app";
  if (/Mac OS X/i.test(agent)) return "/Users/me/projects/my-app";
  return "/home/me/projects/my-app";
}

export function PathDialog({ close, create, remote = false }: { close: () => void; create: (path: string, label: string) => Promise<void>; remote?: boolean }) {
  const [path, setPath] = useState("");
  const [label, setLabel] = useState("");
  const [pending, setPending] = useState(false);
  const [error, setError] = useState("");
  const [example, setExample] = useState("/Users/me/projects/my-app");
  const [folders, setFolders] = useState<Awaited<ReturnType<typeof client.remoteFolders>>>();
  const [browsing, setBrowsing] = useState(false);
  const browse = async (next = "") => {
    setBrowsing(true); setError("");
    try { const result = await client.remoteFolders(next); setFolders(result); setPath(result.path); }
    catch (caught) { setError(errorMessage(caught, "원격 폴더 목록을 읽지 못했습니다.")); }
    finally { setBrowsing(false); }
  };

  useEffect(() => { setExample(remote ? "/home/me/projects/my-app" : hostPathExample()); if (remote) void browse(); }, [remote]);

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    setPending(true);
    setError("");
    try {
      await create(path.trim(), label.trim());
    } catch (caught) {
      setError(errorMessage(caught, "폴더를 열 수 없습니다."));
    } finally {
      setPending(false);
    }
  };

  return (
    <div className="modal-backdrop" role="presentation" onMouseDown={(event) => { if (event.target === event.currentTarget && !pending) close(); }}>
      <section className="folder-dialog" role="dialog" aria-modal="true" aria-labelledby="folder-title">
        <header>
          <div><span>{remote ? "REMOTE WORKSPACE" : "MANUAL BEARING"}</span><h2 id="folder-title">{remote ? "원격 작업 폴더 선택" : "절대 경로로 항구 지정"}</h2></div>
          <button onClick={close} aria-label="닫기">×</button>
        </header>
        <form onSubmit={submit}>
          <label htmlFor="folder-path">폴더 절대 경로</label>
          <input id="folder-path" autoFocus value={path} onChange={(event) => setPath(event.target.value)} placeholder={example} required />
          {remote && <div className="remote-folder-browser">
            <p>SSH 사용자 홈 디렉터리 안에서 작업 폴더를 선택합니다.</p>
            <div><button type="button" className="dialog-action" disabled={browsing || pending} onClick={() => void browse(path.trim())}>경로 탐색</button><button type="button" className="dialog-action" disabled={browsing || pending || !folders || folders.parent === folders.path} onClick={() => void browse(folders?.parent)}>상위 폴더</button></div>
            <p>{browsing ? "폴더 목록을 읽는 중…" : folders?.path}</p>
            <nav aria-label="원격 폴더 목록">{!browsing && folders?.items.map((item) => <button type="button" className="dialog-action" key={item.path} disabled={pending} onClick={() => void browse(item.path)}>▱ {item.name}</button>)}{!browsing && folders && !folders.items.length && <p>하위 폴더가 없습니다.</p>}</nav>
          </div>}
          <label htmlFor="folder-label">표시 이름 <small>선택</small></label>
          <input id="folder-label" value={label} onChange={(event) => setLabel(event.target.value)} placeholder="my-app" />
          {error && <p className="dialog-error">{error}</p>}
          <footer>
            <button type="button" onClick={close}>취소</button>
            <button className="primary" disabled={pending || browsing || !path.trim()}>{pending ? "여는 중…" : "이 폴더 열기"}</button>
          </footer>
        </form>
      </section>
    </div>
  );
}
