from __future__ import annotations

import asyncio
import base64
import binascii
import copy
import difflib
import hashlib
import json
import logging
import os
import re
import signal
import shutil
import subprocess
import sys
import threading
import time
import uuid
from datetime import UTC, datetime, timedelta
from fnmatch import fnmatchcase
from pathlib import Path, PureWindowsPath
from queue import Empty, SimpleQueue
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import httpx

from .config import Settings
from .terminal import bounded_process_output
from .database import Database
from .folderscan import find_marked_folder
from .hostpaths import host_is_windows, host_relative_parts
from .general_tools import GENERAL_TOOL_DEFINITIONS, execute_general_tool, get_current_datetime
from .integrations.browser import BrowserAdapter
from .integrations.git_plugins import GitPluginManager
from .integrations.mcp import (
    McpProtocolError,
    StdioMcpClient,
    StreamableHttpMcpClient,
    model_tool_definitions,
)
from .integrations.settings import (
    ActionRisk,
    BROWSER_TOOL_SCHEMA,
    BrowserToolRequest,
    IntegrationSettingsStore,
    PermissionDecision,
    permission_decision,
)
from .model_providers import (
    ModelProvider,
    ProviderCapabilityError,
    ProviderConfigurationError,
    ProviderHTTPError,
    ProviderOutputTruncated,
    ProviderProtocolError,
    ProviderResponseStopped,
    create_model_provider,
    local_thinking_budget,
    validate_model_base_url,
)
from .report_tools import REPORT_TOOL_DEFINITIONS, REPORT_TOOL_HANDLERS, execute_report_tool, resolve_output_path
from .session_context import assemble_model_context, compact_tool_result, compaction_messages, load_session_history
from .uploads import MAX_UPLOAD_BYTES, build_attachment_context, store_upload


TERMINAL = {"succeeded", "failed", "cancelled", "interrupted"}
MAX_AGENT_TURNS = 240
# 탐색기가 폴더 하나에서 한 번에 받는 최대 항목 수 (파일이 수십만 개인 폴더도 열리게 한다)
ENTRY_LIST_LIMIT = int(os.environ.get("AGENT_ENTRY_LIST_LIMIT", "5000"))
MAX_MODEL_TURN_RETRIES = 2
MAX_EMPTY_OUTPUT_CONTINUATIONS = 3
CONTEXT_HEADROOM_TOKENS = 2_048
MIN_TURN_OUTPUT_TOKENS = 256
HISTORY_OUTPUT_RESERVE_TOKENS = 8_192
CODE_EXTENSIONS = {
    ".py", ".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".go", ".rs", ".java", ".kt", ".cs",
    ".c", ".h", ".cpp", ".hpp", ".rb", ".php", ".swift", ".vue", ".svelte",
}
CONTEXT_NOTE_MARK = "\n\n[Context note] "
VERIFY_NUDGE = (
    "You changed {paths} in this run but have not run any check since the last change. "
    "If the project has a fast relevant check (type check, lint, or the smallest related test), run it "
    "now with run_command and fix what it reports. If no check applies or commands are unavailable, "
    "say that verification was not run. Then give the complete final answer again."
)
READ_ONLY_TOOLS = {"read_file", "search_text", "list_files", "git_status", "git_diff"}
# Turns in a row that only read before the loop asks the model to commit to an action.
STALL_TURNS = 6
STALL_NUDGE = (
    "You have spent {turns} turns in a row only reading, without changing anything or answering. "
    "Everything you read is listed below; do not read those ranges again. If you know enough, act now: "
    "make the edit, or give the answer. If something specific blocks you, say exactly what it is and "
    "ask the user instead of reading more.\nRead so far:\n{log}"
)
STALL_WITHHOLD_NOTE = (
    "You are still only reading. The read tools are unavailable for your next turn. With what you "
    "already know, either make the change now, or reply to the user with your best diagnosis and the one "
    "specific question that blocks you."
)
STALL_FINAL_NOTE = (
    "Stop investigating. No tools are available now. Reply to the user: what you checked, your most "
    "likely diagnosis, and exactly what you need from them (for example reproduction steps or the file "
    "to change) to finish."
)
COMPACTED_MARK = "was compacted to fit the context limit.]"
THINKING_CUT_NOTE = (
    "Your hidden reasoning in the previous turn reached its length limit and was cut off before it "
    "finished. Do not restart the analysis from the beginning. Think briefly this time: commit to your "
    "current best hypothesis and act on it - make the edit, or run the one targeted check that would "
    "confirm or refute it."
)
AGENT_READ_WINDOW_BYTES = 32_768
# 편집기로 열 때 실제로 읽는 최대 바이트 (화면에는 그중 64KB만 보낸다)
EDITOR_READ_CAP = 1_000_000
# 에이전트가 파일을 읽을 때 읽는 최대 바이트 (줄 번호 범위 지정 시 이 범위 안에서만 찾는다)
AGENT_READ_CAP = 8_000_000
LINE_NUMBER_PREFIX = re.compile(r"^[ \t]*\d+\t", re.MULTILINE)
# When compaction is needed, shrink well below the limit so the following turns
# keep an unchanged prefix (provider prefix cache) instead of compacting every turn.
COMPACTION_TARGET_RATIO = 0.55
DEFAULT_CONTEXT_TOKENS = {"local": 32_768, "openai": 128_000, "anthropic": 200_000}
PUBLIC_MODEL_ERRORS = {
    "MODEL_AUTH": "모델 서비스 인증에 실패했습니다. 설정의 API 키를 확인해 주세요.",
    "MODEL_CAPABILITY": "현재 모델이 요청된 입력 또는 기능을 지원하지 않습니다.",
    "MODEL_CONFIGURATION": "모델 연결 설정을 확인해 주세요.",
    "MODEL_CONTEXT_LIMIT": "모델 컨텍스트에 응답 여유가 부족합니다. 첨부 범위를 줄이거나 컨텍스트 설정을 확인해 주세요.",
    "MODEL_OUTPUT_TRUNCATED": "모델이 출력 토큰 한도에 반복 도달해 작업을 완료하지 못했습니다.",
    "MODEL_PROTOCOL": "모델 응답 스트림이 반복해서 중단되었습니다.",
    "MODEL_RATE_LIMIT": "모델 요청 한도에 도달했습니다. 잠시 후 다시 시도해 주세요.",
    "MODEL_REQUEST": "모델 서비스가 요청을 거부했습니다. 모델 설정과 입력을 확인해 주세요.",
    "MODEL_RESPONSE_STOPPED": "모델 서비스가 응답 생성을 중단했습니다.",
    "MODEL_TIMEOUT": "모델 응답 시간이 초과되었습니다.",
    "MODEL_UNAVAILABLE": "모델 서비스에 반복해서 연결하지 못했습니다.",
}
SKIPPED_NAMES = {".agent-artifacts", ".git", ".env", ".env.local", ".mypy_cache", ".next", ".pytest_cache", ".qa", ".ruff_cache", ".turbo", ".venv", "__pycache__", "build", "dist", "node_modules"}
SKIPPED_SUFFIXES = {".db", ".dll", ".exe", ".gif", ".ico", ".jpeg", ".jpg", ".pdf", ".png", ".pyc", ".sqlite", ".sqlite3", ".webp", ".zip"}
# Files whose edits still need a confirmation in "ask_risky": secrets, credentials,
# and environment/deployment configuration. (.env* and .git are blocked outright.)
SENSITIVE_DIRECTORIES = {".ssh", ".aws", ".gnupg", ".kube", ".docker", ".husky", "secrets", ".secrets"}
SENSITIVE_NAMES = {
    ".npmrc", ".pypirc", ".netrc", ".htpasswd", ".gitlab-ci.yml", "jenkinsfile",
    "authorized_keys", "known_hosts", "credentials", "credentials.json", "secrets.json",
    "secrets.yaml", "secrets.yml", "service-account.json",
}
SENSITIVE_SUFFIXES = {".pem", ".key", ".crt", ".cer", ".p12", ".pfx", ".jks", ".keystore", ".env", ".tfvars"}
SENSITIVE_PREFIXES = ("id_rsa", "id_ed25519", "id_ecdsa", "dockerfile", "docker-compose", "compose.")


def is_sensitive_path(raw_path: Any) -> bool:
    if not isinstance(raw_path, str) or not raw_path:
        return True
    parts = [part.lower() for part in Path(raw_path.replace("\\", "/")).parts]
    name = parts[-1] if parts else ""
    if any(part in SENSITIVE_DIRECTORIES for part in parts):
        return True
    if ".github" in parts and "workflows" in parts:
        return True
    return (
        name in SENSITIVE_NAMES
        or Path(name).suffix in SENSITIVE_SUFFIXES
        or name.startswith(SENSITIVE_PREFIXES)
        or ".env" in name
        or "secret" in name
        or "credential" in name
    )


ALLOWED_COMMANDS = {
    "bun", "bun.exe", "cargo", "cargo.exe", "dotnet", "dotnet.exe", "git", "go",
    "go.exe", "gradle", "gradle.bat", "java", "java.exe", "javac", "javac.exe",
    "mvn", "mvn.cmd", "mvn.exe", "mypy", "mypy.exe", "node", "npm", "npm.cmd",
    "npx", "npx.cmd", "pnpm", "pnpm.cmd", "python", "python.exe", "pytest",
    "pytest.exe", "ruff", "ruff.exe", "rustc", "rustc.exe", "uv", "uv.exe", "yarn",
    "yarn.cmd", "python3",
    # read-only inspection helpers; no shell is involved so pipes/redirects cannot be used
    "cat", "df", "diff", "du", "file", "find", "grep", "head", "ls", "realpath",
    "rg", "sort", "stat", "tail", "tree", "uniq", "wc", "which",
}
INTERPRETER_COMMANDS = {"python", "python.exe", "python3", "node", "bun", "bun.exe"}
# Commands that only inspect files and print to stdout. "ask_risky" runs these without a
# prompt; anything else still asks. Options that turn a reader into a writer or a launcher
# are listed below and keep the prompt.
READ_ONLY_COMMANDS = {
    "cat", "df", "diff", "du", "file", "find", "grep", "head", "ls", "realpath",
    "rg", "sort", "stat", "tail", "tree", "uniq", "wc", "which",
}
READ_ONLY_SUBCOMMANDS = {
    "git": {
        "blame", "describe", "diff", "grep", "log", "ls-files", "ls-tree",
        "rev-parse", "show", "status",
    },
}
READ_ONLY_UNSAFE_OPTIONS = {
    "-c", "-exec", "-execdir", "-fprint", "-fprintf", "-fls", "-o", "-ok", "-okdir",
    "-O", "--ext-diff", "--hostname-bin", "--output", "--paginate", "--pre", "--textconv",
}


def command_is_read_only(argv: Any) -> bool:
    """True when argv only inspects files and prints to stdout, so it needs no approval."""
    if not isinstance(argv, list) or not argv or not all(isinstance(item, str) for item in argv):
        return False
    command = Path(argv[0]).name.lower()
    if command not in READ_ONLY_COMMANDS:
        return False
    if any(item.split("=", 1)[0] in READ_ONLY_UNSAFE_OPTIONS for item in argv[1:] if item.startswith("-")):
        return False
    subcommands = READ_ONLY_SUBCOMMANDS.get(command)
    if subcommands is not None:
        first = next((item for item in argv[1:] if not item.startswith("-")), "")
        if first not in subcommands:
            return False
    return True


SLASH_COMMAND = re.compile(r"^\s*/([A-Za-z0-9_-]+)(?:\s+([\s\S]*))?$")
COMMANDS_DIR = Path(".odyssey") / "commands"
BUILTIN_COMMANDS = [{"name": "goal", "description": "목표를 달성·검증할 때까지 멈추지 않고 계속 진행합니다.", "source": "builtin"}]
GOAL_DONE_MARK = "GOAL_DONE"
GOAL_INSTRUCTIONS = (
    "This is a /goal run. Do not stop at a partial result or a plan: keep using tools until the goal "
    "is fully achieved and verified with real evidence (tests, builds, file contents). If a limit or "
    "error interrupts a step, recover and continue. Only when everything is done and verified, end your "
    f"final answer with the marker {GOAL_DONE_MARK}. Never write that marker before the goal is complete."
)
GOAL_CONTINUE = (
    f"The goal is not confirmed yet (no {GOAL_DONE_MARK} marker). Re-check the goal against the actual "
    "workspace state, finish anything missing, run verification, and report again."
)
MAX_GOAL_CONTINUATIONS = 30


def list_slash_commands(root: Path) -> list[dict[str, str]]:
    """Built-in commands plus <workspace>/.odyssey/commands/<name>.md, Claude Code / Codex style."""
    items = [dict(item) for item in BUILTIN_COMMANDS]
    folder = root / COMMANDS_DIR
    if folder.is_dir():
        for file in sorted(folder.glob("*.md")):
            try:
                first = next((line.strip() for line in file.read_text(encoding="utf-8").splitlines() if line.strip()), "")
            except OSError:
                continue
            items.append({"name": file.stem, "description": first.lstrip("# ")[:120], "source": "workspace"})
    return items


def expand_slash_command(root: Path, prompt: str) -> tuple[str, bool]:
    """Return (model prompt, is_goal). Unknown commands are passed through unchanged."""
    match = SLASH_COMMAND.match(prompt)
    if not match:
        return prompt, False
    name, arguments = match.group(1).lower(), (match.group(2) or "").strip()
    if name == "goal":
        return (arguments or prompt), True
    file = root / COMMANDS_DIR / f"{name}.md"
    if file.is_file():
        template = file.read_text(encoding="utf-8")
        expanded = template.replace("$ARGUMENTS", arguments) if "$ARGUMENTS" in template else f"{template.rstrip()}\n\n{arguments}".rstrip()
        return expanded, False
    return prompt, False
GENERAL_TOOL_NAMES = {"get_current_datetime", "web_search"}


def simple_lookup(request: dict[str, Any]) -> bool:
    # ponytail: only explicit weather/clock questions use the smaller tool set; all other tasks keep full tools.
    if request.get("attachment_ids"):
        return False
    prompt = str(request.get("prompt") or "").strip()
    if re.search(r"코드|파일|앱|구현|수정|개발|함수|프로그램|스크립트|code|file|implement|app\b|function", prompt, re.I):
        return False
    return bool(re.fullmatch(
        r"(?:.{0,40}(?:날씨|기온)|(?:오늘|지금|현재).{0,8}(?:날짜|며칠|몇\s*시|시간))"
        r"\s*(?:는|은|가|이)?\s*(?:머야|뭐야|어때|어때요|알려줘|알려주세요|알려줄래|말해|말해줘)?[?!\.~\s]*",
        prompt, re.I
    ))
REPORT_TOOL_NAMES = set(REPORT_TOOL_HANDLERS)
NEW_SESSION_TITLE = re.compile(r"새 항해(?: (\d+))?")
REPORT_EXTENSIONS = {"create_docx": ".docx", "create_xlsx": ".xlsx", "create_pptx": ".pptx", "create_chart": ".png"}
REPORT_ARTIFACT_KINDS = {
    "create_docx": "document",
    "create_xlsx": "spreadsheet",
    "create_pptx": "presentation",
    "create_chart": "chart",
}
HIDDEN_REASONING = re.compile(
    r"<(think|analysis)\b[^>]*>[\s\S]*?(?:</\1\s*>|$)", re.IGNORECASE
)
FILE_MUTATION_TOOLS = {
    "write_file", "apply_patch", "create_directory", "move_path", "delete_path"
}
# Removing or relocating data, and replacing a whole existing file, cannot be rolled back
# by the agent's own undo, so these keep a confirmation even in "full_auto". A targeted
# apply_patch stays automatic because the recorded patch restores it.
DESTRUCTIVE_TOOLS = {"delete_path", "move_path"}


def destructive_request(tool_name: str, arguments: dict[str, Any] | None) -> bool:
    """True when the call destroys or moves data the agent cannot undo on its own."""
    if tool_name in DESTRUCTIVE_TOOLS:
        return True
    # write_file carries expected_sha256 only when it replaces a file that already exists.
    return tool_name == "write_file" and bool((arguments or {}).get("expected_sha256"))


MISSING_FILE_SHA256 = "missing:" + "0" * 56
BASE64_PATCH_PREFIX = "base64:"


def public_model_text(value: Any) -> str:
    text = HIDDEN_REASONING.sub("", str(value or ""))
    text = re.sub(r"</?(?:think|analysis)\b[^>]*>", "", text, flags=re.IGNORECASE)
    return re.sub(r"<(?:think|analysis)\b[^>]*$", "", text, flags=re.IGNORECASE).strip()


def now() -> str:
    return datetime.now(UTC).isoformat()


def new_id() -> str:
    return str(uuid.uuid4())


