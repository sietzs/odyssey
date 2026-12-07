from __future__ import annotations

import locale
import asyncio
import os
import re
import shutil
import signal
import subprocess
import tempfile
import threading
import time
from pathlib import Path
from typing import Any


MAX_OUTPUT_BYTES = 1024 * 1024
_PROFILES = {
    "bash": ("Bash", "bash", ("-lc",)),
    "pwsh": (
        "PowerShell 7",
        "pwsh.exe",
        ("-NoLogo", "-NoProfile", "-NonInteractive", "-Command"),
    ),
    "powershell": (
        "Windows PowerShell",
        "powershell.exe",
        ("-NoLogo", "-NoProfile", "-NonInteractive", "-Command"),
    ),
    "cmd": ("Command Prompt", "cmd.exe", ("/d", "/s", "/c")),
}
_CD = re.compile(r'^\s*cd(?:\s+/d)?(?:\s+(?:"([^"]*)"|([^"&|<>\r\n]+)))?\s*$', re.IGNORECASE)
_EXECUTION_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_ACTIVE_EXECUTIONS: dict[tuple[str, str, str], subprocess.Popen[Any] | None] = {}
_CANCELLED_EXECUTIONS: set[tuple[str, str, str]] = set()
_ACTIVE_LOCK = threading.Lock()


class TerminalProblem(Exception):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


def available_terminal_profiles() -> list[dict[str, str]]:
    return [
        {"id": profile_id, "label": spec[0]}
        for profile_id, spec in _PROFILES.items()
        if _find_executable(spec[1])
    ]


def execute_terminal(
    root: Path,
    profile: str,
    command: str,
    cwd: str | None = None,
    timeout_seconds: int = 30,
    execution_id: str | None = None,
    *,
    session_id: str | None = None,
    workspace_id: str | None = None,
    _reserved: bool = False,
) -> dict[str, Any]:
    started = time.perf_counter()
    key = (
        _claimed_execution(session_id, workspace_id, execution_id)
        if _reserved
        else _reserve_execution(session_id, workspace_id, execution_id)
    )
    try:
        working_directory = _resolve_cwd(root, cwd)
        cd_target = _cd_target(command)
        if cd_target is not None:
            working_directory = _resolve_cwd(root, cd_target, base=working_directory)
            return _result("", "", 0, root, working_directory, started, False)

        spec = _PROFILES.get(profile)
        executable = _find_executable(spec[1]) if spec else None
        if not executable:
            raise TerminalProblem(
                422,
                "TERMINAL_PROFILE_UNAVAILABLE",
                "The selected terminal profile is not installed.",
            )
        if not command.strip():
            raise TerminalProblem(422, "EMPTY_TERMINAL_COMMAND", "Terminal command cannot be empty.")
        argv = [str(executable), *spec[2], command]
        flags = (
            subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP
            if os.name == "nt"
            else 0
        )
        with tempfile.TemporaryFile() as stdout_file, tempfile.TemporaryFile() as stderr_file:
            if key and _execution_cancelled(key):
                raise TerminalProblem(409, "TERMINAL_CANCELLED", "Terminal execution was cancelled.")
            process = subprocess.Popen(
                argv,
                cwd=working_directory,
                stdin=subprocess.DEVNULL,
                stdout=stdout_file,
                stderr=stderr_file,
                shell=False,
                close_fds=True,
                creationflags=flags,
                start_new_session=os.name != "nt",
            )
            if key and _activate_execution(key, process):
                _kill_process_tree(process)
                raise TerminalProblem(409, "TERMINAL_CANCELLED", "Terminal execution was cancelled.")
            try:
                exit_code = process.wait(timeout=timeout_seconds)
            except subprocess.TimeoutExpired as error:
                _kill_process_tree(process)
                raise TerminalProblem(
                    408,
                    "TERMINAL_TIMEOUT",
                    f"Terminal command exceeded the {timeout_seconds}-second timeout and was stopped.",
                ) from error
            stdout, stderr, truncated = _read_output(stdout_file, stderr_file)
    except TerminalProblem:
        raise
    except OSError as error:
        raise TerminalProblem(
            503,
            "TERMINAL_START_FAILED",
            "The terminal process could not be started.",
        ) from error
    finally:
        _release_execution(key)
    return _result(stdout, stderr, exit_code, root, working_directory, started, truncated)


