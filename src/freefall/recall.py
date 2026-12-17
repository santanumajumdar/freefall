"""Ephemeral 60-minute ambient context ring buffer ("What did I look at?").

Keeps a bounded in-memory ring of window titles, frontmost app transitions,
and URLs seen via the client or Chrome bridge over a rolling 60-minute window.
Stored only in memory; never touches disk and skips sensitive/password windows.
"""
from __future__ import annotations

import time
from collections import deque
from dataclasses import dataclass

_SENSITIVE_MARKERS = ("password", "passcode", "1password", "keychain", "bitwarden", "incognito", "inprivate")


@dataclass(frozen=True)
class RecallEntry:
    """Single observed screen/window transition."""

    ts: float
    app: str
    title: str
    url: str = ""

    def format_age(self, now: float | None = None) -> str:
        """Render human-friendly age label."""
        ref = time.monotonic() if now is None else now
        mins = max(0, int((ref - self.ts) // 60))
        age = "just now" if mins == 0 else f"{mins}m ago"
        base = f"{age}: {self.app}"
        if self.title:
            base += f" — {self.title}"
        if self.url:
            base += f" ({self.url})"
        return base


class RecallRing:
    """Bounded rolling 60-minute in-memory window/URL recall buffer."""

    def __init__(self, *, max_age_s: float = 3600.0, max_entries: int = 80) -> None:
        self._max_age_s = max_age_s
        self._entries: deque[RecallEntry] = deque(maxlen=max_entries)

    def record(self, app: str, title: str = "", url: str = "") -> bool:
        """Record an app/window/URL snapshot unless duplicate or sensitive."""
        clean_app = (app or "").strip()
        clean_title = (title or "").strip()[:160]
        clean_url = (url or "").strip()[:300]
        if not clean_app and not clean_title and not clean_url:
            return False
        combined = f"{clean_app} {clean_title} {clean_url}".lower()
        if any(marker in combined for marker in _SENSITIVE_MARKERS):
            return False
        now = time.monotonic()
        self._prune(now)
        if self._entries:
            last = self._entries[-1]
            if last.app == clean_app and last.title == clean_title and last.url == clean_url:
                return False
        self._entries.append(RecallEntry(ts=now, app=clean_app, title=clean_title, url=clean_url))
        return True

    def recent(self, limit: int = 8, query: str = "") -> list[RecallEntry]:
        """Return newest-first matching recall entries within the retention window."""
        now = time.monotonic()
        self._prune(now)
        q = (query or "").strip().lower()
        out: list[RecallEntry] = []
        for entry in reversed(self._entries):
            if q:
                hay = f"{entry.app} {entry.title} {entry.url}".lower()
                if q not in hay:
                    continue
            out.append(entry)
            if len(out) >= limit:
                break
        return out

    def format_lines(self, limit: int = 6, query: str = "") -> list[str]:
        """Format recent recall items for prompt injection or tool return."""
        now = time.monotonic()
        return [item.format_age(now) for item in self.recent(limit=limit, query=query)]

    def clear(self) -> None:
        """Clear all recorded recall entries."""
        self._entries.clear()

    def _prune(self, now: float) -> None:
        cutoff = now - self._max_age_s
        while self._entries and self._entries[0].ts < cutoff:
            self._entries.popleft()
