"""Persistent always-on triggers: interval schedules and safe folder watchers.

Triggers are persisted in `triggers.json` (mode 0o600) inside the data dir.
Folder triggers only watch paths validated inside the six safe Home folders
by `files.resolve_user_path`.
"""
from __future__ import annotations

import asyncio
import json
import os
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import asdict, dataclass, field
from pathlib import Path

from ..files import FileOpError, resolve_user_path

MAX_TRIGGERS = 25
MIN_INTERVAL_S = 30.0


class TriggerError(ValueError):
    """Raised when a trigger definition is invalid."""


@dataclass
class TriggerRule:
    id: str
    kind: str  # "interval" | "folder" | "clipboard" | "app"
    target: str  # interval seconds ("300"), folder ("Downloads"), regex/substr, or "exit:Zoom"
    action: str  # natural-language command or instruction
    enabled: bool = True
    last_run_t: float = 0.0
    known_entries: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, raw: dict) -> TriggerRule | None:
        if not isinstance(raw, dict):
            return None
        kind = str(raw.get("kind", "")).strip().lower()
        target = str(raw.get("target", "")).strip()
        action = str(raw.get("action", "")).strip()
        if kind not in {"interval", "folder", "clipboard", "app"} or not target or not action:
            return None
        rid = str(raw.get("id") or uuid.uuid4().hex[:10])
        enabled = bool(raw.get("enabled", True))
        last_run_t = float(raw.get("last_run_t") or 0.0)
        known = [str(x) for x in (raw.get("known_entries") or []) if isinstance(x, str)][:500]
        return cls(
            id=rid,
            kind=kind,
            target=target,
            action=action[:300],
            enabled=enabled,
            last_run_t=last_run_t,
            known_entries=known,
        )


def default_triggers_path(data_dir: str | Path | None = None) -> Path:
    base = Path(data_dir) if data_dir else (Path.home() / ".freefall")
    return base / "triggers.json"


