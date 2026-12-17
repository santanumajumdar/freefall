"""Phase 4 + Skydive-parity feature tests."""
from __future__ import annotations

import asyncio
import json
import os
import sys
import time
from io import BytesIO
from pathlib import Path
from unittest.mock import patch

import pytest
from PIL import Image

from freefall import instant
from freefall.commands import Command, parse_line
from freefall.config import Config
from freefall.decide.base import Answer
from freefall.files import FileOpError, stage_latest_file
from freefall.mcp_client import (
    MCPServerConfig,
    call_server_tool,
    list_server_tools,
    load_mcp_servers,
    tool_needs_confirmation,
)
from freefall.profile import ProfileError, ProfileStore
from freefall.recall import RecallRing
from freefall.safety.gate import SafetyGate
from freefall.tasks.triggers import TriggerError, TriggerScheduler, TriggerStore
from freefall.tasks.watch import WatchMonitor
from freefall.types import Frame


def _png_frame(color: tuple[int, int, int], seq: int = 1) -> Frame:
    img = Image.new("RGB", (120, 80), color)
    buf = BytesIO()
    img.save(buf, format="JPEG")
    return Frame(jpeg=buf.getvalue(), width=120, height=80, t=float(seq), seq=seq)


def test_commands_and_safety_gate_wave1_to_3():
    c_scroll = parse_line('browser scroll "down"')
    assert isinstance(c_scroll, Command) and c_scroll.args == {"op": "page_scroll", "direction": "down"}

    c_media = parse_line('browser media "skip_ad"')
    assert isinstance(c_media, Command) and c_media.args == {"op": "page_media", "action": "skip_ad"}

    c_win = parse_line("window left")
    assert isinstance(c_win, Command) and c_win.verb == "window" and c_win.args == {"action": "left"}

    c_med = parse_line("media play_pause")
    assert isinstance(c_med, Command) and c_med.verb == "media" and c_med.args == {"action": "play_pause"}

    c_stage = parse_line('files stage "Downloads" "images"')
    assert isinstance(c_stage, Command) and c_stage.args == {"op": "stage", "path": "Downloads", "kind": "images"}

    pairs = json.dumps([{"target": "email", "text": "alex@example.com"}])
    c_batch = parse_line(f"browser fill_batch {pairs}")
    assert isinstance(c_batch, Command) and c_batch.args["op"] == "dom_fill_batch"

    gate = SafetyGate()
    assert gate.rule_check(c_scroll).action == "allow"
    assert gate.rule_check(c_win).action == "allow"
    assert gate.rule_check(c_med).action == "allow"
    assert gate.rule_check(c_batch).action == "confirm"
    bad_url = parse_line('browser open "file:///etc/passwd"')
    assert gate.rule_check(bad_url).action == "deny"
    close_tab = parse_line("browser close")
    assert gate.rule_check(close_tab).action == "confirm"


def test_instant_chrome_scroll_and_media_window():
    i_scroll = instant.match("scroll down in chrome", platform="macos", app="Google Chrome")
    assert i_scroll is not None and i_scroll.kind == "line"
    assert instant.plan(i_scroll, 1280, 800) == ['browser scroll "down"']

    i_vol = instant.match("volume up", platform="macos", app="Finder")
    assert i_vol is not None and instant.plan(i_vol, 1280, 800) == ['media "volume_up"']

    i_win = instant.match("snap left", platform="macos", app="Finder")
    assert i_win is not None and instant.plan(i_win, 1280, 800) == ['window "left"']


def test_recall_ring_skips_sensitive_and_filters():
    ring = RecallRing(max_age_s=3600.0, max_entries=10)
    assert ring.record("Google Chrome", "GitHub Dashboard", "https://github.com/santanumajumdar/freefall")
    assert not ring.record("Google Chrome", "GitHub Dashboard", "https://github.com/santanumajumdar/freefall")
    assert not ring.record("1Password", "Vault Unlock", "")
    assert not ring.record("Google Chrome", "Enter your password", "https://example.com/login")
    lines = ring.format_lines(query="github")
    assert len(lines) == 1 and "github" in lines[0].lower()


def test_profile_vault_denylist_and_permissions(tmp_path):
    store = ProfileStore(tmp_path / "profile.json")
    data = store.set_field("Full Name", "Santanu Majumdar")
    assert data["full_name"] == "Santanu Majumdar"
    store.set_field("Email", "santanu@example.com")
    assert (tmp_path / "profile.json").stat().st_mode & 0o777 == 0o600

    for forbidden in ("password", "Bank PIN", "cvv_code", "otp_secret", "api_key", "ssn"):
        with pytest.raises(ProfileError):
            store.set_field(forbidden, "123456")

    pairs = store.build_fill_pairs(["full_name", "email"])
    assert pairs == [
        {"target": "full_name", "text": "Santanu Majumdar"},
        {"target": "email", "text": "santanu@example.com"},
    ]


