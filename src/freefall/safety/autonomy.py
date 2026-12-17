"""Tiered Autonomy Policy store (`autonomy.json`, mode 0o600).

Allows configuring whether benign categories run automatically (`auto_allow`),
batch-confirm (`batch_confirm`), or always prompt (`always_ask`). Hard safety
rules (shell DENY_TEXT, passwords/CVV/SSN, unvalidated file paths) remain
strictly non-overridable.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

VALID_TIERS = {"auto_allow", "batch_confirm", "always_ask"}
DEFAULT_POLICY = {
    "files_organize": "auto_allow",
    "browser_read": "auto_allow",
    "headless_browse": "auto_allow",
    "sandbox_readonly": "auto_allow",
    "sandbox_write": "batch_confirm",
    "draft_send": "always_ask",
    "mcp_mutating": "always_ask",
    "tool_forge": "batch_confirm",
    "council_run": "auto_allow",
}


class AutonomyPolicyError(ValueError):
    """Raised when an autonomy policy update is invalid."""


class AutonomyPolicyStore:
    """0o600 persistent autonomy policy tier store."""

    def __init__(self, data_dir: str | Path | None = None) -> None:
        base = Path(data_dir) if data_dir else (Path.home() / ".freefall")
        self.path = base / "autonomy.json"

    def load(self) -> dict[str, str]:
        policy = dict(DEFAULT_POLICY)
        if not self.path.exists():
            return policy
        try:
            raw = json.loads(self.path.read_text("utf-8"))
        except Exception:
            return policy
        if isinstance(raw, dict):
            for k, v in raw.items():
                if k in DEFAULT_POLICY and isinstance(v, str) and v in VALID_TIERS:
                    # Sending drafts cannot be silently turned into auto_allow unless valid
                    policy[k] = v
        return policy

    def set_tier(self, category: str, tier: str) -> dict[str, str]:
        cat = (category or "").strip()
        tr = (tier or "").strip()
        if cat not in DEFAULT_POLICY:
            raise AutonomyPolicyError(f"unknown category {cat!r}")
        if tr not in VALID_TIERS:
            raise AutonomyPolicyError(f"tier must be one of {sorted(VALID_TIERS)}")
        policy = self.load()
        policy[cat] = tr
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        tmp = self.path.with_suffix(".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(policy, fh, indent=2, sort_keys=True)
            os.replace(tmp, self.path)
            os.chmod(self.path, 0o600)
        except Exception:
            if tmp.exists():
                tmp.unlink(missing_ok=True)
            raise
        return policy
