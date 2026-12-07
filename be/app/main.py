from __future__ import annotations

import asyncio
import json
import os
import signal
import secrets
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import asdict
from pathlib import Path
from typing import Annotated, Any

from fastapi import Cookie, Depends, FastAPI, File, Header, Query, Request, Response, UploadFile
from fastapi.responses import (
    FileResponse,
    JSONResponse,
    RedirectResponse,
    StreamingResponse,
)
from starlette.concurrency import run_in_threadpool

from .config import Settings, load_settings
from .ssh_remote import SSHRemote, SSHRemoteError
from .contracts import (
    AgentSettingsUpdate,
    ApprovalDecision,
    BrowserActionRequest,
    BrowserFolderSelection,
    CancelRequest,
    CreateRunRequest,
    FileWriteRequest,
    GitPluginCreate,
    GitPluginUpdate,
    McpServerCreate,
    McpServerUpdate,
    SessionCreate,
    SteerRunRequest,
    TerminalExecuteRequest,
    UndoPatchRequest,
    WorkspaceCreate,
    WorkspaceEntryCreate,
    WorkspaceEntryPath,
    WorkspaceEntryTransfer,
    WorkspaceUpdate,
)
from .integrations.git_plugins import IntegrationOperationError
from .integrations.settings import (
    BROWSER_TOOL_SCHEMA,
    BrowserToolRequest,
)
from .services import AgentService, ApiProblem, TERMINAL, request_hash, list_slash_commands
from .terminal import (
    TerminalProblem,
    available_terminal_profiles,
    cancel_all_terminal_executions,
    cancel_terminal_execution,
    execute_terminal,
    reserve_terminal_execution,
)


settings = load_settings()
service = AgentService(settings)
ssh_remote = SSHRemote(settings)
session_cookie = os.environ.get("AGENT_SESSION_COOKIE", "local_agent_session")
authenticated_tokens: set[str] = set()
allowed_hosts = settings.allowed_hosts
frontend_url = settings.frontend_url


def problem_response(problem: ApiProblem) -> JSONResponse:
    return JSONResponse(status_code=problem.status, content={"error": {"code": problem.code, "message": problem.message, "retryable": False, "request_id": str(uuid.uuid4())}})


def release_event_streams() -> None:
    for queues in service.subscribers.values():
        for queue in queues.copy():
            try:
                queue.put_nowait({"type": "server.shutdown", "seq": 0})
            except asyncio.QueueFull:
                pass


@asynccontextmanager
async def lifespan(_: FastAPI):
    service.recover_interrupted_runs()
    # The server waits for open connections before it shuts down, and an event stream
    # of an active run never ends by itself. Without this, a restart (or --reload) during
    # a run leaves a server that accepts nothing - not even the request to stop that run.
    loop = asyncio.get_running_loop()
    for signum in (signal.SIGINT, signal.SIGTERM):
        previous = signal.getsignal(signum)

        def on_signal(number: int, frame: Any, previous: Any = previous) -> None:
            loop.call_soon_threadsafe(release_event_streams)
            if callable(previous):
                previous(number, frame)

        try:
            signal.signal(signum, on_signal)
        except ValueError:
            pass
    yield
    for task in service.tasks.values():
        task.cancel()
    await asyncio.gather(*service.tasks.values(), return_exceptions=True)
    await service.model_client.aclose()
    cancel_all_terminal_executions()
    await asyncio.to_thread(ssh_remote.disconnect)


app = FastAPI(
    title="Odyssey Workspace",
    version="0.1.0",
    lifespan=lifespan,
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
)