def reserve_terminal_execution(
    session_id: str, workspace_id: str, execution_id: str
) -> None:
    _reserve_execution(session_id, workspace_id, execution_id)


def cancel_terminal_execution(session_id: str, workspace_id: str, execution_id: str) -> None:
    key = _execution_key(session_id, workspace_id, execution_id)
    with _ACTIVE_LOCK:
        if key not in _ACTIVE_EXECUTIONS:
            raise TerminalProblem(
                404,
                "TERMINAL_EXECUTION_NOT_FOUND",
                "Active terminal execution was not found in this workspace session.",
            )
        _CANCELLED_EXECUTIONS.add(key)
        process = _ACTIVE_EXECUTIONS[key]
    if process:
        _kill_process_tree(process)


def cancel_all_terminal_executions() -> None:
    with _ACTIVE_LOCK:
        _CANCELLED_EXECUTIONS.update(_ACTIVE_EXECUTIONS)
        processes = [process for process in _ACTIVE_EXECUTIONS.values() if process]
    for process in processes:
        _kill_process_tree(process)


def _find_executable(name: str) -> Path | None:
    found = shutil.which(name)
    if not found:
        return None
    try:
        path = Path(found).resolve(strict=True)
    except OSError:
        return None
    return path if path.is_file() and path.is_absolute() else None


def _execution_key(session_id: str | None, workspace_id: str | None, execution_id: str) -> tuple[str, str, str]:
    if not session_id or not workspace_id or not _EXECUTION_ID.fullmatch(execution_id):
        raise TerminalProblem(422, "INVALID_EXECUTION_ID", "execution_id has an invalid format.")
    return session_id, workspace_id, execution_id


def _reserve_execution(
    session_id: str | None,
    workspace_id: str | None,
    execution_id: str | None,
) -> tuple[str, str, str] | None:
    if execution_id is None:
        return None
    key = _execution_key(session_id, workspace_id, execution_id)
    with _ACTIVE_LOCK:
        if key in _ACTIVE_EXECUTIONS:
            raise TerminalProblem(409, "TERMINAL_EXECUTION_CONFLICT", "execution_id is already active.")
        _ACTIVE_EXECUTIONS[key] = None
    return key


def _claimed_execution(
    session_id: str | None, workspace_id: str | None, execution_id: str | None
) -> tuple[str, str, str]:
    if execution_id is None:
        raise TerminalProblem(422, "INVALID_EXECUTION_ID", "A reserved execution requires execution_id.")
    key = _execution_key(session_id, workspace_id, execution_id)
    with _ACTIVE_LOCK:
        if key not in _ACTIVE_EXECUTIONS:
            raise TerminalProblem(409, "TERMINAL_EXECUTION_NOT_RESERVED", "Terminal execution was not reserved.")
    return key


def _execution_cancelled(key: tuple[str, str, str]) -> bool:
    with _ACTIVE_LOCK:
        return key in _CANCELLED_EXECUTIONS


def _activate_execution(key: tuple[str, str, str], process: subprocess.Popen[Any]) -> bool:
    with _ACTIVE_LOCK:
        _ACTIVE_EXECUTIONS[key] = process
        return key in _CANCELLED_EXECUTIONS


def _release_execution(key: tuple[str, str, str] | None) -> None:
    if not key:
        return
    with _ACTIVE_LOCK:
        _ACTIVE_EXECUTIONS.pop(key, None)
        _CANCELLED_EXECUTIONS.discard(key)


