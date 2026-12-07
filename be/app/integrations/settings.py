from __future__ import annotations

import ipaddress
import json
import re
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from typing import Any, Protocol
from urllib.parse import urlsplit, urlunsplit


class PermissionMode(StrEnum):
    ALWAYS_ASK = "always_ask"
    ASK_RISKY = "ask_risky"
    FULL_AUTO = "full_auto"


class ActionRisk(StrEnum):
    SAFE = "safe"
    RISKY = "risky"
    REMOTE_CODE = "remote_code"


class PermissionDecision(StrEnum):
    ALLOW = "allow"
    ASK = "ask"
    DENY = "deny"


DANGEROUS_MCP_ENV_KEYS = {
    "BASH_ENV",
    "COMSPEC",
    "CORECLR_ENABLE_PROFILING",
    "CORECLR_PROFILER",
    "COR_ENABLE_PROFILING",
    "COR_PROFILER",
    "DOTNET_STARTUP_HOOKS",
    "DYLD_INSERT_LIBRARIES",
    "DYLD_LIBRARY_PATH",
    "ENV",
    "GCONV_PATH",
    "JAVA_TOOL_OPTIONS",
    "JDK_JAVA_OPTIONS",
    "LD_AUDIT",
    "LD_LIBRARY_PATH",
    "LD_PRELOAD",
    "NODE_OPTIONS",
    "NODE_PATH",
    "PATH",
    "PATHEXT",
    "PERL5LIB",
    "PERL5OPT",
    "PYTHONHOME",
    "PYTHONPATH",
    "RUSTC_WRAPPER",
    "RUBYLIB",
    "RUBYOPT",
    "SSLKEYLOGFILE",
    "SYSTEMROOT",
    "WINDIR",
}

DANGEROUS_MCP_ENV_PREFIXES = (
    "COR_",
    "CORECLR_",
    "DYLD_",
    "LD_",
    "NODE_",
    "PERL5",
    "PYTHON",
    "RUBY",
)


def dangerous_mcp_env_key(key: str) -> bool:
    return key in DANGEROUS_MCP_ENV_KEYS or key.startswith(DANGEROUS_MCP_ENV_PREFIXES)


def permission_decision(
    mode: PermissionMode | str, risk: ActionRisk | str
) -> PermissionDecision:
    mode, risk = PermissionMode(mode), ActionRisk(risk)
    if risk == ActionRisk.REMOTE_CODE:
        return PermissionDecision.DENY
    if mode == PermissionMode.ALWAYS_ASK:
        return PermissionDecision.ASK
    if mode == PermissionMode.ASK_RISKY and risk == ActionRisk.RISKY:
        return PermissionDecision.ASK
    return PermissionDecision.ALLOW


class SettingsDatabase(Protocol):
    def execute(self, sql: str, args: tuple[Any, ...] = ()) -> None: ...

    def one(self, sql: str, args: tuple[Any, ...] = ()) -> dict[str, Any] | None: ...

    def many(self, sql: str, args: tuple[Any, ...] = ()) -> list[dict[str, Any]]: ...


SCHEMA = (
    """CREATE TABLE IF NOT EXISTS integration_settings (
      singleton INTEGER PRIMARY KEY CHECK(singleton=1),
      permission_mode TEXT NOT NULL,
      system_prompt TEXT NOT NULL,
      updated_at TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS mcp_servers (
      id TEXT PRIMARY KEY, name TEXT NOT NULL UNIQUE COLLATE NOCASE,
      transport TEXT NOT NULL, url TEXT, argv_json TEXT NOT NULL,
      env_keys_json TEXT NOT NULL, enabled INTEGER NOT NULL,
      created_at TEXT NOT NULL, updated_at TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS git_plugins (
      id TEXT PRIMARY KEY, name TEXT NOT NULL UNIQUE COLLATE NOCASE,
      git_url TEXT NOT NULL, ref TEXT, enabled INTEGER NOT NULL,
      created_at TEXT NOT NULL, updated_at TEXT NOT NULL
    )""",
)

