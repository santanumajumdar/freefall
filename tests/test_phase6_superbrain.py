"""Tests for Phase 6 Supercomputer Brain features (all 9 subsystems)."""
from __future__ import annotations

import asyncio
import json
import stat
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from freefall.ambient import AmbientObserver
from freefall.app_notes import AppNotes
from freefall.brain_router import DualBrainRouter, classify_complexity
from freefall.config import Config
from freefall.context_fusion import ContextFusionEngine
from freefall.council import BrainCouncil
from freefall.critic import ActionCritic, ScreenStateSnapshot
from freefall.live.agent import LiveAgent
from freefall.live.fake import FakeLiveBackend
from freefall.live.resolve import Resolver
from freefall.memory_graph import MemoryGraph
from freefall.recall import RecallRing
from freefall.self_improve import SelfImprovementLoop
from freefall.server.session import Session
from freefall.skill_cache import SkillCacheStore
from freefall.tool_forge import ToolForgeError, ToolForgeStore


def _mode(p: Path) -> int:
    return stat.S_IMODE(p.stat().st_mode)


def test_dual_brain_router_classification_and_escalation():
    router = DualBrainRouter(system1_spec="local:qwen", system2_spec="gemini:pro")
    d1 = router.route("scroll down")
    assert d1.tier == "system1"
    assert d1.model_spec == "local:qwen"
    assert not d1.should_spawn_council

    d2 = router.route("analyze and compare these 5 spreadsheets then summarize discrepancies")
    assert d2.tier == "system2"
    assert d2.model_spec == "gemini:pro"
    assert d2.should_spawn_council

    router.record_outcome(False)
    router.record_outcome(False)
    d3 = router.route("click Submit")
    assert d3.tier == "system2"
    assert "escalated" in d3.reason
    router.record_outcome(True)
    assert router.failure_streak == 0


def test_memory_graph_vector_search_relations_and_redaction(tmp_path: Path):
    mg = MemoryGraph(tmp_path)
    assert _mode(mg.path) == 0o600
    assert mg.remember_episode("My password is secret123", kind="note") is None
    assert mg.remember_episode("Token sk-abcdefghijklmnop1234", kind="note") is None

    mg.link("person", "Priya", "owns", "project", "Q3 Revenue Deck")
    mg.upsert_entity("person", "Priya", {"email": "priya@example.com"})
    ep_id = mg.remember_episode(
        "Exported Q3 revenue numbers with Priya from Downloads spreadsheet",
        kind="task",
        entities=[("person", "Priya"), ("project", "Q3 Revenue Deck")],
    )
    assert ep_id is not None

    res = mg.query("revenue sheet Priya")
    assert res["episodes"]
    assert any("Q3 revenue" in ep["summary"] for ep in res["episodes"])
    assert any(ent["name"] == "Priya" for ent in res["entities"])
    assert any(r["rel"] == "owns" for r in res["relations"])


def test_action_critic_detects_noop_and_suggests_next_strategy():
    critic = ActionCritic()
    snap1 = ScreenStateSnapshot(ts=1.0, app="Google Chrome", title="YouTube", url="https://youtube.com", ax_count=12, frame_hash="abcd")
    snap2 = ScreenStateSnapshot(ts=2.0, app="Google Chrome", title="YouTube", url="https://youtube.com", ax_count=12, frame_hash="abcd")

    c_noop = critic.evaluate(snap1, snap2, action_line="scroll 400 400 0 300", result_status="pointer done", strategy_used="coordinate_click")
    assert c_noop.ok
    assert c_noop.suspicious_noop
    assert c_noop.next_strategy == "chrome_bridge_dom"

    snap3 = ScreenStateSnapshot(ts=3.0, app="Google Chrome", title="YouTube", url="https://youtube.com", ax_count=12, frame_hash="ef99")
    c_ok = critic.evaluate(snap2, snap3, action_line='click @"Play"', result_status="pointer done", strategy_used="ax_element")
    assert c_ok.ok
    assert not c_ok.suspicious_noop


def test_skill_cache_lookup_and_stale_eviction(tmp_path: Path):
    cache = SkillCacheStore(tmp_path)
    cache.record_success(
        app="Finder",
        intent="open downloads folder",
        commands=['open "Downloads"'],
        strategy="act_lines",
        elapsed_ms=42.0,
    )
    assert _mode(cache.path) == 0o600
    hits = cache.lookup("open downloads", app="Finder")
    assert len(hits) == 1
    assert hits[0].commands == ['open "Downloads"']

    for _ in range(4):
        cache.record_failure(app="Finder", intent="open downloads folder")
    assert cache.lookup("open downloads", app="Finder") == []


def test_brain_council_deliberate_and_persist(tmp_path: Path):
    council = BrainCouncil(tmp_path)

    async def _res(g: str) -> str:
        return "Found quarterly_report.csv in Documents"

    async def _ana(g: str) -> str:
        return "Memory links Priya to Q3 report"

    async def _skep(g: str, r: str, a: str) -> str:
        return "Verified both sources agree"

    run = asyncio.run(council.deliberate("Summarize Q3 numbers", researcher_fn=_res, analyst_fn=_ana, skeptic_fn=_skep))
    assert run.status == "done"
    assert "quarterly_report.csv" in run.researcher_notes
    assert "Priya" in run.analyst_notes
    assert "Verified" in run.skeptic_verdict
    runs = council.list_runs()
    assert len(runs) == 1
    saved = council._run_path(run.id)
    assert _mode(saved) == 0o600


