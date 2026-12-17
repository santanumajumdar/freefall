"""Tests for all 10 Phase 5 Autonomous OS Copilot modules."""
from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from unittest.mock import patch

import pytest
from PIL import Image

from freefall.copilot_inbox import CopilotError, DraftStore
from freefall.headless_browser import HeadlessBrowser, HeadlessBrowserError, _validate_url
from freefall.safety.autonomy import AutonomyPolicyError, AutonomyPolicyStore
from freefall.sandbox_exec import (
    SandboxError,
    images_to_pdf,
    merge_csv_files,
    run_sandbox_python,
    summarize_user_folder,
)
from freefall.semantic_index import search_local_files
from freefall.tasks.dag import DAGError, DAGStore
from freefall.tasks.macros import MacroError, MacroStore
from freefall.tasks.swarm_pool import SwarmPool
from freefall.tasks.triggers import TriggerScheduler, TriggerStore
from freefall.undo import UndoJournal


def test_headless_browser_url_and_state_guards(tmp_path):
    assert _validate_url("https://example.com") == "https://example.com"
    with pytest.raises(HeadlessBrowserError):
        _validate_url("file:///etc/passwd")
    hb = HeadlessBrowser(tmp_path)
    assert not hb.running
    with pytest.raises(HeadlessBrowserError):
        asyncio.run(hb.read_page())


def test_dag_checkpoint_store_retry_and_deps(tmp_path):
    store = DAGStore(tmp_path)
    plan = store.create(
        "Monthly invoice pipeline",
        [
            {"id": "s1", "title": "Fetch", "action": "headless open", "deps": []},
            {"id": "s2", "title": "Merge", "action": "sandbox merge_csv", "deps": ["s1"]},
        ],
    )
    assert [n.id for n in plan.ready_nodes()] == ["s1"]
    dag_file = tmp_path / "runs" / f"dag_{plan.id}.json"
    assert dag_file.stat().st_mode & 0o777 == 0o600

    # Failure within retry budget keeps node pending
    plan.mark("s1", "failed", result="timeout")
    store.save(plan)
    reloaded = store.load(plan.id)
    assert reloaded.get_node("s1").retries == 1
    assert reloaded.get_node("s1").status == "pending"

    reloaded.mark("s1", "done", result="downloaded 3 csvs")
    store.save(reloaded)
    assert [n.id for n in store.load(plan.id).ready_nodes()] == ["s2"]

    with pytest.raises(DAGError):
        store.create("Bad cycle", [{"id": "a", "title": "A", "action": "x", "deps": ["b"]}, {"id": "b", "title": "B", "action": "y", "deps": ["a"]}])


def test_sandbox_python_csv_pdf_and_summary(tmp_path):
    ok_res = run_sandbox_python("import json\nprint(json.dumps({'sum': sum([1, 2, 3])}))", work_dir=tmp_path / "sbx")
    assert ok_res["ok"] is True
    assert json.loads(ok_res["stdout"])["sum"] == 6

    for bad_code in ("import os\nos.listdir('.')", "import subprocess", "open('/etc/passwd')", "x = (1).__class__"):
        with pytest.raises(SandboxError):
            run_sandbox_python(bad_code, work_dir=tmp_path / "sbx")

    dl = tmp_path / "Downloads"
    dl.mkdir()
    (dl / "a.csv").write_text("name,qty\napple,2\n")
    (dl / "b.csv").write_text("name,qty\npear,5\n")
    img_path = dl / "pic.png"
    Image.new("RGB", (32, 32), (10, 120, 200)).save(img_path)

    with patch("freefall.files.Path.home", return_value=tmp_path):
        merged = merge_csv_files("Downloads", "Downloads/out.csv")
        assert merged["merged_files"] == 2 and merged["row_count"] == 2
        assert "pear,5" in (dl / "out.csv").read_text()

        pdf = images_to_pdf("Downloads", "Downloads/out.pdf")
        assert pdf["image_count"] == 1 and (dl / "out.pdf").stat().st_size > 100

        summ = summarize_user_folder("Downloads")
        assert summ["files"] == 5 and ".csv" in summ["top_extensions"]


def test_semantic_index_skips_secrets_and_ranks_hits(tmp_path):
    docs = tmp_path / "Documents"
    docs.mkdir()
    (docs / "q4_revenue_deck.md").write_text("Q4 revenue target is 14M ARR.")
    (docs / ".env").write_text("revenue_api_key=secret123")
    (docs / "notes.txt").write_text("Weekly sync notes")

    with patch("freefall.semantic_index.sys.platform", "linux"):
        res = search_local_files("revenue", home=tmp_path)
    names = [r["name"] for r in res["results"]]
    assert "q4_revenue_deck.md" in names
    assert ".env" not in names


def test_copilot_draft_store_requires_explicit_open(tmp_path):
    store = DraftStore(tmp_path)
    d = store.add(to="alex@example.com", subject="Status", body="Pipeline passed.")
    assert (tmp_path / "drafts.json").stat().st_mode & 0o777 == 0o600
    assert d.status == "pending_approval"

    dry = store.open_approved(d.id, dry_run=True)
    assert dry["dry_run"] is True and store.load()[0].status == "pending_approval"

    with patch("subprocess.run") as run_mock:
        opened = store.open_approved(d.id, dry_run=False)
        assert opened["draft"]["status"] == "opened"
        run_mock.assert_called_once()

    with pytest.raises(CopilotError):
        store.add(to="x", subject="y", body="   ")


