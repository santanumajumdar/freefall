"""Draft-first Inbox & Meeting Copilot (read Mail unread, queue drafts safely).

Reads unread summaries via parameterized AppleScript and persists pending
reply drafts in `<data_dir>/drafts.json` (mode 0o600). Sending or opening a
compose window happens ONLY after explicit approval.
"""
from __future__ import annotations

import json
import os
import subprocess
import time
import urllib.parse
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

MAX_DRAFTS = 40


class CopilotError(ValueError):
    """Raised on invalid inbox or draft operations."""


@dataclass
class DraftItem:
    id: str
    channel: str  # "mail" | "note" | "message"
    to: str
    subject: str
    body: str
    status: str = "pending_approval"  # "pending_approval" | "opened" | "discarded"
    created_t: float = field(default_factory=time.time)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> DraftItem | None:
        if not isinstance(raw, dict):
            return None
        did = str(raw.get("id") or uuid.uuid4().hex[:10])
        ch = str(raw.get("channel") or "mail").lower()
        if ch not in {"mail", "note", "message"}:
            ch = "mail"
        return cls(
            id=did,
            channel=ch,
            to=str(raw.get("to") or "")[:200],
            subject=str(raw.get("subject") or "")[:200],
            body=str(raw.get("body") or "")[:4000],
            status=str(raw.get("status") or "pending_approval"),
            created_t=float(raw.get("created_t") or time.time()),
        )


def read_mail_inbox(limit: int = 8) -> dict[str, Any]:
    """Read unread Apple Mail headers cleanly without modifying mailbox state."""
    clamped = max(1, min(15, int(limit)))
    script = """
on run argv
    set maxCount to (item 1 of argv) as integer
    set outLines to {}
    tell application "Mail"
        set msgs to (messages of inbox whose read status is false)
        repeat with m in msgs
            if (count of outLines) ≥ maxCount then exit repeat
            set subj to subject of m
            set snd to sender of m
            set dt to (date received of m) as string
            set end of outLines to (snd & " | " & dt & " | " & subj)
        end repeat
    end tell
    set AppleScript's text item delimiters to linefeed
    return outLines as string
end run
""".strip()
    try:
        proc = subprocess.run(
            ["osascript", "-e", script, str(clamped)],
            capture_output=True,
            text=True,
            timeout=6.0,
            check=False,
        )
    except Exception as exc:
        return {"ok": False, "error": f"mail read failed: {exc}"}
    if proc.returncode != 0:
        err = (proc.stderr or "").strip() or "Apple Mail unavailable"
        return {"ok": False, "error": err}
    items = [ln.strip() for ln in (proc.stdout or "").splitlines() if ln.strip()]
    return {"ok": True, "unread_count": len(items), "items": items}


class DraftStore:
    """0o600 local persistent queue of pending message/email drafts."""

    def __init__(self, data_dir: str | Path | None = None) -> None:
        base = Path(data_dir) if data_dir else (Path.home() / ".freefall")
        self.path = base / "drafts.json"

    def load(self) -> list[DraftItem]:
        if not self.path.exists():
            return []
        try:
            raw = json.loads(self.path.read_text("utf-8"))
        except Exception:
            return []
        if not isinstance(raw, list):
            return []
        out: list[DraftItem] = []
        for item in raw:
            d = DraftItem.from_dict(item)
            if d is not None:
                out.append(d)
        return out[:MAX_DRAFTS]

    def save(self, drafts: list[DraftItem]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        tmp = self.path.with_suffix(".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump([d.to_dict() for d in drafts[:MAX_DRAFTS]], fh, indent=2)
            os.replace(tmp, self.path)
            os.chmod(self.path, 0o600)
        except Exception:
            if tmp.exists():
                tmp.unlink(missing_ok=True)
            raise

    def add(self, *, to: str, subject: str, body: str, channel: str = "mail") -> DraftItem:
        clean_body = (body or "").strip()
        if not clean_body:
            raise CopilotError("draft body cannot be empty")
        ch = (channel or "mail").strip().lower()
        if ch not in {"mail", "note", "message"}:
            raise CopilotError("channel must be mail, note, or message")
        drafts = self.load()
        item = DraftItem(
            id=uuid.uuid4().hex[:10],
            channel=ch,
            to=(to or "").strip()[:200],
            subject=(subject or "").strip()[:200],
            body=clean_body[:4000],
        )
        drafts.insert(0, item)
        self.save(drafts[:MAX_DRAFTS])
        return item

    def open_approved(self, draft_id: str, *, dry_run: bool = False) -> dict[str, Any]:
        drafts = self.load()
        target = next((d for d in drafts if d.id == draft_id), None)
        if target is None:
            raise CopilotError(f"unknown draft id {draft_id!r}")
        if dry_run:
            return {"ok": True, "dry_run": True, "draft": target.to_dict()}
        if target.channel == "mail":
            params = urllib.parse.urlencode({"subject": target.subject, "body": target.body})
            mailto = f"mailto:{urllib.parse.quote(target.to)}?{params}"
            subprocess.run(["open", mailto], check=False, timeout=3.0)
        target.status = "opened"
        self.save(drafts)
        return {"ok": True, "draft": target.to_dict()}

    def discard(self, draft_id: str) -> bool:
        drafts = self.load()
        target = next((d for d in drafts if d.id == draft_id), None)
        if target is None:
            return False
        target.status = "discarded"
        self.save(drafts)
        return True
