"""Lightweight JSON-RPC stdio MCP client bridge (`mcp.json`).

Allows Freefall to connect to user-configured local MCP stdio servers from
`mcp.json` (mode 0o600/0o644) inside `~/.freefall/mcp.json` or `cfg.data_dir`.
Only configured servers in `mcp.json` can be queried or called; the model
cannot supply arbitrary commands or paths.
"""
from __future__ import annotations

import asyncio
import json
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

_MUTATING_TOOL = re.compile(
    r"(create|write|edit|update|delete|remove|send|post|put|patch|run|exec|deploy|move|copy|charge|pay)",
    re.I,
)


class MCPError(RuntimeError):
    """Raised when an MCP server config or tool invocation fails."""


@dataclass(frozen=True)
class MCPServerConfig:
    name: str
    command: str
    args: tuple[str, ...] = ()
    env: dict[str, str] | None = None
    readonly: bool = False


def default_mcp_path(data_dir: str | Path | None = None) -> Path:
    base = Path(data_dir) if data_dir else (Path.home() / ".freefall")
    return base / "mcp.json"


def load_mcp_servers(path: Path | None = None) -> dict[str, MCPServerConfig]:
    """Load configured MCP stdio servers from *path*."""
    target = Path(path) if path else default_mcp_path()
    if not target.exists():
        return {}
    try:
        raw = json.loads(target.read_text("utf-8"))
    except Exception:
        return {}
    servers_obj = raw.get("servers", raw) if isinstance(raw, dict) else {}
    if not isinstance(servers_obj, dict):
        return {}
    out: dict[str, MCPServerConfig] = {}
    for name, spec in servers_obj.items():
        if not isinstance(name, str) or not isinstance(spec, dict):
            continue
        cmd = spec.get("command")
        if not isinstance(cmd, str) or not cmd.strip():
            continue
        raw_args = spec.get("args", [])
        args = tuple(str(a) for a in raw_args) if isinstance(raw_args, list) else ()
        raw_env = spec.get("env")
        env = (
            {str(k): str(v) for k, v in raw_env.items()}
            if isinstance(raw_env, dict)
            else None
        )
        out[name.strip()] = MCPServerConfig(
            name=name.strip(),
            command=cmd.strip(),
            args=args,
            env=env,
            readonly=bool(spec.get("readonly", False)),
        )
    return out


def tool_needs_confirmation(server: MCPServerConfig, tool_name: str) -> bool:
    """Whether invoking *tool_name* on *server* should ask confirmation."""
    if server.readonly and not _MUTATING_TOOL.search(tool_name or ""):
        return False
    return True


async def _stdio_rpc(
    server: MCPServerConfig,
    method: str,
    params: dict[str, Any] | None = None,
    *,
    timeout_s: float = 12.0,
) -> Any:
    """Run a single initialize + request cycle against a stdio MCP server."""
    env = os.environ.copy()
    if server.env:
        env.update(server.env)
    proc = await asyncio.create_subprocess_exec(
        server.command,
        *server.args,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        env=env,
    )
    assert proc.stdin is not None and proc.stdout is not None

    async def _send(msg: dict[str, Any]) -> None:
        line = (json.dumps(msg) + "\n").encode("utf-8")
        proc.stdin.write(line)
        await proc.stdin.drain()

    async def _recv_id(target_id: int) -> dict[str, Any]:
        while True:
            raw = await proc.stdout.readline()
            if not raw:
                err = (await proc.stderr.read()).decode("utf-8", "replace").strip() if proc.stderr else ""
                raise MCPError(err or f"MCP server {server.name!r} closed stdout unexpectedly")
            try:
                msg = json.loads(raw.decode("utf-8"))
            except json.JSONDecodeError:
                continue
            if isinstance(msg, dict) and msg.get("id") == target_id:
                if "error" in msg and msg["error"] is not None:
                    raise MCPError(str(msg["error"]))
                return msg.get("result")

    try:
        async with asyncio.timeout(timeout_s):
            await _send(
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "initialize",
                    "params": {
                        "protocolVersion": "2024-11-05",
                        "capabilities": {},
                        "clientInfo": {"name": "freefall", "version": "0.2"},
                    },
                }
            )
            await _recv_id(1)
            await _send({"jsonrpc": "2.0", "method": "notifications/initialized"})
            await _send(
                {
                    "jsonrpc": "2.0",
                    "id": 2,
                    "method": method,
                    "params": params or {},
                }
            )
            return await _recv_id(2)
    except TimeoutError as exc:
        raise MCPError(f"MCP request timed out after {timeout_s}s") from exc
    finally:
        proc.kill()
        await proc.wait()


async def list_server_tools(
    name: str,
    *,
    mcp_path: Path | None = None,
    timeout_s: float = 10.0,
) -> list[dict[str, Any]]:
    servers = load_mcp_servers(mcp_path)
    server = servers.get(name)
    if server is None:
        raise MCPError(f"unknown MCP server {name!r}")
    res = await _stdio_rpc(server, "tools/list", {}, timeout_s=timeout_s)
    tools = res.get("tools", []) if isinstance(res, dict) else []
    return [
        {
            "name": t.get("name", ""),
            "description": str(t.get("description", ""))[:200],
        }
        for t in tools
        if isinstance(t, dict)
    ]


async def call_server_tool(
    name: str,
    tool_name: str,
    arguments: dict[str, Any] | None = None,
    *,
    mcp_path: Path | None = None,
    timeout_s: float = 15.0,
) -> Any:
    servers = load_mcp_servers(mcp_path)
    server = servers.get(name)
    if server is None:
        raise MCPError(f"unknown MCP server {name!r}")
    if not tool_name:
        raise MCPError("tool_name required")
    return await _stdio_rpc(
        server,
        "tools/call",
        {"name": tool_name, "arguments": arguments or {}},
        timeout_s=timeout_s,
    )
