"""Local authenticated WebSocket bridge for Chrome semantic control.

Binds strictly to 127.0.0.1:8766, writes a 0600 bearer token in the Freefall
data directory (`chrome-bridge.token`), and accepts connections only from local
Chrome extensions (`chrome-extension://` origin) or originless local tests.
"""

from __future__ import annotations

import asyncio
import contextlib
import hmac
import json
import os
import secrets
import uuid
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import websockets

DEFAULT_PORT = 8766
TOKEN_FILE = "chrome-bridge.token"
MAX_TEXT_CHARS = 3000


class BrowserBridgeError(RuntimeError):
    """Raised when the browser bridge is disconnected or rejects an action."""


def load_or_create_token(data_dir: str | Path) -> str:
    d = Path(data_dir).expanduser()
    d.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = d / TOKEN_FILE
    if path.is_file():
        existing = path.read_text(encoding="utf-8").strip()
        if len(existing) >= 32:
            return existing
    token = secrets.token_urlsafe(32)
    fd = os.open(path, os.O_CREAT | os.O_WRONLY | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(token + "\n")
    return token


def sanitize_url(url: str) -> str:
    """Strip query strings and fragments from tab URLs before showing to models."""
    try:
        parts = urlsplit(url)
        if not parts.scheme or not parts.netloc:
            return url[:120]
        return urlunsplit((parts.scheme, parts.netloc, parts.path, "", ""))[:200]
    except Exception:
        return ""


class BrowserBridge:
    """Single-user loopback bridge between the Freefall brain and Chrome."""

    shared: BrowserBridge | None = None

    def __init__(self, token: str, port: int = DEFAULT_PORT):
        self.token = token
        self.port = port
        self._server = None
        self._ws = None
        self._pending: dict[str, asyncio.Future[Any]] = {}

    @property
    def connected(self) -> bool:
        return self._ws is not None

    @staticmethod
    def _allowed_origin(origin: str | None) -> bool:
        if origin is None:
            return True
        return origin.startswith("chrome-extension://")

    async def start(self) -> BrowserBridge:
        async def handler(ws):
            origin = getattr(getattr(ws, "request", None), "headers", {}).get("Origin")
            if not self._allowed_origin(origin):
                await ws.close(1008, "disallowed origin")
                return
            try:
                async with asyncio.timeout(5.0):
                    raw = await ws.recv()
                hello = json.loads(raw)
            except Exception:
                await ws.close(1008, "expected hello")
                return
            tok = hello.get("token") if isinstance(hello, dict) else None
            if not isinstance(tok, str) or not hmac.compare_digest(tok, self.token):
                await ws.close(1008, "invalid token")
                return
            if self._ws is not None and self._ws is not ws:
                with contextlib.suppress(Exception):
                    await self._ws.close(1000, "replaced")
            self._ws = ws
            try:
                async for msg in ws:
                    self._handle_reply(msg)
            finally:
                if self._ws is ws:
                    self._ws = None
                    for fut in list(self._pending.values()):
                        if not fut.done():
                            fut.set_exception(BrowserBridgeError("Chrome bridge disconnected"))
                    self._pending.clear()

        self._server = await websockets.serve(handler, "127.0.0.1", self.port, max_size=2 << 20)
        BrowserBridge.shared = self
        return self

    async def stop(self) -> None:
        if BrowserBridge.shared is self:
            BrowserBridge.shared = None
        if self._ws is not None:
            with contextlib.suppress(Exception):
                await self._ws.close()
            self._ws = None
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()
            self._server = None

    def _handle_reply(self, raw: str | bytes) -> None:
        try:
            data = json.loads(raw)
        except ValueError:
            return
        req_id = data.get("id") if isinstance(data, dict) else None
        if not isinstance(req_id, str):
            return
        fut = self._pending.pop(req_id, None)
        if fut is None or fut.done():
            return
        if data.get("ok") is True:
            fut.set_result(data.get("result"))
        else:
            fut.set_exception(BrowserBridgeError(str(data.get("error") or "browser action failed")))

    async def call(self, op: str, timeout: float = 5.0, **params: Any) -> Any:
        if self._ws is None:
            raise BrowserBridgeError(
                "Chrome bridge is not connected (load clients/chrome-bridge in chrome://extensions)"
            )
        req_id = uuid.uuid4().hex
        loop = asyncio.get_running_loop()
        fut: asyncio.Future[Any] = loop.create_future()
        self._pending[req_id] = fut
        try:
            async with asyncio.timeout(timeout):
                await self._ws.send(json.dumps({"id": req_id, "op": op, "params": params}))
                return await fut
        finally:
            self._pending.pop(req_id, None)