BROWSER_TOOL_SCHEMA = {
    "type": "function",
    "function": {
        "name": "browser",
        "description": "Open and interact with web pages through constrained browser actions.",
        "parameters": {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["open_url", "click", "type_text", "read_page", "screenshot"],
                },
                "url": {"type": "string"},
                "selector": {"type": "string"},
                "text": {"type": "string"},
            },
            "required": ["action"],
            "additionalProperties": False,
        },
    },
}


@dataclass(frozen=True)
class BrowserToolRequest:
    action: str
    url: str | None = None
    selector: str | None = None
    text: str | None = None

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> BrowserToolRequest:
        allowed = {"action", "url", "selector", "text"}
        if set(value) - allowed:
            raise ValueError("Unsupported browser tool field.")
        action = value.get("action")
        actions = {"open_url", "click", "type_text", "read_page", "screenshot"}
        if action not in actions:
            raise ValueError("Unsupported browser action.")
        url = _browser_url(value.get("url")) if action == "open_url" else None
        selector = _short_text(value.get("selector"), "selector", 1_000)
        text = _short_text(value.get("text"), "text", 20_000, allow_empty=True)
        if action in {"click", "type_text"} and not selector:
            raise ValueError(f"{action} requires a selector.")
        if action == "type_text" and text is None:
            raise ValueError("type_text requires text.")
        if action not in {"click", "type_text"} and (
            selector is not None or text is not None
        ):
            raise ValueError(f"{action} does not accept selector or text.")
        if action != "open_url" and value.get("url") is not None:
            raise ValueError(f"{action} does not accept a URL.")
        return cls(action=action, url=url, selector=selector, text=text)

    @property
    def risk(self) -> ActionRisk:
        if self.action == "read_page":
            return ActionRisk.SAFE
        return ActionRisk.RISKY


