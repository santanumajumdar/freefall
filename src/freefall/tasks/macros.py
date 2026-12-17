"""Parameterized Semantic Macro recorder and replay engine (`macros.json`).

Stores reusable high-level Freefall command templates (`open ...`, `files ...`,
`browser ...`, `headless ...`, `window ...`) with `{param}` placeholders, mode
0o600, always executed through the active SafetyGate.
"""
from __future__ import annotations

import json
import os
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

MAX_MACROS = 40
MAX_STEPS = 20
_SENSITIVE = re.compile(r"(password|passcode|pin|otp|cvv|ssn|secret|token|key)", re.I)


class MacroError(ValueError):
    """Raised on invalid macro definitions or substitution."""


@dataclass
class SemanticMacro:
    name: str
    steps: list[str] = field(default_factory=list)
    description: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> SemanticMacro | None:
        if not isinstance(raw, dict):
            return None
        name = str(raw.get("name") or "").strip()
        steps = [str(s).strip() for s in (raw.get("steps") or []) if isinstance(s, str) and s.strip()]
        if not name or not steps:
            return None
        return cls(name=name[:80], steps=steps[:MAX_STEPS], description=str(raw.get("description") or "")[:200])

    def render(self, params: dict[str, str] | None = None) -> list[str]:
        vars_map = params or {}
        out: list[str] = []
        for step in self.steps:
            rendered = step
            for k, v in vars_map.items():
                if _SENSITIVE.search(k):
                    raise MacroError(f"sensitive parameter {k!r} not allowed")
                rendered = rendered.replace("{" + k + "}", str(v))
            if re.search(r"\{[a-zA-Z_][a-zA-Z0-9_]*\}", rendered):
                raise MacroError(f"missing macro parameter in step: {rendered!r}")
            out.append(rendered)
        return out


class MacroStore:
    """0o600 persistent JSON store for SemanticMacro workflows."""

    def __init__(self, data_dir: str | Path | None = None) -> None:
        base = Path(data_dir) if data_dir else (Path.home() / ".freefall")
        self.path = base / "macros.json"

    def load(self) -> list[SemanticMacro]:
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
            m = SemanticMacro.from_dict(item)
            if m is not None:
                out.append(m)
        return out[:MAX_MACROS]

    def save_all(self, macros: list[SemanticMacro]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        tmp = self.path.with_suffix(".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump([m.to_dict() for m in macros[:MAX_MACROS]], fh, indent=2)
            os.replace(tmp, self.path)
            os.chmod(self.path, 0o600)
        except Exception:
            if tmp.exists():
                tmp.unlink(missing_ok=True)
            raise

    def upsert(self, name: str, steps: list[str], description: str = "") -> SemanticMacro:
        clean_name = " ".join((name or "").strip().split())
        if not clean_name:
            raise MacroError("macro name cannot be empty")
        clean_steps = [str(s).strip() for s in steps if isinstance(s, str) and str(s).strip()]
        if not clean_steps or len(clean_steps) > MAX_STEPS:
            raise MacroError(f"macro needs 1-{MAX_STEPS} steps")
        macros = [m for m in self.load() if m.name.casefold() != clean_name.casefold()]
        macro = SemanticMacro(name=clean_name[:80], steps=clean_steps, description=description[:200])
        macros.insert(0, macro)
        self.save_all(macros[:MAX_MACROS])
        return macro

    def get(self, name: str) -> SemanticMacro:
        target = (name or "").strip().casefold()
        for m in self.load():
            if m.name.casefold() == target:
                return m
        raise MacroError(f"unknown macro {name!r}")

    def delete(self, name: str) -> bool:
        target = (name or "").strip().casefold()
        macros = self.load()
        kept = [m for m in macros if m.name.casefold() != target]
        if len(kept) == len(macros):
            return False
        self.save_all(kept)
        return True
