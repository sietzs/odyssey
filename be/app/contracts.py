from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field


RunStatus = Literal[
    "queued", "running", "awaiting_approval", "cancelling", "succeeded", "failed", "cancelled", "interrupted"
]


class WorkspaceCreate(BaseModel):
    path: str = Field(min_length=1)
    label: str = Field(min_length=1, max_length=120)
    trust: Literal[True]


class WorkspaceUpdate(BaseModel):
    label: str | None = Field(default=None, min_length=1, max_length=120)
    pinned: bool | None = None


class BrowserFolderSelection(BaseModel):
    name: str = Field(min_length=1, max_length=255, pattern=r"^[^/\\\x00]+$")
    token: str = Field(pattern=r"^[a-f0-9]{32}$")


class WorkspaceEntryCreate(BaseModel):
    path: str = Field(min_length=1, max_length=4_096)
    kind: Literal["file", "folder"]


class WorkspaceEntryTransfer(BaseModel):
    source: str = Field(min_length=1, max_length=4_096)
    destination: str = Field(min_length=1, max_length=4_096)


class WorkspaceEntryPath(BaseModel):
    path: str = Field(min_length=1, max_length=4_096)


class TerminalExecuteRequest(BaseModel):
    profile: Literal["bash", "pwsh", "powershell", "cmd"]
    command: str = Field(min_length=1, max_length=32_000)
    cwd: str | None = Field(default=None, max_length=4_096)
    timeout_seconds: int = Field(default=30, ge=1, le=300)
    execution_id: str | None = Field(
        default=None,
        min_length=1,
        max_length=128,
        pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]*$",
    )


class SessionCreate(BaseModel):
    title: str = Field(min_length=1, max_length=120)
    workspace_id: str | None = Field(default=None, min_length=1, max_length=64)


class CreateRunRequest(BaseModel):
    workspace_id: str | None = Field(default=None, min_length=1, max_length=64)
    prompt: str = Field(min_length=1, max_length=100_000)
    mode: Literal["plan", "act"]
    model_profile_id: str = Field(default="active-provider", min_length=1, max_length=80)
    reasoning_effort: Literal["low", "medium", "xhigh"] = "xhigh"
    max_output_tokens: int = Field(default=32_768, ge=8_192, le=32_768)
    context_paths: list[str] = Field(default_factory=list, max_length=30)
    attachment_ids: list[str] = Field(default_factory=list, max_length=10)


class SteerRunRequest(BaseModel):
    message: str = Field(min_length=1, max_length=12_000)


class CancelRequest(BaseModel):
    pass


class FileWriteRequest(BaseModel):
    content: str = Field(max_length=2_000_000)
    expected_sha256: str = Field(min_length=64, max_length=64)


class ApprovalDecision(BaseModel):
    decision: Literal["approve", "deny"]
    payload_hash: str


class ExpectedFile(BaseModel):
    path: str
    sha256: str = Field(min_length=64, max_length=64)


class UndoPatchRequest(BaseModel):
    expected_files: list[ExpectedFile] = Field(min_length=1, max_length=30)


class AgentSettingsUpdate(BaseModel):
    permission_mode: Literal["always_ask", "ask_risky", "full_auto"]
    system_prompt: str = Field(max_length=65_536)


class McpServerCreate(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    transport: Literal["streamable_http", "stdio"]
    url: str | None = Field(default=None, max_length=4_096)
    argv: list[str] | None = Field(default=None, max_length=32)
    env_keys: list[str] = Field(default_factory=list, max_length=64)
    enabled: bool = False


class McpServerUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=100)
    transport: Literal["streamable_http", "stdio"] | None = None
    url: str | None = Field(default=None, max_length=4_096)
    argv: list[str] | None = Field(default=None, max_length=32)
    env_keys: list[str] | None = Field(default=None, max_length=64)
    enabled: bool | None = None


class GitPluginCreate(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    git_url: str = Field(min_length=1, max_length=4_096)
    ref: str | None = Field(default=None, max_length=128)
    enabled: bool = False


class GitPluginUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=100)
    git_url: str | None = Field(default=None, min_length=1, max_length=4_096)
    ref: str | None = Field(default=None, max_length=128)
    enabled: bool | None = None


class BrowserActionRequest(BaseModel):
    action: Literal["open_url", "click", "type_text", "read_page", "screenshot"]
    url: str | None = Field(default=None, max_length=4_096)
    selector: str | None = Field(default=None, max_length=1_000)
    text: str | None = Field(default=None, max_length=20_000)


class RunEvent(BaseModel):
    schema_version: Literal[1] = 1
    run_id: str
    seq: int
    timestamp: datetime
    type: str
    payload: dict[str, Any]
