"""Local macOS workspace integration tools (Clipboard, Calendar, Notes).

All tools run strictly locally via standard macOS utilities (`pbpaste`, `pbcopy`,
and parameterized `osascript` with explicit argv passing — no shell interpolation).
"""
from __future__ import annotations

import logging
import subprocess
from dataclasses import dataclass

log = logging.getLogger(__name__)

_CLIPBOARD_MAX_CHARS = 2000


@dataclass(frozen=True)
class WorkspaceResult:
    """Structured result from a local workspace helper."""

    ok: bool
    summary: str
    data: dict[str, object]


def clipboard_read(max_chars: int = _CLIPBOARD_MAX_CHARS) -> WorkspaceResult:
    """Return a bounded preview of the current macOS clipboard text."""
    try:
        proc = subprocess.run(
            ["pbpaste"],
            capture_output=True,
            text=True,
            timeout=2.0,
            check=False,
        )
    except Exception as exc:
        return WorkspaceResult(False, f"clipboard read failed: {exc}", {})
    text = proc.stdout or ""
    clipped = text[:max(1, max_chars)]
    truncated = len(text) > len(clipped)
    return WorkspaceResult(
        True,
        f"Clipboard has {len(text)} characters.",
        {"text": clipped, "length": len(text), "truncated": truncated},
    )


def clipboard_set(text: str, *, dry_run: bool = False) -> WorkspaceResult:
    """Write *text* onto the macOS clipboard cleanly."""
    if dry_run:
        return WorkspaceResult(
            True,
            f"Would copy {len(text)} characters to clipboard.",
            {"dry_run": True, "length": len(text)},
        )
    try:
        proc = subprocess.run(
            ["pbcopy"],
            input=text,
            text=True,
            capture_output=True,
            timeout=2.0,
            check=False,
        )
    except Exception as exc:
        return WorkspaceResult(False, f"clipboard write failed: {exc}", {})
    if proc.returncode != 0:
        return WorkspaceResult(
            False,
            f"pbcopy exited {proc.returncode}: {(proc.stderr or '').strip()}",
            {},
        )
    return WorkspaceResult(
        True,
        f"Copied {len(text)} characters to clipboard.",
        {"length": len(text)},
    )


def calendar_upcoming(hours: int = 24, limit: int = 8) -> WorkspaceResult:
    """Read upcoming macOS Calendar events within the next *hours* hours."""
    clamped_hours = max(1, min(168, int(hours)))
    clamped_limit = max(1, min(20, int(limit)))
    script = """
on run argv
    set hoursAhead to (item 1 of argv) as integer
    set maxCount to (item 2 of argv) as integer
    set nowDate to current date
    set endDate to nowDate + (hoursAhead * hours)
    set linesOut to {}
    tell application "Calendar"
        repeat with cal in calendars
            try
                set evs to (every event of cal whose start date ≥ nowDate and start date ≤ endDate)
                repeat with ev in evs
                    if (count of linesOut) ≥ maxCount then exit repeat
                    set evTitle to summary of ev
                    set evStart to (start date of ev) as string
                    set end of linesOut to (name of cal & " | " & evStart & " | " & evTitle)
                end repeat
            end try
            if (count of linesOut) ≥ maxCount then exit repeat
        end repeat
    end tell
    set AppleScript's text item delimiters to linefeed
    return linesOut as string
end run
""".strip()
    try:
        proc = subprocess.run(
            ["osascript", "-e", script, str(clamped_hours), str(clamped_limit)],
            capture_output=True,
            text=True,
            timeout=6.0,
            check=False,
        )
    except Exception as exc:
        return WorkspaceResult(False, f"calendar query failed: {exc}", {})
    if proc.returncode != 0:
        err = (proc.stderr or "").strip() or "Calendar automation unavailable"
        return WorkspaceResult(False, err, {})
    events = [ln.strip() for ln in (proc.stdout or "").splitlines() if ln.strip()]
    if not events:
        return WorkspaceResult(
            True,
            f"No calendar events in the next {clamped_hours} hours.",
            {"events": [], "hours": clamped_hours},
        )
    return WorkspaceResult(
        True,
        f"Found {len(events)} upcoming event(s).",
        {"events": events, "hours": clamped_hours},
    )


def note_create(
    title: str,
    body: str = "",
    *,
    dry_run: bool = False,
) -> WorkspaceResult:
    """Create a note in Apple Notes inside the default account."""
    clean_title = (title or "").strip()
    if not clean_title:
        return WorkspaceResult(False, "note title cannot be empty", {})
    if dry_run:
        return WorkspaceResult(
            True,
            f"Would create note '{clean_title}'.",
            {"dry_run": True, "title": clean_title},
        )
    script = """
on run argv
    set noteTitle to item 1 of argv
    set noteBody to item 2 of argv
    tell application "Notes"
        set htmlBody to "<div><b>" & noteTitle & "</b></div><div>" & noteBody & "</div>"
        make new note at folder "Notes" with properties {body:htmlBody}
    end tell
    return noteTitle
end run
""".strip()
    try:
        proc = subprocess.run(
            ["osascript", "-e", script, clean_title, body or ""],
            capture_output=True,
            text=True,
            timeout=6.0,
            check=False,
        )
    except Exception as exc:
        return WorkspaceResult(False, f"note creation failed: {exc}", {})
    if proc.returncode != 0:
        err = (proc.stderr or "").strip() or "Notes automation unavailable"
        return WorkspaceResult(False, err, {})
    return WorkspaceResult(
        True,
        f"Created note '{clean_title}' in Apple Notes.",
        {"title": clean_title},
    )


def workspace_summary(
    *,
    app_name: str = "",
    window_title: str = "",
    recent_recall: list[str] | None = None,
) -> WorkspaceResult:
    """Return a concise combined snapshot of active app, clipboard, and recent recall."""
    clip = clipboard_read(max_chars=240)
    cal = calendar_upcoming(hours=8, limit=3)
    return WorkspaceResult(
        True,
        "Workspace snapshot ready.",
        {
            "frontmost_app": app_name,
            "window_title": window_title,
            "clipboard_preview": clip.data.get("text", "") if clip.ok else "",
            "clipboard_length": clip.data.get("length", 0) if clip.ok else 0,
            "upcoming_events": cal.data.get("events", []) if cal.ok else [],
            "recent_recall": recent_recall or [],
        },
    )
