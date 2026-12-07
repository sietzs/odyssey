from __future__ import annotations

import json
import os
import shutil
import subprocess
import uuid
from pathlib import Path
from typing import Any

from .settings import IntegrationSettingsStore


MAX_MANIFEST_BYTES = 64 * 1024
MAX_INSTRUCTION_FILE_BYTES = 64 * 1024
MAX_PLUGIN_INSTRUCTION_BYTES = 128 * 1024
MAX_TOTAL_INSTRUCTION_BYTES = 256 * 1024
MAX_INSTRUCTION_FILES = 32


class IntegrationOperationError(RuntimeError):
    def __init__(self, code: str, message: str):
        self.code, self.message = code, message
        super().__init__(message)


class GitPluginManager:
    """Manages inert, pinned checkouts. It never imports or executes plugin code."""

    def __init__(self, store: IntegrationSettingsStore, data_dir: Path):
        self.store = store
        self.root = (data_dir / "plugins").resolve()

    def list(self) -> list[dict[str, Any]]:
        return [self._view(plugin) for plugin in self.store.list_git_plugins()]

    def prompt_instructions(self, *, strict: bool = False) -> str:
        """Return bounded text instructions from enabled, pinned, inert checkouts."""
        sections: list[str] = []
        total_bytes = 0
        for plugin in self.store.list_git_plugins():
            if not plugin.get("enabled") or not plugin.get("pinned"):
                continue
            try:
                section = self._plugin_instructions(plugin)
                section_bytes = len(section.encode("utf-8"))
                added_bytes = section_bytes + (2 if sections else 0)
                if total_bytes + added_bytes > MAX_TOTAL_INSTRUCTION_BYTES:
                    raise IntegrationOperationError(
                        "PLUGIN_INSTRUCTIONS_TOTAL_LIMIT",
                        "Enabled plugin instructions exceed the total size limit.",
                    )
            except IntegrationOperationError:
                if strict:
                    raise
                continue
            sections.append(section)
            total_bytes += added_bytes
        return "\n\n".join(sections)

    def _plugin_instructions(self, plugin: dict[str, Any]) -> str:
        checkout = self._checkout(plugin["id"])
        manifest_path = self._safe_instruction_path(
            checkout, ".codex-plugin/plugin.json"
        )
        manifest_text = self._read_text(manifest_path, MAX_MANIFEST_BYTES, "manifest")
        try:
            manifest = json.loads(manifest_text)
        except json.JSONDecodeError as error:
            raise IntegrationOperationError(
                "PLUGIN_MANIFEST_INVALID", "Plugin manifest is not valid JSON."
            ) from error
        if not isinstance(manifest, dict):
            raise IntegrationOperationError(
                "PLUGIN_MANIFEST_INVALID", "Plugin manifest must be a JSON object."
            )

        entries: list[str] = []
        for key in ("skills", "instructions", "instruction"):
            value = manifest.get(key)
            if value is None:
                continue
            values = [value] if isinstance(value, str) else value
            if not isinstance(values, list) or not all(isinstance(item, str) for item in values):
                raise IntegrationOperationError(
                    "PLUGIN_MANIFEST_INVALID",
                    f"Plugin manifest {key} must be a path or list of paths.",
                )
            entries.extend(values)
        if not entries:
            entries = ["SKILL.md"]

        paths: list[Path] = []
        for entry in entries:
            target = self._safe_instruction_path(checkout, entry)
            if target.is_dir():
                candidates = sorted(target.rglob("SKILL.md"), key=lambda path: path.as_posix())
                if not candidates:
                    raise IntegrationOperationError(
                        "PLUGIN_INSTRUCTIONS_MISSING",
                        "Declared plugin instruction directory contains no SKILL.md.",
                    )
                paths.extend(
                    self._safe_instruction_path(checkout, path.relative_to(checkout).as_posix())
                    for path in candidates
                )
            elif target.suffix.lower() in {".md", ".txt"}:
                paths.append(target)
            else:
                raise IntegrationOperationError(
                    "PLUGIN_INSTRUCTION_TYPE",
                    "Plugin instruction entrypoints must be Markdown/text files or skill directories.",
                )

        unique = sorted(set(paths), key=lambda path: path.relative_to(checkout).as_posix())
        if not unique or len(unique) > MAX_INSTRUCTION_FILES:
            raise IntegrationOperationError(
                "PLUGIN_INSTRUCTION_FILE_LIMIT",
                f"A plugin may load 1 to {MAX_INSTRUCTION_FILES} instruction files.",
            )
        parts: list[str] = []
        for path in unique:
            text = self._read_text(path, MAX_INSTRUCTION_FILE_BYTES, "instruction").strip()
            if text:
                parts.append(f"Source: {path.relative_to(checkout).as_posix()}\n{text}")
        name = " ".join(str(plugin.get("name") or plugin["id"]).split())[:100]
        section = f"Plugin instructions ({name}):\n" + "\n\n".join(parts)
        if not parts or len(section.encode("utf-8")) > MAX_PLUGIN_INSTRUCTION_BYTES:
            raise IntegrationOperationError(
                "PLUGIN_INSTRUCTIONS_SIZE",
                "Plugin instructions are empty or exceed the per-plugin size limit.",
            )
        return section

    def _checkout(self, plugin_id: str) -> Path:
        lexical = self.root / plugin_id
        if _is_link(lexical):
            raise IntegrationOperationError(
                "PLUGIN_INSTRUCTION_LINK", "Plugin checkout cannot be a symbolic link."
            )
        checkout = self._path(plugin_id)
        if not checkout.is_dir():
            raise IntegrationOperationError(
                "PLUGIN_CHECKOUT_MISSING", "Enabled plugin checkout is missing."
            )
        return checkout

    @staticmethod
    def _safe_instruction_path(checkout: Path, raw_path: str) -> Path:
        if not isinstance(raw_path, str) or not raw_path.strip() or "\0" in raw_path:
            raise IntegrationOperationError(
                "PLUGIN_INSTRUCTION_PATH", "Plugin instruction path is invalid."
            )
        relative = Path(raw_path)
        if relative.is_absolute() or relative.drive or ".." in relative.parts:
            raise IntegrationOperationError(
                "PLUGIN_INSTRUCTION_PATH", "Plugin instruction path must stay in its checkout."
            )
        candidate = checkout / relative
        current = candidate
        while current != checkout:
            if _is_link(current):
                raise IntegrationOperationError(
                    "PLUGIN_INSTRUCTION_LINK",
                    "Plugin instruction paths cannot contain symbolic links or junctions.",
                )
            current = current.parent
        try:
            resolved = candidate.resolve(strict=True)
            resolved.relative_to(checkout)
        except (OSError, ValueError) as error:
            raise IntegrationOperationError(
                "PLUGIN_INSTRUCTIONS_MISSING",
                "Plugin instruction entrypoint is missing or leaves its checkout.",
            ) from error
        if not resolved.is_file() and not resolved.is_dir():
            raise IntegrationOperationError(
                "PLUGIN_INSTRUCTION_TYPE", "Plugin instruction entrypoint has an invalid type."
            )
        return resolved

    @staticmethod
    def _read_text(path: Path, limit: int, kind: str) -> str:
        try:
            if path.stat().st_size > limit:
                raise IntegrationOperationError(
                    "PLUGIN_INSTRUCTIONS_SIZE", f"Plugin {kind} exceeds its size limit."
                )
            raw = path.read_bytes()
        except IntegrationOperationError:
            raise
        except OSError as error:
            raise IntegrationOperationError(
                "PLUGIN_INSTRUCTIONS_MISSING", f"Plugin {kind} could not be read."
            ) from error
        if len(raw) > limit:
            raise IntegrationOperationError(
                "PLUGIN_INSTRUCTIONS_SIZE", f"Plugin {kind} exceeds its size limit."
            )
        try:
            text = raw.decode("utf-8-sig")
        except UnicodeDecodeError as error:
            raise IntegrationOperationError(
                "PLUGIN_INSTRUCTION_ENCODING", f"Plugin {kind} must be UTF-8 text."
            ) from error
        if any(ord(character) < 32 and character not in "\t\r\n" for character in text):
            raise IntegrationOperationError(
                "PLUGIN_INSTRUCTION_ENCODING", f"Plugin {kind} must be plain text."
            )
        return text

    def create(self, **value: Any) -> dict[str, Any]:
        plugin = self.store.create_git_plugin(**value)
        try:
            self._require_safe_activation(plugin)
            self._replace_checkout(plugin)
        except Exception:
            self.store.delete_git_plugin(plugin["id"])
            raise
        return self._view(plugin)

    def update(self, plugin_id: str, **changes: Any) -> dict[str, Any]:
        current = self.store.get_git_plugin(plugin_id)
        plugin = self.store.update_git_plugin(plugin_id, **changes)
        try:
            self._require_safe_activation(plugin)
            repository_changed = any(key in changes for key in ("git_url", "ref"))
            if repository_changed or not self._path(plugin_id).is_dir():
                self._replace_checkout(plugin)
        except Exception:
            original = {
                key: current[key] for key in ("name", "git_url", "ref", "enabled")
            }
            self.store.update_git_plugin(plugin_id, **original)
            raise
        return self._view(plugin)

    def delete(self, plugin_id: str) -> None:
        self.store.get_git_plugin(plugin_id)
        target = self._path(plugin_id)
        if target.exists():
            if not target.is_dir():
                raise IntegrationOperationError(
                    "PLUGIN_PATH_INVALID", "Plugin checkout path is not a directory."
                )
            shutil.rmtree(target)
        self.store.delete_git_plugin(plugin_id)

    def _replace_checkout(self, plugin: dict[str, Any]) -> None:
        git = shutil.which("git")
        if git is None:
            raise IntegrationOperationError("GIT_UNAVAILABLE", "Git is not installed.")
        self.root.mkdir(parents=True, exist_ok=True)
        hooks = self.root / ".empty-hooks"
        hooks.mkdir(exist_ok=True)
        target = self._path(plugin["id"])
        staging = self._path(f".{plugin['id']}.{uuid.uuid4().hex}.tmp")
        backup = self._path(f".{plugin['id']}.{uuid.uuid4().hex}.old")
        try:
            self._git(
                [
                    "clone",
                    "--no-checkout",
                    "--filter=blob:none",
                    "--",
                    plugin["git_url"],
                    str(staging),
                ],
                hooks,
                git,
            )
            if plugin.get("ref"):
                self._git(
                    ["-C", str(staging), "fetch", "--depth=1", "origin", plugin["ref"]],
                    hooks,
                    git,
                )
                revision = self._git(
                    ["-C", str(staging), "rev-parse", "FETCH_HEAD"], hooks, git
                ).strip()
                if plugin["pinned"] and revision.lower() != plugin["ref"].lower():
                    raise IntegrationOperationError(
                        "PLUGIN_REVISION_MISMATCH",
                        "Fetched plugin revision did not match the pinned commit.",
                    )
                if plugin["pinned"]:
                    self._git(
                        ["-C", str(staging), "checkout", "--detach", revision], hooks, git
                    )
            if target.exists():
                target.replace(backup)
            try:
                staging.replace(target)
            except Exception:
                if backup.exists() and not target.exists():
                    backup.replace(target)
                raise
            if backup.exists():
                shutil.rmtree(backup)
        finally:
            if staging.exists():
                shutil.rmtree(staging)

    def _git(self, arguments: list[str], hooks: Path, executable: str) -> str:
        command = [
            executable,
            "-c",
            f"core.hooksPath={hooks}",
            "-c",
            "credential.helper=",
            *arguments,
        ]
        environment = {
            key: value for key, value in os.environ.items() if not key.upper().startswith("GIT_")
        }
        environment.update(
            {
                "GIT_ASKPASS": "",
                "GIT_CONFIG_GLOBAL": os.devnull,
                "GIT_CONFIG_NOSYSTEM": "1",
                "GIT_TERMINAL_PROMPT": "0",
            }
        )
        try:
            result = subprocess.run(
                command,
                capture_output=True,
                text=True,
                timeout=120,
                check=False,
                env=environment,
                shell=False,
            )
        except (OSError, subprocess.TimeoutExpired) as error:
            raise IntegrationOperationError(
                "PLUGIN_GIT_FAILED", "Git plugin operation failed or timed out."
            ) from error
        if result.returncode:
            detail = (result.stderr or result.stdout or "Git failed.")[-2_000:]
            raise IntegrationOperationError("PLUGIN_GIT_FAILED", detail)
        return result.stdout

    def _path(self, name: str) -> Path:
        candidate = (self.root / name).resolve()
        try:
            candidate.relative_to(self.root)
        except ValueError as error:
            raise IntegrationOperationError(
                "PLUGIN_PATH_ESCAPE", "Plugin path leaves the managed plugin directory."
            ) from error
        return candidate

    def _view(self, plugin: dict[str, Any]) -> dict[str, Any]:
        target = self._path(plugin["id"])
        return {**plugin, "path": str(target), "installed": target.is_dir()}

    @staticmethod
    def _require_safe_activation(plugin: dict[str, Any]) -> None:
        if plugin.get("enabled") and not plugin.get("pinned"):
            raise IntegrationOperationError(
                "PLUGIN_PIN_REQUIRED",
                "A plugin must be pinned to an exact commit before it can be enabled.",
            )


def _is_link(path: Path) -> bool:
    return path.is_symlink() or (hasattr(path, "is_junction") and path.is_junction())
