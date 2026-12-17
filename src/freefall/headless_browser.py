"""Background Headless Chrome CDP worker (invisible multi-tab research & automation).

Launches an isolated headless Google Chrome instance using Chrome DevTools Protocol
(CDP) over loopback WebSocket, so web scraping, form reading, and navigation
run silently in the background without moving your cursor or stealing window focus.
"""
from __future__ import annotations

import asyncio
import json
import re
import shutil
import socket
import urllib.request
from pathlib import Path
from typing import Any

from websockets.asyncio.client import connect as ws_connect

_ALLOWED_URL = re.compile(r"^https?://", re.I)

_CHROME_CANDIDATES = (
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    "/Applications/Chromium.app/Contents/MacOS/Chromium",
    "/Applications/Brave Browser.app/Contents/MacOS/Brave Browser",
    "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
)


class HeadlessBrowserError(RuntimeError):
    """Raised when headless browser execution fails or is refused."""


def find_chrome_executable() -> str | None:
    """Locate an installed Chromium-family browser binary."""
    for cand in _CHROME_CANDIDATES:
        if Path(cand).is_file():
            return cand
    for name in ("google-chrome", "chromium", "chromium-browser"):
        hit = shutil.which(name)
        if hit:
            return hit
    return None


def _pick_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _validate_url(url: str) -> str:
    clean = (url or "").strip()
    if not clean or not _ALLOWED_URL.match(clean):
        raise HeadlessBrowserError("only http:// or https:// URLs are allowed")
    return clean


