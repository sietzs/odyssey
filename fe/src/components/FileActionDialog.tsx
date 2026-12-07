"use client";

import { useId, useState, type FormEvent, type KeyboardEvent } from "react";

export type FileAction = "new_file" | "new_folder" | "rename" | "delete";

type FileActionDialogProps = {
  action: FileAction;
  targetName?: string;
  initialValue?: string;
  pending?: boolean;
  error?: string;
  onCancel: () => void;
  onConfirm: (value: string) => void | Promise<void>;
};

const copy = {
  new_file: { title: "새 파일", label: "파일 이름", confirm: "만들기" },
  new_folder: { title: "새 폴더", label: "폴더 이름", confirm: "만들기" },
  rename: { title: "이름 변경", label: "새 이름", confirm: "변경" },
  delete: { title: "삭제 확인", label: "", confirm: "삭제" },
} as const;

export function FileActionDialog({
  action,
  targetName = "선택한 항목",
  initialValue = "",
  pending = false,
  error,
  onCancel,
  onConfirm,
}: FileActionDialogProps) {
  const [value, setValue] = useState(initialValue);
  const titleId = useId();
  const inputId = useId();
  const descriptionId = useId();
  const content = copy[action];
  const deleting = action === "delete";
  const close = () => { if (!pending) onCancel(); };

  const submit = (event: FormEvent) => {
    event.preventDefault();
    const next = value.trim();
    if (!deleting && !next) return;
    void onConfirm(next);
  };

  const keydown = (event: KeyboardEvent) => {
    if (event.key === "Escape") {
      event.stopPropagation();
      close();
    }
  };

  return (
    <div className="modal-backdrop" role="presentation" onMouseDown={(event) => { if (event.target === event.currentTarget) close(); }}>
      <section
        className="folder-dialog file-action-dialog"
        role="dialog"
        aria-modal="true"
        aria-labelledby={titleId}
        aria-describedby={deleting ? descriptionId : undefined}
        onKeyDown={keydown}
      >
        <header>
          <div><span>FILE ACTION</span><h2 id={titleId}>{content.title}</h2></div>
          <button type="button" aria-label={`${content.title} 닫기`} disabled={pending} onClick={close}>×</button>
        </header>
        <form onSubmit={submit}>
          {deleting ? (
            <p className="dialog-copy" id={descriptionId}><strong>{targetName}</strong>을(를) 삭제합니다. 이 작업은 되돌릴 수 없습니다.</p>
          ) : (
            <>
              <label htmlFor={inputId}>{content.label}</label>
              <input id={inputId} autoFocus value={value} maxLength={255} onChange={(event) => setValue(event.target.value)} required />
            </>
          )}
          {error && <p className="dialog-error" role="alert">{error}</p>}
          <footer>
            <button type="button" disabled={pending} onClick={close}>취소</button>
            <button className={deleting ? "danger" : "primary"} autoFocus={deleting} disabled={pending || (!deleting && !value.trim())}>
              {pending ? "처리 중…" : content.confirm}
            </button>
          </footer>
        </form>
      </section>
    </div>
  );
}
