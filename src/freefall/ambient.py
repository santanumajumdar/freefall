"""Ambient World Model & Proactive Co-Pilot Observer.

Maintains a lightweight in-memory WorldModel of current focus, project context,
traceback/build diagnostics, and upcoming commitments—emitting non-intrusive
proactive suggestions while filtering out credentials and private windows.
"""
from __future__ import annotations

import re
import time
import uuid
from collections import deque
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from .memory_graph import contains_sensitive_data

_ERROR_RE = re.compile(
    r"(Traceback \(most recent call last\):|SyntaxError:|TypeError:|NameError:|error:\s+[^\n]+|FAILED\s+tests/)",
    re.I,
)
_URL_RE = re.compile(r"https?://[^\s]+", re.I)


@dataclass(frozen=True)
class ProactiveSuggestion:
    """Single actionable proactive recommendation."""

    id: str
    kind: str  # "fix_error" | "summarize_url" | "meeting_prep" | "focus_hint"
    title: str
    action_prompt: str
    created_t: float = field(default_factory=time.time)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class AmbientObserver:
    """Privacy-filtered local ambient world model & suggestion queue."""

    def __init__(self, max_suggestions: int = 8) -> None:
        self.app: str = ""
        self.title: str = ""
        self.url: str = ""
        self.project_hint: str = ""
        self.last_error_snippet: str = ""
        self.suggestions: deque[ProactiveSuggestion] = deque(maxlen=max_suggestions)

    def update_window(self, app: str, title: str = "", url: str = "") -> None:
        if contains_sensitive_data(f"{app} {title} {url}"):
            return
        self.app = (app or "").strip()[:80]
        self.title = (title or "").strip()[:160]
        self.url = (url or "").strip()[:300]
        if self.title and (" — " in self.title or " - " in self.title):
            part = re.split(r"\s+[—-]\s+", self.title)[0].strip()
            if part and len(part) <= 60:
                self.project_hint = part

    def observe_clipboard(self, text: str) -> ProactiveSuggestion | None:
        clean = (text or "").strip()
        if not clean or contains_sensitive_data(clean):
            return None
        if _ERROR_RE.search(clean):
            snippet = " ".join(clean.splitlines()[:4])[:220]
            if snippet == self.last_error_snippet:
                return None
            self.last_error_snippet = snippet
            sug = ProactiveSuggestion(
                id=uuid.uuid4().hex[:8],
                kind="fix_error",
                title="Build or runtime error copied — diagnose fix?",
                action_prompt=f"Analyze and fix this error: {snippet}",
            )
            self._push(sug)
            return sug
        if _URL_RE.match(clean) and len(clean) <= 300:
            sug = ProactiveSuggestion(
                id=uuid.uuid4().hex[:8],
                kind="summarize_url",
                title="URL copied — summarize page in headless browser?",
                action_prompt=f"Read and summarize {clean} using headless browser",
            )
            self._push(sug)
            return sug
        return None

    def observe_upcoming_event(self, title: str, starts_in_min: int) -> ProactiveSuggestion | None:
        clean = " ".join((title or "").strip().split())[:120]
        if not clean or contains_sensitive_data(clean) or starts_in_min > 20 or starts_in_min < 0:
            return None
        sug = ProactiveSuggestion(
            id=uuid.uuid4().hex[:8],
            kind="meeting_prep",
            title=f"Upcoming in {starts_in_min}m: {clean}",
            action_prompt=f"Prepare a 3-bullet dossier for meeting: {clean}",
        )
        self._push(sug)
        return sug

    def _push(self, sug: ProactiveSuggestion) -> None:
        if any(s.title == sug.title for s in self.suggestions):
            return
        self.suggestions.appendleft(sug)

    def dismiss(self, suggestion_id: str) -> bool:
        before = len(self.suggestions)
        kept = [s for s in self.suggestions if s.id != suggestion_id]
        self.suggestions.clear()
        self.suggestions.extend(kept)
        return len(kept) < before

    def snapshot(self) -> dict[str, Any]:
        return {
            "app": self.app,
            "title": self.title,
            "url": self.url,
            "project_hint": self.project_hint,
            "last_error": self.last_error_snippet,
            "suggestions": [s.to_dict() for s in self.suggestions],
        }


def persist_ambient_snapshot(snapshot: dict[str, Any], data_dir: str | Path | None = None) -> None:
    """Optionally write non-sensitive ambient suggestions for UI drawer inspection."""
    import json
    import os

    base = Path(data_dir) if data_dir else (Path.home() / ".freefall")
    base.mkdir(parents=True, exist_ok=True, mode=0o700)
    path = base / "ambient_state.json"
    tmp = path.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(snapshot, fh, indent=2)
        os.replace(tmp, path)
        os.chmod(path, 0o600)
    except Exception:
        if tmp.exists():
            tmp.unlink(missing_ok=True)