def choose_workspace_folder(initial_directory: Path) -> str | None:
    """Open the desktop folder picker from the local backend process."""
    try:
        import tkinter as tk
        from tkinter import filedialog

        root = tk.Tk()
        root.withdraw()
        root.attributes("-topmost", True)
        root.update_idletasks()
        root.lift()
        root.focus_force()
        try:
            selected = filedialog.askdirectory(
                parent=root,
                initialdir=str(initial_directory),
                mustexist=True,
                title="작업 폴더 선택",
            )
            return selected or None
        finally:
            try:
                root.destroy()
            except Exception:
                pass
    except Exception:
        import subprocess

        script = r"""
Add-Type -AssemblyName System.Windows.Forms
$dialog = New-Object System.Windows.Forms.FolderBrowserDialog
$dialog.Description = 'Odyssey coding workspace folder'
$dialog.SelectedPath = [Environment]::GetEnvironmentVariable('ODYSSEY_PICKER_ROOT')
$dialog.ShowNewFolderButton = $true
$owner = New-Object System.Windows.Forms.Form
$owner.ShowInTaskbar = $false
$owner.TopMost = $true
$owner.Opacity = 0
$owner.Show()
try {
  if ($dialog.ShowDialog($owner) -eq [System.Windows.Forms.DialogResult]::OK) {
    [Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false)
    [Console]::Out.Write($dialog.SelectedPath)
  }
} finally {
  $owner.Close()
  $owner.Dispose()
  $dialog.Dispose()
}
"""
        environment = os.environ.copy()
        environment["ODYSSEY_PICKER_ROOT"] = str(initial_directory)
        result = subprocess.run(
            ["powershell.exe", "-NoLogo", "-NoProfile", "-STA", "-NonInteractive", "-Command", script],
            capture_output=True,
            check=False,
            encoding="utf-8",
            env=environment,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if result.returncode:
            raise RuntimeError("Windows folder picker failed.")
        return result.stdout.strip() or None


@app.exception_handler(ApiProblem)
async def handle_problem(_: Request, exception: ApiProblem) -> JSONResponse:
    return problem_response(exception)


@app.middleware("http")
async def loopback_only(request: Request, call_next):
    host = request.headers.get("host", "").lower()
    hostname = host
    if host.startswith("[") and "]" in host:
        end = host.index("]")
        suffix = host[end + 1 :]
        hostname = host[1:end] if not suffix or (suffix.startswith(":") and suffix[1:].isdigit()) else host
    elif ":" in host:
        name, separator, port = host.rpartition(":")
        hostname = name if separator and port.isdigit() else host
    if hostname and hostname not in allowed_hosts:
        return JSONResponse(status_code=400, content={"error": {"code": "INVALID_HOST", "message": "Local host required.", "retryable": False, "request_id": str(uuid.uuid4())}})
    return await call_next(request)


async def require_auth(local_agent_session: Annotated[str | None, Cookie(alias=session_cookie)] = None) -> str:
    if not local_agent_session or local_agent_session not in authenticated_tokens:
        raise ApiProblem(401, "AUTH_REQUIRED", "Connect from the local launcher first.")
    return local_agent_session


def require_idempotency(key: Annotated[str | None, Header(alias="Idempotency-Key")]) -> str:
    if not key:
        raise ApiProblem(400, "IDEMPOTENCY_KEY_REQUIRED", "Idempotency-Key is required.")
    try:
        uuid.UUID(key)
    except ValueError as error:
        raise ApiProblem(400, "INVALID_IDEMPOTENCY_KEY", "Idempotency-Key must be a UUID.") from error
    return key


def save_idempotent(scope: str, key: str, body: dict[str, Any], create) -> dict[str, Any]:
    digest = request_hash(body)
    try:
        previous = service.db.idempotent(scope, key, digest)
    except ValueError as error:
        raise ApiProblem(409, "IDEMPOTENCY_CONFLICT", "This idempotency key was already used for a different request.") from error
    if previous is not None:
        return previous
    response = create()
    service.db.remember(scope, key, digest, response)
    return response


def raise_integration_problem(error: Exception) -> None:
    if isinstance(error, IntegrationOperationError):
        raise ApiProblem(422, error.code, error.message) from error
    if isinstance(error, KeyError):
        raise ApiProblem(404, "INTEGRATION_NOT_FOUND", str(error.args[0])) from error
    raise ApiProblem(422, "INVALID_INTEGRATION", str(error)) from error


@app.get("/api/v1/health")
async def health() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/api/v1/auth/local", status_code=204)
async def local_auth(response: Response) -> Response:
    """Issue an HttpOnly session only from the loopback-only local application."""
    token = secrets.token_urlsafe(32)
    authenticated_tokens.add(token)
    response.set_cookie(session_cookie, token, httponly=True, samesite="strict", path="/")
    response.status_code = 204
    return response


@app.get("/api/v1/auth/session")
async def auth_session(_: str = Depends(require_auth)) -> dict[str, bool]:
    return {"authenticated": True}


@app.get("/api/v1/settings/ssh")
async def ssh_settings(_: str = Depends(require_auth)) -> dict[str, Any]:
    try:
        return ssh_remote.profile()
    except (SSHRemoteError, OSError, UnicodeError) as error:
        raise ApiProblem(422, "SSH_CONFIG_INVALID", str(error)) from error


@app.post("/api/v1/settings/ssh/connections", status_code=201)
async def ssh_connection_create(payload: dict[str, Any], _: str = Depends(require_auth)) -> dict[str, Any]:
    return await ssh_connection_save(payload)


@app.get("/api/v1/settings/ssh/config")
async def ssh_config(mounted: bool = False, _: str = Depends(require_auth)) -> dict[str, Any]:
    try:
        return ssh_remote.config_text(mounted)
    except (SSHRemoteError, OSError, UnicodeError) as error:
        raise ApiProblem(422, "SSH_CONFIG_INVALID", str(error)) from error


@app.put("/api/v1/settings/ssh/config")
async def ssh_config_save(payload: dict[str, Any], _: str = Depends(require_auth)) -> dict[str, Any]:
    async with ssh_remote.lock:
        try:
            return ssh_remote.save_config_text(payload.get('text'))
        except (SSHRemoteError, OSError, UnicodeError) as error:
            raise ApiProblem(422, "SSH_CONFIG_INVALID", str(error)) from error


@app.put("/api/v1/settings/ssh/connections/{connection_id}")
async def ssh_connection_update(connection_id: str, payload: dict[str, Any], _: str = Depends(require_auth)) -> dict[str, Any]:
    return await ssh_connection_save(payload, connection_id)


async def ssh_connection_save(payload: dict[str, Any], connection_id: str | None = None) -> dict[str, Any]:
    async with ssh_remote.lock:
        try:
            return ssh_remote.save_connection(payload, connection_id)
        except SSHRemoteError as error:
            raise ApiProblem(422, "SSH_SETTINGS_INVALID", str(error)) from error


@app.delete("/api/v1/settings/ssh/connections/{connection_id}")
async def ssh_connection_delete(connection_id: str, _: str = Depends(require_auth)) -> dict[str, Any]:
    async with ssh_remote.lock:
        try:
            return ssh_remote.delete_connection(connection_id)
        except SSHRemoteError as error:
            raise ApiProblem(422, "SSH_SETTINGS_INVALID", str(error)) from error


@app.post("/api/v1/settings/ssh/{action}")
async def ssh_action(action: str, payload: dict[str, Any], _: str = Depends(require_auth)) -> dict[str, Any]:
    try:
        if not ssh_remote.profile()["available"]:
            raise SSHRemoteError("SSH controller is not available in this backend.")
        if action == "host-key":
            return await ssh_remote.discover(payload)
        if action == "test":
            return await ssh_remote.test(payload)
        if action == "connect":
            return await ssh_remote.connect(payload)
        if action == "disconnect":
            async with ssh_remote.lock:
                return await asyncio.to_thread(ssh_remote.disconnect)
        raise ApiProblem(404, "SSH_ACTION_UNKNOWN", "Unknown SSH action.")
    except (SSHRemoteError, OSError, TimeoutError) as error:
        detail = str(error) if isinstance(error, SSHRemoteError) else "SSH process failed or timed out. Check connectivity and authentication."
        raise ApiProblem(422, "SSH_CONNECTION_FAILED", detail) from error


@app.get("/api/v1/settings/model")
async def model_settings(_: str = Depends(require_auth)) -> dict[str, Any]:
    return service.model_settings_profile()


@app.put("/api/v1/settings/model")
async def select_model(payload: dict[str, Any], _: str = Depends(require_auth)) -> dict[str, Any]:
    return service.select_local_model(payload.get("model", ""))


@app.get("/api/v1/settings/agent")
async def get_agent_settings(_: str = Depends(require_auth)) -> dict[str, str]:
    return service.agent_settings()


@app.put("/api/v1/settings/agent")
async def update_agent_settings(
    payload: AgentSettingsUpdate, _: str = Depends(require_auth)
) -> dict[str, str]:
    try:
        return service.integration_settings.update_agent_settings(**payload.model_dump())
    except ValueError as error:
        raise_integration_problem(error)


@app.post("/api/v1/system/resolve-folder")
async def resolve_browser_folder(
    payload: BrowserFolderSelection, _: str = Depends(require_auth)
) -> dict[str, str]:
    return await asyncio.to_thread(service.resolve_browser_folder, payload.name, payload.token)


@app.post("/api/v1/system/pick-folder")
async def pick_folder(_: str = Depends(require_auth)) -> dict[str, Any]:
    if os.environ.get("AGENT_CONTAINER") == "1":
        raise ApiProblem(503, "BROWSER_FOLDER_PICKER_REQUIRED", "Chrome 또는 Edge에서 localhost 주소로 접속해 폴더를 선택해 주세요. 절대 경로 입력도 사용할 수 있습니다.")
    try:
        selected = await asyncio.to_thread(choose_workspace_folder, settings.allowed_root)
    except Exception as error:
        raise ApiProblem(503, "FOLDER_PICKER_UNAVAILABLE", "Windows 폴더 선택기를 열 수 없습니다. 경로를 직접 입력해 주세요.") from error
    if selected is None:
        return {"cancelled": True}
    resolved = service.checked_workspace_path(selected)
    return {"cancelled": False, "path": str(resolved), "label": resolved.name}


@app.get("/api/v1/system/remote-folders")
async def remote_folders(path: str = Query(default="", max_length=4096), _: str = Depends(require_auth)) -> dict[str, Any]:
    if os.environ.get("AGENT_REMOTE_WORKSPACE") != "1":
        raise ApiProblem(404, "REMOTE_ONLY", "원격 연결 후 폴더를 선택해 주세요.")
    def listing() -> dict[str, Any]:
        root = service.checked_workspace_path(path or str(Path.home()))
        try:
            items = []
            for child in root.iterdir():
                try:
                    if child.is_dir() and child.resolve().is_relative_to(settings.allowed_root):
                        items.append({"name": child.name, "path": str(child)})
                except OSError:
                    continue
            parent = root.parent if root.parent.is_relative_to(settings.allowed_root) else root
            return {"path": str(root), "parent": str(parent), "items": sorted(items, key=lambda item: item["name"].casefold())}
        except OSError as error:
            raise ApiProblem(422, "FOLDER_UNAVAILABLE", "폴더 목록을 읽을 수 없습니다. 경로와 접근 권한을 확인해 주세요.") from error
    return await asyncio.to_thread(listing)


@app.get("/api/v1/workspaces")
async def list_workspaces(_: str = Depends(require_auth)) -> dict[str, list[dict[str, Any]]]:
    rows = service.db.many(
        """SELECT workspaces.*, COALESCE(workspace_preferences.pinned,0) AS pinned FROM workspaces
           LEFT JOIN workspace_preferences ON workspace_preferences.workspace_id=workspaces.id
           WHERE COALESCE(workspace_preferences.hidden,0)=0
           ORDER BY pinned DESC, workspaces.created_at DESC"""
    )
    return {"items": [service.workspace_view(row) for row in rows]}


@app.get("/api/v1/terminal/profiles")
async def terminal_profiles(_: str = Depends(require_auth)) -> dict[str, Any]:
    return {"items": available_terminal_profiles()}


@app.post("/api/v1/workspaces/{workspace_id}/terminal/execute")
async def terminal_execute(
    workspace_id: str,
    payload: TerminalExecuteRequest,
    local_session: str = Depends(require_auth),
) -> dict[str, Any]:
    root = service.workspace_path(workspace_id)
    try:
        reserved = payload.execution_id is not None
        if payload.execution_id:
            reserve_terminal_execution(local_session, workspace_id, payload.execution_id)
        return await asyncio.shield(
            asyncio.to_thread(
                execute_terminal,
                root,
                **payload.model_dump(),
                session_id=local_session,
                workspace_id=workspace_id,
                _reserved=reserved,
            )
        )
    except TerminalProblem as error:
        raise ApiProblem(error.status, error.code, error.message) from error


@app.post("/api/v1/workspaces/{workspace_id}/terminal/executions/{execution_id}/cancel")
async def terminal_cancel(
    workspace_id: str,
    execution_id: str,
    local_session: str = Depends(require_auth),
) -> dict[str, Any]:
    service.workspace_path(workspace_id)
    try:
        await asyncio.to_thread(
            cancel_terminal_execution, local_session, workspace_id, execution_id
        )
    except TerminalProblem as error:
        raise ApiProblem(error.status, error.code, error.message) from error
    return {"cancelled": True, "execution_id": execution_id}


@app.post("/api/v1/workspaces", status_code=201)
async def create_workspace(payload: WorkspaceCreate, key: str = Depends(require_idempotency), _: str = Depends(require_auth)) -> dict[str, Any]:
    # 경로 확인(resolve·is_dir)이 느린 Windows 드라이브 마운트에서 오래 걸릴 수 있어 스레드에서 실행한다
    return await run_in_threadpool(save_idempotent, "workspace", key, payload.model_dump(), lambda: service.create_workspace(payload.path, payload.label))


@app.delete("/api/v1/workspaces/{workspace_id}", status_code=204)
async def hide_workspace(workspace_id: str, _: str = Depends(require_auth)) -> Response:
    service.hide_workspace(workspace_id)
    return Response(status_code=204)


@app.patch("/api/v1/workspaces/{workspace_id}")
async def update_workspace(
    workspace_id: str, payload: WorkspaceUpdate, _: str = Depends(require_auth)
) -> dict[str, Any]:
    if payload.label is None and payload.pinned is None:
        raise ApiProblem(422, "EMPTY_WORKSPACE_UPDATE", "Provide a project name or pin state.")
    return service.update_workspace(workspace_id, **payload.model_dump())


@app.get("/api/v1/workspaces/{workspace_id}/commands")
async def list_commands(workspace_id: str, _: str = Depends(require_auth)) -> dict[str, Any]:
    return {"items": await run_in_threadpool(lambda: list_slash_commands(service.workspace_path(workspace_id)))}


@app.get("/api/v1/workspaces/{workspace_id}/files")
async def files(workspace_id: str, glob: str = "**/*", _: str = Depends(require_auth)) -> dict[str, Any]:
    # 전체 폴더를 훑을 수 있으므로 스레드에서 실행한다 (이벤트 루프를 막지 않도록)
    return {"items": await run_in_threadpool(service.list_files, workspace_id, glob), "next_cursor": None}


@app.get("/api/v1/workspaces/{workspace_id}/search")
async def workspace_search(
    workspace_id: str,
    q: str = Query(min_length=1, max_length=1_000),
    pattern: str = Query(default="**/*", min_length=1, max_length=4_096),
    _: str = Depends(require_auth),
) -> dict[str, Any]:
    return await run_in_threadpool(service.search_text, workspace_id, q, pattern)


@app.get("/api/v1/workspaces/{workspace_id}/entries")
async def entries(
    workspace_id: str,
    path: str | None = Query(default=None, max_length=4_096),
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=0, ge=0, le=20_000),
    _: str = Depends(require_auth),
) -> dict[str, Any]:
    if path is None:
        items = await run_in_threadpool(service.list_entries, workspace_id)
        return {"items": items}
    items, total = await run_in_threadpool(service.list_entry_children, workspace_id, path, limit or None, offset)
    # offset+len(items) 가 total 보다 작으면 뒤에 더 있다 (화면이 '더 보기'를 보여준다)
    return {"items": items, "total": total, "offset": offset, "truncated": offset + len(items) < total}


