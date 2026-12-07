"use client";

// title is optional: the same dialog serves "open folder" and "reveal location".
export type RevealState = { status: "loading"; title?: string } | { status: "error"; message: string; title?: string };

// Shown while the folder location opens, and when it fails. Success closes it silently (the toast reports it).
export function RevealDialog({ state, close }: { state: RevealState; close: () => void }) {
  const loading = state.status === "loading";
  const title = state.title ?? (loading ? "폴더 위치를 여는 중" : "폴더 위치를 열지 못했습니다");
  return (
    <div className="modal-backdrop" role="presentation" onMouseDown={(event) => { if (event.target === event.currentTarget && !loading) close(); }}>
      <section className="folder-dialog reveal-dialog" role={loading ? "dialog" : "alertdialog"} aria-modal="true" aria-labelledby="reveal-title">
        <header>
          <div><span>{loading ? "OPENING" : "ERROR"}</span><h2 id="reveal-title">{title}</h2></div>
          {!loading && <button onClick={close} aria-label="닫기">×</button>}
        </header>
        <div className="reveal-body">
          {loading
            ? <div className="progress-bar" role="progressbar" aria-label={title}><span /></div>
            : <p className="dialog-error">{state.message}</p>}
        </div>
        {!loading && <footer><button className="primary" onClick={close} autoFocus>확인</button></footer>}
      </section>
    </div>
  );
}
