"""Sub-Second Predictive Context Fusion Engine.

Fuses partial speech transcripts, frontmost app/window/URL state, selection text,
recent Recall entries, MemoryGraph entities/episodes, and CompiledSkill hits into
a compact context packet ready before the speaker finishes talking.
"""
from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from typing import Any

from .memory_graph import MemoryGraph, contains_sensitive_data
from .recall import RecallRing
from .skill_cache import SkillCacheStore

_DEICTIC_RE = re.compile(r"\b(this|that|here|it|current|above|him|her|folder|file|tab|today)\b", re.I)


@dataclass
class FusedContext:
    """Pre-resolved multimodal context packet for live / fast-turn planning."""

    transcript: str
    app: str = ""
    title: str = ""
    url: str = ""
    resolved_refs: dict[str, str] = field(default_factory=dict)
    matched_skills: list[dict[str, Any]] = field(default_factory=list)
    memory_hits: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def compact_hint(self) -> str:
        parts: list[str] = []
        if self.app:
            where = self.app + (f" ({self.title})" if self.title else "")
            parts.append(f"Active: {where}")
        if self.resolved_refs:
            refs = ", ".join(f"{k}={v}" for k, v in list(self.resolved_refs.items())[:4])
            parts.append(f"Resolved refs: {refs}")
        if self.matched_skills:
            top = self.matched_skills[0]
            parts.append(f"Compiled skill '{top['intent']}' ({top['strategy']}): {' ; '.join(top['commands'][:3])}")
        if self.memory_hits:
            parts.append(f"Memory: {' | '.join(self.memory_hits[:2])}")
        return "\n".join(parts)


class ContextFusionEngine:
    """Zero-wait local fusion of sensory state, memory graph, and cached skills."""

    def fuse(
        self,
        partial_text: str,
        *,
        state: dict[str, Any] | None = None,
        recall: RecallRing | None = None,
        memory: MemoryGraph | None = None,
        skills: SkillCacheStore | None = None,
    ) -> FusedContext:
        clean = " ".join((partial_text or "").strip().split())
        st = state or {}
        app = str(st.get("frontmost_app") or "").strip()
        title = str(st.get("window_title") or "").strip()
        url = str(st.get("url") or "").strip()
        sel = str(st.get("selected_text") or st.get("ax_focus_value") or "").strip()
        if contains_sensitive_data(f"{app} {title} {url} {sel}"):
            sel = ""

        resolved: dict[str, str] = {}
        if _DEICTIC_RE.search(clean):
            if sel:
                resolved["selection"] = sel[:160]
            if url:
                resolved["current_url"] = url[:200]
            elif title:
                resolved["current_window"] = title[:120]
            if recall is not None:
                rec = recall.recent(limit=3)
                if rec:
                    resolved["recent_context"] = "; ".join(r.format_age() for r in rec[:2])

        skill_hits: list[dict[str, Any]] = []
        if skills is not None and clean:
            for sk in skills.lookup(clean, app=app, limit=2):
                skill_hits.append(
                    {
                        "intent": sk.intent,
                        "strategy": sk.strategy,
                        "commands": sk.commands,
                        "success_count": sk.success_count,
                    }
                )

        mem_hits: list[str] = []
        if memory is not None and clean:
            res = memory.query(clean, limit=3)
            for ep in res.get("episodes") or []:
                mem_hits.append(ep["summary"][:160])
            for ent in res.get("entities") or []:
                if ent["kind"] == "person" and ent["name"].lower() in clean.lower():
                    attrs = ent.get("attrs") or {}
                    detail = ", ".join(f"{k}:{v}" for k, v in attrs.items())
                    resolved[f"person:{ent['name']}"] = detail or "known entity"

        return FusedContext(
            transcript=clean,
            app=app,
            title=title,
            url=url,
            resolved_refs=resolved,
            matched_skills=skill_hits,
            memory_hits=mem_hits,
        )