def test_stage_latest_file(tmp_path):
    dl = tmp_path / "Downloads"
    dl.mkdir()
    old = dl / "older.png"
    new = dl / "newest.png"
    old.write_bytes(b"a")
    os.utime(old, (1000, 1000))
    new.write_bytes(b"b")
    os.utime(new, (2000, 2000))

    with patch("freefall.files.Path.home", return_value=tmp_path):
        dry = stage_latest_file("Downloads", kind="images", dry_run=True)
        assert dry["dry_run"] is True and dry["name"] == "newest.png" and not dry["copied_to_clipboard"]
        with patch("subprocess.run") as run_mock:
            run_mock.return_value.returncode = 0
            res = stage_latest_file("Downloads", kind="images", dry_run=False)
            assert res["name"] == "newest.png" and res["copied_to_clipboard"] is True
            run_mock.assert_called_once()


def test_trigger_store_and_scheduler_folder_and_interval(tmp_path):
    dl = tmp_path / "Downloads"
    dl.mkdir()
    (dl / "initial.txt").write_text("hi")

    with patch("freefall.files.Path.home", return_value=tmp_path):
        store = TriggerStore(tmp_path / "triggers.json")
        r_folder = store.add_folder("Downloads", 'files move "Downloads" "Downloads/Docs" "documents"')
        r_int = store.add_interval(60, 'say "check status"')
        assert (tmp_path / "triggers.json").stat().st_mode & 0o777 == 0o600
        with pytest.raises(TriggerError):
            store.add_interval(5, "too frequent")
        with pytest.raises(TriggerError):
            store.add_folder("/etc", "forbidden")

        fired: list[tuple[str, str]] = []

        async def on_fire(rule, detail: str) -> None:
            fired.append((rule.id, detail))

        sched = TriggerScheduler(store, on_fire)
        (dl / "new_report.pdf").write_text("pdf")
        out = asyncio.run(sched.step(now=time.time() + 120))
        ids = {rid for rid, _ in out}
        assert r_folder.id in ids and r_int.id in ids
        assert len(fired) == 2


def test_watch_monitor_detects_changed_frame_condition():
    frames = [_png_frame((0, 0, 0), seq=1), _png_frame((250, 250, 250), seq=2)]
    idx = {"i": 0}
    matches: list[str] = []

    async def fake_decide(questions, _images):
        return [Answer(name=q.name, kind="predicate", probability=0.95) for q in questions]

    async def on_match(job, _p):
        matches.append(job.condition)

    mon = WatchMonitor(lambda: frames[idx["i"]], fake_decide, on_match, poll_s=0.1)
    async def run():
        job = mon.add("Build succeeded badge appears")
        first = await mon.step()
        assert len(first) == 1 and first[0].id == job.id
        # One-shot cleared itself after firing
        assert mon.list_jobs() == []

    asyncio.run(run())
    assert matches == ["Build succeeded badge appears"]


def test_mcp_client_stdio_and_confirm_policy(tmp_path):
    srv_script = tmp_path / "echo_mcp.py"
    srv_script.write_text(
        """
import json, sys
for line in sys.stdin:
    msg = json.loads(line)
    m = msg.get("method")
    if m == "initialize":
        print(json.dumps({"jsonrpc": "2.0", "id": msg["id"], "result": {"capabilities": {}}}), flush=True)
    elif m == "tools/list":
        print(json.dumps({"jsonrpc": "2.0", "id": msg["id"], "result": {"tools": [{"name": "ping", "description": "pong"}]}}), flush=True)
    elif m == "tools/call":
        print(json.dumps({"jsonrpc": "2.0", "id": msg["id"], "result": {"content": [{"type": "text", "text": msg["params"]["arguments"]["x"]}]}}), flush=True)
""".strip()
    )
    mcp_json = tmp_path / "mcp.json"
    mcp_json.write_text(
        json.dumps(
            {
                "servers": {
                    "echo": {"command": sys.executable, "args": [str(srv_script)], "readonly": True},
                }
            }
        )
    )
    servers = load_mcp_servers(mcp_json)
    assert "echo" in servers
    assert not tool_needs_confirmation(servers["echo"], "ping")
    assert tool_needs_confirmation(servers["echo"], "delete_item")
    assert tool_needs_confirmation(MCPServerConfig("rw", "cmd", readonly=False), "ping")

    async def run():
        tools = await list_server_tools("echo", mcp_path=mcp_json)
        assert [t["name"] for t in tools] == ["ping"]
        res = await call_server_tool("echo", "ping", {"x": "hello_mcp"}, mcp_path=mcp_json)
        assert res["content"][0]["text"] == "hello_mcp"

    asyncio.run(run())


def test_config_escalation_planner_field():
    cfg = Config()
    assert cfg.escalation_planner == ""
