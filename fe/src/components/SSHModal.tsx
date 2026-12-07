"use client";

import { useEffect, useRef, useState } from "react";
import { client, type SSHConnection, type SSHProfile } from "@/lib/api";

const emptyConnection = (): SSHConnection => ({ label: "", host: "", user: "", port: 22, remote_port: 7575, workspace: "", key_file: "", host_key: "" });
const message = (error: unknown) => error instanceof Error ? error.message : "SSH 설정을 처리하지 못했습니다.";

export function SSHModal({ close }: { close: () => void }) {
  const [profile, setProfile] = useState<SSHProfile>();
  const [draft, setDraft] = useState<SSHConnection>(emptyConnection);
  const [password, setPassword] = useState("");
  const [trusted, setTrusted] = useState(false);
  const [fingerprint, setFingerprint] = useState("");
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState("");
  const [deleting, setDeleting] = useState(false);
  const [config, setConfig] = useState<string>();
  const [configPath, setConfigPath] = useState("");
  const [configDirty, setConfigDirty] = useState(false);
  const configFile = useRef<HTMLInputElement>(null);
  const dialog = useRef<HTMLElement>(null);
  const choose = (connection: SSHConnection) => {
    setDraft({ ...connection }); setPassword(""); setTrusted(Boolean(connection.host_key));
    setFingerprint(""); setDeleting(false); setNotice("");
  };
  useEffect(() => {
    void client.sshSettings().then((next) => { setProfile(next); if (next.connections[0]) choose(next.connections[0]); }).catch((error) => setNotice(message(error)));
    dialog.current?.querySelector<HTMLButtonElement>("button")?.focus();
  }, []);
  useEffect(() => {
    if (!profile?.connected || busy) return;
    const timer = window.setInterval(() => { void client.sshSettings().then(setProfile).catch((error) => setNotice(message(error))); }, 5000);
    return () => window.clearInterval(timer);
  }, [profile?.connected, busy]);
  const change = (next: Partial<SSHConnection>) => {
    const hostChanged = "host" in next || "port" in next;
    setDraft((current) => ({ ...current, ...next, ...(hostChanged ? { host_key: "" } : {}) }));
    if (hostChanged) { setTrusted(false); setFingerprint(""); }
    setDeleting(false);
  };
  const act = async (action: "save" | "delete" | "key" | "test" | "connect" | "disconnect") => {
    setBusy(true); setNotice("");
    try {
      if (action === "save") {
        const saved = await client.saveSSH({ ...draft, host_key: trusted ? draft.host_key : "" });
        setProfile(await client.sshSettings()); choose(saved); setNotice("서버 설정을 저장했습니다. 비밀번호는 저장하지 않습니다.");
      } else if (action === "delete" && draft.id) {
        const next = await client.deleteSSH(draft.id); setProfile(next); choose(next.connections[0] ?? emptyConnection());
        setNotice("서버 설정을 삭제했습니다. 원격 파일은 유지됩니다.");
      } else if (action === "key") {
        const key = await client.sshHostKey(draft); setDraft((current) => ({ ...current, host_key: key.host_key }));
        setFingerprint(key.fingerprint); setTrusted(false);
      } else if (action === "test") {
        await client.sshTest(draft, password); setNotice("SSH 인증 성공. 서버 파일은 변경하지 않았습니다.");
      } else if (action === "connect") {
        setProfile(await client.sshConnect(draft, password)); setPassword(""); setNotice("연결했습니다. 원격 작업 화면을 열어 주세요.");
      } else if (action === "disconnect") {
        setProfile(await client.sshDisconnect()); setPassword(""); setNotice("연결을 종료했습니다.");
      }
    } catch (error) { setNotice(message(error)); }
    finally { setBusy(false); }
  };
  const active = profile?.connected && (profile.active_id === draft.id || !profile.active_id);
  const openConfig = async (mounted = false) => {
    setBusy(true); setNotice("");
    try { const next = await client.sshConfig(mounted); setConfig(next.text); setConfigPath(next.path); setConfigDirty(mounted); }
    catch (error) { setNotice(message(error)); }
    finally { setBusy(false); }
  };
  const saveConfig = async () => {
    if (config === undefined) return;
    setBusy(true); setNotice("");
    try {
      const next = await client.saveSSHConfig(config); setProfile(next); choose(next.connections[0] ?? emptyConnection());
      setConfig(undefined); setConfigDirty(false); setNotice("SSH config를 저장하고 서버 목록에 반영했습니다.");
    } catch (error) { setNotice(message(error)); }
    finally { setBusy(false); }
  };
  const closeDialog = () => {
    if (configDirty) { setNotice("저장하지 않은 SSH 설정이 있습니다. config 저장 또는 취소를 선택해 주세요."); return; }
    close();
  };
  return <div className="modal-backdrop" onMouseDown={(event) => { if (event.target === event.currentTarget && !busy) closeDialog(); }}>
    <section ref={dialog} className="folder-dialog ssh-modal" role="dialog" aria-modal="true" aria-labelledby="ssh-title" onKeyDown={(event) => {
      if (event.key === "Escape" && !busy) closeDialog();
      if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "s" && config !== undefined) {
        event.preventDefault(); if (!busy && !profile?.connected) void saveConfig();
      }
      if (event.key === "Tab") {
        const nodes = [...event.currentTarget.querySelectorAll<HTMLElement>('button:not(:disabled), input:not(:disabled), textarea:not(:disabled), a[href]')].filter((node) => node.offsetParent !== null);
        if (event.shiftKey && document.activeElement === nodes[0]) { event.preventDefault(); nodes.at(-1)?.focus(); }
        else if (!event.shiftKey && document.activeElement === nodes.at(-1)) { event.preventDefault(); nodes[0]?.focus(); }
      }
    }}>
      <header><div><span>REMOTE SSH</span><h2 id="ssh-title">SSH 호스트</h2></div><button type="button" disabled={busy} onClick={closeDialog} aria-label="SSH 설정 닫기">×</button></header>
      {profile?.remote ? <p className="ssh-modal-copy">현재 원격 작업 화면입니다. SSH 서버 관리는 로컬 화면에서 열어 주세요.</p> : <div className="ssh-modal-body">
        <nav className="ssh-server-list" aria-label="저장된 SSH 서버">
          <button type="button" className="dialog-action" disabled={busy || config !== undefined} onClick={() => choose(emptyConnection())}>+ SSH 호스트 추가</button>
          <button type="button" className="dialog-action" disabled={busy || config !== undefined} onClick={() => void openConfig()}>SSH 구성 파일 열기</button>
          {profile?.connections.map((connection) => <button key={connection.id} type="button" className="dialog-action ssh-server" aria-pressed={connection.id === draft.id} disabled={busy || config !== undefined} onClick={() => choose(connection)}>
            <b>{connection.label}</b><small>{connection.user}@{connection.host}:{connection.port}</small>
            {profile.connected && profile.active_id === connection.id && <small>연결됨</small>}
          </button>)}
          {profile && !profile.connections.length && <p>저장된 서버가 없습니다.</p>}
        </nav>
        {config !== undefined ? <form className="ssh-config-editor" onSubmit={(event) => { event.preventDefault(); void saveConfig(); }}>
          <label htmlFor="ssh-config-text">SSH config 편집</label>
          <p className="ssh-modal-note">{configPath}</p>
          <p className="ssh-modal-note">Host 블록을 추가해 여러 서버를 관리합니다. HostName, User, Port, IdentityFile을 지원하며 키 파일은 연결된 SSH 키 디렉터리에 있어야 합니다. PC에서 연 원본 파일은 변경하지 않습니다.</p>
          <textarea id="ssh-config-text" value={config} onChange={(event) => { setConfig(event.target.value); setConfigDirty(true); }} disabled={busy || profile?.connected} spellCheck={false} placeholder={'Host my-server\n    HostName 192.168.0.10\n    User myname\n    Port 22'} />
          <input className="ssh-config-file" ref={configFile} type="file" aria-label="SSH config 파일 선택" onChange={(event) => {
            const file = event.target.files?.[0]; event.target.value = "";
            if (!file) return;
            if (file.size > 65536) { setNotice("64 KiB 이하의 SSH config 파일을 선택해 주세요."); return; }
            void file.text().then((text) => { setConfig(text.replace(/^\uFEFF/, "")); setConfigPath(file.name); setConfigDirty(true); setNotice("파일을 열었습니다. config 저장을 누르면 서버 목록에 반영됩니다."); }).catch((error) => setNotice(message(error)));
          }} />
          <footer>
            <button type="button" disabled={busy || profile?.connected} onClick={() => configFile.current?.click()}>PC 파일 열기</button>
            <button type="button" disabled={busy || profile?.connected} onClick={() => void openConfig(true)}>연결된 .ssh/config 가져오기</button>
            <button type="button" disabled={busy} onClick={() => {
              const url = URL.createObjectURL(new Blob([config], { type: "text/plain;charset=utf-8" }));
              const link = document.createElement("a"); link.href = url; link.download = "config"; link.click();
              window.setTimeout(() => URL.revokeObjectURL(url), 1000);
            }}>파일로 저장</button>
            <button type="button" disabled={busy} onClick={() => { setConfig(undefined); setConfigDirty(false); setNotice(""); }}>취소</button>
            <button type="submit" className="primary" disabled={busy || profile?.connected}>config 저장</button>
          </footer>
          {profile?.connected && <p className="ssh-modal-note">연결을 종료한 뒤 config를 수정할 수 있습니다.</p>}
          {notice && <p className="ssh-modal-status" role="status">{notice}</p>}
        </form> : <form onSubmit={(event) => { event.preventDefault(); if (!busy && !active) void act("save"); }}>
          <fieldset className="ssh-fields" disabled={busy || active}>
            <label className="ssh-wide">서버 이름<input value={draft.label} onChange={(event) => change({ label: event.target.value })} placeholder="예: 229 개발 서버" maxLength={80} /></label>
            <label>호스트<input value={draft.host} onChange={(event) => change({ host: event.target.value })} placeholder="192.168.0.10" autoComplete="off" /></label>
            <label>사용자<input value={draft.user} onChange={(event) => change({ user: event.target.value })} placeholder="myname" autoComplete="off" /></label>
            <label>SSH 포트<input type="number" min="1" max="65535" value={draft.port} onChange={(event) => change({ port: Number(event.target.value) })} /></label>
            <label>원격 백엔드 포트<input type="number" min="1" max="65535" value={draft.remote_port} onChange={(event) => change({ remote_port: Number(event.target.value) })} /></label>
            <label>SSH 키 파일명<input value={draft.key_file} onChange={(event) => change({ key_file: event.target.value })} placeholder="id_ed25519" /></label>
            <label>비밀번호 · 저장하지 않음<input type="password" value={password} onChange={(event) => setPassword(event.target.value)} autoComplete="new-password" /></label>
          </fieldset>
          <footer className="ssh-save-actions"><button type="submit" className="primary" disabled={busy || active || !draft.label.trim() || !draft.host || !draft.user}>{draft.id ? "변경 저장" : "서버 저장"}</button>
            {draft.id && <button type="button" className="danger" disabled={busy || active} onClick={() => setDeleting(true)}>서버 삭제</button>}
          </footer>
          {deleting && <div className="ssh-delete-confirm"><p>이 서버의 연결 설정을 삭제할까요? 원격 파일은 삭제하지 않습니다.</p><footer><button type="button" disabled={busy} onClick={() => setDeleting(false)}>취소</button><button type="button" className="danger" disabled={busy} onClick={() => void act("delete")}>삭제</button></footer></div>}
          <div className="ssh-host-key">
            <button type="button" className="dialog-action" disabled={busy || active || !profile?.available || !draft.host || !draft.user} onClick={() => void act("key")}>호스트 키 조회</button>
            {fingerprint && <code>{fingerprint}</code>}
            {draft.host_key && <label className="ssh-trust"><input type="checkbox" checked={trusted} disabled={busy || active} onChange={(event) => setTrusted(event.target.checked)} /> 서버 호스트 키를 확인했습니다{!fingerprint && " · 저장된 키"}</label>}
          </div>
          <p className="ssh-modal-note">연결 테스트는 인증만 확인합니다. SSH 연결은 서버에 백엔드를 설치하고 모델 연결 설정을 복사합니다. 작업 폴더는 연결 후 원격 화면에서 선택합니다.</p>
          <footer className="ssh-connect-actions">
            <button type="button" disabled={busy || profile?.connected || !profile?.available || !trusted} onClick={() => void act("test")}>연결 테스트</button>
            <button type="button" className="primary" disabled={busy || profile?.connected || !profile?.available || !trusted} onClick={() => void act("connect")}>호스트에 연결</button>
            {profile?.connected && <><a className="dialog-action" href={profile.url} target="_blank" rel="noreferrer">원격 화면 열기</a><button type="button" disabled={busy} onClick={() => void act("disconnect")}>연결 종료</button></>}
          </footer>
          {(busy || notice) && <p className="ssh-modal-status" role="status">{busy ? "처리 중입니다… 첫 설치에는 시간이 걸릴 수 있습니다." : notice}</p>}
        </form>}
      </div>}
    </section>
  </div>;
}
