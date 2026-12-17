"""Tests for Phase 2 features: BrowserBridge, browser/shortcut commands, safety checks, and no_visible_effect."""

import asyncio
import json

import pytest
import websockets

from freefall.browser_bridge import BrowserBridge, BrowserBridgeError, load_or_create_token, sanitize_url
from freefall.commands import Command, Rejected, parse_line
from freefall.safety.gate import SafetyGate


def test_shortcut_and_browser_parsing():
    c1 = parse_line('shortcut "Morning Setup"')
    assert isinstance(c1, Command) and c1.verb == "shortcut" and c1.args == {"name": "Morning Setup"}

    c2 = parse_line('shortcut "Summarize" "hello"')
    assert isinstance(c2, Command) and c2.args == {"name": "Summarize", "input": "hello"}

    bad = parse_line('shortcut "../bad"')
    assert isinstance(bad, Rejected)

    b1 = parse_line("browser tabs")
    assert isinstance(b1, Command) and b1.verb == "browser" and b1.args == {"op": "tab_list"}

    b2 = parse_line('browser click "Compose"')
    assert isinstance(b2, Command) and b2.args == {"op": "dom_click", "target": "Compose"}

    b3 = parse_line('browser fill "Search" "invoices"')
    assert isinstance(b3, Command) and b3.args == {"op": "dom_fill", "target": "Search", "text": "invoices"}


def test_safety_gate_rules_for_shortcut_and_browser(monkeypatch):
    import brain_host

    brain_host.as_brain_host(monkeypatch, "macos")
    gate = SafetyGate(decider=None, mode="mutating", platform="macos")
    v_shortcut = gate.rule_check(parse_line('shortcut "Daily Backup"'))
    assert v_shortcut is not None and v_shortcut.action == "confirm"

    v_fill_pw = gate.rule_check(parse_line('browser fill "password" "secret"'))
    assert v_fill_pw is not None and v_fill_pw.action == "confirm"

    v_click_send = gate.rule_check(parse_line('browser click "Send Email"'))
    assert v_click_send is not None and v_click_send.action == "confirm"

    v_click_safe = gate.rule_check(parse_line('browser click "Inbox"'))
    assert v_click_safe is None


def test_browser_bridge_auth_and_rpc(tmp_path):
    tok = load_or_create_token(tmp_path)
    assert len(tok) >= 32
    assert sanitize_url("https://mail.google.com/mail/u/0/#inbox?authuser=1") == "https://mail.google.com/mail/u/0/"

    async def run():
        bridge = await BrowserBridge(tok, port=0).start()
        port = bridge._server.sockets[0].getsockname()[1]
        try:
            # Wrong token is rejected.
            async with websockets.connect(f"ws://127.0.0.1:{port}") as bad_ws:
                await bad_ws.send(json.dumps({"token": "wrong"}))
                with pytest.raises(websockets.ConnectionClosed):
                    await bad_ws.recv()

            # Valid client handles RPC.
            async with websockets.connect(f"ws://127.0.0.1:{port}") as ws:
                await ws.send(json.dumps({"token": tok}))
                await asyncio.sleep(0.05)

                async def responder():
                    msg = json.loads(await ws.recv())
                    await ws.send(json.dumps({"id": msg["id"], "ok": True, "result": [{"id": 1, "title": "Gmail"}]}))

                task = asyncio.create_task(responder())
                tabs = await bridge.call("tab_list")
                await task
                assert tabs == [{"id": 1, "title": "Gmail"}]
        finally:
            await bridge.stop()

    asyncio.run(run())