@app.post("/api/v1/workspaces/{workspace_id}/entries", status_code=201)
async def create_entry(
    workspace_id: str, payload: WorkspaceEntryCreate, _: str = Depends(require_auth)
) -> dict[str, Any]:
    return await run_in_threadpool(service.create_entry, workspace_id, payload.path, payload.kind)


@app.patch("/api/v1/workspaces/{workspace_id}/entries")
async def move_entry(
    workspace_id: str, payload: WorkspaceEntryTransfer, _: str = Depends(require_auth)
) -> dict[str, Any]:
    # 큰 폴더는 하위 항목 검사에 수십 초가 걸릴 수 있어 스레드에서 실행한다
    return await run_in_threadpool(service.move_entry, workspace_id, payload.source, payload.destination)


@app.post("/api/v1/workspaces/{workspace_id}/entries/copy", status_code=201)
async def copy_entry(
    workspace_id: str, payload: WorkspaceEntryTransfer, _: str = Depends(require_auth)
) -> dict[str, Any]:
    return await run_in_threadpool(service.copy_entry, workspace_id, payload.source, payload.destination)


@app.delete("/api/v1/workspaces/{workspace_id}/entries", status_code=204)
async def delete_entry(
    workspace_id: str, path: str = Query(min_length=1, max_length=4_096), _: str = Depends(require_auth)
) -> Response:
    await run_in_threadpool(service.delete_entry, workspace_id, path)
    return Response(status_code=204)


