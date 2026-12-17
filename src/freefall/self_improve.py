"""Nightly Self-Improvement & Replay Benchmark Loop.

Captures anonymized, secret-scrubbed traces of successes, critic no-ops,
tool failures, and user corrections (`improvement_traces.json`, mode 0o600),
distills recurring per-app recovery lessons into `AppNotes`, and exports replay
benchmark cases + rolling accuracy telemetry.
"""
from __future__ import annotations

import json
import os
import time
import uuid
from collections import Counter
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from .app_notes import AppNotes, AppNotesError
from .memory_graph import contains_sensitive_data

MAX_TRACES = 200


@dataclass
class ImprovementTrace:
    """Single recorded execution trace or user correction."""

    id: str
    ts: float
    kind: str  # "success" | "critic_noop" | "tool_error" | "user_correction"
    app: str
    request: str
    outcome: str
    detail: str = ""
    applied: bool = False

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> ImprovementTrace | None:
        if not isinstance(raw, dict) or not raw.get("id"):
            return None
        return cls(
            id=str(raw["id"]),
            ts=float(raw.get("ts") or 0.0),
            kind=str(raw.get("kind") or "success"),
            app=str(raw.get("app") or ""),
            request=str(raw.get("request") or ""),
            outcome=str(raw.get("outcome") or ""),
            detail=str(raw.get("detail") or ""),
            applied=bool(raw.get("applied", False)),
        )


class SelfImprovementLoop:
    """Records anonymized outcomes and distills recurring failure lessons."""

    def __init__(self, data_dir: str | Path | None = None) -> None:
        self.base = Path(data_dir) if data_dir else (Path.home() / ".freefall")
        self.path = self.base / "improvement_traces.json"

    def load(self) -> list[ImprovementTrace]:
        if not self.path.exists():
            return []
        try:
            raw = json.loads(self.path.read_text("utf-8"))
        except Exception:
            return []
        if not isinstance(raw, list):
            return []
        out = []
        for item in raw:
            t = ImprovementTrace.from_dict(item)
            if t is not None:
                out.append(t)
        return out[:MAX_TRACES]

    def _save(self, traces: list[ImprovementTrace]) -> None:
        self.base.mkdir(parents=True, exist_ok=True, mode=0o700)
        tmp = self.path.with_suffix(".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump([t.to_dict() for t in traces[:MAX_TRACES]], fh, indent=2)
            os.replace(tmp, self.path)
            os.chmod(self.path, 0o600)
        except Exception:
            if tmp.exists():
                tmp.unlink(missing_ok=True)
            raise

    def record_trace(
        self,
        *,
        kind: str,
        app: str,
        request: str,
        outcome: str,
        detail: str = "",
    ) -> ImprovementTrace | None:
        if contains_sensitive_data(f"{app} {request} {outcome} {detail}"):
            return None
        trace = ImprovementTrace(
            id=uuid.uuid4().hex[:8],
            ts=time.time(),
            kind=(kind or "success").strip().lower()[:32],
            app=" ".join((app or "MacOS").strip().split())[:60],
            request=" ".join((request or "").strip().split())[:180],
            outcome=" ".join((outcome or "").strip().split())[:180],
            detail=" ".join((detail or "").strip().split())[:220],
            applied=False,
        )
        traces = self.load()
        traces.insert(0, trace)
        self._save(traces)
        return trace

    def run_cycle(
        self,
        *,
        app_notes: AppNotes | None = None,
        min_occurrences: int = 2,
        dry_run: bool = False,
    ) -> dict[str, Any]:
        traces = self.load()
        notes = app_notes or AppNotes.in_data_dir(self.base)
        buckets: Counter[tuple[str, str]] = Counter()
        for t in traces:
            if t.kind != "success" and not t.applied and t.app:
                buckets[(t.app, t.kind)] += 1

        lessons: list[dict[str, str]] = []
        for (app_name, kind), count in buckets.items():
            if count < max(1, min_occurrences):
                continue
            if kind == "critic_noop":
                line = f"In {app_name}, prefer Chrome Bridge / AX elements over blind clicks and verify screen state after acting."
            elif kind == "user_correction":
                line = f"In {app_name}, follow user corrections immediately and check folder/file names via tools first."
            else:
                line = f"In {app_name}, use dedicated files/sandbox/browser tools first when UI actions error."
            lessons.append({"app": app_name, "kind": kind, "count": str(count), "lesson": line})
            if not dry_run:
                try:
                    notes.add(app_name, line)
                except AppNotesError:
                    pass
                for t in traces:
                    if t.app == app_name and t.kind == kind and not t.applied:
                        t.applied = True

        if lessons and not dry_run:
            self._save(traces)
        return {
            "ok": True,
            "dry_run": dry_run,
            "lessons_promoted": lessons,
            "metrics": self.report(),
        }

    def export_replay_cases(self, limit: int = 20) -> list[dict[str, str]]:
        out: list[dict[str, str]] = []
        for t in self.load():
            if t.kind != "success" and t.request:
                out.append(
                    {
                        "id": t.id,
                        "app": t.app,
                        "kind": t.kind,
                        "prompt": t.request,
                        "expected_guard": t.detail or t.outcome,
                    }
                )
            if len(out) >= limit:
                break
        return out

    def report(self) -> dict[str, Any]:
        traces = self.load()
        total = len(traces)
        successes = sum(1 for t in traces if t.kind == "success")
        failures = total - successes
        rate = round((successes / total) * 100.0, 1) if total else 100.0
        return {
            "total_traces": total,
            "successes": successes,
            "failures": failures,
            "success_rate_pct": rate,
            "promoted_count": sum(1 for t in traces if t.applied),
        }
