from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from .model_providers import validate_model_base_url


APP_DIR = Path(__file__).resolve().parents[1]
ENV_PATH = Path(os.environ.get("AGENT_ENV_FILE", APP_DIR / ".env"))


def ensure_env_file(path: Path = ENV_PATH) -> None:
    """Create a local-only starter config once; existing user values always win."""
    if path.exists():
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "# Generated on first backend start. Keep this file local.\n"
        "AGENT_HOST=127.0.0.1\n"
        "AGENT_PORT=7575\n"
        "# Only folders below this path can be registered as workspaces.\n"
        "AGENT_ALLOWED_ROOT=~\n"
        "AGENT_DATA_DIR=./data\n"
        "# Model provider: local (OpenAI-compatible), openai, or anthropic.\n"
        "AGENT_MODEL_PROVIDER=local\n"
        "# Local endpoint override. OpenAI and Anthropic use their official API by default.\n"
        "AGENT_MODEL_BASE_URL=\n"
        "# Select a model id supported by the configured provider.\n"
        "AGENT_MODEL_ID=qwen3.8-27b\n"
        "# Optional context-window override. Local/vLLM defaults to 32768.\n"
        "AGENT_MODEL_CONTEXT_TOKENS=\n"
        "AGENT_OPENAI_API_KEY=\n"
        "AGENT_ANTHROPIC_API_KEY=\n"
        "# OpenSERP-compatible search service.\n"
        "AGENT_OPENSERP_BASE_URL=http://127.0.0.1:7001\n"
        "# Frontend URL used for the root redirect.\n"
        "AGENT_FRONTEND_URL=http://127.0.0.1:6868/\n"
        "# Comma-separated extra Host headers accepted by the API (loopback is always allowed).\n"
        "AGENT_ALLOWED_HOSTS=\n"
        "# IANA timezone used when a tool call omits one.\n"
        "AGENT_DEFAULT_TIMEZONE=Asia/Seoul\n",
        encoding="utf-8",
    )
    try:
        path.chmod(0o600)
    except OSError:  # Windows does not expose POSIX modes in the same way.
        pass


def read_dotenv(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, value = line.split("=", 1)
            values[key.strip()] = value.strip().strip('"').strip("'")
    return values


@dataclass(frozen=True)
class Settings:
    host: str
    port: int
    allowed_root: Path
    data_dir: Path
    model_provider: str
    model_base_url: str
    model_id: str
    openai_api_key: str = field(repr=False)
    anthropic_api_key: str = field(repr=False)
    openserp_base_url: str
    model_context_tokens: int | None = None
    workspace_host_root: str = ""
    # 기본 작업 루트 외에 추가로 연결한 PC 폴더/드라이브: (PC 경로, 컨테이너 안 경로) 쌍. 예: ("D:/", /mnt/extra1)
    extra_roots: tuple[tuple[str, Path], ...] = ()
    frontend_url: str = "http://127.0.0.1:6868/"
    allowed_hosts: frozenset[str] = frozenset({"127.0.0.1", "localhost", "::1"})
    default_timezone: str = "Asia/Seoul"
    flash_base_url: str = ""
    flash_model_id: str = "qwen3.8-flash-next"
    vllm_api_key: str = field(default="", repr=False)


def load_settings() -> Settings:
    ensure_env_file()
    file_values = read_dotenv(ENV_PATH)

    def value(name: str, default: str = "") -> str:
        return os.environ.get(name, file_values.get(name, default))

    def resolve(name: str) -> Path:
        candidate = Path(value(name)).expanduser()
        if candidate.is_absolute():
            return candidate.resolve()
        return (ENV_PATH.parent / candidate).resolve()

    model_provider = value("AGENT_MODEL_PROVIDER", "local").strip().lower()
    default_base_url = {
        "openai": "https://api.openai.com/v1",
        "anthropic": "https://api.anthropic.com/v1",
    }.get(model_provider, "")
    model_base_url = validate_model_base_url(
        model_provider, value("AGENT_MODEL_BASE_URL") or default_base_url
    )
    context_value = value("AGENT_MODEL_CONTEXT_TOKENS").strip()
    model_context_tokens = int(context_value) if context_value else None
    if model_context_tokens is not None and not 16_384 <= model_context_tokens <= 2_000_000:
        raise ValueError("AGENT_MODEL_CONTEXT_TOKENS must be between 16384 and 2000000.")
    # 추가 작업 루트(D: 드라이브 등). AGENT_EXTRA_ROOT_n 은 PC 경로, AGENT_EXTRA_MOUNT_n 은 컨테이너 안 연결 위치.
    extra_roots: list[tuple[str, Path]] = []
    for index in range(1, 4):
        host_path = value(f"AGENT_EXTRA_ROOT_{index}").strip()
        if host_path:
            mount = value(f"AGENT_EXTRA_MOUNT_{index}").strip() or host_path
            extra_roots.append((host_path, Path(mount).resolve()))
    return Settings(
        host=value("AGENT_HOST", "127.0.0.1"),
        port=int(value("AGENT_PORT", "7575")),
        allowed_root=resolve("AGENT_ALLOWED_ROOT"),
        data_dir=resolve("AGENT_DATA_DIR"),
        model_provider=model_provider,
        model_base_url=model_base_url,
        model_id=value("AGENT_MODEL_ID", "qwen3.8-27b"),
        openai_api_key=value("AGENT_OPENAI_API_KEY") or os.environ.get("OPENAI_API_KEY", ""),
        anthropic_api_key=value("AGENT_ANTHROPIC_API_KEY")
        or os.environ.get("ANTHROPIC_API_KEY", ""),
        openserp_base_url=value("AGENT_OPENSERP_BASE_URL", "http://127.0.0.1:7001").rstrip("/"),
        model_context_tokens=model_context_tokens,
        workspace_host_root=value("AGENT_WORKSPACE_HOST_ROOT").strip(),
        extra_roots=tuple(extra_roots),
        frontend_url=value("AGENT_FRONTEND_URL", "http://127.0.0.1:6868/").strip(),
        # Extra hosts add to loopback, never replace it: the container healthcheck calls 127.0.0.1.
        allowed_hosts=Settings.allowed_hosts
        | {item.strip().lower() for item in value("AGENT_ALLOWED_HOSTS").split(",") if item.strip()},
        default_timezone=value("AGENT_DEFAULT_TIMEZONE", "Asia/Seoul").strip() or "Asia/Seoul",
        flash_base_url=validate_model_base_url("local", value("AGENT_FLASH_BASE_URL")),
        flash_model_id=value("AGENT_FLASH_MODEL_ID", "qwen3.8-flash-next"),
        vllm_api_key=value("VLLM_API_KEY"),
    )
