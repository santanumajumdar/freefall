"""Reversible action Undo Journal for autonomous operations.

Tracks safe, deterministic inverse steps for file moves, folder creations,
and clipboard modifications so "undo" restores prior state cleanly.
"""
from __future__ import annotations

import shutil
import subprocess
import time
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class UndoEntry:
    kind: str  # "move" | "mkdir" | "clipboard"
    summary: str
    payload: dict[str, Any]
    ts: float = field(default_factory=time.monotonic)


class UndoJournal:
    """In-session bounded LIFO undo stack."""

    def __init__(self, maxlen: int = 40) -> None:
        self._stack: deque[UndoEntry] = deque(maxlen=maxlen)

    def record_move(self, src: Path, dest: Path) -> None:
        self._stack.append(
            UndoEntry(
                kind="move",
                summary=f"Restore {dest.name} -> {src.parent.name}",
                payload={"src": str(src), "dest": str(dest)},
            )
        )

    def record_mkdir(self, folder: Path) -> None:
        self._stack.append(
            UndoEntry(
                kind="mkdir",
                summary=f"Remove empty folder {folder.name}",
                payload={"folder": str(folder)},
            )
        )

    def record_clipboard(self, previous_text: str) -> None:
        self._stack.append(
            UndoEntry(
                kind="clipboard",
                summary="Restore previous clipboard text",
                payload={"previous_text": previous_text[:4000]},
            )
        )

    def history(self, limit: int = 10) -> list[dict[str, Any]]:
        items = list(reversed(self._stack))[:limit]
        return [{"kind": e.kind, "summary": e.summary} for e in items]

    def undo(self, steps: int = 1, *, dry_run: bool = False) -> dict[str, Any]:
        if not self._stack:
            return {"ok": False, "error": "nothing recent to undo"}
        count = max(1, min(10, int(steps)))
        reverted: list[str] = []
        skipped: list[str] = []
        for _ in range(count):
            if not self._stack:
                break
            entry = self._stack[-1]
            if dry_run:
                reverted.append(f"[dry-run] {entry.summary}")
                self._stack.pop()
                continue
            ok, note = self._apply_inverse(entry)
            self._stack.pop()
            if ok:
                reverted.append(note)
            else:
                skipped.append(note)
        return {
            "ok": bool(reverted),
            "reverted": reverted,
            "skipped": skipped,
            "remaining": len(self._stack),
        }

    def _apply_inverse(self, entry: UndoEntry) -> tuple[bool, str]:
        if entry.kind == "move":
            src = Path(entry.payload["src"])
            dest = Path(entry.payload["dest"])
            if not dest.exists():
                return False, f"missing moved item {dest.name}"
            if src.exists():
                return False, f"original location occupied: {src.name}"
            src.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(dest), str(src))
            return True, entry.summary
        if entry.kind == "mkdir":
            folder = Path(entry.payload["folder"])
            if not folder.exists():
                return False, f"folder already removed: {folder.name}"
            if any(folder.iterdir()):
                return False, f"kept non-empty folder: {folder.name}"
            folder.rmdir()
            return True, entry.summary
        if entry.kind == "clipboard":
            prev = str(entry.payload.get("previous_text", ""))
            subprocess.run(["/usr/bin/pbcopy"], input=prev.encode("utf-8"), check=False, timeout=2.0)
            return True, entry.summary
        return False, f"unsupported undo entry {entry.kind}"
