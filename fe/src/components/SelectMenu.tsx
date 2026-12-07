"use client";

import type { FocusEvent, KeyboardEvent, MouseEvent } from "react";

export type SelectOption = {
  value: string;
  label: string;
  actionLabel?: string;
  onAction?: () => void;
  actionDisabled?: boolean;
};

type SelectMenuProps = {
  ariaLabel: string;
  value: string;
  options: SelectOption[];
  onChange: (value: string) => void | Promise<void>;
  className?: string;
  disabled?: boolean;
  placement?: "down" | "up";
  title?: string;
};

export function SelectMenu({ ariaLabel, value, options, onChange, className = "", disabled = false, placement = "down", title }: SelectMenuProps) {
  const selected = options.find((option) => option.value === value) ?? options[0];
  const close = (target: HTMLElement) => target.closest("details")?.removeAttribute("open");
  const choose = (event: MouseEvent<HTMLButtonElement>, next: string) => {
    void onChange(next);
    close(event.currentTarget);
  };
  const blur = (event: FocusEvent<HTMLDetailsElement>) => {
    if (!event.currentTarget.contains(event.relatedTarget)) event.currentTarget.removeAttribute("open");
  };
  const keydown = (event: KeyboardEvent<HTMLDetailsElement>) => {
    const details = event.currentTarget;
    if (disabled) { event.preventDefault(); details.removeAttribute("open"); return; }
    const trigger = details.querySelector<HTMLElement>("summary");
    const items = [...details.querySelectorAll<HTMLButtonElement>(".select-option-choice")];
    if (event.key === "Escape") {
      event.preventDefault();
      details.removeAttribute("open");
      requestAnimationFrame(() => trigger?.focus());
      return;
    }
    if (!["ArrowDown", "ArrowUp", "Home", "End"].includes(event.key)) return;
    event.preventDefault();
    details.setAttribute("open", "");
    const current = items.indexOf(document.activeElement as HTMLButtonElement);
    const next = event.key === "Home" ? 0 : event.key === "End" ? items.length - 1
      : current < 0 ? (event.key === "ArrowDown" ? 0 : items.length - 1)
      : (current + (event.key === "ArrowDown" ? 1 : -1) + items.length) % items.length;
    requestAnimationFrame(() => items[next]?.focus());
  };

  return (
    <details className={`select-menu ${placement === "up" ? "open-up" : ""} ${className}`} data-value={value} data-disabled={disabled || undefined} onBlur={blur} onKeyDown={keydown}>
      <summary aria-label={ariaLabel} aria-disabled={disabled} title={title} onClick={(event) => { if (disabled) event.preventDefault(); }}>
        <span>{selected?.label ?? value}</span><i className="ui-chevron" aria-hidden="true" />
      </summary>
      <div className="select-menu-options" role="listbox" aria-label={`${ariaLabel} 옵션`}>
        {options.map((option) => <div className="select-menu-option" key={option.value}>
          <button className="select-option-choice" type="button" role="option" aria-selected={option.value === value} disabled={disabled} onClick={(event) => choose(event, option.value)}>
            <span aria-hidden="true">{option.value === value ? "◆" : "◇"}</span>{option.label}
          </button>
          {option.onAction && <button className="select-option-action" type="button" aria-label={`${option.label} ${option.actionLabel ?? "작업"}`} title={option.actionLabel} disabled={option.actionDisabled} onClick={(event) => {
            option.onAction?.();
            close(event.currentTarget);
          }}>×</button>}
        </div>)}
      </div>
    </details>
  );
}