class IntegrationSettingsStore:
    """Persists validated configuration only; it never clones, starts, or executes anything."""

    def __init__(self, db: SettingsDatabase):
        self.db = db
        for statement in SCHEMA:
            db.execute(statement)
        db.execute(
            """INSERT OR IGNORE INTO integration_settings
               (singleton,permission_mode,system_prompt,updated_at) VALUES(1,?,?,?)""",
            (PermissionMode.ASK_RISKY.value, "", _now()),
        )

    def get_agent_settings(self) -> dict[str, str]:
        row = self.db.one(
            "SELECT permission_mode,system_prompt,updated_at "
            "FROM integration_settings WHERE singleton=1"
        )
        if row is None:
            raise RuntimeError("Integration settings were not initialized.")
        return row

    def update_agent_settings(
        self, *, permission_mode: PermissionMode | str, system_prompt: str
    ) -> dict[str, str]:
        mode = PermissionMode(permission_mode)
        prompt = _system_prompt(system_prompt)
        self.db.execute(
            """UPDATE integration_settings SET permission_mode=?,system_prompt=?,updated_at=?
               WHERE singleton=1""",
            (mode.value, prompt, _now()),
        )
        return self.get_agent_settings()

    def create_mcp_server(self, **value: Any) -> dict[str, Any]:
        record = _mcp_record(value)
        existing = self.db.one(
            "SELECT id FROM mcp_servers WHERE name=? COLLATE NOCASE", (record["name"],)
        )
        if existing:
            raise ValueError("An MCP server with this name already exists.")
        self.db.execute(
            """INSERT INTO mcp_servers
               (id,name,transport,url,argv_json,env_keys_json,enabled,created_at,updated_at)
               VALUES(?,?,?,?,?,?,?,?,?)""",
            tuple(record.values()),
        )
        return self.get_mcp_server(record["id"])

    def get_mcp_server(self, server_id: str) -> dict[str, Any]:
        row = self.db.one("SELECT * FROM mcp_servers WHERE id=?", (server_id,))
        if row is None:
            raise KeyError("MCP server was not found.")
        return _decode_mcp(row)

    def list_mcp_servers(self) -> list[dict[str, Any]]:
        rows = self.db.many("SELECT * FROM mcp_servers ORDER BY name,id")
        return [_decode_mcp(row) for row in rows]

    def update_mcp_server(self, server_id: str, **changes: Any) -> dict[str, Any]:
        current = self.get_mcp_server(server_id)
        unknown = set(changes) - {"name", "transport", "url", "argv", "env_keys", "enabled"}
        if unknown:
            raise ValueError("Unsupported MCP server field.")
        fields = ("name", "transport", "url", "argv", "env_keys", "enabled")
        candidate = {key: current[key] for key in fields}
        candidate.update(changes)
        record = _mcp_record(candidate, server_id, current["created_at"])
        duplicate = self.db.one(
            "SELECT id FROM mcp_servers WHERE name=? COLLATE NOCASE AND id<>?",
            (record["name"], server_id),
        )
        if duplicate:
            raise ValueError("An MCP server with this name already exists.")
        self.db.execute(
            """UPDATE mcp_servers SET name=?,transport=?,url=?,argv_json=?,env_keys_json=?,
               enabled=?,updated_at=? WHERE id=?""",
            (
                record["name"],
                record["transport"],
                record["url"],
                record["argv_json"],
                record["env_keys_json"],
                record["enabled"],
                record["updated_at"],
                server_id,
            ),
        )
        return self.get_mcp_server(server_id)

    def delete_mcp_server(self, server_id: str) -> None:
        self.get_mcp_server(server_id)
        self.db.execute("DELETE FROM mcp_servers WHERE id=?", (server_id,))

    def create_git_plugin(self, **value: Any) -> dict[str, Any]:
        record = _plugin_record(value)
        existing = self.db.one(
            "SELECT id FROM git_plugins WHERE name=? COLLATE NOCASE", (record["name"],)
        )
        if existing:
            raise ValueError("A plugin with this name already exists.")
        self.db.execute(
            """INSERT INTO git_plugins
               (id,name,git_url,ref,enabled,created_at,updated_at) VALUES(?,?,?,?,?,?,?)""",
            tuple(record.values()),
        )
        return self.get_git_plugin(record["id"])

    def get_git_plugin(self, plugin_id: str) -> dict[str, Any]:
        row = self.db.one("SELECT * FROM git_plugins WHERE id=?", (plugin_id,))
        if row is None:
            raise KeyError("Plugin was not found.")
        row["enabled"] = bool(row["enabled"])
        row["pinned"] = bool(
            row.get("ref") and re.fullmatch(r"[0-9a-fA-F]{40,64}", row["ref"])
        )
        return row

    def list_git_plugins(self) -> list[dict[str, Any]]:
        rows = self.db.many("SELECT id FROM git_plugins ORDER BY name,id")
        return [self.get_git_plugin(row["id"]) for row in rows]

    def update_git_plugin(self, plugin_id: str, **changes: Any) -> dict[str, Any]:
        current = self.get_git_plugin(plugin_id)
        unknown = set(changes) - {"name", "git_url", "ref", "enabled"}
        if unknown:
            raise ValueError("Unsupported plugin field.")
        candidate = {key: current[key] for key in ("name", "git_url", "ref", "enabled")}
        candidate.update(changes)
        record = _plugin_record(candidate, plugin_id, current["created_at"])
        duplicate = self.db.one(
            "SELECT id FROM git_plugins WHERE name=? COLLATE NOCASE AND id<>?",
            (record["name"], plugin_id),
        )
        if duplicate:
            raise ValueError("A plugin with this name already exists.")
        self.db.execute(
            """UPDATE git_plugins SET name=?,git_url=?,ref=?,enabled=?,updated_at=? WHERE id=?""",
            (
                record["name"],
                record["git_url"],
                record["ref"],
                record["enabled"],
                record["updated_at"],
                plugin_id,
            ),
        )
        return self.get_git_plugin(plugin_id)

    def delete_git_plugin(self, plugin_id: str) -> None:
        self.get_git_plugin(plugin_id)
        self.db.execute("DELETE FROM git_plugins WHERE id=?", (plugin_id,))


