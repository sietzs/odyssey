"use client";

import { useEffect, useState } from "react";
import { client, type AgentSettings, type PermissionMode } from "@/lib/api";
import { defaultAppearance, programFontStacks, type AppearanceSettings } from "@/lib/appearance";
import { SelectMenu } from "@/components/SelectMenu";

const permissionCopy: Record<PermissionMode, { title: string; detail: string }> = {
  always_ask: { title: "매번 승인", detail: "작업 실행 전마다 내용을 확인합니다." },
  ask_risky: { title: "일부 승인", detail: "읽기와 소스·문서 파일 수정은 자동으로 진행하고, 명령 실행·삭제·외부 작업과 보안·환경 설정 파일 변경만 확인합니다." },
  full_auto: { title: "완전 자동", detail: "신뢰한 작업 폴더에서 요청을 자동으로 진행합니다." },
};

function message(error: unknown) {
  return error instanceof Error ? error.message : "설정을 처리하지 못했습니다.";
}

export function SettingsDrawer({ appearance, setAppearance, close }: { appearance: AppearanceSettings; setAppearance: (settings: AppearanceSettings) => void; close: () => void }) {
  const [settings, setSettings] = useState<AgentSettings>();
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    void client.agentSettings().then(setSettings).catch((error) => setNotice(message(error)));
  }, []);

  const save = async () => {
    if (!settings) return;
    setBusy(true);
    setNotice("");
    try {
      setSettings(await client.updateAgentSettings(settings));
      setNotice("작업 환경을 저장했습니다.");
    } catch (error) {
      setNotice(message(error));
    } finally {
      setBusy(false);
    }
  };
  const changeAppearance = (next: Partial<AppearanceSettings>) => setAppearance({ ...appearance, ...next });

  return (
    <div className="settings-backdrop" onMouseDown={(event) => { if (event.target === event.currentTarget) close(); }}>
      <aside className="settings-drawer" role="dialog" aria-modal="true" aria-labelledby="settings-title">
        <header>
          <div><small>QUARTERDECK</small><h2 id="settings-title">작업 환경</h2></div>
          <button onClick={close} aria-label="설정 닫기">×</button>
        </header>

        <div className="settings-scroll">
          <section>
            <div className="settings-section-title"><span>01</span><div><b>실행 권한</b><small>작업 변경 전 확인 범위</small></div></div>
            <div className="permission-grid">
              {(Object.keys(permissionCopy) as PermissionMode[]).map((mode) => <label key={mode} className={settings?.permission_mode === mode ? "selected" : ""}>
                <input type="radio" name="permission" value={mode} checked={settings?.permission_mode === mode} onChange={() => settings && setSettings({ ...settings, permission_mode: mode })} />
                <span><b>{permissionCopy[mode].title}</b><small>{permissionCopy[mode].detail}</small></span>
              </label>)}
            </div>
          </section>

          <section>
            <div className="settings-section-title"><span>02</span><div><b>작업 지침</b><small>답변과 결과물에 적용할 추가 요청</small></div></div>
            <textarea className="system-prompt" aria-label="작업 지침" value={settings?.system_prompt ?? ""} onChange={(event) => settings && setSettings({ ...settings, system_prompt: event.target.value })} placeholder="예: 답변은 한국어로, 변경은 최소화하고 테스트 결과를 포함하세요." />
            <button className="settings-primary" disabled={!settings || busy} onClick={() => void save()}>{busy ? "저장 중…" : "작업 환경 저장"}</button>
          </section>

          <section>
            <div className="settings-section-title"><span>03</span><div><b>글꼴과 색상</b><small>프로그램과 코드 편집기에 즉시 적용</small></div></div>
            <div className="appearance-grid">
              <div className="appearance-card">
                <header><b>프로그램 UI</b><small>{appearance.uiFontSize}px</small></header>
                <label><span>글꼴</span><SelectMenu ariaLabel="프로그램 글꼴" value={appearance.uiFont} options={Object.entries(programFontStacks).map(([value, font]) => ({ value, label: font.label }))} onChange={(value) => changeAppearance({ uiFont: value as AppearanceSettings["uiFont"] })} placement="up" /></label>
                <label><span>크기</span><input aria-label="프로그램 글꼴 크기" type="range" min="11" max="17" value={appearance.uiFontSize} onChange={(event) => changeAppearance({ uiFontSize: Number(event.target.value) })} /></label>
                <label><span>글자색</span><input aria-label="프로그램 글자색" type="color" value={appearance.uiColor} onChange={(event) => changeAppearance({ uiColor: event.target.value })} /></label>
              </div>
              <div className="appearance-card">
                <header><b>코드 편집기</b><small>{appearance.editorFontSize}px</small></header>
                <label><span>글꼴</span><SelectMenu ariaLabel="에디터 글꼴" value={appearance.editorFont} options={[{ value: "redhat", label: "Red Hat Mono (기본)" }, { value: "cascadia", label: "Cascadia Code" }, { value: "consolas", label: "Consolas" }, { value: "d2coding", label: "D2Coding" }, { value: "jetbrains", label: "JetBrains Mono" }, { value: "courier", label: "Courier New" }, { value: "lucida", label: "Lucida Console" }]} onChange={(value) => changeAppearance({ editorFont: value as AppearanceSettings["editorFont"] })} placement="up" /></label>
                <label><span>크기</span><input aria-label="에디터 글꼴 크기" type="range" min="10" max="22" value={appearance.editorFontSize} onChange={(event) => changeAppearance({ editorFontSize: Number(event.target.value) })} /></label>
                <label><span>글자색</span><input aria-label="에디터 글자색" type="color" value={appearance.editorColor} onChange={(event) => changeAppearance({ editorColor: event.target.value })} /></label>
              </div>
            </div>
            <p className="font-note">Red Hat Mono는 앱에 포함되어 있습니다. 한글과 PC에 없는 글꼴은 대체 글꼴로 표시됩니다. 나머지 글꼴은 접속한 PC에 설치된 것을 사용합니다.</p>
            <button className="settings-secondary" onClick={() => setAppearance(defaultAppearance)}>글꼴 설정 초기화</button>
          </section>

          <section className="browser-note">
            <div className="settings-section-title"><span>04</span><div><b>보호된 환경</b><small>내부 구성은 표시되지 않습니다</small></div></div>
            <p>작업에 필요한 내부 처리 구성과 연결 정보는 보호되며, 이 화면에서는 작업 결과와 승인 내용만 확인할 수 있습니다.</p>
          </section>
        </div>
        {notice && <div className="settings-notice" role="status">{notice}</div>}
      </aside>
    </div>
  );
}
