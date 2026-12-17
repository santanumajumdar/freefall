"""Parallel Multi-Agent Research & Verification Council (`BrainCouncil`).

Decomposes complex goals across specialist workers running concurrently on
`SwarmPool` (Researcher + Analyst), followed by a Skeptic verification pass
checking evidence before returning and persisting a cited brief (0o600).
"""
from __future__ import annotations

import asyncio
import json
import os
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from .memory_graph import MemoryGraph
from .semantic_index import search_local_files
from .tasks.swarm_pool import SwarmPool

AnalystFn = Callable[[str], Awaitable[str]]


@dataclass
class CouncilRun:
    """Persistent record of one multi-agent Council deliberation."""

    id: str
    goal: str
    status: str = "running"  # "running" | "done" | "error"
    researcher_notes: str = ""
    analyst_notes: str = ""
    skeptic_verdict: str = ""
    synthesis: str = ""
    created_t: float = field(default_factory=time.time)
    done_t: float | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> CouncilRun | None:
        if not isinstance(raw, dict) or not raw.get("id") or not raw.get("goal"):
            return None
        return cls(
            id=str(raw["id"]),
            goal=str(raw["goal"]),
            status=str(raw.get("status") or "done"),
            researcher_notes=str(raw.get("researcher_notes") or ""),
            analyst_notes=str(raw.get("analyst_notes") or ""),
            skeptic_verdict=str(raw.get("skeptic_verdict") or ""),
            synthesis=str(raw.get("synthesis") or ""),
            created_t=float(raw.get("created_t") or 0.0),
            done_t=float(raw["done_t"]) if raw.get("done_t") is not None else None,
        )


class BrainCouncil:
    """Orchestrates Researcher, Analyst, and Skeptic passes over a SwarmPool."""

    def __init__(
        self,
        data_dir: str | Path | None = None,
        *,
        pool: SwarmPool | None = None,
        memory: MemoryGraph | None = None,
    ) -> None:
        base = Path(data_dir) if data_dir else (Path.home() / ".freefall")
        self.runs_dir = base / "runs"
        self.pool = pool or SwarmPool(max_workers=3)
        self.memory = memory or MemoryGraph(base)

    def _run_path(self, run_id: str) -> Path:
        clean = "".join(c for c in run_id if c.isalnum() or c in ("_", "-"))
        return self.runs_dir / f"council_{clean}.json"

    def save_run(self, run: CouncilRun) -> None:
        self.runs_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        path = self._run_path(run.id)
        tmp = path.with_suffix(".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(run.to_dict(), fh, indent=2)
            os.replace(tmp, path)
            os.chmod(path, 0o600)
        except Exception:
            if tmp.exists():
                tmp.unlink(missing_ok=True)
            raise

    def list_runs(self, limit: int = 12) -> list[dict[str, Any]]:
        if not self.runs_dir.exists():
            return []
        items: list[CouncilRun] = []
        for p in sorted(self.runs_dir.glob("council_*.json"), key=lambda x: -x.stat().st_mtime)[:limit]:
            try:
                raw = json.loads(p.read_text("utf-8"))
                parsed = CouncilRun.from_dict(raw)
                if parsed is not None:
                    items.append(parsed)
            except Exception:
                continue
        return [r.to_dict() for r in items]

    def get(self, run_id: str) -> CouncilRun | None:
        path = self._run_path(run_id)
        if not path.exists():
            return None
        try:
            return CouncilRun.from_dict(json.loads(path.read_text("utf-8")))
        except Exception:
            return None

    async def deliberate(
        self,
        goal: str,
        *,
        researcher_fn: AnalystFn | None = None,
        analyst_fn: AnalystFn | None = None,
        skeptic_fn: Callable[[str, str, str], Awaitable[str]] | None = None,
    ) -> CouncilRun:
        clean_goal = " ".join((goal or "").strip().split())
        if not clean_goal:
            raise ValueError("council goal cannot be empty")
        run = CouncilRun(id=uuid.uuid4().hex[:8], goal=clean_goal[:240], status="running")
        self.save_run(run)

        async def _default_researcher(q: str) -> str:
            res = search_local_files(q, limit=6)
            matches = res.get("matches") or []
            if not matches:
                return "No matching local files found via Spotlight/snippet scan."
            return "; ".join(f"{m['path']}: {m.get('snippet', '')[:90]}" for m in matches[:4])

        async def _default_analyst(q: str) -> str:
            mem = self.memory.query(q, limit=4)
            parts: list[str] = []
            for ep in mem.get("episodes") or []:
                parts.append(f"[{ep['kind']}] {ep['summary']}")
            for rel in mem.get("relations") or []:
                parts.append(f"{rel['from']} -({rel['rel']})-> {rel['to']}")
            return " | ".join(parts) if parts else "No prior episodes or entities linked in memory graph yet."

        r_impl = researcher_fn or _default_researcher
        a_impl = analyst_fn or _default_analyst

        r_done = asyncio.Event()
        a_done = asyncio.Event()
        r_box: list[str] = []
        a_box: list[str] = []

        async def _on_r(job) -> None:
            r_box.append(job.result)
            r_done.set()

        async def _on_a(job) -> None:
            a_box.append(job.result)
            a_done.set()

        try:
            self.pool.submit(f"Researcher: {clean_goal[:120]}", lambda: r_impl(clean_goal), on_done=_on_r)
            self.pool.submit(f"Analyst: {clean_goal[:120]}", lambda: a_impl(clean_goal), on_done=_on_a)
            await asyncio.wait_for(asyncio.gather(r_done.wait(), a_done.wait()), timeout=25.0)
            run.researcher_notes = (r_box[0] if r_box else "")[:600]
            run.analyst_notes = (a_box[0] if a_box else "")[:600]

            if skeptic_fn is not None:
                run.skeptic_verdict = (await skeptic_fn(clean_goal, run.researcher_notes, run.analyst_notes))[:500]
            else:
                has_local = "No matching" not in run.researcher_notes
                has_mem = "No prior" not in run.analyst_notes
                if has_local or has_mem:
                    run.skeptic_verdict = "Verified: grounded evidence found; cite exact file paths or memory facts when acting."
                else:
                    run.skeptic_verdict = "Caution: no local file or prior episode evidence; gather live sources before irreversible writes."

            run.synthesis = (
                f"Goal: {clean_goal}\n"
                f"Evidence: {run.researcher_notes}\n"
                f"Memory: {run.analyst_notes}\n"
                f"Skeptic: {run.skeptic_verdict}"
            )[:1200]
            run.status = "done"
        except Exception as exc:
            run.status = "error"
            run.skeptic_verdict = f"{type(exc).__name__}: {exc}"[:300]
            run.synthesis = run.skeptic_verdict
        finally:
            run.done_t = time.time()
            self.save_run(run)
        return run