def _resolve_cwd(root: Path, relative: str | None, *, base: Path | None = None) -> Path:
    try:
        root = root.resolve(strict=True)
    except OSError as error:
        raise TerminalProblem(404, "WORKSPACE_NOT_FOUND", "Workspace folder was not found.") from error
    raw = relative or "."
    candidate = Path(raw)
    if "\x00" in raw or candidate.is_absolute() or candidate.drive:
        raise TerminalProblem(403, "TERMINAL_CWD_ESCAPE", "Terminal cwd must stay inside the workspace.")
    current = base or root
    for part in candidate.parts:
        if part in {"", "."}:
            continue
        current = current.parent if part == ".." else current / part
        try:
            current.relative_to(root)
        except ValueError as error:
            raise TerminalProblem(
                403,
                "TERMINAL_CWD_ESCAPE",
                "Terminal cwd must stay inside the workspace.",
            ) from error
        if current.is_symlink() or (hasattr(current, "is_junction") and current.is_junction()):
            raise TerminalProblem(
                403,
                "TERMINAL_CWD_LINK",
                "Terminal cwd cannot traverse a symbolic link or junction.",
            )
    resolved = current.resolve()
    try:
        resolved.relative_to(root)
    except ValueError as error:
        raise TerminalProblem(
            403,
            "TERMINAL_CWD_ESCAPE",
            "Terminal cwd must stay inside the workspace.",
        ) from error
    if not resolved.is_dir():
        raise TerminalProblem(404, "TERMINAL_CWD_NOT_FOUND", "Terminal cwd must be an existing workspace folder.")
    return resolved


def _cd_target(command: str) -> str | None:
    match = _CD.fullmatch(command)
    if not match:
        return None
    return match.group(1) if match.group(1) is not None else (match.group(2) or ".").strip()


def _kill_process_tree(process: subprocess.Popen[Any]) -> None:
    if process.poll() is not None and os.name == "nt":
        return
    if os.name != "nt":
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        process.wait(timeout=2)
        return
    if os.name == "nt":
        try:
            subprocess.run(
                ["taskkill.exe", "/PID", str(process.pid), "/T", "/F"],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=5,
                check=False,
                shell=False,
            )
        except (OSError, subprocess.SubprocessError):
            pass
    if process.poll() is None:
        try:
            process.kill()
            process.wait(timeout=2)
        except (OSError, subprocess.SubprocessError):
            pass


async def bounded_process_output(process: asyncio.subprocess.Process, timeout: int, limit: int) -> tuple[bytes, bytes, bool]:
    async def read(stream: asyncio.StreamReader) -> tuple[bytes, bool]:
        kept = bytearray()
        total = 0
        while chunk := await stream.read(65_536):
            total += len(chunk)
            kept.extend(chunk)
            del kept[:-limit]
        return bytes(kept), total > limit

    stdout, stderr, _ = await asyncio.wait_for(
        asyncio.gather(read(process.stdout), read(process.stderr), process.wait()), timeout=timeout
    )
    return stdout[0], stderr[0], stdout[1] or stderr[1]


def _read_output(stdout_file: Any, stderr_file: Any) -> tuple[str, str, bool]:
    stdout_file.seek(0)
    stdout_bytes = stdout_file.read(MAX_OUTPUT_BYTES + 1)
    stdout_kept = stdout_bytes[:MAX_OUTPUT_BYTES]
    remaining = MAX_OUTPUT_BYTES - len(stdout_kept)
    stderr_file.seek(0)
    stderr_bytes = stderr_file.read(remaining + 1)
    truncated = len(stdout_bytes) > MAX_OUTPUT_BYTES or len(stderr_bytes) > remaining
    return _decode(stdout_kept), _decode(stderr_bytes[:remaining]), truncated


def _decode(value: bytes) -> str:
    if value.startswith((b"\xff\xfe", b"\xfe\xff")) or value.count(b"\x00") > len(value) // 4:
        return value.decode("utf-16", errors="replace")
    try:
        return value.decode("utf-8")
    except UnicodeDecodeError:
        return value.decode(locale.getpreferredencoding(False), errors="replace")


def _result(
    stdout: str,
    stderr: str,
    exit_code: int,
    root: Path,
    cwd: Path,
    started: float,
    truncated: bool,
) -> dict[str, Any]:
    relative = cwd.relative_to(root.resolve()).as_posix()
    return {
        "stdout": stdout,
        "stderr": stderr,
        "exit_code": exit_code,
        "cwd": relative or ".",
        "duration_ms": round((time.perf_counter() - started) * 1000),
        "truncated": truncated,
    }
