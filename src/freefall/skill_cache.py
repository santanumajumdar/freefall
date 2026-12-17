"""Compiled App-Skill & UI-Map Cache (`skills_cache.json`, mode 0o600).

Compiles verified (app, intent) execution paths—AX targets, Chrome selectors,
or command sequences—along with success/failure telemetry so repeated intents run
deterministically in sub-second time without re-running full visual search.
"""
from __future__ import annotations

import json
import os
import re
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

MAX_SKILLS = 120
_TOKEN_RE = re.compile(r"[a-z0-9]+")


@dataclass
class CompiledSkill:
    """Reusable verified action template scoped to an application + intent."""

    key: str
    app: str
    intent: str
    strategy: str  # "chrome_bridge" | "act_lines" | "files" | "applescript"
    commands: list[str] = field(default_factory=list)
    success_count: int = 1
    fail_count: int = 0
    avg_ms: float = 0.0
    updated_t: float = field(default_factory=time.time)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> CompiledSkill | None:
        if not isinstance(raw, dict):
            return None
        key = str(raw.get("key") or "").strip()
        intent = str(raw.get("intent") or "").strip()
        cmds = [str(c).strip() for c in (raw.get("commands") or []) if isinstance(c, str) and c.strip()]
        if not key or not intent or not cmds:
            return None
        return cls(
            key=key,
            app=str(raw.get("app") or "").strip(),
            intent=intent[:160],
            strategy=str(raw.get("strategy") or "act_lines").strip(),
            commands=cmds[:20],
            success_count=max(0, int(raw.get("success_count") or 0)),
            fail_count=max(0, int(raw.get("fail_count") or 0)),
            avg_ms=float(raw.get("avg_ms") or 0.0),
            updated_t=float(raw.get("updated_t") or 0.0),
        )


def _skill_key(app: str, intent: str) -> str:
    app_part = " ".join((app or "*").strip().lower().split())
    intent_tokens = _TOKEN_RE.findall((intent or "").lower())
    return f"{app_part}::{'_'.join(intent_tokens[:10])}"


class SkillCacheStore:
    """0o600 persistent compiled UI/app skill cache."""

    def __init__(self, data_dir: str | Path | None = None) -> None:
        base = Path(data_dir) if data_dir else (Path.home() / ".freefall")
        self.path = base / "skills_cache.json"

    def load(self) -> list[CompiledSkill]:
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
            skill = CompiledSkill.from_dict(item)
            if skill is not None and skill.fail_count <= max(2, skill.success_count):
                out.append(skill)
        return out[:MAX_SKILLS]

    def save_all(self, skills: list[CompiledSkill]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        tmp = self.path.with_suffix(".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump([s.to_dict() for s in skills[:MAX_SKILLS]], fh, indent=2)
            os.replace(tmp, self.path)
            os.chmod(self.path, 0o600)
        except Exception:
            if tmp.exists():
                tmp.unlink(missing_ok=True)
            raise

    def record_success(
        self,
        *,
        app: str,
        intent: str,
        commands: list[str],
        strategy: str = "act_lines",
        elapsed_ms: float = 0.0,
    ) -> CompiledSkill:
        clean_cmds = [c.strip() for c in commands if isinstance(c, str) and c.strip()]
        if not clean_cmds or not (intent or "").strip():
            raise ValueError("compiled skill requires non-empty intent and commands")
        key = _skill_key(app, intent)
        skills = self.load()
        existing = next((s for s in skills if s.key == key), None)
        if existing is not None:
            skills = [s for s in skills if s.key != key]
            n = existing.success_count + 1
            new_avg = ((existing.avg_ms * existing.success_count) + max(0.0, elapsed_ms)) / max(1, n)
            updated = CompiledSkill(
                key=key,
                app=app.strip(),
                intent=intent.strip()[:160],
                strategy=strategy.strip() or existing.strategy,
                commands=clean_cmds[:20],
                success_count=n,
                fail_count=existing.fail_count,
                avg_ms=round(new_avg, 1),
                updated_t=time.time(),
            )
        else:
            updated = CompiledSkill(
                key=key,
                app=app.strip(),
                intent=intent.strip()[:160],
                strategy=strategy.strip() or "act_lines",
                commands=clean_cmds[:20],
                success_count=1,
                fail_count=0,
                avg_ms=round(max(0.0, elapsed_ms), 1),
                updated_t=time.time(),
            )
        skills.insert(0, updated)
        self.save_all(skills)
        return updated

    def record_failure(self, *, app: str, intent: str) -> bool:
        key = _skill_key(app, intent)
        skills = self.load()
        changed = False
        kept: list[CompiledSkill] = []
        for s in skills:
            if s.key == key:
                s.fail_count += 1
                changed = True
                if s.fail_count > max(2, s.success_count):
                    continue  # auto-evict stale brittle skill
            kept.append(s)
        if changed:
            self.save_all(kept)
        return changed

    def lookup(self, intent: str, *, app: str = "", limit: int = 3) -> list[CompiledSkill]:
        q_tokens = set(_TOKEN_RE.findall((intent or "").lower()))
        if not q_tokens:
            return []
        app_cf = (app or "").strip().casefold()
        scored: list[tuple[float, CompiledSkill]] = []
        for s in self.load():
            s_tokens = set(_TOKEN_RE.findall(s.intent.lower()))
            overlap = len(q_tokens & s_tokens) / max(1, len(q_tokens | s_tokens))
            if overlap < 0.35:
                continue
            app_bonus = 0.25 if (app_cf and s.app.casefold() == app_cf) else 0.0
            rel_score = overlap + app_bonus + min(0.15, 0.02 * s.success_count)
            scored.append((rel_score, s))
        scored.sort(key=lambda item: -item[0])
        return [s for _, s in scored[:limit]]
