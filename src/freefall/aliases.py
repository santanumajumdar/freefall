"""User-defined and built-in instant open aliases (~1 ms, no model call).

Stored in `~/.freefall/aliases.json` (0700 dir, 0600 file). Every target is
validated with `open_links.link_error` so unsafe URL schemes are rejected.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
from contextlib import contextmanager
from pathlib import Path

from .open_links import link_error

try:
    import fcntl
except ImportError:
    fcntl = None

FILE_NAME = "aliases.json"
MAX_ALIASES = 100
MAX_PHRASE_CHARS = 60
MAX_TARGET_CHARS = 200

DEFAULT_ALIASES: dict[str, str] = {
    "gmail": "https://mail.google.com",
    "chatgpt": "https://chatgpt.com",
    "google drive": "https://drive.google.com",
    "google calendar": "https://calendar.google.com",
    "github": "https://github.com",
}

_PREFIX_RE = re.compile(r"^(?:the|my)\s+", re.I)
_SUFFIX_RE = re.compile(r"\s+(?:app|application|website|site|page|folder)$", re.I)
_BROWSER_CLAUSE_RE = re.compile(r"^(.+?)\s+(?:in|on|with|via|using)\s+(.+)$", re.I)


class AliasError(ValueError):
    """Raised when an alias phrase or target is invalid or unreadable."""


def normalize_phrase(text: str) -> str:
    """Lowercase, normalize spaces, and strip common filler words."""
    s = " ".join((text or "").strip().lower().split())
    s = _PREFIX_RE.sub("", s).strip()
    s = _SUFFIX_RE.sub("", s).strip()
    return s


def check_phrase(phrase: str) -> str:
    norm = normalize_phrase(phrase)
    if not norm:
        raise AliasError("alias phrase is empty")
    if len(norm) > MAX_PHRASE_CHARS or not norm.isprintable():
        raise AliasError(f"alias phrase must be printable and at most {MAX_PHRASE_CHARS} characters")
    return norm


def check_target(target: str) -> str:
    clean = (target or "").strip()
    if not clean:
        raise AliasError("alias target is empty")
    if len(clean) > MAX_TARGET_CHARS or "\n" in clean or "\r" in clean or not clean.isprintable():
        raise AliasError(f"alias target must be one printable line under {MAX_TARGET_CHARS} characters")
    if err := link_error(clean):
        raise AliasError(err)
    return clean


class Aliases:
    """Owner-only JSON store of instant open aliases."""

    def __init__(self, path: str | Path):
        self.path = Path(path).expanduser()

    @classmethod
    def in_data_dir(cls, data_dir: str | Path) -> Aliases:
        return cls(Path(data_dir).expanduser() / FILE_NAME)

    @contextmanager
    def _locked(self):
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd = os.open(self.path.with_name(self.path.name + ".lock"), os.O_CREAT | os.O_RDWR, 0o600)
        try:
            if fcntl is not None:
                fcntl.flock(fd, fcntl.LOCK_EX)
            yield
        finally:
            os.close(fd)

    def _read(self) -> dict[str, str]:
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}
        except (OSError, ValueError) as exc:
            raise AliasError(f"cannot read {self.path}: {exc}") from exc
        table = raw.get("aliases") if isinstance(raw, dict) else None
        if not isinstance(table, dict):
            raise AliasError(f"cannot read {self.path}: no aliases table")
        out: dict[str, str] = {}
        for k, v in table.items():
            if len(out) >= MAX_ALIASES:
                break
            try:
                out[check_phrase(str(k))] = check_target(str(v))
            except AliasError:
                continue
        return out

    def _write(self, table: dict[str, str]) -> None:
        if not table:
            self.path.unlink(missing_ok=True)
            return
        fd, tmp = tempfile.mkstemp(dir=self.path.parent, prefix=self.path.name + ".", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump({"version": 1, "aliases": table}, fh, ensure_ascii=False, indent=2)
            os.replace(tmp, self.path)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise

    def custom(self) -> dict[str, str]:
        return self._read()

    def effective(self) -> dict[str, str]:
        """Built-in defaults merged with user overrides (safe on unreadable files)."""
        merged = dict(DEFAULT_ALIASES)
        try:
            merged.update(self._read())
        except AliasError:
            pass
        return merged

    def add(self, phrase: str, target: str) -> tuple[str, str]:
        key, val = check_phrase(phrase), check_target(target)
        with self._locked():
            table = self._read()
            if key not in table and len(table) >= MAX_ALIASES:
                raise AliasError(f"at most {MAX_ALIASES} custom aliases are allowed")
            table[key] = val
            self._write(table)
        return key, val

    def remove(self, phrase: str) -> str | None:
        key = normalize_phrase(phrase)
        if not key:
            return None
        with self._locked():
            table = self._read()
            if key not in table:
                return None
            del table[key]
            self._write(table)
        return key

    def clear(self) -> None:
        with self._locked():
            self.path.unlink(missing_ok=True)


def resolve_alias(
    phrase: str,
    aliases: dict[str, str] | None = None,
    *,
    is_browser_fn=None,
) -> str | None:
    """Resolve an `open <phrase>` target against `aliases` (or built-in defaults).

    Also handles `"my gmail in chrome"` when the trailing clause names a known
    browser, while keeping `"the file in Preview"` on the planner path.
    """
    table = DEFAULT_ALIASES if aliases is None else aliases
    norm = normalize_phrase(phrase)
    if norm in table:
        return table[norm]
    m = _BROWSER_CLAUSE_RE.match(norm)
    if m and is_browser_fn is not None:
        head = normalize_phrase(m.group(1))
        browser = m.group(2).strip()
        if head in table and is_browser_fn(browser):
            return table[head]
    return None
