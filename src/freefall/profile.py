"""Local non-password user profile store for form auto-fill (`profile.json`).

Stores ONLY benign contact/shipping/preference metadata (name, email, phone,
address, company, website, role). Sensitive keys (passwords, PINs, OTPs, CVVs,
SSNs, API keys, payment numbers) are strictly refused.
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path

_SENSITIVE_KEY = re.compile(
    r"(passw|passcode|pin\b|otp|cvv|cvc|ssn|social.?security|secret|token|"
    r"api.?key|private.?key|card.?num|credit.?card|routing|account.?num|tax.?id)",
    re.I,
)

MAX_PROFILE_KEYS = 40
MAX_VALUE_CHARS = 300


class ProfileError(ValueError):
    """Raised when a profile key/value is invalid or forbidden."""


def default_profile_path(data_dir: str | Path | None = None) -> Path:
    """Return the path to `profile.json`, inside *data_dir* or `~/.freefall`."""
    base = Path(data_dir) if data_dir else (Path.home() / ".freefall")
    return base / "profile.json"


def _check_key(key: str) -> str:
    clean = " ".join((key or "").strip().split())
    if not clean or len(clean) > 64 or not clean.isprintable():
        raise ProfileError("profile key must be 1-64 printable chars")
    if _SENSITIVE_KEY.search(clean):
        raise ProfileError(f"sensitive key {clean!r} cannot be stored in profile vault")
    return clean.lower().replace(" ", "_")


def _check_val(val: str) -> str:
    if not isinstance(val, str) or len(val) > MAX_VALUE_CHARS:
        raise ProfileError(f"profile value must be at most {MAX_VALUE_CHARS} chars")
    cleaned = val.strip()
    if not cleaned:
        raise ProfileError("profile value cannot be empty")
    if any(ord(c) < 32 for c in cleaned):
        raise ProfileError("profile value contains control characters")
    return cleaned


class ProfileStore:
    """0o600 JSON store of non-sensitive user profile attributes."""

    def __init__(self, path: Path | None = None) -> None:
        self.path = Path(path) if path else default_profile_path()

    def load(self) -> dict[str, str]:
        if not self.path.exists():
            return {}
        try:
            raw = json.loads(self.path.read_text("utf-8"))
        except Exception:
            return {}
        if not isinstance(raw, dict):
            return {}
        out: dict[str, str] = {}
        for k, v in raw.items():
            if isinstance(k, str) and isinstance(v, str) and not _SENSITIVE_KEY.search(k):
                out[k] = v[:MAX_VALUE_CHARS]
        return out

    def save(self, data: dict[str, str]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        tmp = self.path.with_suffix(".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(data, fh, indent=2, sort_keys=True)
            os.replace(tmp, self.path)
            os.chmod(self.path, 0o600)
        except Exception:
            if tmp.exists():
                tmp.unlink(missing_ok=True)
            raise

    def set_field(self, key: str, value: str) -> dict[str, str]:
        k = _check_key(key)
        v = _check_val(value)
        data = self.load()
        if k not in data and len(data) >= MAX_PROFILE_KEYS:
            raise ProfileError(f"profile limit ({MAX_PROFILE_KEYS} keys) reached")
        data[k] = v
        self.save(data)
        return data

    def delete_field(self, key: str) -> bool:
        k = _check_key(key)
        data = self.load()
        if k not in data:
            return False
        del data[k]
        self.save(data)
        return True

    def build_fill_pairs(self, field_names: list[str] | None = None) -> list[dict[str, str]]:
        """Build `{target, text}` pairs for batch DOM form filling."""
        data = self.load()
        if not data:
            return []
        if not field_names:
            return [{"target": k.replace("_", " "), "text": v} for k, v in data.items()]
        pairs: list[dict[str, str]] = []
        for req in field_names[:20]:
            norm = req.strip().lower().replace(" ", "_")
            if _SENSITIVE_KEY.search(norm):
                raise ProfileError(f"refused sensitive field {req!r}")
            if norm in data:
                pairs.append({"target": req.strip(), "text": data[norm]})
            else:
                for k, v in data.items():
                    if k in norm or norm in k:
                        pairs.append({"target": req.strip(), "text": v})
                        break
        return pairs