@app.post("/api/v1/workspaces/{workspace_id}/entries/reveal")
async def reveal_entry(
    workspace_id: str, payload: WorkspaceEntryPath, _: str = Depends(require_auth)
) -> dict[str, Any]:
    return await asyncio.to_thread(service.reveal_entry, workspace_id, payload.path)


@app.get("/api/v1/workspaces/{workspace_id}/file")
async def file_content(workspace_id: str, path: str, start_line: int | None = None, end_line: int | None = None, _: str = Depends(require_auth)) -> dict[str, Any]:
    # 큰 파일의 해시 계산 등으로 오래 걸릴 수 있어 스레드에서 실행한다
    return await run_in_threadpool(service.read_file, workspace_id, path, start_line, end_line)


@app.put("/api/v1/workspaces/{workspace_id}/file")
async def save_file(workspace_id: str, path: str, payload: FileWriteRequest, _: str = Depends(require_auth)) -> dict[str, Any]:
    return await run_in_threadpool(service.write_file, workspace_id, path, payload.content, payload.expected_sha256)


@app.get("/api/v1/sessions")
async def list_sessions(_: str = Depends(require_auth)) -> dict[str, Any]:
    return {"items": service.db.many("SELECT * FROM sessions ORDER BY updated_at DESC"), "next_cursor": None}