class TriggerStore:
    """0o600 persistent JSON store for TriggerRule objects."""

    def __init__(self, path: Path | None = None) -> None:
        self.path = Path(path) if path else default_triggers_path()

    def load(self) -> list[TriggerRule]:
        if not self.path.exists():
            return []
        try:
            raw = json.loads(self.path.read_text("utf-8"))
        except Exception:
            return []
        if not isinstance(raw, list):
            return []
        rules: list[TriggerRule] = []
        for item in raw:
            r = TriggerRule.from_dict(item)
            if r is not None:
                rules.append(r)
        return rules[:MAX_TRIGGERS]

    def save(self, rules: list[TriggerRule]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        tmp = self.path.with_suffix(".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump([r.to_dict() for r in rules[:MAX_TRIGGERS]], fh, indent=2)
            os.replace(tmp, self.path)
            os.chmod(self.path, 0o600)
        except Exception:
            if tmp.exists():
                tmp.unlink(missing_ok=True)
            raise

    def add_interval(self, every_seconds: float, action: str) -> TriggerRule:
        if every_seconds < MIN_INTERVAL_S or every_seconds > 86400 * 7:
            raise TriggerError(f"interval must be between {int(MIN_INTERVAL_S)}s and 7 days")
        act = (action or "").strip()
        if not act:
            raise TriggerError("trigger action text cannot be empty")
        rules = self.load()
        if len(rules) >= MAX_TRIGGERS:
            raise TriggerError(f"trigger limit ({MAX_TRIGGERS}) reached")
        rule = TriggerRule(
            id=uuid.uuid4().hex[:10],
            kind="interval",
            target=str(int(every_seconds)),
            action=act[:300],
            enabled=True,
            last_run_t=time.time(),
        )
        rules.append(rule)
        self.save(rules)
        return rule

    def add_folder(self, folder_path: str, action: str) -> TriggerRule:
        try:
            resolved = resolve_user_path(folder_path, allow_root_exact=True)
        except FileOpError as exc:
            raise TriggerError(str(exc)) from exc
        if not resolved.exists() or not resolved.is_dir():
            raise TriggerError(f"folder does not exist: {folder_path!r}")
        act = (action or "").strip()
        if not act:
            raise TriggerError("trigger action text cannot be empty")
        rules = self.load()
        if len(rules) >= MAX_TRIGGERS:
            raise TriggerError(f"trigger limit ({MAX_TRIGGERS}) reached")
        initial = sorted(
            p.name for p in resolved.iterdir() if not p.name.startswith(".")
        )[:500]
        rule = TriggerRule(
            id=uuid.uuid4().hex[:10],
            kind="folder",
            target=folder_path.strip(),
            action=act[:300],
            enabled=True,
            last_run_t=time.time(),
            known_entries=initial,
        )
        rules.append(rule)
        self.save(rules)
        return rule

    def add_clipboard(self, pattern: str, action: str) -> TriggerRule:
        pat = (pattern or "").strip()
        act = (action or "").strip()
        if not pat or not act:
            raise TriggerError("clipboard pattern and action required")
        rules = self.load()
        if len(rules) >= MAX_TRIGGERS:
            raise TriggerError(f"trigger limit ({MAX_TRIGGERS}) reached")
        rule = TriggerRule(
            id=uuid.uuid4().hex[:10],
            kind="clipboard",
            target=pat[:160],
            action=act[:300],
            enabled=True,
            last_run_t=time.time(),
        )
        rules.append(rule)
        self.save(rules)
        return rule

    def add_app_trigger(self, app_event: str, action: str) -> TriggerRule:
        ev = (app_event or "").strip()
        act = (action or "").strip()
        if not ev or not act:
            raise TriggerError("app event target (e.g. 'enter:Safari' or 'exit:zoom.us') and action required")
        rules = self.load()
        if len(rules) >= MAX_TRIGGERS:
            raise TriggerError(f"trigger limit ({MAX_TRIGGERS}) reached")
        rule = TriggerRule(
            id=uuid.uuid4().hex[:10],
            kind="app",
            target=ev[:120],
            action=act[:300],
            enabled=True,
            last_run_t=time.time(),
        )
        rules.append(rule)
        self.save(rules)
        return rule

    def toggle(self, rule_id: str, enabled: bool) -> TriggerRule | None:
        rules = self.load()
        for r in rules:
            if r.id == rule_id:
                r.enabled = enabled
                self.save(rules)
                return r
        return None

    def remove(self, rule_id: str) -> bool:
        rules = self.load()
        kept = [r for r in rules if r.id != rule_id]
        if len(kept) == len(rules):
            return False
        self.save(kept)
        return True


class TriggerScheduler:
    """Lightweight async loop evaluating TriggerStore rules."""

    def __init__(
        self,
        store: TriggerStore,
        on_fire: Callable[[TriggerRule, str], Awaitable[None]],
        *,
        poll_s: float = 5.0,
    ) -> None:
        self.store = store
        self.on_fire = on_fire
        self.poll_s = poll_s
        self._task: asyncio.Task | None = None
        self._last_clipboard: str = ""
        self._last_app: str = ""

    def start(self) -> None:
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._loop())

    async def stop(self) -> None:
        if self._task is not None and not self._task.done():
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
        self._task = None

    async def step(self, now: float | None = None) -> list[tuple[str, str]]:
        """Evaluate all enabled triggers once; returns fired (rule_id, detail) pairs."""
        t = time.time() if now is None else now
        rules = self.store.load()
        if not rules:
            return []
        fired: list[tuple[str, str]] = []
        dirty = False
        for rule in rules:
            if not rule.enabled:
                continue
            if rule.kind == "interval":
                try:
                    every = max(MIN_INTERVAL_S, float(rule.target))
                except ValueError:
                    continue
                if t - rule.last_run_t >= every:
                    rule.last_run_t = t
                    dirty = True
                    detail = f"Scheduled interval ({int(every)}s)"
                    await self.on_fire(rule, detail)
                    fired.append((rule.id, detail))
            elif rule.kind == "folder":
                try:
                    folder = resolve_user_path(rule.target, allow_root_exact=True)
                except FileOpError:
                    continue
                if not folder.exists() or not folder.is_dir():
                    continue
                current = sorted(
                    p.name for p in folder.iterdir() if not p.name.startswith(".")
                )[:500]
                known_set = set(rule.known_entries)
                added = [name for name in current if name not in known_set]
                if added or current != rule.known_entries:
                    rule.known_entries = current
                    dirty = True
                if added:
                    rule.last_run_t = t
                    sample = ", ".join(added[:3])
                    detail = f"New file(s) in {rule.target}: {sample}"
                    await self.on_fire(rule, detail)
                    fired.append((rule.id, detail))
        if any(r.enabled and r.kind == "clipboard" for r in rules):
            clip_text = self._read_clipboard()
            if clip_text and clip_text != self._last_clipboard:
                self._last_clipboard = clip_text
                for rule in rules:
                    if rule.enabled and rule.kind == "clipboard" and rule.target.lower() in clip_text.lower():
                        rule.last_run_t = t
                        dirty = True
                        detail = f"Clipboard matched {rule.target!r}"
                        await self.on_fire(rule, detail)
                        fired.append((rule.id, detail))
        if dirty:
            self.store.save(rules)
        return fired

    def _read_clipboard(self) -> str:
        import subprocess

        try:
            proc = subprocess.run(["pbpaste"], capture_output=True, text=True, timeout=1.0, check=False)
            text = (proc.stdout or "")[:2000]
            if any(tok in text.lower() for tok in ("password", "secret", "sk-", "aiza")):
                return ""
            return text
        except Exception:
            return ""

    async def notify_app_transition(self, prev_app: str, new_app: str) -> list[tuple[str, str]]:
        """Evaluate `app` triggers when frontmost app switches from *prev_app* to *new_app*."""
        if prev_app == new_app:
            return []
        self._last_app = new_app
        rules = self.store.load()
        fired: list[tuple[str, str]] = []
        dirty = False
        now = time.time()
        for rule in rules:
            if not rule.enabled or rule.kind != "app":
                continue
            target_low = rule.target.lower()
            matched = False
            if target_low.startswith("exit:") and prev_app and target_low[5:].strip() in prev_app.lower():
                matched = True
            elif target_low.startswith("enter:") and new_app and target_low[6:].strip() in new_app.lower():
                matched = True
            elif ":" not in target_low and new_app and target_low in new_app.lower():
                matched = True
            if matched:
                rule.last_run_t = now
                dirty = True
                detail = f"App event ({rule.target}): {prev_app or '?'} -> {new_app or '?'}"
                await self.on_fire(rule, detail)
                fired.append((rule.id, detail))
        if dirty:
            self.store.save(rules)
        return fired

    async def _loop(self) -> None:
        while True:
            try:
                await self.step()
            except asyncio.CancelledError:
                raise
            except Exception:
                pass
            await asyncio.sleep(self.poll_s)
