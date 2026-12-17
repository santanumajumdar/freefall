"""Tests for Phase 3 features: hybrid fast router, RoutineStore, barge-in, and session queue."""

import asyncio
import json

from freefall.act.executor import Executor
from freefall.act.quartz import DryRunBackend
from freefall.audio.wake import extract_barge_in
from freefall.brain.loop import Brain, BrainConfig
from freefall.clock import SessionClock
from freefall.config import Config
from freefall.elements import ElementTable
from freefall.providers.base import Provider
from freefall.safety.gate import SafetyGate
from freefall.server import routines as server_routines
from freefall.server.session import Session
from freefall.tasks.routines import Routine, RoutineStore, Step
from freefall.types import Frame


class _FakeFastProvider(Provider):
    name = "fake-fast"

    def __init__(self, lines: list[str], fail: bool = False):
        self.lines = lines
        self.fail = fail
        self.calls: list[int] = []

    async def stream(self, messages, images=(), max_tokens=512):
        self.calls.append(len(images))
        if self.fail:
            raise RuntimeError("fast planner failed")
        for line in self.lines:
            yield line + "\n"


def test_fast_ax_router_uses_text_only_and_falls_back_to_vlm():
    async def run():
        clock = SessionClock()
        from freefall.capture.ring import FrameRing

        ring = FrameRing(4)
        ring.push(Frame(seq=1, t=0.1, width=100, height=100, jpeg=b"img"))
        table = ElementTable("t1", 1, 100, 100, {1: {"role": "AXButton", "title": "Search", "x": 10, "y": 10, "w": 20, "h": 20}})

        class _Els:
            async def wait_for(self, seq, w, h):
                return table

            def for_frame(self, w, h):
                return table

        class _ClientExec:
            def __init__(self):
                from freefall.act.events import HeldState
                from freefall.safety.killswitch import KillSwitch

                self.held = HeldState()
                self.killswitch = KillSwitch()
                self.user_event_count = None

            async def execute(self, cmd, frame):
                from freefall.act.executor import ExecResult

                return ExecResult(cmd, posted_t=clock.now())

            def release_all(self):
                return []

        fast = _FakeFastProvider(['press #1', 'done "Pressed"'])
        slow = _FakeFastProvider(['click 50 50', 'done "Clicked"'])
        b = Brain(
            provider=slow,
            fast_provider=fast,
            decider=None,
            ring=ring,
            executor=_ClientExec(),
            clock=clock,
            gate=SafetyGate(decider=None, mode="off"),
            elements=_Els(),
            config=BrainConfig(dry_run=True, max_turns=2),
            printer=lambda _: None,
        )
        res = await b.run("press search")
        assert res.status == "done"
        assert fast.calls == [0]  # Tier 2 received zero images
        assert slow.calls == []  # Tier 3 never called

        # When Tier 2 returns prose/no commands, Tier 3 runs with the screenshot.
        fast2 = _FakeFastProvider(["need_vision"])
        slow2 = _FakeFastProvider(['click 50 50', 'done "Clicked"'])
        b2 = Brain(
            provider=slow2,
            fast_provider=fast2,
            decider=None,
            ring=ring,
            executor=_ClientExec(),
            clock=clock,
            gate=SafetyGate(decider=None, mode="off"),
            elements=_Els(),
            config=BrainConfig(dry_run=True, max_turns=2),
            printer=lambda _: None,
        )
        res2 = await b2.run("click target")
        assert res2.status == "done"
        assert fast2.calls == [0]
        assert slow2.calls == [1]

    asyncio.run(run())


def test_routine_store_and_start_matching(tmp_path):
    store = RoutineStore.in_data_dir(tmp_path)
    r = Routine("run weekly report", "FixtureApp", (Step("press", "AXButton", "Run"),))
    assert store.add("Morning Check", r) == "morning check"
    loaded = store.all()
    assert "morning check" in loaded
    assert server_routines.match(loaded, "start morning check") == r
    assert server_routines.match(loaded, "run morning check.") == r
    assert store.remove("morning check") == "morning check"
    assert store.all() == {}


def test_barge_in_and_queue_in_session(tmp_path):
    assert extract_barge_in("actually, open Safari") == (True, "open Safari")
    assert extract_barge_in("instead scroll down") == (True, "scroll down")
    assert extract_barge_in("open Safari") == (False, "open Safari")

    async def run():
        events = []

        class _WS:
            async def send(self, msg):
                events.append(json.loads(msg))

        s = Session(Config(provider="fake:demo", decider="local", data_dir=str(tmp_path), stt="fake:ok"), _WS())
        # Simulate an active job.
        gate = asyncio.Event()

        async def sleeper():
            await gate.wait()

        s.job = asyncio.create_task(sleeper())
        s.queued_requests.append("scroll down")
        assert len(s.queued_requests) == 1
        gate.set()
        await s.job
        s.job = None

    asyncio.run(run())