@app.post("/api/v1/sessions", status_code=201)
async def create_session(payload: SessionCreate, key: str = Depends(require_idempotency), _: str = Depends(require_auth)) -> dict[str, Any]:
    return save_idempotent("session", key, payload.model_dump(), lambda: service.create_session(payload.title, payload.workspace_id))


@app.get("/api/v1/sessions/{session_id}")
async def session_detail(session_id: str, _: str = Depends(require_auth)) -> dict[str, Any]:
    session = service.db.one("SELECT * FROM sessions WHERE id=?", (session_id,))
    if not session:
        raise ApiProblem(404, "SESSION_NOT_FOUND", "Session was not found.")
    runs = [service.run_view(row) for row in service.db.many("SELECT * FROM runs WHERE session_id=? ORDER BY created_at DESC", (session_id,))]
    messages = service.db.many(
        """SELECT messages.id, messages.role, messages.content, messages.status, messages.run_id,
                  CASE WHEN messages.role='assistant' THEN runs.updated_at ELSE runs.created_at END AS created_at,
                  runs.created_at AS started_at
           FROM messages JOIN runs ON runs.id=messages.run_id
           WHERE runs.session_id=? ORDER BY runs.created_at, messages.ordinal""",
        (session_id,),
    )
    for message in messages:
        if message["role"] == "user" and message["run_id"]:
            message["attachments"] = service.run_attachments(message["run_id"])
    return {
        "session": session,
        "runs": runs,
        "messages": messages,
        "snapshots": [service.snapshot(run["id"]) for run in runs],
    }


