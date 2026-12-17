"""System 1 + System 2 Dual-Brain Cognitive Router.

Routes requests between fast reflex execution (System 1: local / Flash / instant
controls) and deep multi-step reasoning (System 2: Pro / heavy planner / parallel
council), with adaptive confidence tracking and automatic escalation after misses.
"""
from __future__ import annotations

import re
from dataclasses import asdict, dataclass
from typing import Any

_REFLEX_RE = re.compile(
    r"^(scroll\b|click\b|tap\b|press\b|open\s+[^\s]+$|mute$|unmute$|pause$|play$|next$|prev$|back$|forward$|reload$|stop$|wait\b)",
    re.I,
)
_DEEP_CUES = (
    "analyze",
    "analyse",
    "compare",
    "research",
    "investigate",
    "debug",
    "refactor",
    "synthesize",
    "summarize",
    "spreadsheet",
    "python",
    "workflow",
    "plan",
    "multiple",
    "every",
    "all files",
    "organize",
    "organise",
    "draft",
    "strategy",
    "cross-check",
    "verify",
)
_COUNCIL_CUES = ("compare", "research", "analyze all", "analyse all", "cross-check", "papers", "report", "audit")


@dataclass(frozen=True)
class RouteDecision:
    """Single System 1 / System 2 cognitive routing decision."""

    tier: str  # "system1" | "system2"
    model_spec: str
    confidence: float
    reason: str
    should_spawn_council: bool = False

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def classify_complexity(
    prompt: str,
    *,
    recent_failures: int = 0,
    history_len: int = 0,
) -> tuple[str, float, str, bool]:
    """Return (tier, confidence, reason, should_spawn_council) for *prompt*."""
    text = " ".join((prompt or "").strip().split())
    low = text.lower()
    if not text:
        return "system1", 0.5, "empty prompt", False

    if recent_failures >= 2:
        return (
            "system2",
            0.9,
            f"escalated after {recent_failures} recent action failures",
            any(c in low for c in _COUNCIL_CUES),
        )

    words = text.split()
    deep_hits = sum(1 for cue in _DEEP_CUES if cue in low)
    multi_clause = sum(low.count(sep) for sep in (" and then ", " then ", " after ", ";", "\n"))
    spawn_council = deep_hits >= 2 or any(c in low for c in _COUNCIL_CUES)

    if _REFLEX_RE.match(low) and len(words) <= 6 and deep_hits == 0 and multi_clause == 0:
        return "system1", 0.94, "simple reflex OS/browser command", False

    if deep_hits >= 1 or multi_clause >= 1 or len(words) >= 18 or (history_len >= 4 and len(words) >= 10):
        reasons = []
        if deep_hits:
            reasons.append(f"{deep_hits} reasoning cue(s)")
        if multi_clause:
            reasons.append("multi-step chain")
        if len(words) >= 18:
            reasons.append(f"{len(words)} words")
        if not reasons:
            reasons.append("deep context follow-up")
        conf = min(0.96, 0.72 + 0.06 * (deep_hits + multi_clause))
        return "system2", round(conf, 2), ", ".join(reasons), spawn_council

    return "system1", 0.8, "standard single-turn request", False


class DualBrainRouter:
    """Adaptive System 1 / System 2 router tracking streaks and model specs."""

    def __init__(
        self,
        *,
        system1_spec: str = "",
        system2_spec: str = "",
    ) -> None:
        self.system1_spec = (system1_spec or "").strip()
        self.system2_spec = (system2_spec or "").strip()
        self.failure_streak = 0
        self.last_decision: RouteDecision | None = None
        self.counts: dict[str, int] = {"system1": 0, "system2": 0}

    def configure(self, *, system1_spec: str | None = None, system2_spec: str | None = None) -> None:
        if system1_spec is not None:
            self.system1_spec = system1_spec.strip()
        if system2_spec is not None:
            self.system2_spec = system2_spec.strip()

    def route(self, prompt: str, *, history_len: int = 0) -> RouteDecision:
        tier, conf, reason, council = classify_complexity(
            prompt,
            recent_failures=self.failure_streak,
            history_len=history_len,
        )
        spec = self.system2_spec if (tier == "system2" and self.system2_spec) else self.system1_spec
        if tier == "system2" and not spec:
            spec = self.system2_spec or self.system1_spec
        decision = RouteDecision(
            tier=tier,
            model_spec=spec,
            confidence=conf,
            reason=reason,
            should_spawn_council=council,
        )
        self.last_decision = decision
        self.counts[tier] = self.counts.get(tier, 0) + 1
        return decision

    def record_outcome(self, ok: bool) -> None:
        if ok:
            self.failure_streak = 0
        else:
            self.failure_streak += 1

    def status(self) -> dict[str, Any]:
        return {
            "system1_spec": self.system1_spec,
            "system2_spec": self.system2_spec,
            "failure_streak": self.failure_streak,
            "counts": dict(self.counts),
            "last_decision": self.last_decision.to_dict() if self.last_decision else None,
        }