def test_event_triggers_clipboard_and_app_transition(tmp_path):
    store = TriggerStore(tmp_path / "triggers.json")
    r_clip = store.add_clipboard("Traceback", 'say "Copied Python traceback"')
    r_app = store.add_app_trigger("exit:zoom.us", 'workspace note "Meeting ended"')

    fired: list[tuple[str, str]] = []

    async def on_fire(rule, detail: str) -> None:
        fired.append((rule.id, detail))

    sched = TriggerScheduler(store, on_fire)
    with patch.object(sched, "_read_clipboard", return_value="Traceback (most recent call last):"):
        out_clip = asyncio.run(sched.step())
    out_app = asyncio.run(sched.notify_app_transition("zoom.us", "Notes"))
    assert [r for r, _ in out_clip] == [r_clip.id]
    assert [r for r, _ in out_app] == [r_app.id]


def test_swarm_pool_runs_parallel_workers():
    pool = SwarmPool(max_workers=2)
    results: list[str] = []

    async def run():
        async def w1():
            await asyncio.sleep(0.02)
            return "alpha"

        async def w2():
            await asyncio.sleep(0.02)
            return "beta"

        async def done(job):
            results.append(job.result)

        pool.submit("task 1", w1, on_done=done)
        pool.submit("task 2", w2, on_done=done)
        await asyncio.sleep(0.08)

    asyncio.run(run())
    assert set(results) == {"alpha", "beta"}
    assert all(w["status"] == "done" for w in pool.status_list())


def test_semantic_macros_and_undo_and_autonomy(tmp_path):
    mstore = MacroStore(tmp_path)
    m = mstore.upsert("Archive Screenshots", ['files mkdir "{folder}"', 'files move "Desktop" "{folder}" "images"'])
    assert (tmp_path / "macros.json").stat().st_mode & 0o777 == 0o600
    assert m.render({"folder": "Pictures/Shots"}) == [
        'files mkdir "Pictures/Shots"',
        'files move "Desktop" "Pictures/Shots" "images"',
    ]
    with pytest.raises(MacroError):
        m.render({"folder": "Pictures/Shots", "password": "bad"})
    with pytest.raises(MacroError):
        m.render({})

    journal = UndoJournal()
    src_dir = tmp_path / "src"
    dst_dir = tmp_path / "dst"
    src_dir.mkdir()
    dst_dir.mkdir()
    f = src_dir / "note.txt"
    f.write_text("hello")
    moved = dst_dir / "note.txt"
    f.replace(moved)
    journal.record_move(f, moved)
    new_dir = tmp_path / "empty_sub"
    new_dir.mkdir()
    journal.record_mkdir(new_dir)

    res = journal.undo(steps=2)
    assert res["ok"] is True and f.exists() and not moved.exists() and not new_dir.exists()

    pstore = AutonomyPolicyStore(tmp_path)
    pol = pstore.set_tier("files_organize", "batch_confirm")
    assert pol["files_organize"] == "batch_confirm"
    assert (tmp_path / "autonomy.json").stat().st_mode & 0o777 == 0o600
    with pytest.raises(AutonomyPolicyError):
        pstore.set_tier("unknown", "auto_allow")


def test_early_transcriber_speculative_on_transcript():
    from freefall.audio.early import EarlyTranscriber

    class FakeSTT:
        name = "fake"

        async def transcribe(self, _pcm, _rate):
            return "click save button"

    seen: list[str] = []

    async def run():
        et = EarlyTranscriber(FakeSTT(), 24000, pause_ms=30, on_transcript=seen.append)
        import struct

        loud = struct.pack("<" + "h" * 720, *([8000] * 720))
        quiet = b"\x00\x00" * 960
        et.feed(loud, loud)
        et.feed(quiet, loud + quiet)
        got = await et.take()
        assert got == "click save button"

    asyncio.run(run())
    assert seen == ["click save button"]


def test_live_agent_macro_recording(tmp_path):
    from freefall.config import Config
    from freefall.live.agent import LiveAgent
    from freefall.server.session import Session

    cfg = Config(data_dir=str(tmp_path))
    s = Session(cfg)
    s.modes = {"dry-run", "background"}
    s.mode = "background"

    class DummyBackend:
        name = "dummy"
        model = "dummy"
        max_fps = 1.0

    class DummyResolver:
        stats: dict = {}

    class DummyDecider:
        pass

    agent = LiveAgent(s, DummyBackend(), DummyResolver(), DummyDecider())

    async def run():
        r1 = await agent.tool_automate(op="macro_record_start", name="Morning Cleanup")
        assert r1["ok"] is True
        agent._maybe_record_macro('open "Downloads"')
        agent._maybe_record_macro('type "my password"')  # filtered out
        agent._maybe_record_macro('files move "Downloads" "Downloads/Images" "images"')
        r2 = await agent.tool_automate(op="macro_record_stop")
        assert r2["ok"] is True
        assert r2["macro"]["steps"] == ['open "Downloads"', 'files move "Downloads" "Downloads/Images" "images"']

    asyncio.run(run())
    asyncio.run(s.close())
