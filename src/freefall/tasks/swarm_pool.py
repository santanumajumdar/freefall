"""Bounded Multi-Agent Parallel Worker Pool for concurrent non-UI tasks.

Runs up to `max_workers` independent background coroutines concurrently while
keeping the live voice session unblocked and reporting structured results.
"""
from __future__ import annotations

import asyncio
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any


@dataclass
class SwarmWorkerJob:
    id: str
    goal: str
    status: str = "queued"  # "queued" | "running" | "done" | "error" | "cancelled"
    result: str = ""
    created_t: float = field(default_factory=time.monotonic)
    done_t: float | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "goal": self.goal,
            "status": self.status,
            "result": self.result,
        }


class SwarmPool:
    """Bounded async parallel worker pool."""

    def __init__(self, max_workers: int = 3) -> None:
        self._sem = asyncio.Semaphore(max(1, max_workers))
        self.jobs: dict[str, SwarmWorkerJob] = {}
        self._tasks: dict[str, asyncio.Task] = {}

    def submit(
        self,
        goal: str,
        coro_fn: Callable[[], Awaitable[str]],
        *,
        on_done: Callable[[SwarmWorkerJob], Awaitable[None]] | None = None,
    ) -> SwarmWorkerJob:
        clean = " ".join((goal or "").strip().split())
        if not clean:
            raise ValueError("worker goal cannot be empty")
        job = SwarmWorkerJob(id=uuid.uuid4().hex[:8], goal=clean[:240])
        self.jobs[job.id] = job

        async def _runner() -> None:
            async with self._sem:
                job.status = "running"
                try:
                    out = await coro_fn()
                    job.status = "done"
                    job.result = (out or "done")[:500]
                except asyncio.CancelledError:
                    job.status = "cancelled"
                    raise
                except Exception as exc:
                    job.status = "error"
                    job.result = f"{type(exc).__name__}: {exc}"[:300]
                finally:
                    job.done_t = time.monotonic()
                    self._tasks.pop(job.id, None)
                if on_done is not None:
                    try:
                        await on_done(job)
                    except Exception:
                        pass

        self._tasks[job.id] = asyncio.create_task(_runner())
        return job

    def status_list(self, limit: int = 12) -> list[dict[str, Any]]:
        items = sorted(self.jobs.values(), key=lambda j: -j.created_t)
        return [j.to_dict() for j in items[:limit]]

    async def stop_all(self) -> None:
        tasks = list(self._tasks.values())
        for t in tasks:
            t.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._tasks.clear()
