"""Closed-Loop Self-Critique & Strategy Switching Verification Engine.

Compares pre-action and post-action OS/UI state (frontmost app, window title,
URL, accessibility tree count, and newest frame perceptual digest) to detect
silent no-ops and recommend the next fallback strategy in the execution ladder.
"""
from __future__ import annotations

import hashlib
import time
from collections import deque
from dataclasses import asdict, dataclass
from typing import Any

from .commands import VERB_ALIASES

STRATEGY_LADDER = (
    "chrome_bridge_dom",
    "ax_element",
    "coordinate_click",
    "keyboard_shortcut",
    "applescript",
    "shell_files",
)
_EXPECTS_VISUAL_CHANGE = {"click", "double", "right", "scroll", "open", "type", "press", "move"}
_FAIL_PREFIXES = ("denied", "blocked", "stopped", "error", "failed", "refused", "could not", "no result")


@dataclass(frozen=True)
class ScreenStateSnapshot:
    """Compact fingerprint of current OS/browser state."""

    ts: float
    app: str = ""
    title: str = ""
    url: str = ""
    ax_count: int = 0
    frame_hash: str = ""


@dataclass(frozen=True)
class CritiqueResult:
    """Verification judgment after executing a UI or tool action."""

    ok: bool
    suspicious_noop: bool
    reason: str
    strategy_used: str
    next_strategy: str
    hint: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def capture_snapshot(session: Any) -> ScreenStateSnapshot:
    """Extract a lightweight non-blocking snapshot from *session*."""
    state = getattr(session, "state", {}) or {}
    frame = session.ring.newest() if hasattr(session, "ring") and session.ring else None
    f_hash = ""
    if frame is not None and getattr(frame, "jpeg", None):
        f_hash = hashlib.blake2b(frame.jpeg[:16384], digest_size=8).hexdigest()
    elems = getattr(session, "elements", None)
    ax_count = len(elems) if elems is not None and hasattr(elems, "__len__") else 0
    return ScreenStateSnapshot(
        ts=time.monotonic(),
        app=str(state.get("frontmost_app") or ""),
        title=str(state.get("window_title") or ""),
        url=str(state.get("url") or ""),
        ax_count=ax_count,
        frame_hash=f_hash,
    )


def next_strategy_after(current: str, *, verb: str = "", url: str = "") -> str:
    """Pick the next concrete fallback strategy along STRATEGY_LADDER."""
    low = (current or "").strip().lower()
    if low not in STRATEGY_LADDER:
        if verb == "open" and url.startswith("http"):
            return "chrome_bridge_dom"
        return "ax_element"
    idx = STRATEGY_LADDER.index(low)
    if idx + 1 < len(STRATEGY_LADDER):
        return STRATEGY_LADDER[idx + 1]
    return STRATEGY_LADDER[-1]


def _action_verb(action_line: str) -> str:
    first = ((action_line or "").strip().split() or [""])[0].lower()
    return VERB_ALIASES.get(first, first)


class ActionCritic:
    """Tracks closed-loop action verification & suggests recovery strategies."""

    def __init__(self, max_history: int = 30) -> None:
        self.history: deque[dict[str, Any]] = deque(maxlen=max_history)

    def evaluate(
        self,
        before: ScreenStateSnapshot,
        after: ScreenStateSnapshot,
        *,
        action_line: str,
        result_status: str,
        strategy_used: str = "coordinate_click",
    ) -> CritiqueResult:
        status_clean = (result_status or "").strip()
        status_low = status_clean.lower()
        verb = _action_verb(action_line)

        if not status_clean or status_low.startswith(_FAIL_PREFIXES) or "(failed)" in status_low or "(denied)" in status_low:
            nxt = next_strategy_after(strategy_used, verb=verb, url=before.url)
            res = CritiqueResult(
                ok=False,
                suspicious_noop=False,
                reason=status_clean or "action reported failure",
                strategy_used=strategy_used,
                next_strategy=nxt,
                hint=f"Switch strategy to {nxt} instead of repeating {strategy_used}.",
            )
            self._record(action_line, res)
            return res

        # Compare UI fingerprints when a frame existed before and after
        state_unchanged = (
            bool(before.frame_hash)
            and before.frame_hash == after.frame_hash
            and before.app == after.app
            and before.title == after.title
            and before.url == after.url
            and before.ax_count == after.ax_count
        )
        if verb in _EXPECTS_VISUAL_CHANGE and verb != "wait" and state_unchanged:
            nxt = next_strategy_after(strategy_used, verb=verb, url=after.url or before.url)
            if "chrome" in (after.app or before.app).lower() and strategy_used != "chrome_bridge_dom":
                nxt = "chrome_bridge_dom"
            res = CritiqueResult(
                ok=True,
                suspicious_noop=True,
                reason="screen, window title, URL, and AX tree did not change after action",
                strategy_used=strategy_used,
                next_strategy=nxt,
                hint=f"Action likely missed target; verify with check() or retry using {nxt}.",
            )
            self._record(action_line, res)
            return res

        res = CritiqueResult(
            ok=True,
            suspicious_noop=False,
            reason="post-action state updated cleanly",
            strategy_used=strategy_used,
            next_strategy=strategy_used,
            hint="",
        )
        self._record(action_line, res)
        return res

    def _record(self, action_line: str, critique: CritiqueResult) -> None:
        self.history.append({"action": (action_line or "")[:140], **critique.to_dict()})

    def summary(self, limit: int = 10) -> dict[str, Any]:
        items = list(self.history)[-limit:]
        noops = sum(1 for i in items if i["suspicious_noop"])
        fails = sum(1 for i in items if not i["ok"])
        return {
            "total": len(items),
            "suspicious_noops": noops,
            "failures": fails,
            "recent": list(reversed(items)),
        }