@app.delete("/api/v1/sessions/{session_id}", status_code=204)
async def delete_session(session_id: str, _: str = Depends(require_auth)) -> Response:
    service.delete_session(session_id)
    return Response(status_code=204)


@app.post("/api/v1/sessions/{session_id}/uploads", status_code=201)
async def create_upload(
    session_id: str,
    file: Annotated[UploadFile, File()],
    _: str = Depends(require_auth),
) -> dict[str, Any]:
    return await asyncio.to_thread(
        service.create_upload,
        session_id,
        file.filename or "",
        file.file,
        file.content_type,
    )


@app.get("/api/v1/sessions/{session_id}/uploads")
async def list_uploads(
    session_id: str, _: str = Depends(require_auth)
) -> dict[str, list[dict[str, Any]]]:
    return {"items": service.list_uploads(session_id)}


@app.delete("/api/v1/sessions/{session_id}/uploads/{upload_id}", status_code=204)
async def delete_upload(
    session_id: str, upload_id: str, _: str = Depends(require_auth)
) -> Response:
    service.delete_upload(session_id, upload_id)
    return Response(status_code=204)


@app.post("/api/v1/sessions/{session_id}/runs", status_code=202)
async def create_run(session_id: str, payload: CreateRunRequest, key: str = Depends(require_idempotency), _: str = Depends(require_auth)) -> dict[str, Any]:
    return save_idempotent(f"run:{session_id}", key, payload.model_dump(), lambda: service.create_run(session_id, payload.model_dump()))


@app.get("/api/v1/runs/{run_id}")
async def get_run(run_id: str, _: str = Depends(require_auth)) -> dict[str, Any]:
    return service.snapshot(run_id)