def test_tool_forge_creates_tests_executes_and_blocks_unsafe(tmp_path: Path):
    forge = ToolForgeStore(tmp_path)
    with pytest.raises(ToolForgeError):
        forge.create_and_verify(
            "bad_os",
            description="forbidden import",
            code="import os\ndef run(args):\n    return {'x': 1}",
            test_code="assert run({})['x'] == 1",
        )
    with pytest.raises(ToolForgeError):
        forge.create_and_verify(
            "broken_fn",
            description="fails self-test",
            code="def run(args):\n    return {'sum': 0}",
            test_code="assert run({'a': 2, 'b': 3})['sum'] == 5",
        )

    created = forge.create_and_verify(
        "add_nums",
        description="Add two numbers",
        code="def run(args):\n    return {'sum': args.get('a', 0) + args.get('b', 0)}",
        test_code="assert run({'a': 2, 'b': 3})['sum'] == 5",
    )
    assert created["ok"]
    assert _mode(forge.manifest_path) == 0o600

    out = forge.execute("add_nums", {"a": 10, "b": 15})
    assert out == {"ok": True, "result": {"sum": 25}}


def test_ambient_observer_and_context_fusion(tmp_path: Path):
    obs = AmbientObserver()
    obs.update_window("Visual Studio Code", "app.py — freefall")
    assert obs.project_hint == "app.py"
    assert obs.observe_clipboard("password=supersecret") is None
    sug = obs.observe_clipboard("Traceback (most recent call last):\nSyntaxError: bad syntax")
    assert sug is not None and sug.kind == "fix_error"
    assert obs.dismiss(sug.id)

    mg = MemoryGraph(tmp_path)
    mg.upsert_entity("person", "Priya", {"email": "priya@example.com"})
    cache = SkillCacheStore(tmp_path)
    cache.record_success(app="Mail", intent="send report to priya", commands=['open "Mail"'])
    recall = RecallRing()
    recall.record("Mail", "Inbox", "")

    fused = ContextFusionEngine().fuse(
        "send this to Priya",
        state={"frontmost_app": "Mail", "window_title": "Inbox", "selected_text": "Q3 metric +18%"},
        recall=recall,
        memory=mg,
        skills=cache,
    )
    assert fused.resolved_refs["selection"] == "Q3 metric +18%"
    assert "person:Priya" in fused.resolved_refs
    assert fused.matched_skills


def test_self_improvement_loop_promotes_lessons_after_repeats(tmp_path: Path):
    loop = SelfImprovementLoop(tmp_path)
    loop.record_trace(kind="critic_noop", app="Safari", request="scroll down", outcome="no change", detail="try keyboard")
    loop.record_trace(kind="critic_noop", app="Safari", request="click play", outcome="no change", detail="try AX")
    loop.record_trace(kind="success", app="Finder", request="open downloads", outcome="ok")

    notes = AppNotes.in_data_dir(tmp_path)
    res = loop.run_cycle(app_notes=notes, min_occurrences=2, dry_run=False)
    assert res["ok"]
    assert len(res["lessons_promoted"]) == 1
    found = notes.for_app("Safari")
    assert found is not None and any("Safari" in line for line in found[1])
    assert loop.report()["successes"] == 1
    assert len(loop.export_replay_cases()) == 2


def test_session_and_live_agent_superbrain_integration(tmp_path: Path):
    async def _run():
        cfg = Config(data_dir=str(tmp_path), fast_planner="local:qwen", escalation_planner="gemini:pro")
        sess = Session(cfg)
        sess.modes = {"dry-run", "background", "guide"}
        sess.mode = "background"
        sess.memory = "user enabled"
        sess.state = {"frontmost_app": "Google Chrome", "window_title": "Docs", "selected_text": "Quarterly budget"}
        sess._on_early_transcript("save this to memory")
        assert sess.last_fused is not None
        assert sess.last_fused.resolved_refs["selection"] == "Quarterly budget"

        backend = FakeLiveBackend()
        resolver = Resolver(None, None, lambda: None)
        agent = LiveAgent(sess, backend, resolver, AsyncMock())

        r_route = await agent.tool_superbrain(op="route", goal="analyze and compare quarterly PDFs")
        assert r_route["ok"] and r_route["decision"]["tier"] == "system2"

        r_mem = await agent.tool_superbrain(op="memory_add", goal="Quarterly budget approved by Finance", kind="project", target="Budget")
        assert r_mem["ok"]
        r_mq = await agent.tool_superbrain(op="memory_query", query="budget Finance")
        assert r_mq["ok"] and r_mq["episodes"]

        r_forge = await agent.tool_superbrain(
            op="forge_create",
            name="double_val",
            goal="Double input x",
            code="def run(args):\n    return {'v': args['x'] * 2}",
            test_code="assert run({'x': 4})['v'] == 8",
            dry_run=False,
        )
        assert r_forge["ok"]
        r_frun = await agent.tool_superbrain(op="forge_run", name="double_val", params={"x": 9}, dry_run=False)
        assert r_frun["result"]["v"] == 18

        r_stat = await agent.tool_superbrain(op="status")
        assert r_stat["ok"]
        assert r_stat["forged_tools_count"] == 1
        assert r_stat["memory"]["episodes"] >= 1

        await sess.close()

    asyncio.run(_run())