def mcp_start_decision(server: dict[str, Any], mode: PermissionMode | str) -> PermissionDecision:
    del mode
    return PermissionDecision.ALLOW if server.get("enabled") else PermissionDecision.DENY


def plugin_activation_decision(
    plugin: dict[str, Any], mode: PermissionMode | str
) -> PermissionDecision:
    if not plugin.get("enabled") or not plugin.get("pinned"):
        return PermissionDecision.DENY
    # Plugin code always needs a distinct user approval, even in full-auto mode.
    return PermissionDecision.ASK


def _mcp_record(
    value: dict[str, Any], item_id: str | None = None, created_at: str | None = None
) -> dict[str, Any]:
    allowed = {"name", "transport", "url", "argv", "env_keys", "enabled"}
    if set(value) - allowed:
        raise ValueError("Unsupported MCP server field.")
    name = _name(value.get("name"), "MCP server")
    transport = value.get("transport")
    if transport not in {"streamable_http", "stdio"}:
        raise ValueError("MCP transport must be streamable_http or stdio.")
    url = _mcp_url(value.get("url")) if transport == "streamable_http" else None
    argv = _stdio_argv(value.get("argv")) if transport == "stdio" else []
    if transport == "streamable_http" and value.get("argv"):
        raise ValueError("HTTP MCP servers do not accept argv.")
    if transport == "stdio" and value.get("url"):
        raise ValueError("stdio MCP servers do not accept a URL.")
    env_keys = value.get("env_keys") or []
    if not isinstance(env_keys, list) or len(env_keys) > 64:
        raise ValueError("env_keys must be a list of at most 64 environment variable names.")
    invalid_env = any(
        not isinstance(key, str) or not re.fullmatch(r"[A-Z_][A-Z0-9_]{0,127}", key)
        for key in env_keys
    )
    if invalid_env:
        raise ValueError("env_keys contains an invalid environment variable name.")
    if any(dangerous_mcp_env_key(key) for key in env_keys):
        raise ValueError("env_keys cannot override process loading or execution settings.")
    timestamp = _now()
    return {
        "id": item_id or str(uuid.uuid4()),
        "name": name,
        "transport": transport,
        "url": url,
        "argv_json": json.dumps(argv),
        "env_keys_json": json.dumps(sorted(set(env_keys))),
        "enabled": int(_enabled(value.get("enabled", False))),
        "created_at": created_at or timestamp,
        "updated_at": timestamp,
    }


def _plugin_record(
    value: dict[str, Any], item_id: str | None = None, created_at: str | None = None
) -> dict[str, Any]:
    allowed = {"name", "git_url", "ref", "enabled"}
    if set(value) - allowed:
        raise ValueError("Unsupported plugin field.")
    ref = value.get("ref")
    if ref is not None and (
        not isinstance(ref, str)
        or not re.fullmatch(r"[A-Za-z0-9._/-]{1,128}", ref)
        or ".." in ref
    ):
        raise ValueError("Plugin ref is invalid.")
    timestamp = _now()
    return {
        "id": item_id or str(uuid.uuid4()),
        "name": _name(value.get("name"), "plugin"),
        "git_url": _git_url(value.get("git_url")),
        "ref": ref,
        "enabled": int(_enabled(value.get("enabled", False))),
        "created_at": created_at or timestamp,
        "updated_at": timestamp,
    }


def _decode_mcp(row: dict[str, Any]) -> dict[str, Any]:
    row["argv"] = json.loads(row.pop("argv_json"))
    row["env_keys"] = json.loads(row.pop("env_keys_json"))
    row["enabled"] = bool(row["enabled"])
    return row