@app.post("/api/v1/runs/{run_id}/steer", status_code=202)
async def steer_run(
    run_id: str,
    payload: SteerRunRequest,
    key: str = Depends(require_idempotency),
    _: str = Depends(require_auth),
) -> dict[str, Any]:
    body = payload.model_dump()
    return save_idempotent(
        f"steer:{run_id}", key, body, lambda: service.steer_run(run_id, payload.message)
    )


def encode_event(event: dict[str, Any]) -> str:
    return f"id: {event['seq']}\nevent: run.event\ndata: {json.dumps(event, ensure_ascii=False)}\n\n"


@app.get("/api/v1/runs/{run_id}/events")
async def events(run_id: str, after_seq: int = Query(0, ge=0), last_event_id: Annotated[str | None, Header(alias="Last-Event-ID")] = None, _: str = Depends(require_auth)) -> StreamingResponse:
    snapshot = service.snapshot(run_id)
    if last_event_id:
        try:
            after_seq = max(after_seq, int(last_event_id))
        except ValueError as error:
            raise ApiProblem(400, "INVALID_EVENT_CURSOR", "Last-Event-ID must be an integer.") from error
    if after_seq > snapshot["snapshot_seq"]:
        raise ApiProblem(400, "INVALID_EVENT_CURSOR", "Event cursor is ahead of this run.")

    async def stream() -> AsyncIterator[str]:
        queue = service.subscribe(run_id)
        try:
            replayed_through = after_seq
            for event in service.events_after(run_id, after_seq):
                replayed_through = event["seq"]
                yield encode_event(event)
                if event["type"] == "run.finished":
                    return
            if snapshot["run"]["status"] in TERMINAL:
                return
            while True:
                try:
                    event = await asyncio.wait_for(queue.get(), timeout=15)
                    if event["type"] == "server.shutdown":
                        return
                    if event["seq"] <= replayed_through:
                        continue
                    replayed_through = event["seq"]
                    yield encode_event(event)
                    if event["type"] == "run.finished":
                        return
                except TimeoutError:
                    yield ": heartbeat\n\n"
        finally:
            service.unsubscribe(run_id, queue)

    return StreamingResponse(stream(), media_type="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@app.post("/api/v1/runs/{run_id}/cancel", status_code=202)
async def cancel_run(run_id: str, _: CancelRequest, key: str = Depends(require_idempotency), auth: str = Depends(require_auth)) -> dict[str, Any]:
    return save_idempotent(f"cancel:{run_id}", key, {}, lambda: service.cancel(run_id))


@app.post("/api/v1/approvals/{approval_id}/decision")
async def decide_approval(approval_id: str, payload: ApprovalDecision, key: str = Depends(require_idempotency), _: str = Depends(require_auth)) -> dict[str, Any]:
    return save_idempotent(f"approval:{approval_id}", key, payload.model_dump(), lambda: service.decide_approval(approval_id, payload.decision, payload.payload_hash))


@app.post("/api/v1/patches/{patch_id}/undo")
async def undo_patch(patch_id: str, payload: UndoPatchRequest, key: str = Depends(require_idempotency), _: str = Depends(require_auth)) -> dict[str, Any]:
    body = payload.model_dump()
    return save_idempotent(f"undo:{patch_id}", key, body, lambda: service.undo_patch(patch_id, body["expected_files"]))


@app.get("/api/v1/runs/{run_id}/artifacts")
async def list_artifacts(run_id: str, _: str = Depends(require_auth)) -> dict[str, list[Any]]:
    return {"items": service.snapshot(run_id)["artifacts"]}


@app.get("/api/v1/artifacts/{artifact_id}")
async def get_artifact(artifact_id: str, _: str = Depends(require_auth)) -> dict[str, Any]:
    return service.artifact(artifact_id)[0]


@app.get("/api/v1/artifacts/{artifact_id}/content")
async def artifact_content(artifact_id: str, _: str = Depends(require_auth)) -> Response:
    metadata, content = service.artifact(artifact_id)
    if isinstance(content, Path):
        return FileResponse(content, media_type=metadata.get("mime_type"), filename=Path(metadata["name"]).name)
    return Response(content=content, media_type=metadata.get("mime_type"))


@app.get("/", include_in_schema=False)
async def frontend() -> RedirectResponse:
    return RedirectResponse(frontend_url)
