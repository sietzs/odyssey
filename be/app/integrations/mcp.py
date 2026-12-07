from __future__ import annotations

import asyncio
import json
import os
import re
import signal
import subprocess
import uuid
from contextlib import suppress
from pathlib import Path
from typing import Any

import httpx

from .browser import require_public_or_loopback
from .settings import dangerous_mcp_env_key


class McpProtocolError(RuntimeError):
    pass


class StreamableHttpMcpClient:
    def __init__(self, transport: httpx.AsyncBaseTransport | None = None):
        self.transport = transport

    async def list_tools(self, server: dict[str, Any]) -> list[dict[str, Any]]:
        try:
            result = await self._modern_request(server, "tools/list", {})
            server["_protocol"] = "2026-07-28"
        except (McpProtocolError, httpx.HTTPError):
            session, _ = await self._initialize(server)
            result = await self._request(server, "tools/list", {}, session)
            server["_protocol"] = "2025-11-25"
        tools = result.get("tools") if isinstance(result, dict) else None
        if not isinstance(tools, list):
            raise McpProtocolError("MCP tools/list returned an invalid result.")
        return [tool for tool in tools[:100] if isinstance(tool, dict)]

    async def call_tool(
        self, server: dict[str, Any], name: str, arguments: dict[str, Any]
    ) -> dict[str, Any]:
        params = {"name": name, "arguments": arguments}
        if server.get("_protocol") == "2026-07-28":
            result = await self._modern_request(server, "tools/call", params, name)
        else:
            session, _ = await self._initialize(server)
            result = await self._request(server, "tools/call", params, session)
        return {"ok": not bool(result.get("isError")), "result": result}

    async def _modern_request(
        self,
        server: dict[str, Any],
        method: str,
        params: dict[str, Any],
        name: str | None = None,
    ) -> dict[str, Any]:
        modern_params = {
            **params,
            "_meta": {
                "io.modelcontextprotocol/clientInfo": {
                    "name": "local-coding-agent",
                    "version": "0.1.0",
                }
            },
        }
        headers = {"MCP-Protocol-Version": "2026-07-28", "Mcp-Method": method}
        if name:
            headers["Mcp-Name"] = name
        result, _ = await self._post(
            server,
            {
                "jsonrpc": "2.0",
                "id": str(uuid.uuid4()),
                "method": method,
                "params": modern_params,
            },
            None,
            extra_headers=headers,
        )
        return result

    async def _initialize(self, server: dict[str, Any]) -> tuple[str | None, dict[str, Any]]:
        result, session = await self._post(
            server,
            {
                "jsonrpc": "2.0",
                "id": str(uuid.uuid4()),
                "method": "initialize",
                "params": {
                    "protocolVersion": "2025-11-25",
                    "capabilities": {},
                    "clientInfo": {"name": "local-coding-agent", "version": "0.1.0"},
                },
            },
            None,
        )
        await self._post(
            server,
            {"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}},
            session,
            notification=True,
        )
        return session, result

    async def _request(
        self, server: dict[str, Any], method: str, params: dict[str, Any], session: str | None
    ) -> dict[str, Any]:
        result, _ = await self._post(
            server,
            {"jsonrpc": "2.0", "id": str(uuid.uuid4()), "method": method, "params": params},
            session,
        )
        return result

    async def _post(
        self,
        server: dict[str, Any],
        payload: dict[str, Any],
        session: str | None,
        notification: bool = False,
        extra_headers: dict[str, str] | None = None,
    ) -> tuple[dict[str, Any], str | None]:
        headers = {
            "Accept": "application/json, text/event-stream",
            "Content-Type": "application/json",
        }
        if session:
            headers["Mcp-Session-Id"] = session
        headers.update(extra_headers or {})
        if "MCP_AUTHORIZATION" in server.get("env_keys", []):
            authorization = os.environ.get("MCP_AUTHORIZATION")
            if authorization:
                headers["Authorization"] = authorization
        await require_public_or_loopback(server["url"])
        async with httpx.AsyncClient(
            timeout=httpx.Timeout(30, connect=10), transport=self.transport
        ) as client:
            response = await client.post(server["url"], json=payload, headers=headers)
        response.raise_for_status()
        if notification and not response.content:
            return {}, response.headers.get("Mcp-Session-Id") or session
        if len(response.content) > 2_000_000:
            raise McpProtocolError("MCP response exceeded 2 MB.")
        data = _response_json(response)
        if "error" in data:
            raise McpProtocolError(str(data["error"])[:2_000])
        result = data.get("result")
        if not isinstance(result, dict):
            raise McpProtocolError("MCP response did not contain an object result.")
        return result, response.headers.get("Mcp-Session-Id") or session


class StdioMcpClient:
    def __init__(self, timeout_seconds: float = 30):
        self.timeout_seconds = timeout_seconds

    async def list_tools(self, server: dict[str, Any]) -> list[dict[str, Any]]:
        result = await self._run(server, "tools/list", {})
        tools = result.get("tools") if isinstance(result, dict) else None
        if not isinstance(tools, list):
            raise McpProtocolError("MCP tools/list returned an invalid result.")
        return [tool for tool in tools[:100] if isinstance(tool, dict)]

    async def call_tool(
        self, server: dict[str, Any], name: str, arguments: dict[str, Any]
    ) -> dict[str, Any]:
        result = await self._run(
            server, "tools/call", {"name": name, "arguments": arguments}
        )
        return {"ok": not bool(result.get("isError")), "result": result}

    async def _run(
        self, server: dict[str, Any], method: str, params: dict[str, Any]
    ) -> dict[str, Any]:
        argv = server.get("argv")
        if not isinstance(argv, list) or not argv or not Path(argv[0]).is_absolute():
            raise McpProtocolError("MCP stdio configuration is invalid.")
        raw_executable = str(argv[0])
        if raw_executable.startswith(("\\\\", "//")):
            raise McpProtocolError("MCP stdio executable must be a local regular file.")
        try:
            executable = Path(raw_executable).resolve(strict=True)
        except OSError as error:
            raise McpProtocolError("MCP stdio executable was not found.") from error
        blocked_names = {
            "bash", "cmd", "cmd.exe", "node", "node.exe", "npx", "npx.cmd",
            "powershell", "powershell.exe", "pwsh", "pwsh.exe", "python",
            "python.exe", "sh", "uvx", "uvx.exe",
        }
        blocked_suffixes = {
            ".bat", ".cmd", ".com", ".js", ".ps1", ".py", ".sh", ".vbs", ".wsf"
        }
        if (
            not executable.is_file()
            or executable.name.lower() in blocked_names
            or executable.suffix.lower() in blocked_suffixes
        ):
            raise McpProtocolError("MCP stdio executable must be a local regular binary.")
        argv = [str(executable), *argv[1:]]
        env_keys = server.get("env_keys", [])
        invalid_env = (
            not isinstance(env_keys, list)
            or any(
                not isinstance(key, str)
                or not re.fullmatch(r"[A-Z_][A-Z0-9_]{0,127}", key)
                or dangerous_mcp_env_key(key)
                for key in env_keys
            )
        )
        if invalid_env:
            raise McpProtocolError("MCP stdio environment configuration is unsafe.")
        env = {
            key: value
            for key in (
                "LANG",
                "LC_ALL",
                "SYSTEMROOT",
                "TEMP",
                "TMP",
                "WINDIR",
            )
            if (value := os.environ.get(key)) is not None
        }
        env.update(
            {
                key: os.environ[key]
                for key in env_keys
                if key in os.environ
            }
        )
        flags = (
            subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP
            if os.name == "nt"
            else 0
        )
        try:
            process = await asyncio.create_subprocess_exec(
                *argv,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                cwd=str(Path(argv[0]).parent),
                env=env,
                shell=False,
                creationflags=flags,
                start_new_session=os.name != "nt",
                limit=2_000_001,
            )
        except OSError as error:
            raise McpProtocolError("MCP stdio server could not start.") from error
        stderr_task = asyncio.create_task(self._drain_stderr(process.stderr))
        try:
            result = await asyncio.wait_for(
                self._protocol(process, method, params), self.timeout_seconds
            )
        except TimeoutError as error:
            raise McpProtocolError("MCP stdio server timed out.") from error
        finally:
            cleanup = asyncio.create_task(self._cleanup(process, stderr_task))
            try:
                await asyncio.shield(cleanup)
            except asyncio.CancelledError:
                await cleanup
                raise
        return result

    async def _protocol(self, process, method: str, params: dict[str, Any]):
        budget = [0]
        initialize_id = str(uuid.uuid4())
        await self._send(
            process.stdin,
            {
                "jsonrpc": "2.0",
                "id": initialize_id,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2025-11-25",
                    "capabilities": {},
                    "clientInfo": {"name": "local-coding-agent", "version": "0.1.0"},
                },
            },
        )
        initialized = await self._receive(process.stdout, initialize_id, budget)
        if initialized.get("protocolVersion") != "2025-11-25":
            raise McpProtocolError("MCP stdio protocol version was not accepted.")
        await self._send(
            process.stdin,
            {"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}},
        )
        request_id = str(uuid.uuid4())
        await self._send(
            process.stdin,
            {
                "jsonrpc": "2.0",
                "id": request_id,
                "method": method,
                "params": params,
            },
        )
        return await self._receive(process.stdout, request_id, budget)

    @staticmethod
    async def _send(writer, payload: dict[str, Any]) -> None:
        data = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode() + b"\n"
        if len(data) > 2_000_000:
            raise McpProtocolError("MCP stdio message exceeded 2 MB.")
        writer.write(data)
        await writer.drain()

    @staticmethod
    async def _receive(reader, request_id: str, budget: list[int]) -> dict[str, Any]:
        while True:
            try:
                line = await reader.readline()
            except (ValueError, asyncio.LimitOverrunError) as error:
                raise McpProtocolError("MCP stdio output exceeded 2 MB.") from error
            if not line:
                raise McpProtocolError("MCP stdio server closed without a response.")
            budget[0] += len(line)
            if budget[0] > 2_000_000:
                raise McpProtocolError("MCP stdio output exceeded 2 MB.")
            try:
                message = json.loads(line)
            except (json.JSONDecodeError, UnicodeDecodeError) as error:
                raise McpProtocolError("MCP stdio returned invalid JSON.") from error
            if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
                raise McpProtocolError("MCP stdio returned an invalid JSON-RPC message.")
            if "id" not in message and isinstance(message.get("method"), str):
                continue
            if "method" in message or message.get("id") != request_id:
                raise McpProtocolError("MCP stdio response ID did not match the request.")
            if "error" in message:
                raise McpProtocolError("MCP stdio server returned an error.")
            result = message.get("result")
            if not isinstance(result, dict):
                raise McpProtocolError("MCP response did not contain an object result.")
            return result

    @staticmethod
    async def _drain_stderr(reader) -> None:
        while await reader.read(65_536):
            pass

    @classmethod
    async def _cleanup(cls, process, stderr_task: asyncio.Task[None]) -> None:
        with suppress(Exception):
            await cls._stop(process)
        try:
            await asyncio.wait_for(stderr_task, 0.25)
        except TimeoutError:
            stderr_task.cancel()
        except Exception:
            pass
        await asyncio.gather(stderr_task, return_exceptions=True)

    @staticmethod
    async def _stop(process) -> None:
        if process.stdin is not None:
            with suppress(Exception):
                process.stdin.close()
        with suppress(Exception):
            await asyncio.wait_for(process.wait(), 0.1)
        # Always target the original process group, even if the leader just exited.
        await StdioMcpClient._terminate_tree(process)
        try:
            await asyncio.wait_for(process.wait(), 1)
        except TimeoutError:
            with suppress(ProcessLookupError):
                process.kill()
            with suppress(Exception):
                await asyncio.wait_for(process.wait(), 1)

    @staticmethod
    async def _terminate_tree(process) -> None:
        pid = getattr(process, "pid", None)
        if os.name == "nt" and pid:
            # ponytail: taskkill is best-effort after leader exit; use a Job Object
            # if untrusted MCP servers ever require a hard descendant guarantee.
            taskkill = Path(os.environ.get("SYSTEMROOT", r"C:\Windows")) / "System32" / "taskkill.exe"
            with suppress(OSError, subprocess.SubprocessError):
                await asyncio.to_thread(
                    subprocess.run,
                    [str(taskkill), "/PID", str(pid), "/T", "/F"],
                    check=False,
                    shell=False,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=3,
                )
        elif pid:
            with suppress(OSError):
                os.killpg(pid, signal.SIGTERM)
            await asyncio.sleep(0.1)
            with suppress(OSError):
                os.killpg(pid, signal.SIGKILL)
        else:
            with suppress(ProcessLookupError):
                if process.returncode is not None:
                    return
                process.terminate()


def _response_json(response: httpx.Response) -> dict[str, Any]:
    content_type = response.headers.get("content-type", "")
    if "text/event-stream" in content_type:
        payload = next(
            (line[5:].strip() for line in response.text.splitlines() if line.startswith("data:")),
            "",
        )
        data = json.loads(payload)
    else:
        data = response.json()
    if not isinstance(data, dict):
        raise McpProtocolError("MCP response was not a JSON object.")
    return data


def model_tool_definitions(
    server: dict[str, Any], tools: list[dict[str, Any]], used_names: set[str]
) -> tuple[list[dict[str, Any]], dict[str, tuple[dict[str, Any], str]]]:
    definitions: list[dict[str, Any]] = []
    bindings: dict[str, tuple[dict[str, Any], str]] = {}
    for index, tool in enumerate(tools):
        original = tool.get("name")
        schema = tool.get("inputSchema") or {"type": "object", "properties": {}}
        if not isinstance(original, str) or not original or not isinstance(schema, dict):
            continue
        if schema.get("type") != "object" or len(json.dumps(schema).encode()) > 50_000:
            continue
        safe = re.sub(r"[^A-Za-z0-9_-]", "_", original)
        base = f"mcp_{server['id'][:8]}_{safe}"[:60]
        name = base
        suffix = 1
        while name in used_names:
            suffix += 1
            name = f"{base[:60 - len(str(suffix))]}_{suffix}"
        used_names.add(name)
        definitions.append(
            {
                "type": "function",
                "function": {
                    "name": name,
                    "description": str(tool.get("description") or f"MCP tool {original}")[:1_000],
                    "parameters": schema,
                },
            }
        )
        bindings[name] = (server, original)
        if index >= 99:
            break
    return definitions, bindings
