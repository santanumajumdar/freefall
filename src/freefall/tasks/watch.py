"""Passive screen condition watch ("Tell me when the build finishes").

Checks the newest frame only when visually changed and only while a watch job
is active, avoiding idle API churn. Uses the fast Decider predicate model.
"""
from __future__ import annotations

import asyncio
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from io import BytesIO

from PIL import Image, ImageChops

from ..decide.base import Question


@dataclass
class WatchJob:
    id: str
    condition: str
    created_t: float
    last_check_t: float = 0.0
    hits: int = 0
    one_shot: bool = True


def _frame_changed(prev: Image.Image | None, cur: Image.Image, threshold: int = 16) -> bool:
    if prev is None or prev.size != cur.size:
        return True
    small_a = prev.convert("L").resize((96, max(1, round(cur.height * 96 / cur.width))))
    small_b = cur.convert("L").resize(small_a.size)
    diff = ImageChops.difference(small_a, small_b).point(lambda v: 255 if v > threshold else 0)
    return diff.getbbox() is not None


class WatchMonitor:
    """Monitors active visual conditions on a Session's FrameRing."""

    def __init__(
        self,
        get_frame: Callable[[], object | None],
        decide_fn: Callable[[list[Question], list], Awaitable[list]],
        on_match: Callable[[WatchJob, float], Awaitable[None]],
        *,
        poll_s: float = 3.0,
        threshold: float = 0.65,
    ) -> None:
        self._get_frame = get_frame
        self._decide = decide_fn
        self._on_match = on_match
        self.poll_s = poll_s
        self.threshold = threshold
        self.jobs: dict[str, WatchJob] = {}
        self._prev_seq: int | None = None
        self._prev_img: Image.Image | None = None
        self._task: asyncio.Task | None = None

    def add(self, condition: str, *, one_shot: bool = True) -> WatchJob:
        clean = " ".join((condition or "").strip().split())
        if not clean:
            raise ValueError("watch condition cannot be empty")
        job = WatchJob(
            id=uuid.uuid4().hex[:8],
            condition=clean[:200],
            created_t=time.monotonic(),
            one_shot=one_shot,
        )
        self.jobs[job.id] = job
        self.ensure_running()
        return job

    def remove(self, job_id: str) -> bool:
        removed = self.jobs.pop(job_id, None) is not None
        if not self.jobs:
            self.stop_nowait()
        return removed

    def clear(self) -> int:
        count = len(self.jobs)
        self.jobs.clear()
        self.stop_nowait()
        return count

    def list_jobs(self) -> list[dict]:
        return [
            {
                "id": j.id,
                "condition": j.condition,
                "one_shot": j.one_shot,
                "hits": j.hits,
            }
            for j in self.jobs.values()
        ]

    def ensure_running(self) -> None:
        if self.jobs and (self._task is None or self._task.done()):
            self._task = asyncio.create_task(self._loop())

    def stop_nowait(self) -> None:
        if self._task is not None and not self._task.done():
            self._task.cancel()
        self._task = None

    async def stop(self) -> None:
        if self._task is not None and not self._task.done():
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
        self._task = None

    async def step(self) -> list[WatchJob]:
        if not self.jobs:
            return []
        frame = self._get_frame()
        if frame is None:
            return []
        seq = getattr(frame, "seq", None)
        if seq is not None and seq == self._prev_seq:
            return []
        img = Image.open(BytesIO(frame.jpeg))
        if not _frame_changed(self._prev_img, img):
            self._prev_seq = seq
            return []
        self._prev_seq = seq
        self._prev_img = img

        active = list(self.jobs.values())
        questions = [
            Question(
                name=f"w_{i}",
                kind="predicate",
                instructions=f"Is this true on screen right now? {job.condition}",
            )
            for i, job in enumerate(active)
        ]
        answers = await self._decide(questions, [frame])
        matched: list[WatchJob] = []
        now = time.monotonic()
        for job, ans in zip(active, answers):
            job.last_check_t = now
            p = getattr(ans, "probability", None)
            if p is not None and p >= self.threshold:
                job.hits += 1
                matched.append(job)
                await self._on_match(job, float(p))
                if job.one_shot:
                    self.jobs.pop(job.id, None)
        if not self.jobs:
            self.stop_nowait()
        return matched

    async def _loop(self) -> None:
        while self.jobs:
            try:
                await self.step()
            except asyncio.CancelledError:
                raise
            except Exception:
                pass
            await asyncio.sleep(self.poll_s)