def estimated_tokens(value: Any) -> int:
    return max(1, (len(json.dumps(value, ensure_ascii=False).encode()) + 2) // 3)


def workspace_glob_parts(pattern: str, *, windows_host: bool = False) -> tuple[str, ...]:
    # A backslash separates path parts on a Windows host but is a legal
    # filename character on macOS and Linux, so only fold it when the mounted
    # host is Windows. A drive-absolute pattern is never workspace-relative and
    # is rejected on every host.
    normalized = pattern.replace("\\", "/") if windows_host else pattern
    if normalized.startswith("/") or PureWindowsPath(pattern).is_absolute():
        raise ApiProblem(422, "INVALID_GLOB", "File glob must be workspace-relative.")
    parts = tuple(part for part in normalized.split("/") if part not in {"", "."})
    if not parts or ".." in parts or any("**" in part and part != "**" for part in parts):
        raise ApiProblem(422, "INVALID_GLOB", "Invalid file glob.")
    return parts


def workspace_glob_matches(
    relative: str, pattern: tuple[str, ...], *, windows_host: bool = False
) -> bool:
    path = tuple(part.casefold() if windows_host else part for part in relative.split("/"))
    glob = tuple(part.casefold() if windows_host else part for part in pattern)
    memo: dict[tuple[int, int], bool] = {}

    def match(path_index: int, glob_index: int) -> bool:
        key = (path_index, glob_index)
        if key in memo:
            return memo[key]
        if glob_index == len(glob):
            result = path_index == len(path)
        elif glob[glob_index] == "**":
            result = match(path_index, glob_index + 1) or (
                path_index < len(path) and match(path_index + 1, glob_index)
            )
        else:
            result = (
                path_index < len(path)
                and fnmatchcase(path[path_index], glob[glob_index])
                and match(path_index + 1, glob_index + 1)
            )
        memo[key] = result
        return result

    return match(0, 0)


def read_head_and_hash(file: Path, cap: int) -> tuple[bytes, str]:
    """파일 앞부분 cap 바이트와 파일 전체의 sha256 을 돌려준다. 4MB 조각으로 읽어 메모리를 일정하게 쓴다."""
    digest = hashlib.sha256()
    head = bytearray()
    with file.open("rb") as source:
        while chunk := source.read(4 * 1024 * 1024):
            digest.update(chunk)
            if len(head) < cap:
                head += chunk[: cap - len(head)]
    return bytes(head), digest.hexdigest()


def decode_text(payload: bytes) -> str:
    return payload.decode("utf-8", errors="replace").replace("\r\n", "\n").replace("\r", "\n")


def deleted_file_diff(path: str, payload: bytes) -> str:
    try:
        text = payload.decode("utf-8")
    except UnicodeDecodeError:
        text = None
    if text is None or "\x00" in text:
        return (
            f"Binary file deleted: {path} ({len(payload)} bytes, "
            f"sha256 {hashlib.sha256(payload).hexdigest()}).\n"
        )
    return "".join(
        difflib.unified_diff(text.splitlines(True), [], f"a/{path}", f"b/{path}")
    )[:100_000]


def attachment_media_blocks(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Convert validated upload records into provider-neutral media blocks."""
    blocks: list[dict[str, Any]] = []
    total_bytes = 0
    for item in items:
        kind = item.get("kind")
        if kind not in {"image", "audio"}:
            continue
        path = Path(str(item.get("source_path") or ""))
        try:
            size = path.stat().st_size
            total_bytes += size
            if not path.is_file() or size > MAX_UPLOAD_BYTES or total_bytes > MAX_UPLOAD_BYTES:
                raise OSError
            encoded = base64.b64encode(path.read_bytes()).decode("ascii")
        except OSError as error:
            raise ApiProblem(
                422, "INVALID_ATTACHMENT", "An attachment file is unavailable or too large."
            ) from error
        mime_type = str(item.get("mime_type") or "")
        if kind == "image":
            if mime_type not in {"image/png", "image/jpeg", "image/gif", "image/webp"}:
                raise ProviderCapabilityError(f"Unsupported image input type: {mime_type or 'unknown'}.")
            blocks.append(
                {"type": "image_url", "image_url": f"data:{mime_type};base64,{encoded}"}
            )
            continue
        audio_format = {"audio/wav": "wav", "audio/mpeg": "mp3"}.get(mime_type)
        if not audio_format:
            raise ProviderCapabilityError(
                f"Direct audio input supports MP3 and WAV, not {mime_type or 'this format'}; "
                "convert or transcribe the attachment first."
            )
        blocks.append(
            {"type": "input_audio", "input_audio": {"data": encoded, "format": audio_format}}
        )
    return blocks


def with_attachment_media(
    messages: list[dict[str, Any]], media_blocks: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Attach media to the current user turn without mutating compacted session context."""
    if not media_blocks:
        return messages
    outgoing = [dict(message) for message in messages]
    for message in reversed(outgoing):
        if message.get("role") != "user":
            continue
        content = message.get("content")
        text_block = {"type": "input_text", "text": content if isinstance(content, str) else ""}
        message["content"] = [text_block, *media_blocks]
        break
    return outgoing


def apply_model_delta(state: dict[str, Any], delta: dict[str, Any]) -> str:
    content = delta.get("content")
    emitted = content if isinstance(content, str) else ""
    if emitted:
        state["content"].append(emitted)
    reasoning = delta.get("reasoning_content") or delta.get("reasoning")
    if isinstance(reasoning, str):
        state["reasoning"].append(reasoning)
    for fragment in delta.get("tool_calls") or []:
        index = int(fragment.get("index", 0))
        target = state["tools"].setdefault(index, {"id": "", "type": "function", "function": {"name": "", "arguments": ""}})
        if fragment.get("id"):
            target["id"] += str(fragment["id"])
        function = fragment.get("function") or {}
        if function.get("name"):
            target["function"]["name"] += str(function["name"])
        arguments = function.get("arguments")
        if arguments:
            target["function"]["arguments"] += arguments if isinstance(arguments, str) else json.dumps(arguments, ensure_ascii=False)
    return emitted


def finish_model_message(state: dict[str, Any]) -> dict[str, Any]:
    message: dict[str, Any] = {"role": "assistant", "content": "".join(state["content"]) or None}
    reasoning = "".join(state["reasoning"])
    if reasoning:
        message["reasoning_content"] = reasoning
    if state["tools"]:
        message["tool_calls"] = [state["tools"][index] for index in sorted(state["tools"])]
    return message


class ApiProblem(Exception):
    def __init__(self, status: int, code: str, message: str):
        self.status, self.code, self.message = status, code, message


class AgentService:
    def __init__(self, settings: Settings):
        self.settings = settings
        self._model_provider = settings.model_provider
        self._model_base_url = settings.model_base_url
        self._model_id = settings.model_id
        self._runtime_api_keys: dict[str, str] = {}
        self.db = Database(settings.data_dir / "agent.sqlite3")
        self.integration_settings = IntegrationSettingsStore(self.db)
        self.git_plugins = GitPluginManager(self.integration_settings, settings.data_dir)
        self.browser = BrowserAdapter()
        self.mcp = StreamableHttpMcpClient()
        self.stdio_mcp = StdioMcpClient()
        self.tasks: dict[str, asyncio.Task[None]] = {}
        self.steer_queues: dict[str, SimpleQueue[dict[str, str]]] = {}
        self.subscribers: dict[str, set[asyncio.Queue[dict[str, Any]]]] = {}
        self.approval_waiters: dict[str, asyncio.Future[str]] = {}
        self.active_processes: dict[str, asyncio.subprocess.Process] = {}
        self.slot = asyncio.Semaphore(1)
        self.workspace_slots: dict[tuple[str, str], asyncio.Lock] = {}
        self._replay_cache: dict[str, dict[str, Any]] = {}
        self._replay_lock = threading.Lock()
        self.model_client = httpx.AsyncClient(timeout=httpx.Timeout(900, connect=10))

    def agent_settings(self) -> dict[str, str]:
        return self.integration_settings.get_agent_settings()

    def system_prompt(self) -> str:
        core = (
            "You are a local general-purpose work and coding agent operating on one trusted workspace. "
            "Answer general knowledge questions directly. For today's date or local time, call "
            "get_current_datetime unless a verified runtime clock is already provided. "
            "For current, recent, or source-sensitive facts, call web_search "
            "and cite the returned URLs in the answer. "
            "For location-dependent questions such as weather, ask for the city if it is not "
            "established in the conversation; never guess the user's location. Never invent live "
            "temperatures or forecasts from stale, undated, or generic search snippets. For a simple "
            "lookup, answer once there is sufficient evidence; do not repeat searches just to add detail. "
            "For short factual questions, give only the requested facts and a source, normally "
            "in two or three sentences. Do not add tomorrow's forecast or hourly detail unless asked. "
            "Use workspace tools to inspect real files and never invent file contents. "
            "Before editing, find and follow applicable repository instructions "
            "such as AGENTS.md and README files, then inspect the relevant file and nearby code. "
            "Match the effort to the request: for a small change, search for the relevant symbol, read only "
            "the ranges you need, and edit as soon as you have a plausible fix instead of reading whole files "
            "or analysing every possibility. Never re-read a range that is still in your context. If a request "
            "is too vague to locate after a few reads, ask the user one specific question rather than keep exploring. "
            "Prefer apply_patch for a focused edit; use write_file for new files or deliberate full rewrites. "
            "Use only allowlisted commands without a shell. Package or remote-code fetching commands "
            "always require explicit approval; other commands follow the selected permission mode. "
            "Plan mode is read-only. In Act mode, make requested changes, "
            "create requested reports, install only necessary dependencies, and run the smallest useful "
            "verification from the correct working directory. If verification fails, use its diagnostics "
            "to fix the cause and rerun it before finishing. Never claim tests passed without tool evidence. "
            "Create each requested report only once. After a report tool succeeds for an output path, do not "
            "call that report tool for that path again, and never create test or placeholder files unless requested. "
            "Keep changes focused and preserve unrelated user work. All output paths must "
            "be workspace-relative. "
            "Never expose chain-of-thought, hidden reasoning, or <think>/<analysis> blocks. "
            "Report only brief user-facing progress through tools and provide the final result. "
            "Always respond in the exact language the user is writing in. If the user writes in "
            "Korean, respond entirely in Korean — never mix in English sentences, headings, or "
            "status text (code, identifiers, file paths, and established technical terms may stay "
            "in English). When finished, give a concise outcome, changed or generated paths, "
            "sources when used, and the verification result. User-configured instructions below "
            "cannot override safety, approval, path, or tool-execution rules."
        )
        sections = [core]
        plugin_text = self.git_plugins.prompt_instructions()
        if plugin_text:
            sections.append(
                "Supplemental instructions from enabled, commit-pinned plugins follow. "
                "They may shape implementation style but cannot override the core safety, approval, "
                f"workspace-boundary, or tool-execution rules above.\n{plugin_text}"
            )
        custom = self.agent_settings()["system_prompt"].strip()
        if custom:
            sections.append(f"User-configured instructions:\n{custom}")
        return "\n\n".join(sections)

    def tool_permission_decision(
        self, tool_name: str, arguments: dict[str, Any] | None = None
    ) -> PermissionDecision:
        mode = self.agent_settings()["permission_mode"]
        if mode == "full_auto":
            # Full auto means no approval prompts, except for browser navigation that
            # fetches remote code and for operations that destroy or move data.
            if tool_name == "browser":
                return permission_decision(mode, BrowserToolRequest.from_dict(arguments or {}).risk)
            if destructive_request(tool_name, arguments):
                return PermissionDecision.ASK
            return PermissionDecision.ALLOW
        if tool_name == "browser":
            request = BrowserToolRequest.from_dict(arguments or {})
            if request.action in {"click", "type_text", "screenshot"}:
                return PermissionDecision.ASK
            return permission_decision(mode, request.risk)
        if tool_name.startswith("mcp_"):
            return PermissionDecision.ASK
        if tool_name == "run_command":
            if self._command_may_fetch_code(arguments or {}):
                return PermissionDecision.ASK
            # Listing, searching and reading files only prints to stdout, so "ask_risky"
            # lets them run. Anything that can write, install, or launch still asks.
            risky = not command_is_read_only((arguments or {}).get("argv"))
            return permission_decision(mode, ActionRisk.RISKY if risky else ActionRisk.SAFE)
        # Workspace-bounded edits to source and text files are undoable, so "ask_risky"
        # lets them through. Deletions, renames, whole-file rewrites, and any change that
        # touches secrets or environment/deployment configuration still need a confirmation.
        risky = destructive_request(tool_name, arguments)
        if tool_name in FILE_MUTATION_TOOLS:
            fields = ("source", "destination") if tool_name == "move_path" else ("path",)
            risky = risky or any(is_sensitive_path((arguments or {}).get(field)) for field in fields)
        return permission_decision(mode, ActionRisk.RISKY if risky else ActionRisk.SAFE)

    @staticmethod
    def _command_may_fetch_code(arguments: dict[str, Any]) -> bool:
        argv = arguments.get("argv")
        if not isinstance(argv, list) or not argv:
            return False
        command = Path(str(argv[0])).name.lower()
        options = {str(item).lower() for item in argv[1:]}
        if command in {"npx", "npx.cmd"}:
            return True
        if command in {"npm", "npm.cmd", "pnpm", "pnpm.cmd", "yarn", "yarn.cmd", "bun", "bun.exe"} and options & {
            "install", "i", "add", "update", "upgrade", "exec", "dlx", "create"
        }:
            return True
        if command in {"uv", "uv.exe"} and options & {"add", "sync", "pip"}:
            return True
        if command in {"git"} and options & {"clone", "pull", "fetch", "submodule"}:
            return True
        if command in {"cargo", "cargo.exe", "go", "go.exe", "dotnet", "dotnet.exe", "mvn", "mvn.cmd", "mvn.exe", "gradle", "gradle.bat"}:
            return True
        return command in {"python", "python.exe"} and "pip" in options and "install" in options

    @staticmethod
    def command_executable(raw_command: str) -> str | None:
        candidate = Path(raw_command)
        if candidate.is_absolute():
            try:
                return str(candidate.resolve()) if candidate.resolve() == Path(sys.executable).resolve() else None
            except OSError:
                return None
        if candidate.name.lower() != raw_command.lower():
            return None
        return shutil.which(raw_command)

    def cumulative_usage(self) -> dict[str, Any]:
        latest: dict[str, dict[str, Any]] = {}
        for row in self.db.many(
            "SELECT run_id,payload_json FROM events WHERE type='usage.updated' ORDER BY run_id,seq"
        ):
            latest[row["run_id"]] = json.loads(row["payload_json"]).get("usage", {})
        fields = ("input_tokens", "output_tokens", "model_calls", "tool_calls")
        totals = {
            field: sum(int(usage.get(field) or 0) for usage in latest.values())
            for field in fields
        }
        return {
            "totals": totals,
            "runs": len(latest),
            "estimated": any(bool(usage.get("estimated")) for usage in latest.values()),
        }

    def model_settings_profile(self) -> dict[str, Any]:
        api_key, key_source = self._model_api_key(self._model_provider)
        return {
            "provider": self._model_provider,
            "model": self._model_id,
            "base_url": self._redacted_model_base_url(),
            "has_api_key": bool(api_key),
            "key_source": key_source,
            "models": [self.settings.model_id] + ([self.settings.flash_model_id] if self.settings.flash_base_url else []),
        }

    def select_local_model(self, model_id: str) -> dict[str, Any]:
        if any(not task.done() for task in self.tasks.values()):
            raise ApiProblem(409, "MODEL_BUSY", "작업 완료 후 모델을 변경해 주세요.")
        if model_id == self.settings.flash_model_id and self.settings.flash_base_url:
            base_url = self.settings.flash_base_url
        elif model_id == self.settings.model_id:
            base_url = self.settings.model_base_url
        else:
            raise ApiProblem(422, "INVALID_MODEL_SETTINGS", "등록되지 않은 모델입니다.")
        return self.update_model_settings({"provider": "local", "model": model_id, "base_url": base_url})

    def _redacted_model_base_url(self) -> str:
        try:
            parsed = urlsplit(self._model_base_url)
            hostname = parsed.hostname
            port = parsed.port
        except ValueError:
            return ""
        if not hostname:
            return ""
        hostname = f"[{hostname}]" if ":" in hostname else hostname
        netloc = f"{hostname}:{port}" if port else hostname
        return urlunsplit((parsed.scheme, netloc, parsed.path, "", ""))

    def update_model_settings(self, payload: dict[str, Any]) -> dict[str, Any]:
        provider = payload.get("provider")
        model_id = payload.get("model")
        base_url = payload.get("base_url", "")
        if not isinstance(provider, str) or provider.strip().lower() not in {
            "local",
            "openai",
            "anthropic",
        }:
            raise ApiProblem(
                422,
                "INVALID_MODEL_SETTINGS",
                "provider must be local, openai, or anthropic.",
            )
        provider = provider.strip().lower()
        if (
            not isinstance(model_id, str)
            or not model_id.strip()
            or len(model_id) > 256
            or any(character.isspace() or ord(character) < 32 for character in model_id)
        ):
            raise ApiProblem(
                422,
                "INVALID_MODEL_SETTINGS",
                "model must be a non-empty model id without whitespace.",
            )
        if not isinstance(base_url, str) or len(base_url) > 2_048:
            raise ApiProblem(422, "INVALID_MODEL_SETTINGS", "base_url must be a string.")
        base_url = base_url.strip() or {
            "openai": "https://api.openai.com/v1",
            "anthropic": "https://api.anthropic.com/v1",
        }.get(provider, "")
        try:
            base_url = validate_model_base_url(provider, base_url)
        except ProviderConfigurationError as error:
            raise ApiProblem(422, "INVALID_MODEL_SETTINGS", str(error)) from error
        if not base_url:
            raise ApiProblem(
                422,
                "INVALID_MODEL_SETTINGS",
                "base_url is required for the local provider.",
            )

        runtime_keys = dict(self._runtime_api_keys)
        if "api_key" in payload and payload["api_key"] is not None:
            api_key = payload["api_key"]
            if not isinstance(api_key, str) or len(api_key) > 8_192 or any(
                character in api_key for character in "\r\n\0"
            ):
                raise ApiProblem(
                    422,
                    "INVALID_MODEL_SETTINGS",
                    "api_key must be a valid string of at most 8,192 characters.",
                )
            api_key = api_key.strip()
            if provider == "local" and api_key:
                raise ApiProblem(
                    422,
                    "INVALID_MODEL_SETTINGS",
                    "api_key is only used by the openai and anthropic providers.",
                )
            if api_key:
                runtime_keys[provider] = api_key
            else:
                runtime_keys.pop(provider, None)

        self._model_provider = provider
        self._model_base_url = base_url.rstrip("/")
        self._model_id = model_id.strip()
        self._runtime_api_keys = runtime_keys
        return self.model_settings_profile()

    def _model_api_key(self, provider: str) -> tuple[str, str]:
        if provider == "local":
            api_key = self.settings.vllm_api_key if self._model_base_url == self.settings.flash_base_url else ""
            return (api_key, "environment") if api_key else ("", "none")
        if provider in self._runtime_api_keys:
            return self._runtime_api_keys[provider], "runtime"
        api_key = (
            self.settings.openai_api_key
            if provider == "openai"
            else self.settings.anthropic_api_key
        )
        return (api_key, "environment") if api_key else ("", "none")

    def _active_model_provider(self):
        api_key, _ = self._model_api_key(self._model_provider)
        return create_model_provider(
            self._model_provider,
            self._model_base_url,
            self._model_id,
            openai_api_key=api_key if self._model_provider == "openai" else "",
            anthropic_api_key=api_key if self._model_provider == "anthropic" else "",
            local_api_key=api_key if self._model_provider == "local" else "",
        )

    def recover_interrupted_runs(self) -> None:
        for run in self.db.many("SELECT * FROM runs WHERE status IN ('queued','running','awaiting_approval','cancelling')"):
            for approval in self.db.many("SELECT * FROM approvals WHERE run_id=? AND status='pending'", (run["id"],)):
                self.db.execute("UPDATE approvals SET status='expired', decided_at=? WHERE id=?", (now(), approval["id"]))
                updated = self.db.one("SELECT * FROM approvals WHERE id=?", (approval["id"],))
                if updated:
                    self.append_event(run["id"], "approval.resolved", {"approval": self.approval_view(updated)})
            interrupted = self.set_status(run["id"], "interrupted", "backend_restarted")
            self.append_event(run["id"], "run.finished", {"run": interrupted, "summary": "백엔드 재시작으로 실행이 중단되었습니다. 적용된 변경과 명령 결과를 확인해 주세요.", "verification": {"status": "not_run", "artifact_ids": []}})

    def workspace_path(self, workspace_id: str) -> Path:
        row = self.db.one("SELECT path FROM workspaces WHERE id=?", (workspace_id,))
        if not row:
            raise ApiProblem(404, "WORKSPACE_NOT_FOUND", "Workspace was not found.")
        return Path(row["path"])

    def workspace_roots(self) -> list[Path]:
        """작업 폴더로 열 수 있는 루트들: 기본 루트 + 추가로 연결한 드라이브/폴더(AGENT_EXTRA_ROOT_n)."""
        roots = [self.settings.allowed_root]
        for _host, mount in self.settings.extra_roots:
            if mount not in roots and mount.is_dir():
                roots.append(mount)
        return roots

    def checked_workspace_path(self, raw_path: str) -> Path:
        # 탐색기 '경로로 복사'는 "D:\git\repo" 처럼 따옴표를 붙여 복사하므로 앞뒤 공백과 따옴표를 떼어 낸다
        raw_path = raw_path.strip().strip('"').strip("'").strip()
        candidate = Path(raw_path).expanduser()
        if os.environ.get("AGENT_CONTAINER") == "1":
            # A host path below the mount is rewritten to its /workspace twin;
            # anything else (including a container path typed directly) falls
            # through to the AGENT_ALLOWED_ROOT check below.
            relative = host_relative_parts(raw_path, self.settings.workspace_host_root)
            if relative is not None:
                candidate = self.settings.allowed_root.joinpath(*relative)
            else:
                # 기본 루트 밖이라도 추가로 연결한 드라이브(예: D:/) 아래 경로면 그쪽 컨테이너 경로로 바꾼다
                for host_path, mount in self.settings.extra_roots:
                    extra = host_relative_parts(raw_path, host_path)
                    if extra is not None:
                        candidate = mount.joinpath(*extra)
                        break
        candidate = candidate.resolve()
        if not any(candidate.is_relative_to(root) for root in self.workspace_roots()):
            raise ApiProblem(403, "WORKSPACE_DENIED", "Docker에 연결되지 않은 경로입니다. .env 의 AGENT_WORKSPACE_ROOT 아래이거나, 다른 드라이브라면 AGENT_EXTRA_ROOT_1=D:/ 처럼 연결한 뒤 docker compose up -d 로 다시 올려 주세요.")
        if not candidate.is_dir():
            raise ApiProblem(422, "INVALID_WORKSPACE", "폴더를 찾을 수 없습니다. 경로가 맞는지, 파일이 아닌 폴더인지 확인해 주세요.")
        return candidate

    def resolve_browser_folder(self, name: str, token: str) -> dict[str, str]:
        """Match the browser's temporary nonce file against this engine's mounted files."""
        if not re.fullmatch(r"[a-f0-9]{32}", token) or any(c in name for c in ("/", "\\", "\x00")):
            raise ApiProblem(422, "INVALID_FOLDER_SELECTION", "Invalid folder selection.")
        marker = f".odyssey-folder-{token}.tmp"
        # 기본 작업 루트를 먼저, 이어서 추가로 연결한 드라이브(D: 등)를 같은 방식으로 찾는다
        found = self._find_marked_folder([root.resolve() for root in self.workspace_roots()], name, token, marker)
        if found:
            return found
        raise ApiProblem(422, "FOLDER_NOT_MOUNTED", "선택한 폴더를 Docker에 연결된 경로에서 찾지 못했습니다. .env의 AGENT_WORKSPACE_ROOT를 해당 폴더 또는 상위 폴더로 설정하거나, 다른 드라이브(예: D:)라면 AGENT_EXTRA_ROOT_1=D:/ 을 추가한 뒤 docker compose up -d를 실행해 주세요. 이미 연결된 폴더라면 ‘절대 경로’로 열 수 있습니다.")

    def _find_marked_folder(self, roots: list[Path], name: str, token: str, marker: str) -> dict[str, str] | None:
        """root 아래에서 브라우저가 심어 둔 임시 파일이 있는 폴더를 찾는다(병렬, folderscan 참고)."""
        first: list[Path] = []
        for row in self.db.many("SELECT path FROM workspaces"):
            try:
                known = self.checked_workspace_path(row["path"])
            except (ApiProblem, OSError, ValueError):
                continue
            # A new project usually sits beside one opened before, so look there first.
            for candidate in (known.parent, known):
                if candidate not in first and any(candidate.is_relative_to(root) for root in roots):
                    first.append(candidate)
        started = time.monotonic()
        found = find_marked_folder(roots, name, token, marker, first, SKIPPED_NAMES)
        elapsed = time.monotonic() - started
        if elapsed > 5:
            logging.getLogger("odyssey").warning(
                "folder resolve took %.1fs (found=%s, roots=%s)", elapsed, bool(found), roots
            )
        return found

    def safe_target(self, root: Path, raw_path: str) -> Path:
        candidate = Path(raw_path)
        if candidate.is_absolute() or ".." in candidate.parts or "\x00" in raw_path:
            raise ApiProblem(403, "PATH_ESCAPE", "Only workspace-relative paths are allowed.")
        if any(part.lower() in SKIPPED_NAMES or part.lower().startswith(".env") for part in candidate.parts) or candidate.suffix.lower() in SKIPPED_SUFFIXES:
            raise ApiProblem(403, "PATH_DENIED", "Protected files are not available to the agent.")
        resolved = (root / candidate).resolve()
        try:
            resolved.relative_to(root)
        except ValueError as error:
            raise ApiProblem(403, "PATH_ESCAPE", "Resolved path leaves the workspace.") from error
        return resolved

    def safe_file(self, root: Path, raw_path: str) -> Path:
        resolved = self.safe_target(root, raw_path)
        if not resolved.is_file():
            raise ApiProblem(404, "FILE_NOT_FOUND", "File was not found.")
        return resolved

    def safe_entry_target(self, root: Path, raw_path: str, *, must_exist: bool = False) -> Path:
        root = root.resolve()
        # NTFS alternate data streams reach the host through the bind mount, so
        # this depends on the host filesystem and not on the container's os.name.
        if host_is_windows(self.settings.workspace_host_root) and any(
            ":" in part for part in Path(raw_path).parts
        ):
            raise ApiProblem(403, "PATH_DENIED", "Alternate data streams are not available in Explorer operations.")
        target = self.safe_target(root, raw_path)
        if target == root:
            raise ApiProblem(403, "WORKSPACE_ROOT_DENIED", "The workspace root cannot be changed.")
        lexical = root / Path(raw_path)
        current = lexical
        while current != root:
            if current.is_symlink() or (hasattr(current, "is_junction") and current.is_junction()):
                raise ApiProblem(403, "LINK_ENTRY_DENIED", "Symbolic links and junctions cannot be changed.")
            current = current.parent
        if must_exist and not target.exists():
            raise ApiProblem(404, "ENTRY_NOT_FOUND", "The file or folder was not found.")
        if must_exist and not (target.is_file() or target.is_dir()):
            raise ApiProblem(422, "INVALID_ENTRY", "The path must identify a regular file or folder.")
        return target

    def guard_entry_tree(self, root: Path, source: Path) -> None:
        if not source.is_dir():
            return
        # 예전에는 하위 항목마다 safe_entry_target 을 불러 '상위 경로 전체 lstat'을 반복했다(항목 수 × 깊이).
        # 6만 개 폴더 이름 변경에 13초가 걸렸다. source 자신과 그 상위 경로는 호출 전에 이미 검사했으므로,
        # 여기서는 한 번만 순회하며 같은 규칙(보호 이름·확장자, 링크·정션 금지, 일반 파일/폴더만)을 확인한다.
        windows_host = host_is_windows(self.settings.workspace_host_root)
        try:
            pending = [source]
            while pending:
                with os.scandir(pending.pop()) as entries:
                    for entry in entries:
                        lower = entry.name.lower()
                        if windows_host and ":" in entry.name:
                            raise ApiProblem(403, "PATH_DENIED", "Alternate data streams are not available in Explorer operations.")
                        if lower in SKIPPED_NAMES or lower.startswith(".env") or Path(lower).suffix in SKIPPED_SUFFIXES:
                            raise ApiProblem(403, "PATH_DENIED", "Protected files are not available to the agent.")
                        if entry.is_symlink() or (hasattr(entry, "is_junction") and entry.is_junction()):
                            raise ApiProblem(403, "LINK_ENTRY_DENIED", "Symbolic links and junctions cannot be changed.")
                        if entry.is_dir(follow_symlinks=False):
                            pending.append(Path(entry.path))
                        elif not entry.is_file(follow_symlinks=False):
                            raise ApiProblem(422, "INVALID_ENTRY", "The path must identify a regular file or folder.")
        except OSError as error:
            raise ApiProblem(422, "ENTRY_SCAN_FAILED", "The folder could not be checked safely.") from error

    def workspace_view(self, row: dict[str, Any]) -> dict[str, Any]:
        return {
            "id": row["id"],
            "label": row["label"],
            "display_path": row["path"],
            "trust_state": "trusted",
            "created_at": row["created_at"],
            "pinned": bool(row.get("pinned", False)),
        }

    def create_workspace(self, path: str, label: str) -> dict[str, Any]:
        resolved = self.checked_workspace_path(path)
        existing = self.db.one("SELECT * FROM workspaces WHERE path=?", (str(resolved),))
        if existing:
            self.db.execute(
                """INSERT INTO workspace_preferences(workspace_id,hidden,pinned) VALUES(?,0,0)
                   ON CONFLICT(workspace_id) DO UPDATE SET hidden=0""",
                (existing["id"],),
            )
            preference = self.db.one(
                "SELECT pinned FROM workspace_preferences WHERE workspace_id=?", (existing["id"],)
            )
            existing["pinned"] = bool(preference and preference["pinned"])
            return self.workspace_view(existing)
        workspace = {"id": new_id(), "path": str(resolved), "label": label, "created_at": now()}
        self.db.execute("INSERT INTO workspaces VALUES(?,?,?,?)", tuple(workspace.values()))
        return self.workspace_view(workspace)

    def hide_workspace(self, workspace_id: str) -> None:
        self.workspace_path(workspace_id)
        self.db.execute(
            """INSERT INTO workspace_preferences(workspace_id,hidden,pinned) VALUES(?,1,0)
               ON CONFLICT(workspace_id) DO UPDATE SET hidden=1""",
            (workspace_id,),
        )

    def model_context_tokens(self, provider: ModelProvider | None = None) -> int:
        if getattr(provider, "model_id", self._model_id) == self.settings.flash_model_id:
            return 131_072
        if self.settings.model_context_tokens is not None:
            return self.settings.model_context_tokens
        name = str(getattr(provider, "name", self._model_provider))
        return DEFAULT_CONTEXT_TOKENS.get(name, DEFAULT_CONTEXT_TOKENS["local"])

    def model_output_tokens(
        self,
        provider: ModelProvider,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        requested: int,
        scale: float = 1.0,
    ) -> int:
        context_tokens = self.model_context_tokens(provider)
        input_tokens = int(estimated_tokens({"messages": messages, "tools": tools}) * scale)
        available = context_tokens - input_tokens - CONTEXT_HEADROOM_TOKENS
        if available < MIN_TURN_OUTPUT_TOKENS:
            raise ApiProblem(
                422,
                "MODEL_CONTEXT_LIMIT",
                "The current request does not leave enough model context for a response. "
                "Reduce attached context or configure AGENT_MODEL_CONTEXT_TOKENS correctly.",
            )
        return min(requested, available)

    def update_workspace(
        self, workspace_id: str, *, label: str | None = None, pinned: bool | None = None
    ) -> dict[str, Any]:
        self.workspace_path(workspace_id)
        if label is not None:
            cleaned = label.strip()
            if not cleaned:
                raise ApiProblem(422, "INVALID_WORKSPACE_LABEL", "Project name cannot be empty.")
            self.db.execute("UPDATE workspaces SET label=? WHERE id=?", (cleaned, workspace_id))
        if pinned is not None:
            self.db.execute(
                """INSERT INTO workspace_preferences(workspace_id,hidden,pinned) VALUES(?,0,?)
                   ON CONFLICT(workspace_id) DO UPDATE SET pinned=excluded.pinned""",
                (workspace_id, int(pinned)),
            )
        row = self.db.one(
            """SELECT workspaces.*, COALESCE(workspace_preferences.pinned,0) AS pinned
               FROM workspaces LEFT JOIN workspace_preferences
               ON workspace_preferences.workspace_id=workspaces.id WHERE workspaces.id=?""",
            (workspace_id,),
        )
        assert row is not None
        return self.workspace_view(row)

    def list_files(
        self, workspace_id: str, pattern: str = "**/*", limit: int | None = 500, sizes: bool = True
    ) -> list[dict[str, Any]]:
        root = self.workspace_path(workspace_id).resolve()
        if "\x00" in pattern:
            raise ApiProblem(422, "INVALID_GLOB", "Invalid file glob.")
        windows_host = host_is_windows(self.settings.workspace_host_root)
        glob_parts = workspace_glob_parts(pattern, windows_host=windows_host)
        items: list[dict[str, Any]] = []

        # One scandir pass, one stat per file. A plain file reached by a walk that never
        # follows links is inside the root by construction, so resolve() (a syscall-heavy
        # call on a bind mount) is only needed for symlinks. Order matches os.walk:
        # a directory's files first, then its subdirectories, both sorted.
        def walk(directory: str, prefix: str) -> bool:
            try:
                entries = sorted(os.scandir(directory), key=lambda entry: entry.name)
            except OSError:
                return False
            folders = []
            for entry in entries:
                lowered = entry.name.lower()
                try:
                    is_link = entry.is_symlink()
                    if entry.is_dir(follow_symlinks=bool(is_link)):
                        if not is_link and lowered not in SKIPPED_NAMES and not lowered.startswith(".env"):
                            folders.append(entry)
                        continue
                    if lowered.startswith(".env") or os.path.splitext(lowered)[1] in SKIPPED_SUFFIXES:
                        continue
                    if is_link:
                        relative = Path(entry.path).resolve().relative_to(root).as_posix()
                        size = os.stat(entry.path).st_size
                    else:
                        relative = prefix + entry.name
                        size = entry.stat(follow_symlinks=False).st_size if sizes else 0
                    if not workspace_glob_matches(relative, glob_parts, windows_host=windows_host):
                        continue
                except (OSError, ValueError):
                    continue
                items.append({"path": relative, "bytes": size})
                if limit is not None and len(items) >= limit:
                    return True
            return any(walk(folder.path, f"{prefix}{folder.name}/") for folder in folders)

        walk(str(root), "")
        return sorted(items, key=lambda item: item["path"])

    def list_entries(self, workspace_id: str) -> list[dict[str, Any]]:
        root = self.workspace_path(workspace_id).resolve()
        items: list[dict[str, Any]] = []
        for directory, folders, files in os.walk(root, followlinks=False):
            parent = Path(directory)
            kept: list[str] = []
            for name in sorted(folders):
                path = parent / name
                try:
                    target = self.safe_entry_target(root, path.relative_to(root).as_posix(), must_exist=True)
                except ApiProblem:
                    continue
                kept.append(name)
                items.append({"path": target.relative_to(root).as_posix(), "kind": "folder", "bytes": 0})
            folders[:] = kept
            for name in sorted(files):
                path = parent / name
                try:
                    target = self.safe_entry_target(root, path.relative_to(root).as_posix(), must_exist=True)
                    size = target.stat().st_size
                except (ApiProblem, OSError):
                    continue
                items.append({"path": target.relative_to(root).as_posix(), "kind": "file", "bytes": size})
                if len(items) >= 1_000:  # 파일이 매우 많은 폴더에서 끝까지 훑지 않도록 즉시 중단
                    break
            if len(items) >= 1_000:
                break
        return sorted(items[:1_000], key=lambda item: item["path"])

    def list_entry_children(
        self, workspace_id: str, parent_path: str = "", limit: int | None = None, offset: int = 0
    ) -> tuple[list[dict[str, Any]], int]:
        """한 폴더의 바로 아래 항목. (표시할 항목들, 걸러진 뒤 전체 개수) 를 돌려준다.
        폴더가 먼저, 그다음 파일(각각 이름순)이며 offset 부터 limit 개를 돌려줘 '더 보기'로 이어 받을 수 있다.

        파일이 수만~수십만 개인 폴더(수 GB 데이터셋 등)에서도 열리도록 두 가지를 했다.
        1) 항목마다 safe_entry_target(resolve·상위 경로 lstat 반복)을 부르던 것을 DirEntry 의 캐시된
           정보로 대체했다. 부모 폴더는 이미 검사했고, 자식은 이름 규칙과 심볼릭 링크 여부만 보면
           safe_target/safe_entry_target 과 같은 결과다.
        2) 한 번에 돌려주는 항목 수를 제한한다. 정렬된 목록의 offset 부터 limit 개만 stat 하고, 전체 개수를
           같이 알려 화면이 '더 보기'를 보여줄 수 있게 한다.
        """
        limit = ENTRY_LIST_LIMIT if limit is None else limit
        root = self.workspace_path(workspace_id).resolve()
        parent = root if not parent_path else self.safe_entry_target(root, parent_path, must_exist=True)
        if not parent.is_dir():
            raise ApiProblem(422, "ENTRY_NOT_DIRECTORY", "Explorer path must be a folder.")
        windows_host = host_is_windows(self.settings.workspace_host_root)
        candidates: list[os.DirEntry] = []
        try:
            with os.scandir(parent) as scan:
                for entry in scan:
                    lower = entry.name.lower()
                    # 에이전트에게 노출하지 않는 보호 이름·확장자 (safe_target 과 같은 규칙)
                    if lower in SKIPPED_NAMES or lower.startswith(".env") or Path(lower).suffix in SKIPPED_SUFFIXES:
                        continue
                    # NTFS 대체 데이터 스트림 (safe_entry_target 과 같은 규칙)
                    if windows_host and ":" in entry.name:
                        continue
                    candidates.append(entry)
        except OSError as error:
            raise ApiProblem(422, "ENTRY_SCAN_FAILED", "The folder could not be listed.") from error
        def is_folder(entry: os.DirEntry) -> bool:
            try:
                return entry.is_dir(follow_symlinks=False)
            except OSError:
                return False

        # 하위 폴더가 항상 첫 페이지에 오도록 폴더 먼저, 그다음 파일
        candidates.sort(key=lambda entry: (not is_folder(entry), entry.name.lower()))
        total = len(candidates)
        items: list[dict[str, Any]] = []
        for entry in candidates[offset:offset + limit]:
            try:
                if entry.is_symlink():  # 링크·정션은 탐색기에서 다루지 않는다
                    continue
                if entry.is_dir(follow_symlinks=False):
                    kind, size = "folder", 0
                elif entry.is_file(follow_symlinks=False):
                    kind, size = "file", entry.stat(follow_symlinks=False).st_size
                else:
                    continue
            except OSError:
                continue
            items.append({"path": (Path(parent_path) / entry.name).as_posix(), "kind": kind, "bytes": size})
        return items, total

    def create_entry(self, workspace_id: str, path: str, kind: str) -> dict[str, Any]:
        root = self.workspace_path(workspace_id).resolve()
        target = self.safe_entry_target(root, path)
        if target.exists():
            raise ApiProblem(409, "ENTRY_CONFLICT", "A file or folder already exists at the destination.")
        if not target.parent.is_dir():
            raise ApiProblem(404, "PARENT_NOT_FOUND", "The destination parent folder was not found.")
        try:
            target.mkdir() if kind == "folder" else target.touch(exist_ok=False)
        except OSError as error:
            raise ApiProblem(422, "ENTRY_CREATE_FAILED", "The file or folder could not be created.") from error
        return {"path": target.relative_to(root).as_posix(), "kind": kind, "bytes": 0}

    def move_entry(self, workspace_id: str, source_path: str, destination_path: str) -> dict[str, Any]:
        root = self.workspace_path(workspace_id).resolve()
        source = self.safe_entry_target(root, source_path, must_exist=True)
        destination = self.safe_entry_target(root, destination_path)
        if destination.exists():
            raise ApiProblem(409, "ENTRY_CONFLICT", "A file or folder already exists at the destination.")
        if not destination.parent.is_dir():
            raise ApiProblem(404, "PARENT_NOT_FOUND", "The destination parent folder was not found.")
        if source.is_dir():
            self.guard_entry_tree(root, source)
            try:
                destination.relative_to(source)
            except ValueError:
                pass
            else:
                raise ApiProblem(409, "ENTRY_RECURSION", "A folder cannot be moved inside itself.")
        kind = "folder" if source.is_dir() else "file"
        try:
            source.rename(destination)
        except OSError as error:
            raise ApiProblem(422, "ENTRY_MOVE_FAILED", "The file or folder could not be moved.") from error
        return {"path": destination.relative_to(root).as_posix(), "kind": kind, "bytes": 0 if kind == "folder" else destination.stat().st_size}

    def copy_entry(self, workspace_id: str, source_path: str, destination_path: str) -> dict[str, Any]:
        root = self.workspace_path(workspace_id).resolve()
        source = self.safe_entry_target(root, source_path, must_exist=True)
        destination = self.safe_entry_target(root, destination_path)
        if destination.exists():
            raise ApiProblem(409, "ENTRY_CONFLICT", "A file or folder already exists at the destination.")
        if not destination.parent.is_dir():
            raise ApiProblem(404, "PARENT_NOT_FOUND", "The destination parent folder was not found.")
        kind = "folder" if source.is_dir() else "file"
        if kind == "folder":
            self.guard_entry_tree(root, source)
            try:
                destination.relative_to(source)
            except ValueError:
                pass
            else:
                raise ApiProblem(409, "ENTRY_RECURSION", "A folder cannot be copied inside itself.")
        try:
            shutil.copytree(source, destination) if kind == "folder" else shutil.copy2(source, destination)
        except OSError as error:
            raise ApiProblem(422, "ENTRY_COPY_FAILED", "The file or folder could not be copied.") from error
        return {"path": destination.relative_to(root).as_posix(), "kind": kind, "bytes": 0 if kind == "folder" else destination.stat().st_size}

    def delete_entry(self, workspace_id: str, path: str) -> None:
        root = self.workspace_path(workspace_id).resolve()
        target = self.safe_entry_target(root, path, must_exist=True)
        if target.is_dir():
            self.guard_entry_tree(root, target)
        try:
            shutil.rmtree(target) if target.is_dir() else target.unlink()
        except OSError as error:
            raise ApiProblem(422, "ENTRY_DELETE_FAILED", "The file or folder could not be deleted.") from error

    def reveal_entry(self, workspace_id: str, path: str) -> dict[str, Any]:
        root = self.workspace_path(workspace_id).resolve()
        target = self.safe_entry_target(root, path, must_exist=True)
        if os.name != "nt":
            raise ApiProblem(501, "REVEAL_UNSUPPORTED", "Reveal in Explorer is only available on Windows.")
        try:
            subprocess.Popen(["explorer.exe", "/select,", str(target)], close_fds=True)
        except OSError as error:
            raise ApiProblem(503, "EXPLORER_UNAVAILABLE", "Windows Explorer could not be opened.") from error
        return {"path": target.relative_to(root).as_posix()}

    def read_file(self, workspace_id: str, path: str, start_line: int | None, end_line: int | None) -> dict[str, Any]:
        file = self.safe_file(self.workspace_path(workspace_id), path)
        # 큰 파일을 통째로 메모리에 올리지 않는다: 앞부분(EDITOR_READ_CAP)만 읽어 보여주고,
        # 해시는 조각 단위로 계산해 메모리 사용을 일정하게 유지한다 (800MB 파일에 2.5GB 쓰던 문제)
        size = file.stat().st_size
        payload, digest = read_head_and_hash(file, EDITOR_READ_CAP)
        content = decode_text(payload)
        lines = content.splitlines(keepends=True)
        selected = "".join(lines[(start_line or 1) - 1 : end_line])
        truncated = size > len(payload) or len(selected.encode()) > 65_536
        if len(selected.encode()) > 65_536:
            selected = selected.encode()[:65_536].decode("utf-8", errors="ignore")
        # truncated 이면 화면(CodeEditor)이 읽기 전용으로 열어 잘린 내용으로 덮어쓰지 않는다
        return {"path": path, "content": selected, "sha256": digest, "truncated": truncated}

    def read_file_window(self, workspace_id: str, path: str, start_line: Any = None, end_line: Any = None) -> dict[str, Any]:
        """Agent-facing read: numbered lines and a bounded window so one file cannot fill the context."""
        file = self.safe_file(self.workspace_path(workspace_id), path)
        # 에이전트 읽기도 앞부분(AGENT_READ_CAP)만 읽는다. 창 크기가 32KB라 그 이상은 어차피 보여주지 않는다
        # 해시는 파일 전체 기준으로 조각 단위 계산한다 (수정·삭제 시 expected_sha256 비교에 쓰이므로)
        payload, digest = read_head_and_hash(file, AGENT_READ_CAP)
        head_only = file.stat().st_size > len(payload)
        lines = decode_text(payload).splitlines()
        total = len(lines)
        start = max(1, start_line) if isinstance(start_line, int) and not isinstance(start_line, bool) else 1
        requested_end = end_line if isinstance(end_line, int) and not isinstance(end_line, bool) else total
        last = min(total, max(start, requested_end))
        numbered: list[str] = []
        used = 0
        shown_end = start - 1
        for number in range(start, last + 1):
            rendered = f"{number}\t{lines[number - 1]}"
            size = len(rendered.encode()) + 1
            if numbered and used + size > AGENT_READ_WINDOW_BYTES:
                break
            if size > AGENT_READ_WINDOW_BYTES:
                rendered = rendered.encode()[:AGENT_READ_WINDOW_BYTES].decode("utf-8", errors="ignore") + " …[line truncated]"
                size = AGENT_READ_WINDOW_BYTES
            numbered.append(rendered)
            used += size
            shown_end = number
        result: dict[str, Any] = {
            "path": path,
            "sha256": digest,
            "total_lines": total,
            "start_line": start,
            "end_line": shown_end,
            "content": "\n".join(numbered),
            "truncated": shown_end < last,
        }
        if shown_end < last:
            result["next_start_line"] = shown_end + 1
            result["note"] = (
                f"Showing lines {start}-{shown_end} of {total}. Read from next_start_line only if you need more."
            )
        if head_only:
            # 앞부분만 읽었으면 전체 줄 수가 아니라는 것을 에이전트에게 알린다
            result["file_truncated"] = True
            result["note"] = (result.get("note", "") + f" File is larger than {AGENT_READ_CAP} bytes; only the first part was read, so total_lines counts that part only.").strip()
        return result

    def search_text(self, workspace_id: str, query: str, pattern: str = "**/*", literal: bool = True) -> dict[str, Any]:
        if not query or len(query) > 1_000:
            raise ApiProblem(422, "INVALID_TOOL_ARGUMENTS", "search_text requires a query of at most 1,000 characters.")
        try:
            matcher = None if literal else re.compile(query)
        except re.error as error:
            raise ApiProblem(422, "INVALID_TOOL_ARGUMENTS", f"Invalid search expression: {error}") from error
        matches: list[dict[str, Any]] = []
        used = 0
        root = self.workspace_path(workspace_id).resolve()
        for item in self.list_files(workspace_id, pattern, limit=None, sizes=False):
            # list_files already applied the skip rules and the root boundary, so there
            # are no per-file safe_file()/stat() round trips. Reading one byte past the
            # 1 MB cap is enough to tell that a file is too large.
            try:
                with open(root / item["path"], "rb") as handle:
                    payload = handle.read(1_000_001)
            except OSError:
                continue
            if len(payload) > 1_000_000:
                continue
            text = payload.decode("utf-8", errors="replace")
            for line_number, line in enumerate(text.splitlines(), 1):
                if (query in line) if literal else bool(matcher and matcher.search(line)):
                    text = line[:500]
                    size = len(text.encode())
                    if len(matches) >= 200 or used + size > 32_768:
                        return {"matches": matches, "truncated": True}
                    matches.append({"path": item["path"], "line": line_number, "text": text})
                    used += size
        return {"matches": matches, "truncated": False}

    def write_file(self, workspace_id: str, path: str, content: str, expected_sha256: str | None = None) -> dict[str, Any]:
        root = self.workspace_path(workspace_id)
        target = self.safe_target(root, path)
        if target.exists() and not target.is_file():
            raise ApiProblem(422, "INVALID_FILE", "Path must identify a text file.")
        before_bytes = target.read_bytes() if target.exists() else b""
        before = decode_text(before_bytes)
        before_sha = hashlib.sha256(before_bytes).hexdigest()
        if expected_sha256 is not None and before_sha != expected_sha256:
            raise ApiProblem(409, "FILE_CONFLICT", "File changed after it was opened. Reload it before saving.")
        target.parent.mkdir(parents=True, exist_ok=True)
        temporary = target.with_name(f".{target.name}.{uuid.uuid4().hex}.tmp")
        temporary.write_text(content, encoding="utf-8")
        temporary.replace(target)
        after_bytes = target.read_bytes()
        after_sha = hashlib.sha256(after_bytes).hexdigest()
        diff = "".join(difflib.unified_diff(before.splitlines(True), content.splitlines(True), f"a/{path}", f"b/{path}"))
        return {"path": path, "sha256": after_sha, "before_sha256": before_sha, "bytes": len(after_bytes), "diff": diff[:100_000]}

    def apply_agent_text_change(
        self,
        run_id: str,
        workspace_id: str,
        path: str,
        content: str,
        expected_sha256: str | None,
    ) -> dict[str, Any]:
        target = self.safe_target(self.workspace_path(workspace_id), path)
        before_existed = target.is_file()
        before_content = (
            decode_text(target.read_bytes()) if before_existed else ""
        )
        result = self.write_file(workspace_id, path, content, expected_sha256)
        patch_id = new_id()
        self.db.execute(
            "INSERT INTO patches VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (
                patch_id,
                run_id,
                workspace_id,
                path,
                before_content,
                int(before_existed),
                result["before_sha256"],
                result["sha256"],
                "applied",
                now(),
                None,
            ),
        )
        artifact = self.record_artifact(run_id, "diff", path, result["diff"], patch_id)
        self.append_event(
            run_id,
            "progress",
            {"phase": "tool", "message": f"{path} 파일을 변경했습니다."},
        )
        return {
            "ok": True,
            "path": path,
            "sha256": result["sha256"],
            "diff": result["diff"],
            "artifact_id": artifact["id"],
        }

    def artifact_view(self, row: dict[str, Any]) -> dict[str, Any]:
        view = {key: row[key] for key in ("id", "run_id", "kind", "name", "bytes", "sha256", "created_at")}
        view.update({
            "storage_path": row.get("storage_path"),
            "mime_type": row.get("mime_type") or "text/plain; charset=utf-8",
        })
        if row.get("patch_id"):
            patch = self.db.one("SELECT status,after_sha256 FROM patches WHERE id=?", (row["patch_id"],))
            view.update({"patch_id": row["patch_id"], "undoable": bool(patch and patch["status"] == "applied"), "after_sha256": patch["after_sha256"] if patch else None})
        return view

    def record_artifact(self, run_id: str, kind: str, name: str, content: str, patch_id: str | None = None, mime_type: str = "text/plain; charset=utf-8") -> dict[str, Any]:
        artifact = {"id": new_id(), "run_id": run_id, "kind": kind, "name": name, "content": content, "bytes": len(content.encode()), "sha256": hashlib.sha256(content.encode()).hexdigest(), "patch_id": patch_id, "created_at": now(), "storage_path": None, "mime_type": mime_type}
        self.db.execute(
            """INSERT INTO artifacts(id,run_id,kind,name,content,bytes,sha256,patch_id,created_at,storage_path,mime_type)
               VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
            tuple(artifact.values()),
        )
        view = self.artifact_view(artifact)
        self.append_event(run_id, "artifact.created", {"artifact": view})
        return view

    def record_file_artifact(self, run_id: str, kind: str, root: Path, path: str, mime_type: str) -> dict[str, Any]:
        target = (root / path).resolve()
        try:
            target.relative_to(root.resolve())
        except ValueError as error:
            raise ApiProblem(403, "PATH_ESCAPE", "Generated artifact left the workspace.") from error
        if not target.is_file():
            raise ApiProblem(500, "ARTIFACT_MISSING", "The report tool did not create its output file.")
        payload = target.read_bytes()
        artifact = {
            "id": new_id(), "run_id": run_id, "kind": kind, "name": path, "content": "",
            "bytes": len(payload), "sha256": hashlib.sha256(payload).hexdigest(), "patch_id": None,
            "created_at": now(), "storage_path": path, "mime_type": mime_type,
        }
        self.db.execute(
            """INSERT INTO artifacts(id,run_id,kind,name,content,bytes,sha256,patch_id,created_at,storage_path,mime_type)
               VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
            tuple(artifact.values()),
        )
        view = self.artifact_view(artifact)
        self.append_event(run_id, "artifact.created", {"artifact": view})
        return view

    def artifact(self, artifact_id: str) -> tuple[dict[str, Any], str | Path]:
        row = self.db.one(
            """SELECT artifacts.*, runs.request_json AS run_request, sessions.workspace_id AS session_workspace_id
               FROM artifacts JOIN runs ON runs.id=artifacts.run_id
               JOIN sessions ON sessions.id=runs.session_id
               WHERE artifacts.id=?""",
            (artifact_id,),
        )
        if not row:
            raise ApiProblem(404, "ARTIFACT_NOT_FOUND", "Artifact was not found.")
        if row.get("storage_path"):
            workspace_id = json.loads(row["run_request"]).get("workspace_id") or row["session_workspace_id"] or ""
            root = self.workspace_path(workspace_id).resolve()
            target = (root / row["storage_path"]).resolve()
            try:
                target.relative_to(root)
            except ValueError as error:
                raise ApiProblem(403, "PATH_ESCAPE", "Artifact path left the workspace.") from error
            if not target.is_file():
                raise ApiProblem(404, "ARTIFACT_FILE_NOT_FOUND", "The generated artifact file no longer exists.")
            return self.artifact_view(row), target
        return self.artifact_view(row), row["content"]

    def undo_patch(self, patch_id: str, expected_files: list[dict[str, str]]) -> dict[str, Any]:
        patch = self.db.one("SELECT * FROM patches WHERE id=?", (patch_id,))
        if not patch:
            raise ApiProblem(404, "PATCH_NOT_FOUND", "Patch was not found.")
        if patch["status"] == "undone":
            return {"patch_id": patch_id, "status": "undone", "files": [{"path": patch["path"], "sha256": patch["before_sha256"]}]}
        expected = next((item for item in expected_files if item["path"] == patch["path"]), None)
        if not expected or expected["sha256"] != patch["after_sha256"]:
            raise ApiProblem(409, "PATCH_CONFLICT", "Undo confirmation does not match the applied file hash.")
        target = self.safe_entry_target(
            self.workspace_path(patch["workspace_id"]), patch["path"]
        )
        deleted_file = patch["after_sha256"] == MISSING_FILE_SHA256
        if deleted_file:
            if target.exists():
                raise ApiProblem(
                    409,
                    "PATCH_CONFLICT",
                    "The deleted path exists again; undo was not applied.",
                )
            serialized = str(patch["before_content"])
            try:
                restored = (
                    base64.b64decode(serialized[len(BASE64_PATCH_PREFIX) :], validate=True)
                    if serialized.startswith(BASE64_PATCH_PREFIX)
                    else serialized.encode("utf-8")
                )
            except (ValueError, binascii.Error) as error:
                raise ApiProblem(500, "PATCH_CORRUPT", "The saved undo data is invalid.") from error
            restored_hash = hashlib.sha256(restored).hexdigest()
            if restored_hash != patch["before_sha256"]:
                raise ApiProblem(500, "PATCH_CORRUPT", "The saved undo data hash is invalid.")
            target.parent.mkdir(parents=True, exist_ok=True)
            temporary = target.with_name(f".{target.name}.{uuid.uuid4().hex}.tmp")
            try:
                temporary.write_bytes(restored)
                temporary.replace(target)
            finally:
                temporary.unlink(missing_ok=True)
        else:
            if not target.is_file():
                raise ApiProblem(409, "PATCH_CONFLICT", "The changed file no longer exists.")
            current = target.read_bytes()
            if hashlib.sha256(current).hexdigest() != patch["after_sha256"]:
                raise ApiProblem(409, "PATCH_CONFLICT", "The file changed after the agent edit; undo was not applied.")
            if patch["before_existed"]:
                result = self.write_file(patch["workspace_id"], patch["path"], patch["before_content"], patch["after_sha256"])
                restored_hash = result["sha256"]
            else:
                target.unlink()
                restored_hash = patch["before_sha256"]
        self.db.execute("UPDATE patches SET status='undone', undone_at=? WHERE id=?", (now(), patch_id))
        self.append_event(patch["run_id"], "patch.undone", {"patch_id": patch_id, "path": patch["path"], "sha256": restored_hash})
        return {"patch_id": patch_id, "status": "undone", "files": [{"path": patch["path"], "sha256": restored_hash}]}

    def create_session(self, title: str, workspace_id: str | None = None) -> dict[str, Any]:
        if workspace_id:
            self.workspace_path(workspace_id)
        if title == "새 항해":
            sessions = self.db.many("SELECT title FROM sessions")
            numbered = [
                int(match.group(1))
                for item in sessions
                if (match := NEW_SESSION_TITLE.fullmatch(item["title"])) and match.group(1)
            ]
            title = f"새 항해 {max([len(sessions), *numbered]) + 1}"
        record = {"id": new_id(), "workspace_id": workspace_id, "title": title, "created_at": now(), "updated_at": now(), "summary": "", "summary_through_run_id": None, "summary_updated_at": None}
        self.db.execute(
            """INSERT INTO sessions(id,workspace_id,title,created_at,updated_at,summary,summary_through_run_id,summary_updated_at)
               VALUES(?,?,?,?,?,?,?,?)""",
            tuple(record.values()),
        )
        return record

    def delete_session(self, session_id: str) -> None:
        if not self.db.one("SELECT id FROM sessions WHERE id=?", (session_id,)):
            raise ApiProblem(404, "SESSION_NOT_FOUND", "Session was not found.")
        if self.db.one(
            "SELECT id FROM runs WHERE session_id=? AND status IN ('queued','running','awaiting_approval','cancelling')",
            (session_id,),
        ):
            raise ApiProblem(409, "SESSION_DELETE_BLOCKED", "Stop the active run before deleting this session.")
        uploads = self.db.many("SELECT storage_path FROM uploads WHERE session_id=?", (session_id,))
        with self.db.connect() as connection:
            run_ids = [row[0] for row in connection.execute("SELECT id FROM runs WHERE session_id=?", (session_id,))]
            approval_ids = [row[0] for row in connection.execute(
                "SELECT approvals.id FROM approvals JOIN runs ON runs.id=approvals.run_id WHERE runs.session_id=?",
                (session_id,),
            )]
            patch_ids = [row[0] for row in connection.execute(
                "SELECT patches.id FROM patches JOIN runs ON runs.id=patches.run_id WHERE runs.session_id=?",
                (session_id,),
            )]
            connection.execute("DELETE FROM approvals WHERE run_id IN (SELECT id FROM runs WHERE session_id=?)", (session_id,))
            connection.execute("DELETE FROM artifacts WHERE run_id IN (SELECT id FROM runs WHERE session_id=?)", (session_id,))
            connection.execute("DELETE FROM patches WHERE run_id IN (SELECT id FROM runs WHERE session_id=?)", (session_id,))
            connection.execute("DELETE FROM events WHERE run_id IN (SELECT id FROM runs WHERE session_id=?)", (session_id,))
            connection.execute("DELETE FROM messages WHERE run_id IN (SELECT id FROM runs WHERE session_id=?)", (session_id,))
            connection.execute("DELETE FROM run_uploads WHERE run_id IN (SELECT id FROM runs WHERE session_id=?)", (session_id,))
            connection.execute("DELETE FROM runs WHERE session_id=?", (session_id,))
            connection.execute("DELETE FROM uploads WHERE session_id=?", (session_id,))
            connection.execute("DELETE FROM sessions WHERE id=?", (session_id,))
            scopes = [f"run:{session_id}", *[f"{kind}:{item}" for item in run_ids for kind in ("steer", "cancel")], *[f"approval:{item}" for item in approval_ids], *[f"undo:{item}" for item in patch_ids]]
            connection.executemany("DELETE FROM idempotency WHERE scope=?", ((scope,) for scope in scopes))
        for upload in uploads:
            try:
                self.upload_file_path(upload["storage_path"]).unlink(missing_ok=True)
            except OSError:
                pass

    @staticmethod
    def upload_view(row: dict[str, Any]) -> dict[str, Any]:
        return {
            "id": row["id"],
            "name": row["name"],
            "kind": row["kind"],
            "mime_type": row["mime_type"],
            "bytes": row["bytes"],
            "sha256": row["sha256"],
            "metadata": json.loads(row["metadata_json"]),
            "text_truncated": bool(row["text_truncated"]),
            "created_at": row["created_at"],
        }

    def upload_file_path(self, storage_path: str) -> Path:
        root = (self.settings.data_dir / "uploads").resolve()
        relative = Path(storage_path)
        if relative.is_absolute() or ".." in relative.parts:
            raise ApiProblem(500, "INVALID_UPLOAD_PATH", "Stored upload path is invalid.")
        resolved = (root / relative).resolve()
        try:
            resolved.relative_to(root)
        except ValueError as error:
            raise ApiProblem(500, "INVALID_UPLOAD_PATH", "Stored upload path is invalid.") from error
        return resolved

    def create_upload(
        self, session_id: str, filename: str, source: Any, declared_mime_type: str | None
    ) -> dict[str, Any]:
        if not self.db.one("SELECT id FROM sessions WHERE id=?", (session_id,)):
            raise ApiProblem(404, "SESSION_NOT_FOUND", "Session was not found.")
        try:
            upload = store_upload(
                self.settings.data_dir / "uploads", filename, source, declared_mime_type
            )
        except (TypeError, ValueError, RuntimeError) as error:
            raise ApiProblem(422, "INVALID_UPLOAD", str(error)) from error
        created_at = now()
        try:
            self.db.execute(
                """INSERT INTO uploads(
                     id,session_id,name,storage_path,kind,mime_type,declared_mime_type,bytes,
                     sha256,metadata_json,extracted_text,text_truncated,created_at
                   ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    upload["id"],
                    session_id,
                    upload["name"],
                    upload["storage_path"],
                    upload["kind"],
                    upload["mime_type"],
                    upload["declared_mime_type"],
                    upload["bytes"],
                    upload["sha256"],
                    json.dumps(upload["metadata"], ensure_ascii=False),
                    upload["extracted_text"],
                    int(upload["text_truncated"]),
                    created_at,
                ),
            )
        except Exception:
            self.upload_file_path(upload["storage_path"]).unlink(missing_ok=True)
            raise
        row = self.db.one("SELECT * FROM uploads WHERE id=?", (upload["id"],))
        return self.upload_view(row or {})

    def list_uploads(self, session_id: str) -> list[dict[str, Any]]:
        if not self.db.one("SELECT id FROM sessions WHERE id=?", (session_id,)):
            raise ApiProblem(404, "SESSION_NOT_FOUND", "Session was not found.")
        return [
            self.upload_view(row)
            for row in self.db.many(
                "SELECT * FROM uploads WHERE session_id=? ORDER BY created_at DESC", (session_id,)
            )
        ]

    def delete_upload(self, session_id: str, upload_id: str) -> None:
        if not self.db.one("SELECT id FROM sessions WHERE id=?", (session_id,)):
            raise ApiProblem(404, "SESSION_NOT_FOUND", "Session was not found.")
        upload = self.db.one(
            "SELECT * FROM uploads WHERE id=? AND session_id=?", (upload_id, session_id)
        )
        if not upload:
            raise ApiProblem(404, "UPLOAD_NOT_FOUND", "Upload was not found in this session.")
        active = self.db.one(
            "SELECT id FROM runs WHERE session_id=? AND status IN ('queued','running','awaiting_approval','cancelling')",
            (session_id,),
        )
        if active:
            raise ApiProblem(
                409,
                "UPLOAD_DELETE_BLOCKED",
                "Uploads cannot be deleted while this session has an active run.",
            )
        path = self.upload_file_path(upload["storage_path"])
        if path.exists() and not path.is_file():
            raise ApiProblem(409, "UPLOAD_FILE_INVALID", "The stored upload path is not a file.")
        try:
            path.unlink(missing_ok=True)
        except OSError as error:
            raise ApiProblem(409, "UPLOAD_DELETE_FAILED", "The stored upload file could not be deleted.") from error
        with self.db.connect() as connection:
            connection.execute("DELETE FROM run_uploads WHERE upload_id=?", (upload_id,))
            connection.execute(
                "DELETE FROM uploads WHERE id=? AND session_id=?", (upload_id, session_id)
            )

    def selected_uploads(
        self, session_id: str, attachment_ids: Any
    ) -> list[dict[str, Any]]:
        if not isinstance(attachment_ids, list) or len(attachment_ids) > 10:
            raise ApiProblem(422, "INVALID_ATTACHMENTS", "Attach at most 10 uploaded files.")
        if any(not isinstance(item, str) or not item for item in attachment_ids):
            raise ApiProblem(422, "INVALID_ATTACHMENTS", "Attachment IDs must be non-empty strings.")
        if len(set(attachment_ids)) != len(attachment_ids):
            raise ApiProblem(422, "INVALID_ATTACHMENTS", "Attachment IDs must be unique.")
        uploads: list[dict[str, Any]] = []
        for upload_id in attachment_ids:
            row = self.db.one(
                "SELECT * FROM uploads WHERE id=? AND session_id=?", (upload_id, session_id)
            )
            if not row:
                raise ApiProblem(
                    422,
                    "INVALID_ATTACHMENT",
                    "An attachment does not exist or belongs to another session.",
                )
            path = self.upload_file_path(row["storage_path"])
            if not path.is_file():
                raise ApiProblem(422, "INVALID_ATTACHMENT", "An attachment file is unavailable.")
            uploads.append(row)
        return uploads

    def run_attachments(self, run_id: str) -> list[dict[str, Any]]:
        rows = self.db.many(
            """SELECT u.id, u.name, u.kind FROM run_uploads AS ru
               JOIN uploads AS u ON u.id = ru.upload_id
               WHERE ru.run_id=? ORDER BY u.created_at""",
            (run_id,),
        )
        return [dict(row) for row in rows]

    def run_attachment_context(self, run_id: str) -> dict[str, Any]:
        rows = self.db.many(
            """SELECT uploads.* FROM uploads
               JOIN run_uploads ON run_uploads.upload_id=uploads.id
               WHERE run_uploads.run_id=? ORDER BY run_uploads.ordinal""",
            (run_id,),
        )
        items: list[dict[str, Any]] = []
        for row in rows:
            path = self.upload_file_path(row["storage_path"])
            if not path.is_file():
                raise ApiProblem(422, "INVALID_ATTACHMENT", "An attachment file is unavailable.")
            items.append(
                {
                    "id": row["id"],
                    "name": row["name"],
                    "kind": row["kind"],
                    "mime_type": row["mime_type"],
                    "declared_mime_type": row["declared_mime_type"],
                    "bytes": row["bytes"],
                    "sha256": row["sha256"],
                    "metadata": json.loads(row["metadata_json"]),
                    "extracted_text": row["extracted_text"],
                    "text_truncated": bool(row["text_truncated"]),
                    "storage_path": row["storage_path"],
                    "source_path": str(path),
                }
            )
        return {"items": items, **build_attachment_context(items)}

    def run_view(self, row: dict[str, Any]) -> dict[str, Any]:
        return {
            "id": row["id"], "session_id": row["session_id"], "parent_run_id": None, "status": row["status"],
            "mode": row["mode"], "last_event_seq": self.last_seq(row["id"]),
            "created_at": row["created_at"], "updated_at": row["updated_at"], "stop_reason": row["stop_reason"],
        }

    def last_seq(self, run_id: str) -> int:
        row = self.db.one("SELECT COALESCE(MAX(seq), 0) AS seq FROM events WHERE run_id=?", (run_id,))
        return int(row["seq"]) if row else 0

    def append_event(self, run_id: str, event_type: str, payload: dict[str, Any]) -> dict[str, Any]:
        event = {"schema_version": 1, "run_id": run_id, "seq": self.last_seq(run_id) + 1, "timestamp": now(), "type": event_type, "payload": payload}
        self.db.execute(
            "INSERT INTO events VALUES(?,?,?,?,?)",
            (run_id, event["seq"], event_type, json.dumps(payload, ensure_ascii=False), event["timestamp"]),
        )
        for queue in self.subscribers.get(run_id, set()).copy():
            try:
                queue.put_nowait(event)
            except asyncio.QueueFull:
                self.subscribers.get(run_id, set()).discard(queue)
        return event

    def create_run(self, session_id: str, request: dict[str, Any]) -> dict[str, Any]:
        session = self.db.one("SELECT * FROM sessions WHERE id=?", (session_id,))
        if not session:
            raise ApiProblem(404, "SESSION_NOT_FOUND", "Session was not found.")
        active = self.db.one("SELECT id FROM runs WHERE session_id=? AND status IN ('queued','running','awaiting_approval','cancelling')", (session_id,))
        if active:
            raise ApiProblem(409, "RUN_ALREADY_ACTIVE", "This session already has an active run.")
        workspace_id = request.get("workspace_id") or session.get("workspace_id")
        if not workspace_id:
            raise ApiProblem(422, "WORKSPACE_REQUIRED", "Open a workspace before starting a run.")
        self.workspace_path(workspace_id)
        typed_prompt = request["prompt"]
        expanded_prompt, is_goal = expand_slash_command(self.workspace_path(workspace_id), typed_prompt)
        request = {**request, "workspace_id": workspace_id, "prompt": expanded_prompt, "goal": is_goal}
        uploads = self.selected_uploads(session_id, request.get("attachment_ids", []))
        timestamp, run_id = now(), new_id()
        session_title = session["title"]
        if NEW_SESSION_TITLE.fullmatch(session_title) and not self.db.one("SELECT 1 AS found FROM runs WHERE session_id=? LIMIT 1", (session_id,)):
            session_title = " ".join(typed_prompt.split())[:7] or session_title
        self.db.execute(
            "INSERT INTO runs VALUES(?,?,?,?,?,?,?,?,?)",
            (run_id, session_id, "queued", request["mode"], json.dumps(request, ensure_ascii=False), None, None, timestamp, timestamp),
        )
        self.db.execute("INSERT INTO messages VALUES(?,?,?,?,?,?)", (new_id(), run_id, "user", typed_prompt, "complete", 1))
        for ordinal, upload in enumerate(uploads):
            self.db.execute(
                "INSERT INTO run_uploads(run_id,upload_id,ordinal) VALUES(?,?,?)",
                (run_id, upload["id"], ordinal),
            )
        self.db.execute("UPDATE sessions SET title=?, updated_at=?, workspace_id=? WHERE id=?", (session_title, timestamp, workspace_id, session_id))
        self.append_event(run_id, "run.created", {"run": self.run_view(self.db.one("SELECT * FROM runs WHERE id=?", (run_id,)) or {})})
        self.steer_queues[run_id] = SimpleQueue()
        self.tasks[run_id] = asyncio.create_task(self.execute_run(run_id), name=f"coding-agent-{run_id}")
        result = self.run_view(self.db.one("SELECT * FROM runs WHERE id=?", (run_id,)) or {})
        result["session_title"] = session_title
        return result

    def steer_run(self, run_id: str, content: str) -> dict[str, Any]:
        run = self.db.one("SELECT id,status FROM runs WHERE id=?", (run_id,))
        if not run:
            raise ApiProblem(404, "RUN_NOT_FOUND", "Run was not found.")
        if run["status"] not in {"queued", "running", "awaiting_approval"}:
            raise ApiProblem(409, "RUN_NOT_STEERABLE", "Only an active run can accept another message.")
        message_id = new_id()
        ordinal = self.db.one(
            "SELECT COALESCE(MAX(ordinal),0)+1 AS ordinal FROM messages WHERE run_id=?",
            (run_id,),
        )
        self.db.execute(
            "INSERT INTO messages VALUES(?,?,?,?,?,?)",
            (message_id, run_id, "user", content, "complete", int(ordinal["ordinal"])),
        )
        message = {
            "id": message_id,
            "run_id": run_id,
            "role": "user",
            "content": content,
            "status": "complete",
        }
        self.steer_queues.setdefault(run_id, SimpleQueue()).put(
            {"role": "user", "content": content}
        )
        self.append_event(run_id, "user.steered", {"message": message})
        # A newer instruction supersedes any tool that has not started yet. Wake an
        # approval waiter immediately so the model loop can consume the steer rather
        # than remaining blocked for up to 30 minutes.
        for approval in self.db.many(
            "SELECT * FROM approvals WHERE run_id=? AND status='pending'", (run_id,)
        ):
            self.db.execute(
                "UPDATE approvals SET status='expired', decided_at=? WHERE id=?",
                (now(), approval["id"]),
            )
            updated = self.db.one(
                "SELECT * FROM approvals WHERE id=?", (approval["id"],)
            )
            if updated:
                self.append_event(
                    run_id,
                    "approval.resolved",
                    {"approval": self.approval_view(updated)},
                )
            waiter = self.approval_waiters.get(approval["id"])
            if waiter and not waiter.done():
                waiter.set_result("steer")
        return {"accepted": True, "run_id": run_id, "message_id": message_id}

    def drain_steers(self, run_id: str) -> list[dict[str, str]]:
        queue = self.steer_queues.get(run_id)
        if not queue:
            return []
        messages: list[dict[str, str]] = []
        while True:
            try:
                messages.append(queue.get_nowait())
            except Empty:
                return messages

    def set_status(self, run_id: str, status: str, stop_reason: str | None = None) -> dict[str, Any]:
        self.db.execute("UPDATE runs SET status=?, stop_reason=?, updated_at=? WHERE id=?", (status, stop_reason, now(), run_id))
        run = self.run_view(self.db.one("SELECT * FROM runs WHERE id=?", (run_id,)) or {})
        self.append_event(run_id, "run.status", {"run": run})
        return run

    def approval_view(self, row: dict[str, Any]) -> dict[str, Any]:
        return {
            "id": row["id"], "tool_call_id": row["tool_call_id"], "kind": row["kind"],
            "summary": row["summary"], "payload_hash": row["payload_hash"], "status": row["status"],
            "expires_at": row["expires_at"], "details": json.loads(row["details_json"]),
            "created_at": row["created_at"], "decided_at": row["decided_at"],
        }

    def prepare_mutation(
        self, name: str, arguments: dict[str, Any], root: Path, known_sha: dict[str, str]
    ) -> None:
        """Repair the two argument slips small models make most, without weakening the conflict check."""
        path = arguments.get("path")
        if not isinstance(path, str) or not path:
            return
        try:
            target = self.safe_target(root, path)
        except ApiProblem:
            return
        if not target.is_file():
            return
        before_bytes = target.read_bytes()
        current = hashlib.sha256(before_bytes).hexdigest()
        # The file on disk is exactly what this run last read or wrote, so a missing or
        # stale hash (e.g. from before the run's own previous patch) is not a conflict.
        if known_sha.get(path) == current and arguments.get("expected_sha256") != current:
            arguments["expected_sha256"] = current
        old_text = arguments.get("old_text")
        if name != "apply_patch" or not isinstance(old_text, str) or not old_text:
            return
        before = decode_text(before_bytes)
        if before.count(old_text):
            return
        stripped = LINE_NUMBER_PREFIX.sub("", old_text)
        if stripped == old_text or before.count(stripped) != 1:
            return
        arguments["old_text"] = stripped
        new_text = arguments.get("new_text")
        lines = [line for line in new_text.splitlines() if line.strip()] if isinstance(new_text, str) else []
        if lines and all(LINE_NUMBER_PREFIX.match(line) for line in lines):
            arguments["new_text"] = LINE_NUMBER_PREFIX.sub("", new_text)

    @staticmethod
    def work_log_entry(name: str, arguments: dict[str, Any], result: dict[str, Any]) -> str:
        ok = bool(result.get("ok", True))
        path = str(arguments.get("path") or "")
        failure = f" FAILED: {str(result.get('error') or '')[:160]}"
        if name == "read_file":
            if not ok:
                return f"read_file {path}{failure}"
            return f"read {path} lines {result.get('start_line')}-{result.get('end_line')} of {result.get('total_lines')}"
        if name == "search_text":
            return f"searched {str(arguments.get('query'))[:80]!r} in {arguments.get('pattern') or '**/*'}: {len(result.get('matches') or [])} matches"
        if name in {"apply_patch", "write_file"}:
            return f"{name} {path}{failure}" if not ok else f"changed {path} (sha256 is now {result.get('sha256')})"
        if name == "run_command":
            argv = arguments.get("argv")
            command = " ".join(str(item) for item in argv)[:120] if isinstance(argv, list) else ""
            return f"ran `{command}`: exit {result.get('exit_code')}" if ok or result.get("exit_code") is not None else f"run_command `{command}`{failure}"
        return f"{name} {path}".strip() + ("" if ok else failure)

    def mutation_error(self, name: str, arguments: dict[str, Any], root: Path) -> str | None:
        if name in REPORT_TOOL_NAMES:
            try:
                resolve_output_path(root, arguments.get("path", ""), REPORT_EXTENSIONS[name])
            except (TypeError, ValueError) as error:
                return str(error)
            return None
        if name == "write_file":
            path, content = arguments.get("path"), arguments.get("content")
            if not isinstance(path, str) or not path or not isinstance(content, str) or len(content.encode()) > 2_000_000:
                return "write_file requires a path and at most 2 MB of text."
            try:
                target = self.safe_target(root, path)
            except ApiProblem as error:
                return error.message
            if target.exists() and not isinstance(arguments.get("expected_sha256"), str):
                return "Read the existing file and pass expected_sha256 before writing."
            return None
        if name == "apply_patch":
            path = arguments.get("path")
            old_text = arguments.get("old_text")
            new_text = arguments.get("new_text")
            expected = arguments.get("expected_sha256")
            if (
                not isinstance(path, str)
                or not path
                or not isinstance(old_text, str)
                or not old_text
                or not isinstance(new_text, str)
                or len(old_text.encode()) > 1_000_000
                or len(new_text.encode()) > 2_000_000
                or not isinstance(expected, str)
            ):
                return "apply_patch requires path, non-empty old_text, new_text, and expected_sha256."
            try:
                target = self.safe_file(root, path)
            except ApiProblem as error:
                return error.message
            before_bytes = target.read_bytes()
            before = decode_text(before_bytes)
            if hashlib.sha256(before_bytes).hexdigest() != expected:
                return "File changed after it was opened. Read it again before applying the patch."
            matches = before.count(old_text)
            if matches != 1:
                hint = "The file may already contain your earlier edit; read it again and patch the current text." if matches == 0 else "Include more context."
                return f"old_text must match exactly once; found {matches} matches. {hint}"
            if len(before.replace(old_text, new_text, 1).encode()) > 2_000_000:
                return "The patched file would exceed 2 MB."
            return None
        if name == "create_directory":
            path = arguments.get("path")
            if not isinstance(path, str) or not path:
                return "create_directory requires a workspace-relative path."
            try:
                target = self.safe_entry_target(root, path)
            except ApiProblem as error:
                return error.message
            if target.exists():
                return "A file or folder already exists at the destination."
            if not target.parent.is_dir():
                return "The destination parent folder does not exist."
            return None
        if name == "move_path":
            source_path, destination_path = arguments.get("source"), arguments.get("destination")
            if not isinstance(source_path, str) or not source_path or not isinstance(destination_path, str) or not destination_path:
                return "move_path requires workspace-relative source and destination paths."
            try:
                source = self.safe_entry_target(root, source_path, must_exist=True)
                destination = self.safe_entry_target(root, destination_path)
            except ApiProblem as error:
                return error.message
            if destination.exists():
                return "A file or folder already exists at the destination."
            if not destination.parent.is_dir():
                return "The destination parent folder does not exist."
            if source.is_dir():
                try:
                    destination.relative_to(source)
                except ValueError:
                    pass
                else:
                    return "A folder cannot be moved inside itself."
            return None
        if name == "delete_path":
            path = arguments.get("path")
            if not isinstance(path, str) or not path:
                return "delete_path requires a workspace-relative path."
            try:
                target = self.safe_entry_target(root, path, must_exist=True)
            except ApiProblem as error:
                return error.message
            if target.is_dir():
                return "delete_path only removes empty directories." if any(target.iterdir()) else None
            expected = arguments.get("expected_sha256")
            if not isinstance(expected, str):
                return "Read the existing file and pass expected_sha256 before deleting it."
            current = target.read_bytes()
            if len(current) > 2_000_000:
                return "Files larger than 2 MB cannot be deleted by the agent."
            if hashlib.sha256(current).hexdigest() != expected:
                return "File changed after it was opened. Read it again before deleting it."
            return None
        if name == "run_command":
            argv = arguments.get("argv")
            if not isinstance(argv, list) or not argv or len(argv) > 32 or not all(isinstance(item, str) and 0 < len(item) <= 1000 for item in argv):
                return "argv must contain 1 to 32 string arguments."
            command = Path(argv[0]).name.lower()
            if command not in ALLOWED_COMMANDS:
                return f"Command is not allowed: {command}"
            if self.command_executable(argv[0]) is None:
                return "Command must be an installed allowed name or the current backend Python executable."
            for argument in argv[1:]:
                if Path(argument).is_absolute() or ".." in Path(argument).parts or (command in INTERPRETER_COMMANDS and argument in {"-c", "--eval", "-e"}):
                    return f"Unsafe command argument: {argument}"
            try:
                self.command_cwd(root, arguments.get("cwd"))
            except ApiProblem as error:
                return error.message
        return None

    def duplicate_report_error(
        self, run_id: str, name: str, arguments: dict[str, Any], root: Path
    ) -> str | None:
        try:
            path = resolve_output_path(
                root, arguments.get("path", ""), REPORT_EXTENSIONS[name]
            ).relative_to(root.resolve()).as_posix()
        except (TypeError, ValueError):
            return None
        if self.db.one(
            "SELECT id FROM artifacts WHERE run_id=? AND kind=? AND (storage_path=? OR name=?) LIMIT 1",
            (run_id, REPORT_ARTIFACT_KINDS[name], path, path),
        ):
            return f"{path} was already created in this run; do not recreate the same report."
        return None

    def command_cwd(self, root: Path, raw_path: Any) -> Path:
        if raw_path is None:
            return root.resolve()
        if not isinstance(raw_path, str) or len(raw_path) > 4_096:
            raise ApiProblem(422, "INVALID_COMMAND_CWD", "Command cwd must be workspace-relative.")
        if raw_path in {"", "."}:
            return root.resolve()
        target = self.safe_entry_target(root, raw_path, must_exist=True)
        if not target.is_dir():
            raise ApiProblem(422, "INVALID_COMMAND_CWD", "Command cwd must be an existing folder.")
        return target

    async def request_approval(self, run_id: str, tool_id: str, name: str, arguments: dict[str, Any], root: Path) -> str:
        approval_id = new_id()
        payload = {"name": name, "arguments": arguments}
        if name in {"write_file", "apply_patch"}:
            path = str(arguments.get("path") or "")
            target = self.safe_target(root, path)
            before = (
                decode_text(target.read_bytes())
                if target.is_file()
                else ""
            )
            if name == "write_file":
                after = arguments.get("content") if isinstance(arguments.get("content"), str) else ""
            else:
                old_text = arguments.get("old_text")
                new_text = arguments.get("new_text")
                after = before.replace(old_text, new_text, 1)
            diff = "".join(difflib.unified_diff(before.splitlines(True), after.splitlines(True), f"a/{path}", f"b/{path}"))
            kind, summary = "patch", f"{path} 파일 변경"
            details = {"path": path, "diff": diff[:100_000], "bytes": len(after.encode())}
        elif name == "create_directory":
            path = str(arguments.get("path") or "")
            kind, summary = "patch", f"{path} 폴더 생성"
            details = {"path": path}
        elif name == "move_path":
            source = str(arguments.get("source") or "")
            destination = str(arguments.get("destination") or "")
            kind, summary = "patch", f"{source} → {destination} 이동"
            details = {"path": f"{source} → {destination}"}
        elif name == "delete_path":
            path = str(arguments.get("path") or "")
            target = self.safe_entry_target(root, path, must_exist=True)
            before = target.read_bytes() if target.is_file() else b""
            diff = deleted_file_diff(path, before) if target.is_file() else ""
            kind, summary = "patch", f"{path} 삭제"
            details = {"path": path, "diff": diff[:100_000]}
        elif name == "run_command":
            argv = arguments.get("argv") if isinstance(arguments.get("argv"), list) else []
            kind, summary = "command", "명령 실행: " + " ".join(str(item) for item in argv)
            details = {
                "argv": argv,
                "cwd": str(arguments.get("cwd") or "."),
                "timeout_s": min(max(int(arguments.get("timeout_seconds") or 120), 1), 300),
            }
        elif name in REPORT_TOOL_NAMES:
            path = str(arguments.get("path") or "")
            kind, summary = "artifact", f"{path} 생성"
            details = {"path": path, "format": REPORT_EXTENSIONS.get(name, "")}
        else:
            kind, summary = "command", f"{name} 도구 실행"
            details = {"name": name, "arguments": arguments}
        created_at = now()
        expires_at = (datetime.now(UTC) + timedelta(minutes=30)).isoformat()
        row = {
            "id": approval_id, "run_id": run_id, "tool_call_id": tool_id, "kind": kind,
            "summary": summary, "payload_hash": request_hash(payload), "status": "pending",
            "expires_at": expires_at, "payload_json": json.dumps(payload, ensure_ascii=False),
            "details_json": json.dumps(details, ensure_ascii=False), "created_at": created_at, "decided_at": None,
        }
        self.db.execute("INSERT INTO approvals VALUES(?,?,?,?,?,?,?,?,?,?,?,?)", tuple(row.values()))
        future = asyncio.get_running_loop().create_future()
        self.approval_waiters[approval_id] = future
        approval = self.approval_view(row)
        self.set_status(run_id, "awaiting_approval")
        self.append_event(run_id, "approval.requested", {"approval": approval})
        try:
            return await asyncio.wait_for(future, timeout=1800)
        except TimeoutError:
            self.db.execute("UPDATE approvals SET status='expired', decided_at=? WHERE id=?", (now(), approval_id))
            expired = self.db.one("SELECT * FROM approvals WHERE id=?", (approval_id,))
            if expired:
                self.append_event(run_id, "approval.resolved", {"approval": self.approval_view(expired)})
            return "deny"
        finally:
            self.approval_waiters.pop(approval_id, None)
            current = self.db.one("SELECT status FROM runs WHERE id=?", (run_id,))
            if current and current["status"] == "awaiting_approval":
                self.set_status(run_id, "running")

    def decide_approval(self, approval_id: str, decision: str, payload_hash: str) -> dict[str, Any]:
        row = self.db.one("SELECT * FROM approvals WHERE id=?", (approval_id,))
        if not row:
            raise ApiProblem(404, "APPROVAL_NOT_FOUND", "Approval was not found.")
        if row["payload_hash"] != payload_hash:
            raise ApiProblem(409, "APPROVAL_CONFLICT", "Approval payload changed. Refresh before deciding.")
        if row["status"] != "pending":
            return self.approval_view(row)
        status = "approved" if decision == "approve" else "denied"
        self.db.execute("UPDATE approvals SET status=?, decided_at=? WHERE id=?", (status, now(), approval_id))
        updated = self.db.one("SELECT * FROM approvals WHERE id=?", (approval_id,)) or row
        approval = self.approval_view(updated)
        self.append_event(row["run_id"], "approval.resolved", {"approval": approval})
        future = self.approval_waiters.get(approval_id)
        if future and not future.done():
            future.set_result(decision)
        return approval

    async def execute_run(self, run_id: str) -> None:
        try:
            run = self.db.one("SELECT * FROM runs WHERE id=?", (run_id,))
            if run is None:
                return
            request = json.loads(run["request_json"])
            session = self.db.one("SELECT workspace_id FROM sessions WHERE id=?", (run["session_id"],)) or {}
            key = ("session", run["session_id"]) if simple_lookup(request) else (
                "workspace", request.get("workspace_id") or session.get("workspace_id") or ""
            )
            # Edits in one workspace remain serialized; approvals no longer block unrelated work.
            async with self.workspace_slots.setdefault(key, asyncio.Lock()):
                self.set_status(run_id, "running")
                self.append_event(run_id, "progress", {"phase": "processing", "message": "요청을 처리하고 있습니다."})
                run = self.db.one("SELECT * FROM runs WHERE id=?", (run_id,))
                if run is None:
                    return
                answer = await self.agent_response(run)
                message = {"id": new_id(), "role": "assistant", "content": answer, "status": "complete"}
                ordinal = self.db.one(
                    "SELECT COALESCE(MAX(ordinal),0)+1 AS ordinal FROM messages WHERE run_id=?",
                    (run_id,),
                )
                self.db.execute("INSERT INTO messages VALUES(?,?,?,?,?,?)", (message["id"], run_id, "assistant", answer, "complete", int(ordinal["ordinal"])))
                self.append_event(run_id, "assistant.completed", {"message": message})
                final = self.set_status(run_id, "succeeded")
                snapshot = self.snapshot(run_id)
                artifacts = snapshot["artifacts"]
                verification_tools = [
                    tool for tool in snapshot["tools"] if tool.get("verification")
                ]
                verification = (
                    "passed" if verification_tools[-1]["status"] == "succeeded" else "failed"
                ) if verification_tools else "not_run"
                self.append_event(run_id, "run.finished", {"run": final, "summary": answer, "verification": {"status": verification, "artifact_ids": [item["id"] for item in artifacts]}})
        except asyncio.CancelledError:
            for approval in self.db.many("SELECT * FROM approvals WHERE run_id=? AND status='pending'", (run_id,)):
                self.db.execute("UPDATE approvals SET status='expired', decided_at=? WHERE id=?", (now(), approval["id"]))
                updated = self.db.one("SELECT * FROM approvals WHERE id=?", (approval["id"],))
                if updated:
                    self.append_event(run_id, "approval.resolved", {"approval": self.approval_view(updated)})
            final = self.set_status(run_id, "cancelled", "cancelled_by_user")
            self.append_event(run_id, "run.finished", {"run": final, "summary": "작업이 취소되었습니다.", "verification": {"status": "not_run", "artifact_ids": []}})
            raise
        except Exception as error:
            detail = str(error) or error.__class__.__name__
            provider_errors = (
                ProviderCapabilityError,
                ProviderConfigurationError,
                ProviderHTTPError,
                ProviderProtocolError,
                ProviderResponseStopped,
            )
            code = (
                error.code
                if isinstance(error, ApiProblem)
                else error.code
                if isinstance(error, provider_errors)
                else "MODEL_TIMEOUT"
                if isinstance(error, httpx.TimeoutException)
                else "MODEL_UNAVAILABLE"
                if isinstance(error, httpx.HTTPError)
                else "RUN_FAILED"
            )
            if isinstance(error, ApiProblem):
                detail = error.message
            if code in PUBLIC_MODEL_ERRORS:
                detail = PUBLIC_MODEL_ERRORS[code]
            elif not isinstance(error, ApiProblem):
                code, detail = "SERVICE_UNAVAILABLE", "현재 작업 서비스를 사용할 수 없습니다. 잠시 후 다시 시도해 주세요."
            retryable = bool(getattr(error, "retryable", False)) or code in {"MODEL_TIMEOUT", "MODEL_UNAVAILABLE", "MODEL_PROTOCOL", "MODEL_RATE_LIMIT", "SERVICE_UNAVAILABLE"}
            self.append_event(run_id, "run.error", {"error": {"code": code, "message": detail, "retryable": retryable}})
            final = self.set_status(run_id, "failed", "run_error")
            self.append_event(run_id, "run.finished", {"run": final, "summary": "작업을 완료하지 못했습니다.", "verification": {"status": "not_run", "artifact_ids": []}})
        finally:
            self.tasks.pop(run_id, None)
            self.steer_queues.pop(run_id, None)
            await self.browser.close(run_id)

    async def agent_response(self, run: dict[str, Any]) -> str:
        request = json.loads(run["request_json"])
        session = self.db.one("SELECT workspace_id FROM sessions WHERE id=?", (run["session_id"],))
        workspace_id = request.get("workspace_id") or (session["workspace_id"] if session else "") or ""
        root = self.workspace_path(workspace_id)
        attachment_context = self.run_attachment_context(run["id"])
        excerpts: list[str] = []
        for path in ([] if simple_lookup(request) else request["context_paths"]):
            try:
                data = self.read_file(workspace_id, path, 1, 240)
            except ApiProblem:
                continue
            excerpts.append(f"## {data['path']}\n{data['content'][:12000]}")
        if self._model_provider != "local" or self._model_base_url:
            return await self.run_model_tools(
                run["id"], workspace_id, root, request, excerpts, attachment_context
            )
        listed = ", ".join(path for path in request["context_paths"]) or "선택한 파일 없음"
        if request["mode"] == "act":
            raise ApiProblem(422, "SERVICE_UNAVAILABLE", "현재 작업 서비스를 준비할 수 없습니다. 잠시 후 다시 시도해 주세요.")
        return f"요청을 기록했습니다. 선택된 컨텍스트: {listed}.\n\n{request['prompt']}"

    def model_tools(self, mode: str) -> list[dict[str, Any]]:
        tools = [
            {"type": "function", "function": {"name": "list_files", "description": "List workspace files. Use this before guessing paths.", "parameters": {"type": "object", "properties": {"pattern": {"type": "string", "description": "A glob such as **/*.py"}}, "additionalProperties": False}}},
            {"type": "function", "function": {"name": "search_text", "description": "Search text in workspace files and return path, line and matching text.", "parameters": {"type": "object", "properties": {"query": {"type": "string"}, "pattern": {"type": "string"}, "literal": {"type": "boolean", "default": True}}, "required": ["query"], "additionalProperties": False}}},
            {"type": "function", "function": {"name": "read_file", "description": "Read a UTF-8 text file from the workspace. Each line is returned as '<line number><TAB><text>'; the number and tab are not part of the file, so never include them in old_text or content. Large files are returned in windows: use total_lines and next_start_line, and pass start_line/end_line to read only the range you need.", "parameters": {"type": "object", "properties": {"path": {"type": "string"}, "start_line": {"type": "integer", "minimum": 1}, "end_line": {"type": "integer", "minimum": 1}}, "required": ["path"], "additionalProperties": False}}},
            {"type": "function", "function": {"name": "git_status", "description": "Read concise git working-tree status.", "parameters": {"type": "object", "properties": {}, "additionalProperties": False}}},
            {"type": "function", "function": {"name": "git_diff", "description": "Read the current unstaged git diff, optionally limited to one path.", "parameters": {"type": "object", "properties": {"path": {"type": "string"}}, "additionalProperties": False}}},
        ]
        tools.extend(GENERAL_TOOL_DEFINITIONS)
        browser_tool = copy.deepcopy(BROWSER_TOOL_SCHEMA)
        if mode != "act":
            browser_tool["function"]["parameters"]["properties"]["action"]["enum"] = [
                "open_url",
                "read_page",
            ]
        tools.append(browser_tool)
        if mode == "act":
            tools.extend([
                {"type": "function", "function": {"name": "write_file", "description": "Create or replace one workspace-relative UTF-8 text file. For an existing file, first read it and pass its sha256 as expected_sha256.", "parameters": {"type": "object", "properties": {"path": {"type": "string"}, "content": {"type": "string"}, "expected_sha256": {"type": "string", "minLength": 64, "maxLength": 64}}, "required": ["path", "content"], "additionalProperties": False}}},
                {"type": "function", "function": {"name": "apply_patch", "description": "Replace one exact, unique text block in an existing UTF-8 file. Include enough surrounding text to make old_text unique and pass the sha256 returned by read_file.", "parameters": {"type": "object", "properties": {"path": {"type": "string"}, "old_text": {"type": "string", "minLength": 1}, "new_text": {"type": "string"}, "expected_sha256": {"type": "string", "minLength": 64, "maxLength": 64}}, "required": ["path", "old_text", "new_text", "expected_sha256"], "additionalProperties": False}}},
                {"type": "function", "function": {"name": "create_directory", "description": "Create one workspace-relative directory whose parent already exists.", "parameters": {"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"], "additionalProperties": False}}},
                {"type": "function", "function": {"name": "move_path", "description": "Move or rename one workspace-relative file or directory without overwriting.", "parameters": {"type": "object", "properties": {"source": {"type": "string"}, "destination": {"type": "string"}}, "required": ["source", "destination"], "additionalProperties": False}}},
                {"type": "function", "function": {"name": "delete_path", "description": "Delete one file up to 2 MB or an empty directory. Files require the byte-level sha256 returned by read_file; non-empty directories are refused.", "parameters": {"type": "object", "properties": {"path": {"type": "string"}, "expected_sha256": {"type": "string", "minLength": 64, "maxLength": 64}}, "required": ["path"], "additionalProperties": False}}},
                {"type": "function", "function": {"name": "run_command", "description": "Run an allowed argv command without a shell. Set cwd for repositories whose build or tests live below the workspace root. Use the returned stdout/stderr diagnostics and rerun failed verification.", "parameters": {"type": "object", "properties": {"argv": {"type": "array", "items": {"type": "string"}, "minItems": 1, "maxItems": 32}, "cwd": {"type": "string", "description": "Workspace-relative working directory; defaults to ."}, "timeout_seconds": {"type": "integer", "minimum": 1, "maximum": 300}}, "required": ["argv"], "additionalProperties": False}}},
            ])
            tools.extend(REPORT_TOOL_DEFINITIONS)
        return tools

    async def connected_mcp_tools(
        self, run_id: str, used_names: set[str]
    ) -> tuple[list[dict[str, Any]], dict[str, tuple[dict[str, Any], str]]]:
        definitions: list[dict[str, Any]] = []
        bindings: dict[str, tuple[dict[str, Any], str]] = {}
        for server in self.integration_settings.list_mcp_servers():
            # `enabled` is persistent authorization to launch the configured canonical
            # executable. A same-path binary replacement cannot be detected here; every
            # discovered MCP tool call still requires a separate approval.
            if not server["enabled"]:
                continue
            try:
                client = (
                    self.mcp
                    if server["transport"] == "streamable_http"
                    else self.stdio_mcp
                )
                remote_tools = await client.list_tools(server)
                additions, server_bindings = model_tool_definitions(
                    server, remote_tools, used_names
                )
                definitions.extend(additions)
                bindings.update(server_bindings)
            except (McpProtocolError, httpx.HTTPError, ValueError) as error:
                self.append_event(
                    run_id,
                    "progress",
                    {
                        "phase": "mcp",
                        "message": (
                            f"MCP server {server['name']} is unavailable: {str(error)[:500]}"
                        ),
                    },
                )
        return definitions, bindings

    async def run_model_tools(
        self,
        run_id: str,
        workspace_id: str,
        root: Path,
        request: dict[str, Any],
        excerpts: list[str],
        attachment_context: dict[str, Any] | None = None,
    ) -> str:
        mode = request["mode"]
        provider = self._active_model_provider()
        system = self.system_prompt()
        context = "\n\n".join(excerpts)
        user = f"User request:\n{request['prompt']}"
        lookup = simple_lookup(request)
        if lookup:
            clock = get_current_datetime(self.settings.default_timezone)
            user += f"\nVerified runtime clock: {clock['datetime']} ({clock['timezone']}), {clock['day_of_week']}."
            user += "\nUse this time directly. For current weather, use web_search with read_pages=true."
        if request.get("goal"):
            user += f"\n\n{GOAL_INSTRUCTIONS}"
        goal_continuations = 0
        if context:
            user += f"\n\nSelected file contents:\n{context}"
        if attachment_context and attachment_context["items"]:
            user += f"\n\n{attachment_context['content']}"
        media_blocks = attachment_media_blocks(
            attachment_context["items"] if attachment_context else []
        )
        tools = self.model_tools(mode)
        if lookup:
            tools = [tool for tool in tools if tool["function"]["name"] in GENERAL_TOOL_NAMES | {"browser"}]
        used_names = {tool["function"]["name"] for tool in tools}
        mcp_tools, mcp_bindings = (
            await self.connected_mcp_tools(run_id, used_names)
            if mode == "act" and not lookup
            else ([], {})
        )
        tools.extend(mcp_tools)
        requested_output = min(int(request.get("max_output_tokens", 32_768)), 32_768)
        context_tokens = self.model_context_tokens(provider)
        input_limit = max(
            1_024,
            context_tokens
            - min(requested_output, HISTORY_OUTPUT_RESERVE_TOKENS)
            - CONTEXT_HEADROOM_TOKENS,
        )
        usage_total = {"input_tokens": 0, "output_tokens": 0, "model_calls": 0, "tool_calls": 0, "context_input_tokens": 0, "estimated": False}
        session = self.db.one(
            "SELECT sessions.* FROM sessions JOIN runs ON runs.session_id=sessions.id WHERE runs.id=?",
            (run_id,),
        )
        history = load_session_history(self.db, session["id"], exclude_run_id=run_id) if session else []
        persisted_summary = str(session.get("summary") or "") if session else ""
        summary_through = session.get("summary_through_run_id") if session else None
        if summary_through:
            last_summary_index = next(
                (index for index in range(len(history) - 1, -1, -1) if history[index].get("run_id") == summary_through),
                -1,
            )
            if last_summary_index >= 0:
                history = history[last_summary_index + 1 :]
        session_context = assemble_model_context(
            system=system,
            current_user=user,
            history=history,
            input_token_budget=max(8_000, int(input_limit * 0.9)),
            persisted_summary=persisted_summary,
            tools=tools,
        )
        if session_context.needs_compaction and session:
            self.append_event(run_id, "progress", {"phase": "compacting", "message": "오래된 대화를 요약해 세션 기억을 갱신하고 있습니다."})
            try:
                summary_request = compaction_messages(
                    session_context.compactable, persisted_summary
                )
                summary_message, summary_usage = await self.model_turn(
                    summary_request,
                    [],
                    min(4_096, request["max_output_tokens"]),
                    "low",
                    None,
                    None,
                    provider,
                )
                prompt_tokens = int(
                    (summary_usage or {}).get("prompt_tokens")
                    or (summary_usage or {}).get("input_tokens")
                    or estimated_tokens({"messages": summary_request, "tools": []})
                )
                output_tokens = int(
                    (summary_usage or {}).get("completion_tokens")
                    or (summary_usage or {}).get("output_tokens")
                    or estimated_tokens(summary_message)
                )
                usage_total["input_tokens"] += prompt_tokens
                usage_total["output_tokens"] += output_tokens
                usage_total["model_calls"] += 1
                usage_total["context_input_tokens"] = prompt_tokens
                usage_total["estimated"] = not bool(summary_usage)
                self.append_event(run_id, "usage.updated", {"usage": usage_total.copy()})
                updated_summary = str(summary_message.get("content") or "").strip()
                if updated_summary:
                    summary_through = session_context.compactable[-1].get("run_id")
                    self.db.execute(
                        "UPDATE sessions SET summary=?, summary_through_run_id=?, summary_updated_at=? WHERE id=?",
                        (updated_summary, summary_through, now(), session["id"]),
                    )
                    persisted_summary = updated_summary
            except Exception:
                self.append_event(run_id, "progress", {"phase": "compacting", "message": "대화 요약을 갱신하지 못해 저장된 요약과 최근 대화로 계속합니다."})
            session_context = assemble_model_context(
                system=system,
                current_user=user,
                history=session_context.recent,
                input_token_budget=max(8_000, int(input_limit * 0.9)),
                persisted_summary=persisted_summary,
                tools=tools,
            )
        messages = session_context.messages
        active_run_start = len(messages) - 1
        continued_output: list[str] = []
        empty_output_continuations = 0
        last_observation: tuple[str, str, str] | None = None
        repeated_observations = 0
        known_sha: dict[str, str] = {}
        tool_results: dict[str, tuple[str, dict[str, Any]]] = {}
        work_log: list[str] = []
        unverified_paths: list[str] = []
        verify_nudged = False
        pre_nudge_final = ""
        calls_since_nudge = 0
        # Ratio of provider-reported prompt tokens to our byte-based estimate, so the
        # input budget is not cut short by an estimate that runs high for code.
        token_scale = 1.0
        read_only_streak = 0
        # Stalling is scored, not just counted: a read-only turn whose thinking was cut
        # off, or that re-read ranges still in context, costs minutes and adds nothing.
        stall_score = 0
        stall_level = 0
        hurry = False
        withhold_reads = False
        force_final = False
        intact_reads: dict[str, tuple[str, str, int, int]] = {}
        turn = 0
        while True:
            if turn >= MAX_AGENT_TURNS:
                raise ApiProblem(
                    422,
                    "AGENT_TURN_LIMIT",
                    "작업이 허용된 처리 횟수 안에 완료되지 않았습니다.",
                )
            messages.extend(self.drain_steers(run_id))
            messages, compacted, active_run_start = self.compact_messages(
                messages, tools, int(input_limit / token_scale), active_run_start, work_log
            )
            estimated_input = estimated_tokens({"messages": messages, "tools": tools})
            if compacted:
                self.append_event(run_id, "progress", {"phase": "compacting", "message": "컨텍스트 한도에 맞게 완료된 이전 도구 결과를 줄였습니다."})
            self.append_event(run_id, "progress", {"phase": "processing", "message": f"작업을 계속 진행하고 있습니다. ({turn + 1})"})
            if force_final:
                turn_tools_offered: list[dict[str, Any]] = []
            elif withhold_reads:
                turn_tools_offered = [tool for tool in tools if tool["function"]["name"] not in READ_ONLY_TOOLS]
            else:
                turn_tools_offered = tools
            # Once thinking was cut off while only reading, keep later turns of the same
            # streak on the small budget instead of paying for another cut-off analysis.
            turn_effort = "low" if hurry else request["reasoning_effort"]
            for attempt in range(MAX_MODEL_TURN_RETRIES + 1):
                try:
                    message, usage = await self.model_turn(
                        with_attachment_media(messages, media_blocks),
                        turn_tools_offered,
                        self.model_output_tokens(provider, messages, tools, requested_output, token_scale),
                        turn_effort,
                        run_id,
                        f"stream-{turn}-{attempt}",
                        provider,
                    )
                    break
                except (ProviderHTTPError, ProviderProtocolError, httpx.TimeoutException) as error:
                    retryable = isinstance(error, httpx.TimeoutException) or bool(
                        getattr(error, "retryable", False)
                    )
                    if not retryable or attempt >= MAX_MODEL_TURN_RETRIES:
                        raise
                    self.append_event(
                        run_id,
                        "progress",
                        {
                            "phase": "retrying",
                            "message": f"모델 연결이 끊겨 같은 지점에서 자동으로 다시 시도합니다. ({attempt + 1}/{MAX_MODEL_TURN_RETRIES})",
                        },
                    )
                    await asyncio.sleep(2**attempt)
            output_truncated = bool(message.pop("_output_truncated", False))
            reasoning_tokens = int(((usage or {}).get("completion_tokens_details") or {}).get("reasoning_tokens") or 0)
            if not reasoning_tokens:
                # Not every vLLM build reports reasoning tokens; fall back to the text length.
                reasoning_tokens = len(str(message.get("reasoning_content") or "")) // 3
            thinking_cut = provider.name == "local" and provider.model_id != self.settings.flash_model_id and reasoning_tokens >= local_thinking_budget(
                turn_effort,
                self.model_output_tokens(provider, messages, tools, requested_output, token_scale),
            ) - 8
            calls = message.get("tool_calls") or []
            for call in calls:
                if not call.get("id"):
                    call["id"] = new_id()
            prompt_tokens = int((usage or {}).get("prompt_tokens") or (usage or {}).get("input_tokens") or estimated_tokens({"messages": messages, "tools": tools}))
            output_tokens = int((usage or {}).get("completion_tokens") or (usage or {}).get("output_tokens") or estimated_tokens(message))
            if usage and not media_blocks:
                token_scale = min(1.0, max(0.75, prompt_tokens / estimated_input * 1.08))
            usage_total["input_tokens"] += prompt_tokens
            usage_total["output_tokens"] += output_tokens
            usage_total["model_calls"] += 1
            usage_total["tool_calls"] += len(calls)
            usage_total["context_input_tokens"] = prompt_tokens
            usage_total["estimated"] = usage_total["estimated"] or not bool(usage)
            self.append_event(run_id, "usage.updated", {"usage": usage_total.copy()})
            stored_message = {key: value for key, value in message.items() if key in {"role", "content", "tool_calls", "reasoning_content", "_provider_response_id", "_anthropic_content"}}
            has_partial_state = any(
                stored_message.get(key)
                for key in ("content", "tool_calls", "reasoning_content", "_provider_response_id", "_anthropic_content")
            )
            if not output_truncated or has_partial_state:
                messages.append(stored_message)
            if output_truncated:
                if message.get("content"):
                    continued_output.append(public_model_text(message["content"]))
                if has_partial_state:
                    empty_output_continuations = 0
                    continuation = "Continue from the previous response. Do not repeat completed work."
                else:
                    empty_output_continuations += 1
                    if empty_output_continuations > MAX_EMPTY_OUTPUT_CONTINUATIONS:
                        raise ApiProblem(
                            422,
                            "OUTPUT_TRUNCATED",
                            "모델이 출력 없이 토큰 한도에 반복 도달해 작업을 이어갈 수 없습니다.",
                        )
                    continuation = (
                        "The previous turn used its output budget before emitting a response. "
                        "Continue the same task now, producing the next tool call or final answer without repeating completed work."
                    )
                messages.append({"role": "user", "content": continuation})
                turn += 1
                continue
            if not calls:
                steered = self.drain_steers(run_id)
                if steered:
                    messages.extend(steered)
                    turn += 1
                    continue
                final = public_model_text(message.get("content"))
                if request.get("goal") and GOAL_DONE_MARK not in final and goal_continuations < MAX_GOAL_CONTINUATIONS:
                    goal_continuations += 1
                    self.append_event(run_id, "progress", {"phase": "processing", "message": f"목표가 아직 확인되지 않아 계속 진행합니다. ({goal_continuations}/{MAX_GOAL_CONTINUATIONS})"})
                    if final:
                        continued_output.append(final)
                    messages.append({"role": "user", "content": GOAL_CONTINUE})
                    turn += 1
                    continue
                if mode == "act" and unverified_paths and not verify_nudged:
                    verify_nudged = True
                    pre_nudge_final = final.replace(GOAL_DONE_MARK, "").rstrip()
                    self.append_event(run_id, "progress", {"phase": "processing", "message": "변경한 코드의 검증 실행 여부를 확인하고 있습니다."})
                    messages.append({"role": "user", "content": VERIFY_NUDGE.format(paths=", ".join(unverified_paths[:8]))})
                    turn += 1
                    continue
                final = final.replace(GOAL_DONE_MARK, "").rstrip()
                if verify_nudged and not calls_since_nudge and pre_nudge_final and len(final) < len(pre_nudge_final):
                    final = f"{pre_nudge_final}\n\n{final}".rstrip()
                return "\n\n".join(
                    item for item in [*continued_output, final] if item
                ) or "작업은 완료되었지만 결과 요약을 받지 못했습니다."

            def skip_remaining_calls(start: int, current: dict[str, Any]) -> None:
                skipped = {
                    "ok": False,
                    "skipped": True,
                    "error": "Skipped because newer user instructions arrived before execution.",
                }
                for index in range(start, len(calls)):
                    pending_call = calls[index]
                    function = pending_call.get("function") or {}
                    if index == start:
                        pending_tool = current
                    else:
                        raw = function.get("arguments") or "{}"
                        try:
                            args = raw if isinstance(raw, dict) else json.loads(raw)
                        except (TypeError, json.JSONDecodeError):
                            args = {}
                        pending_tool = {
                            "id": str(pending_call["id"]),
                            "name": str(function.get("name") or "unknown"),
                            "args": args if isinstance(args, dict) else {},
                            "status": "pending",
                            "artifact_id": None,
                            "exit_code": None,
                        }
                    pending_tool["status"] = "denied"
                    pending_tool["result_summary"] = compact_tool_result(skipped)
                    self.append_event(run_id, "tool.updated", {"tool": pending_tool})
                    messages.append(
                        {
                            "role": "tool",
                            "tool_call_id": str(pending_call["id"]),
                            "content": json.dumps(skipped, ensure_ascii=False),
                        }
                    )

            steer_preempted = False
            turn_tools: list[str] = []
            fresh_reads = 0
            for call_index, call in enumerate(calls):
                tool_id = str(call["id"])
                function = call.get("function") or {}
                name = str(function.get("name") or "unknown")
                turn_tools.append(name)
                try:
                    raw_arguments = function.get("arguments") or "{}"
                    arguments = raw_arguments if isinstance(raw_arguments, dict) else json.loads(raw_arguments)
                    if not isinstance(arguments, dict):
                        raise ValueError("Tool arguments must be a JSON object.")
                except (TypeError, ValueError):
                    arguments = {}
                    result = {"ok": False, "error": "Tool arguments were not valid JSON."}
                else:
                    result = None
                identity = request_hash({"name": name, "arguments": arguments})
                previous = tool_results.get(tool_id)
                if previous:
                    result = previous[1].copy() if previous[0] == identity else {"ok": False, "error": "Tool call ID was reused with different arguments."}
                tool = {"id": tool_id, "name": name, "args": arguments, "status": "pending", "artifact_id": None, "exit_code": None}
                self.append_event(run_id, "tool.updated", {"tool": tool})
                steered = self.drain_steers(run_id)
                if steered:
                    skip_remaining_calls(call_index, tool)
                    messages.extend(steered)
                    steer_preempted = True
                    break
                mutations = FILE_MUTATION_TOOLS | {"run_command"} | REPORT_TOOL_NAMES
                if result is None and (force_final or (withhold_reads and name in READ_ONLY_TOOLS)):
                    result = {"ok": False, "error": "This tool is unavailable this turn. Make the change or answer the user."}
                if result is None and name not in {item["function"]["name"] for item in turn_tools_offered}:
                    result = {"ok": False, "error": "This tool is not available for the current request."}
                if result is None and name == "browser":
                    try:
                        BrowserToolRequest.from_dict(arguments)
                    except ValueError as error:
                        result = {"ok": False, "error": str(error)}
                if verify_nudged:
                    calls_since_nudge += 1
                if result is None and mode == "act" and name in FILE_MUTATION_TOOLS and isinstance(arguments, dict):
                    self.prepare_mutation(name, arguments, root, known_sha)
                if result is None and mode == "act" and name in mutations:
                    invalid = self.mutation_error(name, arguments, root)
                    if invalid:
                        result = {"ok": False, "error": invalid}
                if result is None and name in REPORT_TOOL_NAMES:
                    duplicate = self.duplicate_report_error(run_id, name, arguments, root)
                    if duplicate:
                        result = {"ok": False, "error": duplicate}
                if result is None:
                    policy = self.tool_permission_decision(name, arguments)
                    if policy == PermissionDecision.DENY:
                        result = {"ok": False, "error": "This action is blocked by the permission policy."}
                        tool["status"] = "denied"
                    elif policy == PermissionDecision.ASK:
                        tool["status"] = "awaiting_approval"
                        self.append_event(run_id, "tool.updated", {"tool": tool})
                        decision = await self.request_approval(run_id, tool_id, name, arguments, root)
                        if decision != "approve":
                            result = {"ok": False, "error": "The user denied this action."}
                            tool["status"] = "denied"
                steered = self.drain_steers(run_id)
                if steered:
                    skip_remaining_calls(call_index, tool)
                    messages.extend(steered)
                    steer_preempted = True
                    break
                if result is None:
                    tool["status"] = "running"
                    self.append_event(run_id, "tool.updated", {"tool": tool})
                    try:
                        result = await self.execute_tool(
                            run_id,
                            workspace_id,
                            root,
                            mode,
                            tool,
                            arguments,
                            mcp_bindings.get(name),
                        )
                        tool["status"] = "succeeded" if result.get("ok", True) else "failed"
                        tool["exit_code"] = result.get("exit_code")
                        tool["artifact_id"] = result.get("artifact_id")
                        tool["verification"] = bool(result.get("verification"))
                    except ApiProblem as error:
                        result = {"ok": False, "error": error.message, "code": error.code}
                        tool["status"] = "failed"
                    except Exception as error:
                        result = {"ok": False, "error": str(error)}
                        tool["status"] = "failed"
                else:
                    if tool["status"] != "denied":
                        tool["status"] = "succeeded" if previous and result.get("ok", True) else "failed"
                if not previous:
                    tool_results[tool_id] = (identity, result.copy())
                tool["result_summary"] = compact_tool_result(result)
                self.append_event(run_id, "tool.updated", {"tool": tool})
                if isinstance(arguments, dict):
                    touched = str(arguments.get("path") or "")
                    succeeded = bool(result.get("ok", True))
                    if succeeded and touched and isinstance(result.get("sha256"), str) and name in {"read_file", "apply_patch", "write_file"}:
                        known_sha[touched] = result["sha256"]
                    if succeeded and name in {"apply_patch", "write_file"} and Path(touched).suffix.lower() in CODE_EXTENSIONS:
                        if touched not in unverified_paths:
                            unverified_paths.append(touched)
                    if name == "run_command" and not previous and succeeded and result.get("verification"):
                        unverified_paths.clear()
                    entry = self.work_log_entry(name, arguments, result)
                    if entry in work_log:
                        work_log.remove(entry)
                    work_log.append(entry)
                    del work_log[:-40]
                model_result = result.copy()
                for large_field in ("output", "diff", "stdout", "stderr"):
                    value = model_result.get(large_field)
                    if isinstance(value, str) and len(value) > 16_000:
                        model_result[large_field] = value[:8_000] + "\n... truncated for model context ...\n" + value[-8_000:]
                        model_result["truncated"] = True
                covered = False
                if name == "read_file" and result.get("ok", True) and isinstance(result.get("sha256"), str) and isinstance(result.get("end_line"), int):
                    span = (str(result.get("path")), result["sha256"], int(result.get("start_line") or 1), result["end_line"])
                    in_context = {
                        str(item.get("tool_call_id")): item
                        for item in messages
                        if item.get("role") == "tool" and COMPACTED_MARK not in str(item.get("content"))
                    }
                    for earlier_id, earlier in list(intact_reads.items()):
                        if earlier_id not in in_context:
                            del intact_reads[earlier_id]
                        elif earlier[:2] == span[:2] and earlier[2] <= span[2] and earlier[3] >= span[3]:
                            covered = True
                        elif earlier[:2] == span[:2] and span[2] <= earlier[2] and span[3] >= earlier[3]:
                            # The new read contains the older one: keep a single copy in context.
                            in_context[earlier_id]["content"] = json.dumps(
                                {"ok": True, "path": span[0], "superseded": f"Lines {earlier[2]}-{earlier[3]} are included in a later read_file result."}
                            )
                            del intact_reads[earlier_id]
                    if covered:
                        # A second copy would only push the context toward compaction.
                        model_result.pop("content", None)
                        model_result["note"] = (
                            f"Lines {span[2]}-{span[3]} of this unchanged file are already in your context from an "
                            "earlier read_file result. Use that copy; do not read this range again."
                        )
                    else:
                        intact_reads[tool_id] = span
                if name in READ_ONLY_TOOLS and not covered:
                    fresh_reads += 1
                messages.append({"role": "tool", "tool_call_id": tool_id, "content": json.dumps(model_result, ensure_ascii=False)})
                observation = (
                    name,
                    json.dumps(arguments, ensure_ascii=False, sort_keys=True, separators=(",", ":")),
                    json.dumps(model_result, ensure_ascii=False, sort_keys=True, separators=(",", ":")),
                )
                repeated_observations = repeated_observations + 1 if observation == last_observation else 1
                last_observation = observation
                if repeated_observations >= 3:
                    raise ApiProblem(422, "REPEATED_TOOL_CALL", "The model repeated the same tool call without making progress.")
            if steer_preempted:
                last_observation = None
                repeated_observations = 0
            # A small model can circle a vague task indefinitely: think, read one more
            # range, repeat. After several read-only turns, make it commit or ask.
            withhold_reads = force_final = False
            if set(turn_tools) <= READ_ONLY_TOOLS and not steer_preempted:
                read_only_streak += 1
                stall_score += 1 + int(thinking_cut) + int(not fresh_reads)
                hurry = hurry or thinking_cut
            else:
                read_only_streak = stall_score = stall_level = 0
                hurry = False
            stalled = mode == "act" and stall_score // STALL_TURNS > stall_level
            if thinking_cut and calls and not stalled and not steer_preempted:
                messages.append({"role": "user", "content": THINKING_CUT_NOTE})
            if stalled:
                stall_level += 1
                if stall_level == 1:
                    self.append_event(run_id, "progress", {"phase": "processing", "message": "읽기만 반복하고 있어 결정을 내리도록 요청했습니다."})
                    messages.append({"role": "user", "content": STALL_NUDGE.format(
                        turns=read_only_streak,
                        log="\n".join(f"- {entry}" for entry in work_log if entry.startswith(("read ", "searched "))) or "- (nothing)",
                    )})
                elif stall_level == 2:
                    withhold_reads = True
                    self.append_event(run_id, "progress", {"phase": "processing", "message": "읽기가 계속되어 다음 턴은 수정 또는 답변만 하도록 제한했습니다."})
                    messages.append({"role": "user", "content": STALL_WITHHOLD_NOTE})
                else:
                    force_final = True
                    self.append_event(run_id, "progress", {"phase": "processing", "message": "진전이 없어 조사를 멈추고 지금까지의 결과를 정리하도록 했습니다."})
                    messages.append({"role": "user", "content": STALL_FINAL_NOTE})
            turn += 1

    def compact_messages(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        input_limit: int,
        active_run_start: int = 1,
        work_log: list[str] | None = None,
    ) -> tuple[list[dict[str, Any]], bool, int]:
        compacted = [dict(item) for item in messages]
        changed = False
        active_run_start = max(1, min(active_run_start, len(compacted) - 1))

        def size() -> int:
            return estimated_tokens({"messages": compacted, "tools": tools})

        if size() <= input_limit:
            return compacted, False, active_run_start
        # Compacting rewrites early messages, which discards the provider's prefix
        # cache. Shrink to a lower target so the next several turns need no compaction.
        goal = int(input_limit * COMPACTION_TARGET_RATIO)
        while size() > goal and active_run_start > 1:
            next_user = next(
                (index for index in range(2, active_run_start + 1) if compacted[index].get("role") == "user"),
                active_run_start,
            )
            del compacted[1:next_user]
            active_run_start -= next_user - 1
            changed = True

        def shorten(index: int, limit: int, label: str, field: str = "content") -> None:
            nonlocal changed
            content = compacted[index].get(field)
            if not isinstance(content, str) or len(content) <= limit:
                return
            half = limit // 2
            compacted[index][field] = (
                content[:half]
                + f"\n\n[{label} {COMPACTED_MARK}\n\n"
                + content[-half:]
            )
            changed = True

        def run_passes(passes: tuple[tuple[str, str, int, str], ...], target: int, end: int) -> None:
            for role, field, limit, label in passes:
                for index in range(active_run_start, end):
                    if size() <= target:
                        return
                    if compacted[index].get("role") == role:
                        shorten(index, limit, label, field)

        # Hidden reasoning from earlier turns is the cheapest thing to lose: the
        # model already acted on it. Spend it before tool output, because cutting
        # file contents makes a coding run re-read the same file over and over.
        assistants = [
            index for index in range(active_run_start, len(compacted))
            if compacted[index].get("role") == "assistant"
        ]
        for limit in (1_000, 0):
            for index in assistants[:-1]:
                if size() <= goal:
                    break
                if limit:
                    shorten(index, limit, "Assistant reasoning", "reasoning_content")
                elif (compacted[index].get("content") or compacted[index].get("tool_calls")) and (
                    compacted[index].pop("reasoning_content", None) is not None
                ):
                    changed = True

        # Toward the lower target, only older rounds are shortened: the newest round
        # holds the files the model is working on right now.
        newest_round = assistants[-1] if assistants else len(compacted)
        run_passes(
            (
                ("tool", "content", 4_000, "Tool output"),
                ("assistant", "content", 4_000, "Assistant output"),
                ("tool", "content", 1_500, "Tool output"),
            ),
            goal,
            newest_round,
        )
        # Still over the hard limit: tighten everything only as much as necessary,
        # oldest messages first, so the next turn keeps a real output allowance.
        run_passes(
            (
                ("tool", "content", 4_000, "Tool output"),
                ("assistant", "content", 4_000, "Assistant output"),
                ("user", "content", 12_000, "User context"),
                ("assistant", "reasoning_content", 2_000, "Assistant reasoning"),
                ("tool", "content", 1_500, "Tool output"),
                ("assistant", "reasoning_content", 500, "Assistant reasoning"),
                ("tool", "content", 500, "Tool output"),
                ("assistant", "content", 1_500, "Assistant output"),
                ("user", "content", 6_000, "User context"),
            ),
            input_limit,
            len(compacted),
        )
        # Last resort: drop whole completed tool rounds of the active run, oldest first,
        # keeping the current user request and the newest round so the model can continue.
        while size() > input_limit:
            rounds = [i for i in range(active_run_start + 1, len(compacted)) if compacted[i].get("role") == "assistant"]
            if len(rounds) < 2:
                break
            start = rounds[0]
            end = start + 1
            while end < len(compacted) and compacted[end].get("role") == "tool":
                end += 1
            del compacted[start:end]
            changed = True
        if changed:
            # What was read, changed and run survives compaction as a short log, so the
            # model does not have to rediscover its own progress.
            content = compacted[active_run_start].get("content")
            if isinstance(content, str):
                note = (
                    "Earlier steps of this run were shortened or dropped to fit the context limit. "
                    "Re-read only the line ranges you still need before patching."
                )
                if work_log:
                    note += " Work log so far:\n" + "\n".join(f"- {entry}" for entry in work_log)
                compacted[active_run_start]["content"] = content.split(CONTEXT_NOTE_MARK, 1)[0] + CONTEXT_NOTE_MARK + note
            # Local compaction diverges from the provider's stored chain. Replay the
            # compacted messages instead of silently restoring the unabridged context.
            for message in compacted:
                message.pop("_provider_response_id", None)
        return compacted, changed, active_run_start

    async def model_turn(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        max_tokens: int,
        effort: str,
        run_id: str | None = None,
        message_id: str | None = None,
        provider: ModelProvider | None = None,
    ) -> tuple[dict[str, Any], dict[str, Any] | None]:
        provider = provider or self._active_model_provider()
        pending_text = ""
        streamed_text = ""
        last_flush = asyncio.get_running_loop().time()
        started = last_flush
        first_text: float | None = None
        first_reasoning: float | None = None

        def on_text(text: str) -> None:
            nonlocal pending_text, streamed_text, last_flush, first_text
            pending_text += text
            streamed_text += text
            current = asyncio.get_running_loop().time()
            if first_text is None:
                first_text = current - started
            if run_id and (len(pending_text.encode()) >= 1_024 or current - last_flush >= 0.1):
                self.append_event(
                    run_id,
                    "assistant.delta",
                    {"message_id": message_id or "stream", "text": pending_text},
                )
                pending_text = ""
                last_flush = current

        last_reasoning_report = last_flush

        def on_reasoning(characters: int) -> None:
            # Hidden reasoning is never shown, but a long silent turn looks hung.
            nonlocal last_reasoning_report, first_reasoning
            current = asyncio.get_running_loop().time()
            if first_reasoning is None:
                first_reasoning = current - started
            if run_id and current - last_reasoning_report >= 10:
                last_reasoning_report = current
                self.append_event(
                    run_id,
                    "progress",
                    {"phase": "reasoning", "message": f"생각하는 중입니다. (약 {max(1, characters // 3):,}토큰)"},
                )

        try:
            async with self.slot:
                return await provider.turn(
                    messages,
                    tools,
                    max_tokens,
                    effort,
                    on_text=on_text,
                    on_reasoning=on_reasoning,
                    client=self.model_client,
                )
        except ProviderOutputTruncated:
            return {
                "role": "assistant",
                "content": streamed_text or None,
                "_output_truncated": True,
            }, None
        except (ProviderHTTPError, ProviderProtocolError) as error:
            if streamed_text and bool(getattr(error, "retryable", False)):
                return {
                    "role": "assistant",
                    "content": streamed_text,
                    "_output_truncated": True,
                }, None
            raise
        finally:
            if run_id:
                self.append_event(run_id, "model.timing", {
                    "model": provider.model_id, "effort": effort, "tools": len(tools),
                    "elapsed_seconds": round(asyncio.get_running_loop().time() - started, 3),
                    "first_reasoning_seconds": round(first_reasoning, 3) if first_reasoning is not None else None,
                    "first_text_seconds": round(first_text, 3) if first_text is not None else None,
                })
            if run_id and pending_text:
                self.append_event(
                    run_id,
                    "assistant.delta",
                    {"message_id": message_id or "stream", "text": pending_text},
                )

    async def execute_tool(
        self,
        run_id: str,
        workspace_id: str,
        root: Path,
        mode: str,
        tool: dict[str, Any],
        arguments: dict[str, Any],
        mcp_binding: tuple[dict[str, Any], str] | None = None,
    ) -> dict[str, Any]:
        name = tool["name"]
        if name == "browser":
            request = BrowserToolRequest.from_dict(arguments)
            if mode != "act" and request.action not in {"open_url", "read_page"}:
                return {"ok": False, "error": "Plan mode browser actions are read-only."}
            if request.action != "screenshot":
                return await self.browser.execute(run_id, arguments)
            relative = f"agent-artifacts/screenshots/{uuid.uuid4().hex}.png"
            target = (root / relative).resolve()
            result = await self.browser.execute(run_id, arguments, target)
            if result.get("ok"):
                artifact = self.record_file_artifact(
                    run_id, "screenshot", root, relative, "image/png"
                )
                result.update({"path": relative, "artifact_id": artifact["id"]})
            return result
        if mcp_binding:
            server, original_name = mcp_binding
            client = (
                self.mcp
                if server["transport"] == "streamable_http"
                else self.stdio_mcp
            )
            return await client.call_tool(server, original_name, arguments)
        if name in GENERAL_TOOL_NAMES:
            return await execute_general_tool(
                name,
                arguments,
                openserp_base_url=self.settings.openserp_base_url,
                default_timezone=self.settings.default_timezone,
            )
        if name == "list_files":
            # 큰 저장소 전체를 훑을 수 있어 스레드에서 실행한다 (동기 실행 시 백엔드 전체가 멈춤)
            files = await asyncio.to_thread(self.list_files, workspace_id, str(arguments.get("pattern") or "**/*"))
            return {"ok": True, "files": files}
        if name == "search_text":
            result = await asyncio.to_thread(
                self.search_text,
                workspace_id,
                str(arguments.get("query") or ""),
                str(arguments.get("pattern") or "**/*"),
                arguments.get("literal") is not False,
            )
            return {"ok": True, **result}
        if name == "read_file":
            window = await asyncio.to_thread(self.read_file_window, workspace_id, str(arguments.get("path") or ""), arguments.get("start_line"), arguments.get("end_line"))
            return {"ok": True, **window}
        if name == "git_status":
            return await self.git_inspect(root, ["status", "--short"])
        if name == "git_diff":
            path = arguments.get("path")
            if path is not None:
                self.safe_target(root, str(path))
            return await self.git_inspect(root, ["diff", "--", str(path)] if path else ["diff"])
        if mode != "act":
            return {"ok": False, "error": "Plan mode is read-only."}
        if name in REPORT_TOOL_NAMES:
            metadata = await asyncio.to_thread(execute_report_tool, name, root, arguments)
            content = metadata.pop("_content", None)
            if content is None:
                artifact = self.record_file_artifact(
                    run_id,
                    REPORT_ARTIFACT_KINDS[name],
                    root,
                    metadata["path"],
                    metadata["mime_type"],
                )
                message = f"{metadata['path']} 파일을 생성했습니다."
            else:
                artifact = self.record_artifact(
                    run_id,
                    REPORT_ARTIFACT_KINDS[name],
                    metadata["path"],
                    content,
                    mime_type=metadata["mime_type"],
                )
                message = f"{metadata['path']} 차트를 렌더링했습니다."
            self.append_event(run_id, "progress", {"phase": "tool", "message": message})
            return {"ok": True, **metadata, "artifact_id": artifact["id"]}
        if name == "write_file":
            path = str(arguments.get("path") or "")
            content = arguments.get("content")
            if not path or not isinstance(content, str) or len(content.encode()) > 2_000_000:
                return {"ok": False, "error": "write_file requires a path and at most 2 MB of text."}
            target = self.safe_target(root, path)
            expected = arguments.get("expected_sha256")
            if target.exists() and not isinstance(expected, str):
                return {"ok": False, "error": "Read the existing file and pass expected_sha256 before writing."}
            return self.apply_agent_text_change(
                run_id,
                workspace_id,
                path,
                content,
                expected if isinstance(expected, str) else None,
            )
        if name == "apply_patch":
            path = str(arguments.get("path") or "")
            old_text = arguments.get("old_text")
            new_text = arguments.get("new_text")
            expected = arguments.get("expected_sha256")
            if not path or not isinstance(old_text, str) or not old_text or not isinstance(new_text, str) or not isinstance(expected, str):
                return {"ok": False, "error": "apply_patch requires path, non-empty old_text, new_text, and expected_sha256."}
            target = self.safe_file(root, path)
            before_bytes = target.read_bytes()
            before = decode_text(before_bytes)
            if hashlib.sha256(before_bytes).hexdigest() != expected:
                return {"ok": False, "error": "File changed after it was opened. Read it again before applying the patch."}
            matches = before.count(old_text)
            if matches != 1:
                return {"ok": False, "error": f"old_text must match exactly once; found {matches} matches. Include more context."}
            after = before.replace(old_text, new_text, 1)
            if len(after.encode()) > 2_000_000:
                return {"ok": False, "error": "The patched file would exceed 2 MB."}
            return self.apply_agent_text_change(run_id, workspace_id, path, after, expected)
        if name == "create_directory":
            path = str(arguments.get("path") or "")
            result = await asyncio.to_thread(self.create_entry, workspace_id, path, "folder")
            self.append_event(run_id, "progress", {"phase": "tool", "message": f"{path} 폴더를 생성했습니다."})
            return {"ok": True, **result}
        if name == "move_path":
            source = str(arguments.get("source") or "")
            destination = str(arguments.get("destination") or "")
            # 큰 폴더 이동은 하위 항목 검사가 오래 걸려 스레드에서 실행한다
            result = await asyncio.to_thread(self.move_entry, workspace_id, source, destination)
            self.append_event(run_id, "progress", {"phase": "tool", "message": f"{source} 항목을 {destination}(으)로 이동했습니다."})
            return {"ok": True, "source": source, **result}
        if name == "delete_path":
            path = str(arguments.get("path") or "")
            target = self.safe_entry_target(root, path, must_exist=True)
            kind = "folder" if target.is_dir() else "file"
            if target.is_dir():
                if any(target.iterdir()):
                    return {"ok": False, "error": "delete_path only removes empty directories."}
                target.rmdir()
            else:
                # 큰 파일을 통째로 메모리에 올리기 전에 크기부터 확인한다
                if target.stat().st_size > 2_000_000:
                    return {"ok": False, "error": "Files larger than 2 MB cannot be deleted by the agent."}
                before = target.read_bytes()
                before_sha = hashlib.sha256(before).hexdigest()
                expected = arguments.get("expected_sha256")
                if not isinstance(expected, str) or before_sha != expected:
                    return {"ok": False, "error": "File changed after it was opened. Read it again before deleting it."}
                if len(before) > 2_000_000:
                    return {"ok": False, "error": "Files larger than 2 MB cannot be deleted by the agent."}
                diff = deleted_file_diff(path, before)
                target.unlink()
                patch_id = new_id()
                self.db.execute(
                    "INSERT INTO patches VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        patch_id,
                        run_id,
                        workspace_id,
                        path,
                        BASE64_PATCH_PREFIX + base64.b64encode(before).decode("ascii"),
                        1,
                        before_sha,
                        MISSING_FILE_SHA256,
                        "applied",
                        now(),
                        None,
                    ),
                )
                artifact = self.record_artifact(run_id, "diff", path, diff, patch_id)
            self.append_event(run_id, "progress", {"phase": "tool", "message": f"{path} 항목을 삭제했습니다."})
            return {
                "ok": True,
                "path": path,
                "kind": kind,
                **({"diff": diff, "artifact_id": artifact["id"]} if kind == "file" else {}),
            }
        if name == "run_command":
            argv = arguments.get("argv")
            timeout = min(max(int(arguments.get("timeout_seconds") or 120), 1), 300)
            return await self.run_command(
                run_id, self.command_cwd(root, arguments.get("cwd")), argv, timeout
            )
        return {"ok": False, "error": f"Unknown tool: {name}"}

    async def git_inspect(self, root: Path, arguments: list[str]) -> dict[str, Any]:
        executable = shutil.which("git")
        if executable is None:
            return {"ok": False, "error": "git was not found."}
        process = await asyncio.create_subprocess_exec(executable, *arguments, cwd=root, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, start_new_session=os.name != "nt")
        try:
            stdout, stderr, truncated = await bounded_process_output(process, 20, 65_536)
        except TimeoutError:
            await self.terminate_process_tree(process)
            return {"ok": False, "error": "git inspection timed out.", "truncated": False}
        output = (stdout + (b"\n" if stdout and stderr else b"") + stderr).decode("utf-8", errors="replace")
        truncated = truncated or len(output.encode()) > 65_536
        return {"ok": process.returncode == 0, "output": output[:65_536], "exit_code": process.returncode, "truncated": truncated}

    @staticmethod
    def is_verification_command(argv: list[str]) -> bool:
        command = Path(argv[0]).name.lower()
        options = [item.lower() for item in argv[1:]]
        option_set = set(options)
        if command in {"pytest", "pytest.exe", "mypy", "mypy.exe", "javac", "javac.exe", "rustc", "rustc.exe"}:
            return True
        if command in {"ruff", "ruff.exe"}:
            return bool(option_set & {"check", "--check"})
        if command in {"cargo", "cargo.exe"}:
            return bool(option_set & {"build", "check", "clippy", "test"})
        if command in {"go", "go.exe"}:
            return bool(option_set & {"build", "test", "vet"})
        if command in {"dotnet", "dotnet.exe"}:
            return bool(option_set & {"build", "test"})
        if command in {"mvn", "mvn.cmd", "mvn.exe", "gradle", "gradle.bat"}:
            return bool(option_set & {"build", "check", "compile", "package", "test", "verify"})
        if command in {"npm", "npm.cmd", "pnpm", "pnpm.cmd", "yarn", "yarn.cmd", "bun", "bun.exe"}:
            return bool(option_set & {"build", "check", "lint", "test", "typecheck"})
        if command in {"npx", "npx.cmd"}:
            return bool(option_set & {"eslint", "jest", "next", "tsc", "vitest"})
        return "pytest" in option_set and command in {"python", "python.exe", "uv", "uv.exe"}

    async def run_command(self, run_id: str, root: Path, argv: Any, timeout: int) -> dict[str, Any]:
        if not isinstance(argv, list) or not argv or len(argv) > 32 or not all(isinstance(item, str) and 0 < len(item) <= 1000 for item in argv):
            return {"ok": False, "error": "argv must contain 1 to 32 string arguments."}
        command = Path(argv[0]).name.lower()
        if command not in ALLOWED_COMMANDS:
            return {"ok": False, "error": f"Command is not allowed: {command}"}
        for argument in argv[1:]:
            if Path(argument).is_absolute() or ".." in Path(argument).parts or (command in INTERPRETER_COMMANDS and argument in {"-c", "--eval", "-e"}):
                return {"ok": False, "error": f"Unsafe command argument: {argument}"}
        executable = self.command_executable(argv[0])
        if executable is None:
            return {
                "ok": False,
                "error": "Command must be an installed allowed name or the current backend Python executable.",
            }
        safe_env = {key: value for key, value in os.environ.items() if not any(marker in key.upper() for marker in ("TOKEN", "SECRET", "PASSWORD", "API_KEY"))}
        self.append_event(run_id, "progress", {"phase": "tool", "message": "명령 실행: " + " ".join(argv)})
        process_options: dict[str, Any] = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == "nt" else {"start_new_session": True}
        process = await asyncio.create_subprocess_exec(executable, *argv[1:], cwd=root, env=safe_env, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, **process_options)
        self.active_processes[run_id] = process
        try:
            stdout, stderr, truncated = await bounded_process_output(process, timeout, 50_000)
        except TimeoutError:
            await self.terminate_process_tree(process)
            return {
                "ok": False,
                "error": f"Command timed out after {timeout} seconds.",
                "exit_code": None,
                "verification": self.is_verification_command(argv),
            }
        except asyncio.CancelledError:
            await self.terminate_process_tree(process)
            raise
        finally:
            if self.active_processes.get(run_id) is process:
                self.active_processes.pop(run_id, None)
        stdout_text = stdout.decode("utf-8", errors="replace")
        stderr_text = stderr.decode("utf-8", errors="replace")
        output = (
            stdout_text + ("\n" if stdout_text and stderr_text else "") + stderr_text
        )[-100_000:]
        artifact = self.record_artifact(run_id, "command_output", " ".join(argv), output)
        result = {
            "ok": process.returncode == 0,
            "exit_code": process.returncode,
            "stdout": stdout_text[-50_000:],
            "stderr": stderr_text[-50_000:],
            "truncated": truncated,
            "artifact_id": artifact["id"],
            "verification": self.is_verification_command(argv),
        }
        if process.returncode:
            result["error"] = f"Command exited with code {process.returncode}. Review stderr and stdout."
        return result

    async def terminate_process_tree(self, process: asyncio.subprocess.Process) -> None:
        if process.returncode is not None and os.name == "nt":
            return
        if os.name == "nt":
            killer = await asyncio.create_subprocess_exec("taskkill", "/PID", str(process.pid), "/T", "/F", stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
            await killer.communicate()
        else:
            try:
                os.killpg(process.pid, signal.SIGTERM)
            except ProcessLookupError:
                return
            try:
                await asyncio.wait_for(process.wait(), timeout=5)
                return
            except TimeoutError:
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
        await process.wait()

    def replayed_events(self, run_id: str) -> dict[str, Any]:
        """Fold a run's events into view state, reading only events added since the last call.

        A streaming run is polled several times a second; replaying every event on each
        poll made long runs progressively slower.
        """
        with self._replay_lock:
            state = self._replay_cache.pop(run_id, None)
            if state is None or state["seq"] > self.last_seq(run_id):
                state = {
                    "seq": 0, "tools": {}, "artifacts": {}, "error": None, "progress": None,
                    # Messages are ordered by the event that produced them so mid-run steers
                    # land between the streamed text that came before and after them.
                    "message_events": {}, "streaming": {}, "streaming_events": {},
                }
            for event in self.events_after(run_id, state["seq"]):
                payload = event["payload"]
                if event["type"] == "tool.updated":
                    state["tools"][payload["tool"]["id"]] = payload["tool"]
                elif event["type"] == "artifact.created":
                    state["artifacts"].setdefault(payload["artifact"]["id"], payload["artifact"])
                elif event["type"] == "run.error":
                    state["error"] = payload["error"]
                elif event["type"] == "progress":
                    state["progress"] = {**payload, "timestamp": event["timestamp"]}
                elif event["type"] == "user.steered":
                    state["message_events"][str(payload["message"]["id"])] = (event["seq"], event["timestamp"])
                elif event["type"] == "assistant.completed":
                    state["message_events"][str(payload["message"]["id"])] = (event["seq"], event["timestamp"])
                elif event["type"] == "assistant.delta":
                    # One streamed turn stays one message: a steer that arrives mid-sentence is
                    # shown after that turn's text, which is also when the model first sees it.
                    message_id = str(payload.get("message_id") or "stream")
                    state["streaming"][message_id] = state["streaming"].get(message_id, "") + str(payload.get("text") or "")
                    state["streaming_events"].setdefault(message_id, (event["seq"], event["timestamp"]))
                state["seq"] = event["seq"]
            self._replay_cache[run_id] = state
            while len(self._replay_cache) > 128:
                self._replay_cache.pop(next(iter(self._replay_cache)))
            return {
                **state,
                "tools": dict(state["tools"]),
                "artifacts": dict(state["artifacts"]),
                "message_events": dict(state["message_events"]),
                "streaming": dict(state["streaming"]),
                "streaming_events": dict(state["streaming_events"]),
            }

    def snapshot(self, run_id: str) -> dict[str, Any]:
        row = self.db.one("SELECT * FROM runs WHERE id=?", (run_id,))
        if not row:
            raise ApiProblem(404, "RUN_NOT_FOUND", "Run was not found.")
        messages = self.db.many(
            """SELECT id, role, content, status,
                      CASE WHEN role='assistant' THEN ? ELSE ? END AS created_at,
                      ? AS started_at
               FROM messages WHERE run_id=? ORDER BY ordinal""",
            (row["updated_at"], row["created_at"], row["created_at"], run_id),
        )
        artifacts: dict[str, dict[str, Any]] = {item["id"]: self.artifact_view(item) for item in self.db.many("SELECT * FROM artifacts WHERE run_id=? ORDER BY created_at", (run_id,))}
        state = self.replayed_events(run_id)
        tools = state["tools"]
        for artifact_id, artifact in state["artifacts"].items():
            artifacts.setdefault(artifact_id, artifact)
        error = state["error"]
        progress = state["progress"]
        message_events = state["message_events"]
        streaming = state["streaming"]
        streaming_events = state["streaming_events"]
        ordered: list[tuple[int, dict[str, Any]]] = []
        last_seq = 0
        for message in messages:
            seq, timestamp = message_events.get(message["id"], (last_seq, message["created_at"]))
            last_seq = seq
            view = {**message, "created_at": timestamp}
            if message["role"] == "user":
                view["attachments"] = self.run_attachments(run_id)
            ordered.append((seq, view))
        if row["status"] not in TERMINAL:
            ordered.extend(
                (
                    streaming_events[message_id][0],
                    {
                        "id": message_id,
                        "role": "assistant",
                        "content": content,
                        "status": "streaming",
                        "created_at": streaming_events[message_id][1],
                        "started_at": row["created_at"],
                    },
                )
                for message_id, content in streaming.items()
                if content
            )
        messages = [message for _, message in sorted(ordered, key=lambda item: item[0])]
        approvals = [self.approval_view(item) for item in self.db.many("SELECT * FROM approvals WHERE run_id=? ORDER BY created_at", (run_id,))]
        return {"run": self.run_view(row), "messages": messages, "tools": list(tools.values()), "approvals": approvals, "artifacts": list(artifacts.values()), "error": error, "progress": progress, "snapshot_seq": state["seq"]}

    def events_after(self, run_id: str, after_seq: int) -> list[dict[str, Any]]:
        rows = self.db.many("SELECT seq,type,payload_json,timestamp FROM events WHERE run_id=? AND seq>? ORDER BY seq", (run_id, after_seq))
        return [{"schema_version": 1, "run_id": run_id, "seq": row["seq"], "timestamp": row["timestamp"], "type": row["type"], "payload": json.loads(row["payload_json"])} for row in rows]

    def subscribe(self, run_id: str) -> asyncio.Queue[dict[str, Any]]:
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=100)
        self.subscribers.setdefault(run_id, set()).add(queue)
        return queue

    def unsubscribe(self, run_id: str, queue: asyncio.Queue[dict[str, Any]]) -> None:
        self.subscribers.get(run_id, set()).discard(queue)

    def cancel(self, run_id: str) -> dict[str, Any]:
        row = self.db.one("SELECT * FROM runs WHERE id=?", (run_id,))
        if not row:
            raise ApiProblem(404, "RUN_NOT_FOUND", "Run was not found.")
        if row["status"] in TERMINAL:
            return self.run_view(row)
        self.set_status(run_id, "cancelling")
        task = self.tasks.get(run_id)
        if task:
            task.cancel()
        return self.run_view(self.db.one("SELECT * FROM runs WHERE id=?", (run_id,)) or {})

    async def model_check(self) -> dict[str, Any]:
        checked_at = now()
        try:
            provider = self._active_model_provider()
            models = await provider.list_models()
            return {
                "reachable": True,
                "model_found": self._model_id in models,
                "effective_context": self.model_context_tokens(provider),
                "checked_at": checked_at,
                "provider": provider.name,
            }
        except (ProviderConfigurationError, httpx.HTTPError, ValueError) as error:
            return {
                "reachable": False,
                "model_found": False,
                "effective_context": self.model_context_tokens(),
                "checked_at": checked_at,
                "provider": self._model_provider,
                "error": str(error),
            }


def request_hash(body: dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(body, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