class HeadlessBrowser:
    """Isolated headless Chromium CDP client scoped to a local user-data dir."""

    def __init__(self, data_dir: str | Path | None = None, *, executable: str | None = None) -> None:
        base = Path(data_dir) if data_dir else (Path.home() / ".freefall")
        self.profile_dir = base / "headless-profile"
        self.executable = executable
        self._proc: asyncio.subprocess.Process | None = None
        self._port: int | None = None
        self._ws = None
        self._msg_id = 0
        self._lock = asyncio.Lock()

    @property
    def running(self) -> bool:
        return self._proc is not None and self._proc.returncode is None

    async def start(self) -> None:
        if self.running and self._ws is not None:
            return
        exe = self.executable or find_chrome_executable()
        if not exe:
            raise HeadlessBrowserError("Google Chrome or Chromium not found on this Mac")
        self.profile_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        port = _pick_free_port()
        self._proc = await asyncio.create_subprocess_exec(
            exe,
            "--headless=new",
            "--disable-gpu",
            "--no-first-run",
            "--no-default-browser-check",
            f"--remote-debugging-port={port}",
            f"--user-data-dir={self.profile_dir}",
            "about:blank",
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
        )
        self._port = port
        ws_url = await self._wait_page_ws(port)
        self._ws = await ws_connect(ws_url, max_size=8 << 20)
        await self._cdp("Page.enable", {})
        await self._cdp("Runtime.enable", {})

    async def _wait_page_ws(self, port: int, timeout_s: float = 8.0) -> str:
        deadline = asyncio.get_running_loop().time() + timeout_s
        while asyncio.get_running_loop().time() < deadline:
            if self._proc is not None and self._proc.returncode is not None:
                raise HeadlessBrowserError("headless Chrome exited early")
            try:
                def _fetch() -> list[dict]:
                    with urllib.request.urlopen(f"http://127.0.0.1:{port}/json/list", timeout=1.0) as resp:
                        return json.loads(resp.read().decode("utf-8"))

                targets = await asyncio.to_thread(_fetch)
                for t in targets:
                    if t.get("type") == "page" and t.get("webSocketDebuggerUrl"):
                        return str(t["webSocketDebuggerUrl"])
            except Exception:
                pass
            await asyncio.sleep(0.15)
        raise HeadlessBrowserError("timed out waiting for headless Chrome CDP")

    async def _cdp(self, method: str, params: dict[str, Any] | None = None, *, timeout_s: float = 12.0) -> Any:
        if self._ws is None:
            raise HeadlessBrowserError("headless Chrome is not connected")
        self._msg_id += 1
        req_id = self._msg_id
        payload = json.dumps({"id": req_id, "method": method, "params": params or {}})
        await self._ws.send(payload)
        async with asyncio.timeout(timeout_s):
            while True:
                raw = await self._ws.recv()
                msg = json.loads(raw)
                if msg.get("id") == req_id:
                    if "error" in msg and msg["error"] is not None:
                        raise HeadlessBrowserError(str(msg["error"]))
                    return msg.get("result") or {}

    async def eval_js(self, expression: str) -> Any:
        res = await self._cdp(
            "Runtime.evaluate",
            {
                "expression": expression,
                "awaitPromise": True,
                "returnByValue": True,
            },
        )
        exc = res.get("exceptionDetails")
        if exc:
            raise HeadlessBrowserError(str(exc.get("text") or "JS evaluation error"))
        return (res.get("result") or {}).get("value")

    async def open_url(self, url: str) -> dict[str, Any]:
        safe_url = _validate_url(url)
        async with self._lock:
            await self.start()
            await self._cdp("Page.navigate", {"url": safe_url})
            await asyncio.sleep(0.6)
            info = await self.eval_js(
                "({title: document.title || '', url: location.href, text: (document.body?.innerText || '').replace(/\\s+/g, ' ').trim().slice(0, 2500)})"
            )
            return dict(info) if isinstance(info, dict) else {"url": safe_url}

    async def read_page(self, max_chars: int = 3000) -> dict[str, Any]:
        async with self._lock:
            if not self.running:
                raise HeadlessBrowserError("no active headless page (call open first)")
            lim = max(100, min(8000, int(max_chars)))
            info = await self.eval_js(
                f"({{title: document.title || '', url: location.href, text: (document.body?.innerText || '').replace(/\\s+/g, ' ').trim().slice(0, {lim})}})"
            )
            return dict(info) if isinstance(info, dict) else {"title": "", "url": "", "text": ""}

    async def click(self, target: str) -> dict[str, Any]:
        q = (target or "").strip()
        if not q:
            raise HeadlessBrowserError("click target required")
        async with self._lock:
            if not self.running:
                raise HeadlessBrowserError("no active headless page")
            js = f"""
            (() => {{
                const q = {json.dumps(q.lower())};
                const els = [...document.querySelectorAll('a,button,[role="button"],input[type="submit"],[aria-label]')];
                const hit = els.find(e => (e.getAttribute('aria-label') || '').toLowerCase() === q)
                         || els.find(e => (e.innerText || e.value || '').trim().toLowerCase() === q)
                         || els.find(e => (e.innerText || e.getAttribute('aria-label') || '').toLowerCase().includes(q));
                if (!hit) return {{ok: false, error: 'element not found'}};
                if (hit.type === 'password') return {{ok: false, error: 'refused password element'}};
                hit.click();
                return {{ok: true, clicked: (hit.innerText || hit.getAttribute('aria-label') || q).slice(0, 80)}};
            }})()
            """
            res = await self.eval_js(js)
            if not isinstance(res, dict) or not res.get("ok"):
                raise HeadlessBrowserError(str((res or {}).get("error") or "click failed"))
            return res

    async def fill(self, target: str, text: str) -> dict[str, Any]:
        q = (target or "").strip()
        if not q:
            raise HeadlessBrowserError("fill target required")
        async with self._lock:
            if not self.running:
                raise HeadlessBrowserError("no active headless page")
            js = f"""
            (() => {{
                const q = {json.dumps(q.lower())};
                const val = {json.dumps(text or '')};
                const els = [...document.querySelectorAll('input,textarea,[contenteditable="true"]')];
                const hit = els.find(e =>
                    (e.getAttribute('aria-label') || '').toLowerCase().includes(q) ||
                    (e.getAttribute('placeholder') || '').toLowerCase().includes(q) ||
                    (e.getAttribute('name') || '').toLowerCase().includes(q)
                );
                if (!hit) return {{ok: false, error: 'input not found'}};
                if (hit.type === 'password' || /password|passcode|otp|cvv|ssn/i.test(hit.name || ''))
                    return {{ok: false, error: 'refused sensitive field'}};
                hit.focus();
                if ('value' in hit) {{
                    hit.value = val;
                    hit.dispatchEvent(new Event('input', {{bubbles: true}}));
                    hit.dispatchEvent(new Event('change', {{bubbles: true}}));
                }} else {{
                    hit.textContent = val;
                }}
                return {{ok: true}};
            }})()
            """
            res = await self.eval_js(js)
            if not isinstance(res, dict) or not res.get("ok"):
                raise HeadlessBrowserError(str((res or {}).get("error") or "fill failed"))
            return res

    async def close(self) -> None:
        ws, self._ws = self._ws, None
        proc, self._proc = self._proc, None
        if ws is not None:
            try:
                await ws.close()
            except Exception:
                pass
        if proc is not None and proc.returncode is None:
            proc.terminate()
            try:
                await asyncio.wait_for(proc.wait(), timeout=2.5)
            except TimeoutError:
                proc.kill()
                await proc.wait()