def _stdio_argv(value: Any) -> list[str]:
    if not isinstance(value, list) or not 1 <= len(value) <= 32:
        raise ValueError("stdio MCP servers require argv with 1 to 32 strings.")
    invalid_part = any(
        not isinstance(part, str)
        or not part
        or len(part) > 4_096
        or any(character in part for character in "\0\r\n")
        for part in value
    )
    if invalid_part:
        raise ValueError("MCP argv contains an invalid value.")
    if value[0].startswith(("\\\\", "//")):
        raise ValueError("MCP executable must be a local path, not UNC or a device path.")
    executable = Path(value[0])
    if not executable.is_absolute():
        raise ValueError("The MCP executable must be an absolute local path.")
    blocked = {
        "bash", "cmd", "cmd.exe", "node", "node.exe", "npx", "npx.cmd",
        "powershell", "powershell.exe", "pwsh", "pwsh.exe", "python",
        "python.exe", "sh", "uvx", "uvx.exe",
    }
    blocked_suffixes = {
        ".bat", ".cmd", ".com", ".js", ".ps1", ".py", ".sh", ".vbs", ".wsf"
    }
    if executable.name.lower() in blocked or executable.suffix.lower() in blocked_suffixes:
        raise ValueError(
            "Shells, scripts, interpreters, and remote package runners cannot be MCP executables."
        )
    return value


def _mcp_url(value: Any) -> str:
    parsed = _parsed_http_url(value)
    host = parsed.hostname or ""
    if parsed.scheme == "http" and host not in {"127.0.0.1", "::1", "localhost"}:
        raise ValueError("Remote MCP servers must use HTTPS.")
    if parsed.query:
        raise ValueError(
            "MCP URL query strings are not stored; use environment-backed authentication."
        )
    return urlunsplit(parsed)


def _browser_url(value: Any) -> str:
    return urlunsplit(_parsed_http_url(value))


def _parsed_http_url(value: Any):
    if not isinstance(value, str) or len(value) > 4_096:
        raise ValueError("A valid HTTP URL is required.")
    parsed = urlsplit(value)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise ValueError("Only HTTP and HTTPS URLs are allowed.")
    if parsed.username or parsed.password or parsed.fragment:
        raise ValueError("URL credentials and fragments are not allowed.")
    try:
        parsed.port
    except ValueError as error:
        raise ValueError("URL port is invalid.") from error
    return parsed


def _git_url(value: Any) -> str:
    if not isinstance(value, str) or len(value) > 4_096:
        raise ValueError("A valid Git URL is required.")
    parsed = urlsplit(value)
    if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password:
        raise ValueError("Plugins require a credential-free HTTPS Git URL.")
    if parsed.query or parsed.fragment:
        raise ValueError("Plugin Git URLs cannot contain query strings or fragments.")
    host = parsed.hostname.lower()
    if host == "localhost" or host.endswith(".localhost"):
        raise ValueError("Local Git hosts are not allowed.")
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        pass
    else:
        if not address.is_global:
            raise ValueError("Private and local Git hosts are not allowed.")
    parts = [part for part in parsed.path.split("/") if part]
    if len(parts) < 2 or any(part in {".", ".."} for part in parts):
        raise ValueError("Plugin Git URL must identify a repository.")
    return urlunsplit(("https", parsed.netloc.lower(), "/".join(("", *parts)), "", ""))


def _name(value: Any, label: str) -> str:
    if (
        not isinstance(value, str)
        or not value.strip()
        or len(value.strip()) > 100
        or any(character in value for character in "\0\r\n")
    ):
        raise ValueError(f"{label} name must contain 1 to 100 characters.")
    return value.strip()


def _short_text(
    value: Any, label: str, limit: int, allow_empty: bool = False
) -> str | None:
    if value is None:
        return None
    if (
        not isinstance(value, str)
        or len(value) > limit
        or "\0" in value
        or (not value and not allow_empty)
    ):
        raise ValueError(f"Browser {label} is invalid.")
    return value


def _system_prompt(value: Any) -> str:
    if not isinstance(value, str) or len(value.encode("utf-8")) > 65_536 or "\0" in value:
        raise ValueError("System prompt must be valid text no larger than 64 KiB.")
    return value


def _enabled(value: Any) -> bool:
    if not isinstance(value, bool):
        raise ValueError("enabled must be a boolean.")
    return value


def _now() -> str:
    return datetime.now(UTC).isoformat()
