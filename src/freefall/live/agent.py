"""The always-on live session: one realtime model hears the user and watches
the screen; its function calls become Freefall line commands.

    mic PCM ──────────────┐
    screen frames (≤fps) ─┼─> LiveBackend (Gemini Live / OpenAI Realtime / Qwen)
                          │         │ tool calls          │ transcripts, audio
                          │         v                     v
                          │   act / find / check / say / task   -> client bubble, speaker
                          │     │      │      │            └─ delegate -> planner loop
                          │     │      │      └─ Decider (Decisions API)
                          │     │      └─ Resolver: AX tree -> grounding model
                          │     └─ Session.live_act -> safety gate -> computer.commands
"""

from __future__ import annotations

import asyncio
import json
import re
import sys
import time
from contextlib import suppress
from dataclasses import dataclass, field
from io import BytesIO
from typing import Any

from PIL import Image, ImageChops

from .. import draw
from ..commands import POINTER, VERB_ALIASES, Command, Rejected, parse_line
from ..decide.base import Question
from ..types import Frame, ToolSpec
from .base import LiveBackend, LiveEvent, Usage
from .resolve import Found, Resolver

LIVE_PROMPT = f"""You are Freefall, a voice and screen assistant on the user's {"Windows PC" if sys.platform == "win32" else "Mac"}. You hear the user live and see their screen as a video (about one frame per second; the newest frame is the current screen).

Act with tools as soon as the request is clear, even mid-sentence; harmless steps need no permission. Do the requested action directly instead of talking about it. NEVER say "I am doing it" or "Done" unless a tool call returned ok=true. If a tool fails (ok=false), state the exact short reason instead of pretending it worked. Keep spoken replies to a few words and never read out coordinates. Never fill silence with greetings or phrases like "I am here", "I am ready", or "Let me know". If the user tells you to stop talking, stay silent and emit no spoken reply.

Tools:
- files(op, path, dest="", kind=""): fast, direct file/folder organizer for Desktop, Documents, Downloads, Pictures, Movies, and Music:
    op="list", path="Downloads"
    op="mkdir", path="Downloads/Images"
    op="move", path="Downloads/FolderA", dest="Downloads/FolderB"   (moves a file or folder)
    op="move", path="Downloads", dest="Downloads/Images", kind="images"  (moves matching loose files: images|documents|videos|audio|archives|all_files or .ext)
    op="stage", path="Downloads", kind="images"  (copies the newest matching file to the macOS clipboard for easy pasting)
  Always use `files` (instead of dragging in Finder) when creating folders or moving files/images/folders.
- act(lines): run Freefall command lines in order, one per item:
    open "App or https://..."    click @"target"    double @"target"    move @"target"    scroll @"target" 0 400
    type "text"                  press enter        press {"ctrl" if sys.platform == "win32" else "cmd"}+a       wait 300    shortcut "Name"
    window left|right|max|center|next_display       media play_pause|mute|vol_up|vol_down|next|prev
  @"target" is a short description of a visible element ("search field", "Search button", "second result"); Freefall locates it. A ref from find (@t1) or @last (the last highlighted place from find/draw) also works. Never write pixel coordinates.
  To scroll a web page (like YouTube), prefer `browser(op="scroll", target="down")` first if Chrome Bridge is connected, or `act(lines=['scroll @"video feed" 0 400'])` / `act(lines=['press pagedown'])`.
  To open Downloads/Desktop/Documents/Pictures or an app/site, use `act(lines=['open "Downloads"'])` or `act(lines=['open "https://..."'])`.
  To fill a field: click @"the field", then type "text", then press enter if it should submit.
- browser(op, target="", text=""): control Chrome directly without moving the mouse (when Chrome Bridge is connected):
    op="tabs" (list tabs), op="tab", target="title or url", op="scroll", target="down|up|top|bottom",
    op="click", target="button or link text", op="fill", target="field", text="value", op="read",
    op="open", target="https://...", op="new_tab", target="https://...", op="back"|"forward"|"reload",
    op="media", target="play_pause|mute|skip_ad|next|seek_forward|seek_back".
- workspace(op, text="", title="", query="", hours=24): local Mac workspace helpers:
    op="clipboard_read" (peek clipboard), op="clipboard_set" (copy text), op="calendar" (upcoming Calendar events),
    op="note" (create Apple Note), op="recall" (what was on screen in the last 60 minutes), op="summary" (combined view).
- watch(op, condition="", target="", action="", interval_s=300, rule_id=""): monitor screen conditions or background triggers:
    op="start_screen" (notify when condition is visible), op="status", op="clear",
    op="add_folder" (trigger action on new files in Desktop/Downloads/Documents), op="add_interval", op="toggle_trigger", op="remove_trigger".
- profile(op, key="", value="", fields=[]): manage safe non-password profile info (name, email, phone, address) and auto-fill Chrome forms (`op="fill_form"`). Never store passwords, PINs, OTPs, CVVs, or SSNs.
- mcp(op, server="", tool="", args={{}}): discover and invoke user-configured local MCP stdio tools from mcp.json (`op="servers"|"tools"|"call"`).
- headless(op, url="", target="", text=""): run isolated background headless Chrome CDP (`op="open"|"read"|"click"|"fill"|"eval"|"close"`) without moving the mouse or stealing window focus.
- sandbox(op, code="", folder="", dest_file="", query=""): deterministic local data & file tools (`run_python`, `merge_csv`, `images_to_pdf`, `summarize_folder`, `search_files`).
- automate(op, ...): long-horizon task plans (`plan_create` / `plan_step` / `plan_list`), mail/draft copilot (`mail_inbox` / `draft_add` / `draft_list` / `draft_approve`), parameterized macros (`macro_save` / `macro_run` / `macro_list`), parallel workers (`swarm_run` / `swarm_status`), event triggers (`add_clipboard_trigger` / `add_app_trigger`), and autonomy tiers (`autonomy_get` / `autonomy_set`).
- undo(op="undo", steps=1): revert recent file moves, empty folder creations, or clipboard changes (`op="undo"|"history"`).
- superbrain(op, ...): Phase 6 supercomputer capabilities: `status`, `route` (System 1 vs 2), `memory_query` / `memory_add` (knowledge graph + vector episodes), `critic_status`, `skill_lookup` / `skill_record` / `skill_run` (compiled app-skill cache), `council_run` / `council_status` (Researcher+Analyst+Skeptic swarm), `forge_create` / `forge_run` / `forge_list` (self-tested sandbox tools), `ambient_status` / `ambient_dismiss`, `fuse_context`, `improve_cycle` / `improve_report` / `improve_replay`.
- find(target): check whether an element exists and where; returns a ref like t1.
- check(question): yes/no question about the current screen, answered by a fast verifier. Use it to confirm an outcome instead of guessing.
- say(text): show a short message on screen (for things the user must read).
- draw(lines): draw on the user's screen to show where, never acting, one line per item:
    circle @"target" 30    step 1 @"target" "Type here"    label @"target" "This one"    arrow 40 40 @"target"
    answer "a written answer with details"    clear
  @"target" becomes the target's centre. Drawings fade after a few seconds; Esc clears them. If the user says "do it" / "click it" right after a drawing, call `task(op="takeover")`.
- task(op, text): op "delegate" hands long multi-app UI jobs to the planner (it works while you keep talking; you get a note when it ends), "add" notes a task for later, "status" lists tasks, "stop" stops the delegated job, "takeover" clicks the target last shown with draw/find.

If a tool fails, fix it or tell the user in a few words. If the user corrects you, follow the correction. Spelled letters ("J E V") mean that exact word."""

ACT_LINE_LIMIT = 12

TOOLS = [
    ToolSpec(
        "act",
        'Run Freefall command lines in order (click @"target", type "text", press KEY, scroll, wait). Use @"description" or a find ref instead of coordinates.',
        {
            "type": "object",
            "properties": {
                "lines": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": f"One command per item, at most {ACT_LINE_LIMIT} per call.",
                }
            },
            "required": ["lines"],
        },
    ),
    ToolSpec(
        "find",
        "Locate a visible UI element by description. Returns a ref (t1, t2...) for act, or found=false.",
        {"type": "object", "properties": {"target": {"type": "string"}}, "required": ["target"]},
    ),
    ToolSpec(
        "check",
        "Ask a fast verifier a yes/no question about the current screen, e.g. 'Does the result list show Jev?'.",
        {"type": "object", "properties": {"question": {"type": "string"}}, "required": ["question"]},
    ),
    ToolSpec(
        "say",
        "Show a short message to the user on screen.",
        {"type": "object", "properties": {"text": {"type": "string"}}, "required": ["text"]},
    ),
    ToolSpec(
        "draw",
        'Draw on the user\'s screen to show where (circle, arrow, step badge, label, answer card, clear). Never acts. Use @"description" for a place.',
        {
            "type": "object",
            "properties": {
                "lines": {"type": "array", "items": {"type": "string"}, "description": "One draw line per item."}
            },
            "required": ["lines"],
        },
    ),
    ToolSpec(
        "browser",
        "Control Chrome tabs, scrolling, links, inputs, page text, and YouTube/video media without moving the mouse (requires Chrome Bridge extension).",
        {
            "type": "object",
            "properties": {
                "op": {
                    "type": "string",
                    "enum": ["tabs", "tab", "scroll", "click", "fill", "read", "open", "new_tab", "close", "back", "forward", "reload", "media"],
                },
                "target": {"type": "string", "description": "Target element, tab query, URL, scroll direction, or media action."},
                "text": {"type": "string", "description": "Text to type when op='fill'."},
            },
            "required": ["op"],
        },
    ),
    ToolSpec(
        "files",
        "List folders, create subfolders, move files/images/folders, or stage the latest file onto the clipboard inside Desktop, Documents, Downloads, Pictures, Movies, or Music.",
        {
            "type": "object",
            "properties": {
                "op": {"type": "string", "enum": ["list", "mkdir", "move", "stage"]},
                "path": {"type": "string", "description": "Folder or source path, e.g. 'Downloads' or 'Downloads/Test'"},
                "dest": {"type": "string", "description": "Destination folder or path for move"},
                "kind": {
                    "type": "string",
                    "description": "Optional filter: images, documents, videos, audio, archives, all_files, or an extension like .png",
                },
            },
            "required": ["op", "path"],
        },
    ),
    ToolSpec(
        "workspace",
        "Read/copy clipboard, inspect upcoming Calendar events, create Apple Notes, or recall what window/URL was open recently.",
        {
            "type": "object",
            "properties": {
                "op": {
                    "type": "string",
                    "enum": ["clipboard_read", "clipboard_set", "calendar", "note", "recall", "summary"],
                },
                "text": {"type": "string", "description": "Text to copy or note body."},
                "title": {"type": "string", "description": "Note title when op='note'."},
                "query": {"type": "string", "description": "Optional filter keyword for op='recall'."},
                "hours": {"type": "integer", "description": "Lookahead hours for op='calendar' (default 24)."},
            },
            "required": ["op"],
        },
    ),
    ToolSpec(
        "watch",
        "Watch the active screen for a visual condition or manage background folder/interval triggers.",
        {
            "type": "object",
            "properties": {
                "op": {
                    "type": "string",
                    "enum": ["start_screen", "status", "clear", "add_folder", "add_interval", "toggle_trigger", "remove_trigger"],
                },
                "condition": {"type": "string", "description": "Visual condition to wait for when op='start_screen'."},
                "target": {"type": "string", "description": "Folder path (e.g. Downloads) for add_folder."},
                "action": {"type": "string", "description": "Action text when trigger fires."},
                "interval_s": {"type": "integer", "description": "Interval seconds (>=30) for add_interval."},
                "rule_id": {"type": "string", "description": "Rule/watch id for toggle/remove."},
                "enabled": {"type": "boolean", "description": "Enabled flag for toggle_trigger."},
            },
            "required": ["op"],
        },
    ),
    ToolSpec(
        "profile",
        "Read/save benign contact or shipping profile fields (no passwords/OTP/CVV/SSN) and auto-fill web forms via Chrome Bridge.",
        {
            "type": "object",
            "properties": {
                "op": {"type": "string", "enum": ["get", "set", "delete", "fill_form"]},
                "key": {"type": "string"},
                "value": {"type": "string"},
                "fields": {"type": "array", "items": {"type": "string"}},
            },
            "required": ["op"],
        },
    ),
    ToolSpec(
        "mcp",
        "Inspect or call user-configured local MCP tools from mcp.json.",
        {
            "type": "object",
            "properties": {
                "op": {"type": "string", "enum": ["servers", "tools", "call"]},
                "server": {"type": "string"},
                "tool": {"type": "string"},
                "args": {"type": "object"},
            },
            "required": ["op"],
        },
    ),
    ToolSpec(
        "headless",
        "Invisible background headless Chrome CDP worker (never moves mouse or steals window focus).",
        {
            "type": "object",
            "properties": {
                "op": {"type": "string", "enum": ["open", "read", "click", "fill", "eval", "close"]},
                "url": {"type": "string"},
                "target": {"type": "string"},
                "text": {"type": "string"},
            },
            "required": ["op"],
        },
    ),
    ToolSpec(
        "sandbox",
        "Run deterministic local Python snippets, merge CSVs, combine images to PDF, summarize folders, or Spotlight/semantic file search.",
        {
            "type": "object",
            "properties": {
                "op": {"type": "string", "enum": ["run_python", "merge_csv", "images_to_pdf", "summarize_folder", "search_files"]},
                "code": {"type": "string"},
                "folder": {"type": "string"},
                "dest_file": {"type": "string"},
                "query": {"type": "string"},
            },
            "required": ["op"],
        },
    ),
    ToolSpec(
        "automate",
        "Long-horizon DAG plans, draft-first mail/inbox copilot, semantic macros, parallel background swarm workers, clipboard/app triggers, and autonomy policy.",
        {
            "type": "object",
            "properties": {
                "op": {
                    "type": "string",
                    "enum": [
                        "plan_create",
                        "plan_step",
                        "plan_list",
                        "mail_inbox",
                        "draft_add",
                        "draft_list",
                        "draft_approve",
                        "macro_save",
                        "macro_run",
                        "macro_list",
                        "macro_record_start",
                        "macro_record_stop",
                        "swarm_run",
                        "swarm_status",
                        "add_clipboard_trigger",
                        "add_app_trigger",
                        "autonomy_get",
                        "autonomy_set",
                    ],
                },
                "id": {"type": "string"},
                "goal": {"type": "string"},
                "steps": {"type": "array", "items": {"type": "object"}},
                "status": {"type": "string"},
                "result": {"type": "string"},
                "to": {"type": "string"},
                "subject": {"type": "string"},
                "body": {"type": "string"},
                "channel": {"type": "string"},
                "name": {"type": "string"},
                "lines": {"type": "array", "items": {"type": "string"}},
                "params": {"type": "object"},
                "target": {"type": "string"},
                "action": {"type": "string"},
                "category": {"type": "string"},
                "tier": {"type": "string"},
            },
            "required": ["op"],
        },
    ),
    ToolSpec(
        "undo",
        "Inspect undoable actions or revert the last N file/folder/clipboard operations.",
        {
            "type": "object",
            "properties": {
                "op": {"type": "string", "enum": ["undo", "history"]},
                "steps": {"type": "integer"},
            },
            "required": ["op"],
        },
    ),
    ToolSpec(
        "superbrain",
        "Phase 6 Superbrain: System1/System2 routing, knowledge-graph/vector memory, closed-loop critic, compiled skill cache, multi-agent Council, self-healing Tool Forge, ambient world model, predictive context fusion, and self-improvement loop.",
        {
            "type": "object",
            "properties": {
                "op": {
                    "type": "string",
                    "enum": [
                        "status",
                        "route",
                        "memory_query",
                        "memory_add",
                        "critic_status",
                        "skill_lookup",
                        "skill_record",
                        "skill_run",
                        "council_run",
                        "council_status",
                        "forge_create",
                        "forge_run",
                        "forge_list",
                        "ambient_status",
                        "ambient_dismiss",
                        "fuse_context",
                        "improve_cycle",
                        "improve_report",
                        "improve_replay",
                    ],
                },
                "id": {"type": "string"},
                "goal": {"type": "string"},
                "query": {"type": "string"},
                "target": {"type": "string"},
                "kind": {"type": "string"},
                "strategy": {"type": "string"},
                "name": {"type": "string"},
                "lines": {"type": "array", "items": {"type": "string"}},
                "code": {"type": "string"},
                "test_code": {"type": "string"},
                "params": {"type": "object"},
                "dry_run": {"type": "boolean"},
            },
            "required": ["op"],
        },
    ),
    ToolSpec(
        "task",
        "Task list, delegation, and guide takeover. op: delegate, add, status, stop, takeover.",
        {
            "type": "object",
            "properties": {
                "op": {"type": "string", "enum": ["delegate", "add", "status", "stop", "takeover"]},
                "text": {"type": "string"},
            },
            "required": ["op"],
        },
    ),
]

_VERB = re.compile(r"^\s*(?:[-*•>]+\s*|\d+[.)]\s+|`+)?([A-Za-z_]+)\b")
REF = re.compile(r'(?:(?<=^)|(?<=[\s(,]))@(?:"([^"]+)"|\'([^\']+)\'|(t\d+)\b)')
# Lines whose @"target" / @tN become coordinates: pointer actions, and
# Guide's `point` (it shows a place, never acts), whose target is only the
# word right after it: `point "instruction"` is text and stays verbatim.
REF_VERBS = POINTER | {"point"}
RAW_TOLERANCE_PX = 16


@dataclass
class LiveMetrics:
    started_t: float = 0.0
    frames_sent: int = 0
    frames_skipped: int = 0
    crops_sent: int = 0
    audio_s: float = 0.0
    tool_calls: list[dict] = field(default_factory=list)
    usage: Usage = field(default_factory=Usage)
    decisions: int = 0
    decision_tokens: int = 0
    interrupts: int = 0
    errors: list[str] = field(default_factory=list)
    speech_events: list[tuple[float, bool]] = field(default_factory=list)


def voiced(pcm: bytes, threshold: float = 0.01) -> bool:
    """Cheap energy check on PCM16LE (RMS over full scale)."""
    import array
    import math

    a = array.array("h")
    a.frombytes(pcm[: len(pcm) // 2 * 2][:4800])  # first 100 ms is plenty
    if not a:
        return False
    return math.sqrt(sum(x * x for x in a[::4]) / len(a[::4])) / 32768 > threshold


def diff_box(
    prev: Image.Image | None, cur: Image.Image, threshold: int = 24
) -> tuple[float, tuple[int, int, int, int] | None]:
    """(changed fraction 0..1, bounding box in `cur` pixels) between frames."""
    if prev is None or prev.size != cur.size:
        return 1.0, (0, 0, cur.width, cur.height)
    w = 160
    h = max(1, round(cur.height * w / cur.width))
    a = prev.convert("L").resize((w, h))
    b = cur.convert("L").resize((w, h))
    d = ImageChops.difference(a, b).point(lambda v: 255 if v > threshold else 0)
    box = d.getbbox()
    if box is None:
        return 0.0, None
    sx, sy = cur.width / w, cur.height / h
    full = (int(box[0] * sx), int(box[1] * sy), int(box[2] * sx) + 1, int(box[3] * sy) + 1)
    frac = (box[2] - box[0]) * (box[3] - box[1]) / (w * h)
    return frac, full


QUEUED_AFTER_DENY = "skipped: an earlier action was denied, so this one did not run"

# Outcome words that mean the line did not run. They also appear inside text
# the user asked to type, so only the outcome is inspected, never the command.
_ACT_FAIL = ("denied", "error", "skipped", "busy", "refused")


def _escaped(text: str, i: int) -> bool:
    """Whether the quote at text[i] is escaped: an odd run of backslashes
    before it. quote() writes a name ending in a backslash as two backslashes
    and then the closing quote, which is not escaped."""
    n = 0
    while i - n - 1 >= 0 and text[i - n - 1] == "\\":
        n += 1
    return n % 2 == 1


def _trailing_group(text: str) -> str | None:
    """The text inside the last balanced parenthesis group at the end of
    `text`, or None. Parentheses inside double-quoted text (element names,
    typed text; inner quotes are backslash-escaped) do not count."""
    if not text.endswith(")"):
        return None
    depth, quoted = 0, False
    for i in range(len(text) - 1, -1, -1):
        c = text[i]
        if c == '"' and not _escaped(text, i):
            quoted = not quoted
        elif quoted:
            continue
        elif c == ")":
            depth += 1
        elif c == "(":
            depth -= 1
            if depth == 0:
                return text[i + 1 : -1]
    return None


def act_denied(status: str) -> bool:
    """True when one `act` or `draw` result says the safety gate or the user
    denied that line: a bare `denied: ...` or the brain's trailing
    `(denied: ...)` group."""
    text = (status or "").strip()
    if text.startswith("denied"):
        return True
    return (_trailing_group(text) or "").startswith("denied")


def act_failed(status: str) -> bool:
    """True when one `act` result says that line did not run.

    A result is either a bare outcome (`busy: ...`, `denied: ...`) or a command
    plus the outcome the brain appends (`type "busy" (ok)`,
    `click 1 2 (denied: risk 1.00 (not confirmed))`).
    """
    text = (status or "").strip()
    if not text or text == "no result":
        return True
    # Only the brain's own trailing group counts: a reason can quote an
    # element name such as button "Send (ok)", which must never read as ok.
    outcome = _trailing_group(text)
    if outcome is None or not outcome.startswith((*_ACT_FAIL, "ok", "pointer ")):
        # No outcome group the brain wrote (bare "busy: ...", or a status
        # that cannot be read): fail closed, so it never lets a batch go on.
        return not text.endswith("(ok)")
    if outcome.startswith("ok"):
        return False
    if outcome.startswith("pointer "):
        kind = outcome.split()[1].rstrip(",") if len(outcome.split()) > 1 else ""
        return kind not in {"done", "pressed"}
    return outcome.startswith(_ACT_FAIL)


class LiveAgent:
    def __init__(
        self,
        session,
        backend: LiveBackend,
        resolver: Resolver,
        decider,
        *,
        crop_below: float = 0.3,
        keepalive_s: float = 60.0,
        idle_gap_s: float = 3.0,
        busy_hold_s: float = 4.0,
        speak: bool = False,
    ):
        self.s = session
        self.backend = backend
        self.resolver = resolver
        self.decider = decider
        self.crop_below = crop_below
        self.keepalive_s = keepalive_s
        # Frame pacing (LiveKit-style): the backend's max fps while the user
        # speaks or the agent acts, one frame per `idle_gap_s` otherwise.
        self.idle_gap_s = idle_gap_s
        self.busy_hold_s = busy_hold_s
        # Spoken replies are opt-in: the model's voice goes to the client only
        # when it asked for it (live.start speak: true); transcripts always do.
        self.speak = speak
        self.last_voice_t = -1e9
        self.last_tool_t = -1e9
        self.trace: list[dict[str, Any]] = []
        self.metrics = LiveMetrics()
        self.refs: dict[str, Found] = {}
        self.tasks: set[asyncio.Task] = set()
        self._tool_tasks: dict[str, asyncio.Task] = {}
        self._cancelled_calls: set[str] = set()
        # Answers to finished calls by id (the newest 64): a call the
        # server delivers again, after a reconnect, gets its answer again
        # and never runs a second time.
        self._answered: dict[str, dict] = {}
        self.repeated_calls = 0
        self.loops: list[asyncio.Task] = []
        self.audio_q: asyncio.Queue[bytes | None] = asyncio.Queue(maxsize=500)
        self.act_lock = asyncio.Lock()
        # Bumped when an act or draw line is denied. A call queued behind the
        # denied one (waiting on act_lock) sees it change and does not run.
        self.denials = 0
        self.last_act_t: float | None = None
        self.agent_text = ""
        self.user_text = ""
        self._mute_audio_until = 0.0
        self.last_guide: Found | None = None
        self.closed = False

    # ---------------------------------------------------------------- lifecycle
    async def start(self) -> None:
        await self.backend.connect(LIVE_PROMPT, TOOLS)
        self.metrics.started_t = self.s.clock.now()
        self.loops = [
            asyncio.create_task(self._events()),
            asyncio.create_task(self._frames()),
            asyncio.create_task(self._audio()),
        ]

    async def close(self) -> None:
        self.closed = True
        self.cancel_tools()
        # A provider disconnect initiates shutdown from the event loop task itself.
        others = [t for t in self.loops if t is not asyncio.current_task()]
        for t in others:
            t.cancel()
        await asyncio.gather(*others, return_exceptions=True)
        await self.backend.close()

    def cancel_tools(self) -> list[asyncio.Task]:
        """Cancel the running tool calls and return them, so a caller can wait
        until they have let go of the session. The calling task is left
        alone: `task stop` is itself a tool and has to finish Session.stop
        and send its reply."""
        caller = asyncio.current_task()
        cancelled = [t for t in list(self.tasks) if t is not caller and not t.done()]
        for t in cancelled:
            t.cancel()
        return cancelled

    def feed_audio(self, pcm: bytes) -> None:
        """Client mic PCM16 24 kHz. Never blocks the receive loop."""
        try:
            self.audio_q.put_nowait(pcm)
        except asyncio.QueueFull:
            pass

    # ------------------------------------------------------------------- pumps
    async def _audio(self) -> None:
        while True:
            pcm = await self.audio_q.get()
            if pcm is None:
                return
            self.metrics.audio_s += len(pcm) / 2 / 24000
            if voiced(pcm):
                self.last_voice_t = self.s.clock.now()
            await self.backend.send_audio(pcm, 24000)

    def frame_gap(self) -> float:
        """Seconds between frames right now (see __init__)."""
        now = self.s.clock.now()
        busy = now - self.last_voice_t < 1.0 or now - self.last_tool_t < self.busy_hold_s or bool(self.tasks)
        fast = 1.0 / max(0.05, self.backend.max_fps)
        return fast if busy else max(fast, self.idle_gap_s)

    async def _frames(self) -> None:
        """Change-gated frames at <= the backend's fps (paced by activity);
        crops of small changes for backends that bill each image separately."""
        ring = self.s.ring
        last_seq, last_sent, prev = 0, -1e9, None
        while True:
            f = await ring.wait_for(lambda f, after=last_seq: f.seq > after, timeout=5)
            if f is None:
                f = ring.newest()
                idle = getattr(self.backend, "idle_s", 0.0)
                # While the client holds frames the newest one may be stale:
                # never resend it as if it were the screen now.
                held = getattr(self.s, "frames_held", None) is not None
                if f is not None and prev is not None and idle > self.keepalive_s and not held:
                    await self.backend.send_frame(f)  # keeps the 120 s idle timer away
                continue
            # Wait out the gap, but wake early when the user starts talking.
            while (wait := self.frame_gap() - (time.monotonic() - last_sent)) > 0:
                await asyncio.sleep(min(wait, 0.1))
            f = ring.newest()
            last_seq = f.seq
            try:
                with Image.open(BytesIO(f.jpeg)) as im:
                    img = im.convert("RGB")
            except Exception:
                continue
            frac, box = diff_box(prev, img)
            if box is None:
                self.metrics.frames_skipped += 1
                continue
            send, note = f, ""
            if self.backend.prefers_crops and prev is not None and frac < self.crop_below:
                send, note = self._crop(f, img, box)
                self.metrics.crops_sent += 1
            if await self.backend.send_frame(send, note):
                self.metrics.frames_sent += 1
                last_sent = time.monotonic()
                prev = img

    def _crop(self, f: Frame, img: Image.Image, box) -> tuple[Frame, str]:
        x0, y0, x1, y1 = box
        pad = 24
        x0, y0 = max(0, x0 - pad), max(0, y0 - pad)
        x1, y1 = min(img.width, x1 + pad), min(img.height, y1 + pad)
        buf = BytesIO()
        img.crop((x0, y0, x1, y1)).save(buf, "JPEG", quality=75)
        note = f"Screen update: only the region x={x0} y={y0} w={x1 - x0} h={y1 - y0} of the {img.width}x{img.height} screen changed; this image is that region."
        return Frame(
            buf.getvalue(), x1 - x0, y1 - y0, f.t, seq=f.seq, meta=dict(f.meta, crop=[x0, y0, x1 - x0, y1 - y0])
        ), note

    async def _events(self) -> None:
        async for ev in self.backend.events():
            try:
                await self._on_event(ev)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self.metrics.errors.append(f"{type(exc).__name__}: {exc}"[:200])
            if ev.kind == "closed":
                if self.s.live is self:
                    await self.s.live_stop(disconnected=True)
                return

    async def _on_event(self, ev: LiveEvent) -> None:
        s = self.s
        if ev.kind == "tool_call":
            if ev.call_id and (ev.call_id in self._tool_tasks or ev.call_id in self._answered):
                # The same call again (a reconnect that resends it): never a
                # second click. A running call answers when it finishes.
                self.repeated_calls += 1
                self.trace.append({"t": round(s.clock.now(), 3), "repeated_call": ev.name})
                if ev.call_id in self._answered:
                    await self._reply(ev, self._answered[ev.call_id])
                return
            t = asyncio.create_task(self._tool(ev))
            self.tasks.add(t)
            if ev.call_id:
                self._tool_tasks[ev.call_id] = t

            def _done(task: asyncio.Task, cid: str = ev.call_id) -> None:
                self.tasks.discard(task)
                if cid:
                    self._cancelled_calls.discard(cid)
                    # Cancelled before it answered: still never run again.
                    self._answered.setdefault(cid, {"ok": False, "error": "cancelled"})
                    if self._tool_tasks.get(cid) is task:
                        self._tool_tasks.pop(cid, None)

            t.add_done_callback(_done)
        elif ev.kind == "tool_cancel":
            for cid in ev.args.get("ids") or ():
                cid_str = str(cid)
                task = self._tool_tasks.get(cid_str)
                if task is not None and not task.done():
                    self._cancelled_calls.add(cid_str)
                    task.cancel()
        elif ev.kind == "transcript_in":
            self.user_text = (self.user_text + ev.text) if not ev.final else ev.text
            self.trace.append({"t": round(s.clock.now(), 3), "user": self.user_text[-200:]})
            await s.emit("live.transcript", role="user", text=self.user_text[-400:], final=ev.final)
            low = re.sub(r"[^a-z\s]", "", self.user_text.lower()).strip()
            if any(p in low for p in ("stop talking", "be quiet", "shut up", "stop speaking")):
                self._mute_audio_until = s.clock.now() + 2.5
                await s.emit("live.activity", who="agent", active=False, interrupted=True)
            elif ev.final:
                self._mute_audio_until = 0.0
                if hasattr(s, "router"):
                    s.router.route(self.user_text, history_len=len(getattr(s, "_history", [])))
                if hasattr(s, "fusion"):
                    s.last_fused = s.fusion.fuse(
                        self.user_text,
                        state=getattr(s, "state", None),
                        recall=getattr(s, "recall", None),
                        memory=s.memory_graph() if hasattr(s, "memory_graph") else None,
                        skills=s.skill_cache() if hasattr(s, "skill_cache") else None,
                    )
        elif ev.kind == "transcript_out":
            self.agent_text += ev.text
            await s.emit("live.transcript", role="agent", text=self.agent_text[-400:], final=False)
        elif ev.kind == "audio_out":
            if self.speak and s.clock.now() >= self._mute_audio_until:
                await s.emit_media(3, ev.audio)
        elif ev.kind == "activity":
            self.metrics.speech_events.append((s.clock.now(), ev.active))
            self.trace.append({"t": round(s.clock.now(), 3), "vad": "start" if ev.active else "end"})
            if ev.active:
                self.user_text = ""
            await s.emit("live.activity", who="user", active=ev.active)
        elif ev.kind == "interrupted":
            # Discard the partial reply before either turn_complete or the next reply arrives.
            self.agent_text = ""
            self.metrics.interrupts += 1
            await s.emit("live.activity", who="agent", active=False, interrupted=True)
        elif ev.kind == "turn_complete":
            if self.agent_text.strip():
                self.trace.append({"t": round(s.clock.now(), 3), "agent": self.agent_text[-200:]})
                await s.emit("live.transcript", role="agent", text=self.agent_text[-400:], final=True)
            self.agent_text = ""
        elif ev.kind == "usage" and ev.usage:
            self.metrics.usage.add(ev.usage)
        elif ev.kind == "error":
            self.metrics.errors.append(ev.text[:200])

    # ------------------------------------------------------------------- tools
    async def _tool(self, ev: LiveEvent) -> None:
        t0 = self.s.clock.now()
        self.last_tool_t = t0
        handler = {
            "act": self.tool_act,
            "find": self.tool_find,
            "check": self.tool_check,
            "say": self.tool_say,
            "browser": self.tool_browser,
            "files": self.tool_files,
            "workspace": self.tool_workspace,
            "watch": self.tool_watch,
            "profile": self.tool_profile,
            "mcp": self.tool_mcp,
            "headless": self.tool_headless,
            "sandbox": self.tool_sandbox,
            "automate": self.tool_automate,
            "undo": self.tool_undo,
            "superbrain": self.tool_superbrain,
            "task": self.tool_task,
            "draw": self.tool_draw,
        }.get(ev.name)
        try:
            result = await handler(**ev.args) if handler else {"ok": False, "error": f"unknown tool {ev.name}"}
        except asyncio.CancelledError:
            if ev.call_id in self._cancelled_calls:
                self._cancelled_calls.discard(ev.call_id)
                raise
            result = {"ok": False, "error": "stopped by the user"}
            await self._reply(ev, result)
            raise
        except TypeError as exc:
            result = {"ok": False, "error": f"bad arguments: {exc}"[:200]}
        except Exception as exc:
            result = {"ok": False, "error": f"{type(exc).__name__}: {exc}"[:200]}
        done = self.s.clock.now()
        self.last_tool_t = done
        self.metrics.tool_calls.append(
            {"t": t0, "done_t": done, "name": ev.name, "args": ev.args, "ok": bool(result.get("ok", True))}
        )
        self.trace.append(
            {"t": round(t0, 3), "ms": round((done - t0) * 1000), "tool": ev.name, "args": ev.args, "result": result}
        )
        await self._reply(ev, result)

    async def _reply(self, ev: LiveEvent, result: dict) -> None:
        if ev.call_id:
            self._answered[ev.call_id] = result
            while len(self._answered) > 64:
                self._answered.pop(next(iter(self._answered)))
        try:
            await self.backend.send_tool_result(ev.call_id, ev.name, result)
        except Exception as exc:
            self.metrics.errors.append(f"tool reply: {exc}"[:200])

    def _ref(self, found: Found) -> str:
        key = f"t{len(self.refs) + 1}"
        self.refs[key] = found
        return key

    async def tool_find(self, target: str = "") -> dict:
        f = await self.resolver.find(target, wait_s=0.6)
        if f is None:
            return {"ok": True, "found": False, "target": target}
        self.last_guide = f
        await self.s.emit(
            "ink.draw",
            shape="circle",
            params={"x": f.x - 14, "y": f.y - 14, "w": 28, "h": 28},
            color="#4285ff",
            ttl_ms=900,
        )
        return {"ok": True, "found": True, "ref": self._ref(f), "label": f.label, "via": f.via}

    async def _resolve_line(self, line: str) -> tuple[str | None, str | None]:
        """Replace @"target" / @tN with coordinates. Returns (line, error)."""
        m_verb = _VERB.match(line)
        verb = VERB_ALIASES.get(m_verb.group(1).lower(), m_verb.group(1).lower()) if m_verb else ""
        resolved = line
        if "@last" in resolved and self.last_guide is not None:
            resolved = resolved.replace("@last", f"{self.last_guide.x} {self.last_guide.y}")
        if verb in REF_VERBS and REF.search(resolved):
            parts: list[str] = []
            pos = 0
            target_at = len(line) - len(line[m_verb.end() :].lstrip())
            for m in REF.finditer(resolved):
                if verb == "point" and m.start() != target_at:
                    continue
                parts.append(resolved[pos : m.start()])
                desc = m.group(1) or m.group(2)
                if desc:
                    f = await self.resolver.find(desc)
                    if f is None:
                        return None, f"could not find {desc!r} on screen"
                    self._ref(f)
                else:
                    f = self.refs.get(m.group(3))
                    if f is None:
                        return None, f"unknown ref {m.group(3)}"
                parts.append(f"{f.x} {f.y}")
                pos = m.end()
            parts.append(resolved[pos:])
            resolved = "".join(parts)
        frame = self.s.ring.newest()
        p = parse_line(resolved, width=frame.width if frame else None, height=frame.height if frame else None)
        if isinstance(p, Rejected):
            return None, f"bad line {line!r}: {p.reason}"
        if p is None:
            return None, f"not a command: {line!r}"
        if p.verb in POINTER:
            pts = (
                [(p.args["x1"], p.args["y1"]), (p.args["x2"], p.args["y2"])]
                if p.verb == "drag"
                else [(p.args["x"], p.args["y"])]
            )
            for x, y in pts:
                near = any(
                    abs(f.x - x) <= RAW_TOLERANCE_PX and abs(f.y - y) <= RAW_TOLERANCE_PX for f in self.refs.values()
                )
                if not near:
                    return None, f'{line!r}: use @"description" or a find ref, not raw coordinates'
        return resolved, None

    def _maybe_record_macro(self, line: str) -> None:
        rec = getattr(self.s, "recording_macro", None)
        if rec is None or not line.strip():
            return
        low = line.lower()
        if any(tok in low for tok in ("password", "passcode", "otp", "cvv", "ssn", "secret")):
            return
        _name, buf = rec
        if len(buf) < 20:
            buf.append(line.strip())

    async def tool_act(self, lines: list[str] | str = ()) -> dict:
        if isinstance(lines, str):
            lines = [l for l in lines.splitlines() if l.strip()]
        if not lines:
            return {"ok": False, "error": "no lines"}
        # Refuse an oversized batch before taking the turn or sending a line.
        # Running only its first lines and reporting success would make the
        # model retry the whole batch and repeat the part that already ran.
        if len(lines) > ACT_LINE_LIMIT:
            return {"ok": False, "done": [], "error": f"act accepts at most {ACT_LINE_LIMIT} lines. No lines ran."}
        batch = tuple(lines)  # the checked batch, unchanged across awaits
        done: list[str] = []
        denials = self.denials
        async with self.act_lock:
            if self.denials != denials:
                return {"ok": False, "done": done, "error": QUEUED_AFTER_DENY}
            # One turn for the whole batch: a typed request, an instant
            # command or a delegated task cannot start between two lines
            # (while the next target is looked up) and act in the middle.
            with self.s.live_turn() as held:
                if not held:
                    return {
                        "ok": False,
                        "done": done,
                        "error": "busy: another action is running (task stop to cancel it)",
                    }
                from ..critic import capture_snapshot

                critic = getattr(self.s, "critic", None)
                router = getattr(self.s, "router", None)
                si = self.s.self_improve() if hasattr(self.s, "self_improve") else None
                last_critique = None
                for line in batch:
                    before = capture_snapshot(self.s) if critic is not None else None
                    resolved, err = await self._resolve_line(line.strip())
                    if err:
                        if router is not None:
                            router.record_outcome(False)
                        if si is not None:
                            with suppress(Exception):
                                si.record_trace(
                                    kind="tool_error",
                                    app=(before.app if before else ""),
                                    request=line.strip(),
                                    outcome=err,
                                )
                        return {"ok": False, "done": done, "error": err}
                    out = await self.s.live_act([resolved])
                    status = out[-1] if out else "no result"
                    done.append(status)
                    self.last_act_t = self.s.clock.now()
                    if critic is not None and before is not None:
                        after = capture_snapshot(self.s)
                        strat = "ax_element" if "@" in line else "coordinate_click"
                        critique = critic.evaluate(before, after, action_line=line.strip(), result_status=status, strategy_used=strat)
                        last_critique = critique.to_dict()
                        if critique.suspicious_noop and si is not None:
                            with suppress(Exception):
                                si.record_trace(
                                    kind="critic_noop",
                                    app=after.app or before.app,
                                    request=line.strip(),
                                    outcome=critique.reason,
                                    detail=critique.hint,
                                )
                    if act_failed(status):
                        if act_denied(status):
                            self.denials += 1
                        if router is not None:
                            router.record_outcome(False)
                        res: dict[str, Any] = {"ok": False, "done": done, "error": status}
                        if last_critique is not None:
                            res["critique"] = last_critique
                        return res
                    if router is not None:
                        router.record_outcome(True)
                    self._maybe_record_macro(line.strip())
        res = {"ok": True, "done": done}
        if last_critique is not None and last_critique.get("suspicious_noop"):
            res["critique"] = last_critique
        return res

    async def tool_draw(self, lines: list[str] | str = ()) -> dict:
        """Draw lines only (draw.py), through the same path as act: the brain's
        draw limits, the client's checks. @"target" becomes its centre."""
        if isinstance(lines, str):
            lines = [l for l in lines.splitlines() if l.strip()]
        if not lines:
            return {"ok": False, "error": "no lines"}
        frame = self.s.ring.newest()
        ready: list[str] = []
        for line in lines[:12]:
            line = line.strip()
            while m := REF.search(line):
                desc = m.group(1) or m.group(2)
                f = await self.resolver.find(desc) if desc else self.refs.get(m.group(3))
                if f is None:
                    return {"ok": False, "error": f"could not find {desc or m.group(3)!r} on screen"}
                if desc:
                    self._ref(f)
                self.last_guide = f
                line = line[: m.start()] + f"{f.x} {f.y}" + line[m.end() :]
            p = parse_line(line, width=frame.width if frame else None, height=frame.height if frame else None)
            if not isinstance(p, Command) or p.verb not in draw.ALL_DRAW_VERBS:
                reason = p.reason if isinstance(p, Rejected) else "not a draw line"
                return {"ok": False, "error": f"{line!r}: {reason}"}
            ready.append(p.raw)
        denials = self.denials
        async with self.act_lock:
            if self.denials != denials:
                return {"ok": False, "done": [], "error": QUEUED_AFTER_DENY}
            out = await self.s.live_act(ready)
            if any(act_denied(o) for o in out):
                self.denials += 1
        failed = any(o.startswith("busy") or "denied" in o or "error" in o or "not drawn" in o for o in out)
        return {"ok": not failed, "done": out}

    async def tool_check(self, question: str = "") -> dict:
        if self.last_act_t is not None:
            # look at a frame taken after the last action
            await self.s.ring.wait_for(lambda f: f.t > self.last_act_t + 0.15, timeout=1.2)
        frame = self.s.ring.newest()
        if frame is None:
            return {"ok": False, "error": "no screen frame"}
        q = Question(name="check", kind="predicate", instructions=question or "Is the task done?")
        async with asyncio.timeout(8):
            answers = await self.decider.decide([q], images=[frame])
        self.metrics.decisions += 1
        p = answers[0].probability if answers else None
        if p is None:
            return {"ok": False, "error": "no answer"}
        return {"ok": True, "answer": "yes" if p >= 0.5 else "no", "probability": round(p, 2)}

    async def tool_say(self, text: str = "") -> dict:
        await self.s.emit("say", text=text[:300])
        return {"ok": True}

    async def tool_browser(self, op: str = "tabs", target: str = "", text: str = "") -> dict:
        from ..commands import quote

        op_clean = (op or "").strip().lower()
        t = (target or "").strip()
        if op_clean in {"tabs", "read", "back", "forward", "reload"}:
            lines = [f"browser {op_clean}"]
        elif op_clean == "close":
            lines = [f"browser close {quote(t)}" if t else "browser close"]
        elif op_clean in {"tab", "scroll", "click", "open", "new_tab", "media"}:
            if not t:
                return {"ok": False, "error": f"browser {op_clean} needs target"}
            lines = [f"browser {op_clean} {quote(t)}"]
        elif op_clean == "fill":
            if not t:
                return {"ok": False, "error": "browser fill needs target and text"}
            lines = [f"browser fill {quote(t)} {quote(text or '')}"]
        else:
            return {"ok": False, "error": f"unknown browser op {op_clean!r}"}
        out = await self.s.live_act(lines)
        status = out[-1] if out else "no result"
        if not act_failed(status):
            for ln in lines:
                self._maybe_record_macro(ln)
        return {"ok": not act_failed(status), "result": status}

    async def tool_files(self, op: str = "list", path: str = "", dest: str = "", kind: str = "") -> dict:
        from ..files import FileOpError, list_folder, make_folder, move_items, stage_latest_file

        s = self.s
        op_clean = (op or "").strip().lower()
        if s.mode == "guide" and op_clean != "list":
            return {"ok": False, "error": "Guide mode never changes files"}
        dry = s.mode == "dry-run"
        try:
            if op_clean == "list":
                out = list_folder(path)
                return {"ok": True, **out}
            with s.live_turn() as held:
                if not held:
                    return {"ok": False, "error": "busy: another action is running (task stop to cancel it)"}
                if op_clean == "mkdir":
                    from pathlib import Path as _Path

                    from ..files import resolve_user_path as _resolve_up

                    target_dir = _resolve_up(path, allow_root_exact=True)
                    existed = target_dir.exists()
                    out = make_folder(path, dry_run=dry)
                    if not dry and not existed and target_dir.exists():
                        if (u := getattr(s, "undo", None)) is not None:
                            u.record_mkdir(target_dir)
                    self._maybe_record_macro(f'files mkdir "{path}"')
                    return {"ok": True, **out}
                if op_clean == "move":
                    from pathlib import Path as _Path

                    from ..files import resolve_user_path as _resolve_up

                    src_resolved = _resolve_up(path, allow_root_exact=bool(kind))
                    out = move_items(path, dest, kind=kind, dry_run=dry)
                    if not dry and not kind and out.get("moved_count") == 1 and out.get("dest"):
                        if (u := getattr(s, "undo", None)) is not None:
                            u.record_move(src_resolved, _Path(out["dest"]))
                    kind_sfx = f' "{kind}"' if kind else ""
                    self._maybe_record_macro(f'files move "{path}" "{dest}"{kind_sfx}')
                    return {"ok": True, **out}
                if op_clean == "stage":
                    out = stage_latest_file(path, kind=kind, dry_run=dry)
                    return {"ok": True, **out}
            return {"ok": False, "error": "unknown files op (expected list, mkdir, move, stage)"}
        except FileOpError as exc:
            return {"ok": False, "error": str(exc)}

    async def tool_workspace(
        self,
        op: str = "summary",
        text: str = "",
        title: str = "",
        query: str = "",
        hours: int = 24,
    ) -> dict:
        from ..workspace_tools import (
            calendar_upcoming,
            clipboard_read,
            clipboard_set,
            note_create,
            workspace_summary,
        )

        s = self.s
        op_clean = (op or "").strip().lower()
        dry = s.mode == "dry-run"
        if op_clean == "clipboard_read":
            res = clipboard_read()
            return {"ok": res.ok, "summary": res.summary, **res.data}
        if op_clean == "clipboard_set":
            if s.mode == "guide":
                return {"ok": False, "error": "Guide mode never edits the clipboard"}
            prev = clipboard_read(max_chars=4000)
            res = clipboard_set(text, dry_run=dry)
            if res.ok and not dry and prev.ok:
                if (u := getattr(s, "undo", None)) is not None:
                    u.record_clipboard(str(prev.data.get("text", "")))
            return {"ok": res.ok, "summary": res.summary, **res.data}
        if op_clean == "calendar":
            res = calendar_upcoming(hours=hours)
            return {"ok": res.ok, "summary": res.summary, **res.data}
        if op_clean == "note":
            if s.mode == "guide":
                return {"ok": False, "error": "Guide mode never creates notes"}
            res = note_create(title=title, body=text, dry_run=dry)
            return {"ok": res.ok, "summary": res.summary, **res.data}
        if op_clean == "recall":
            items = s.recall.format_lines(limit=8, query=query)
            return {"ok": True, "entries": items, "count": len(items)}
        if op_clean == "summary":
            app_name = s.state.get("frontmost_app") if isinstance(s.state.get("frontmost_app"), str) else ""
            win_title = s.state.get("window_title") if isinstance(s.state.get("window_title"), str) else ""
            res = workspace_summary(
                app_name=app_name,
                window_title=win_title,
                recent_recall=s.recall.format_lines(limit=5),
            )
            return {"ok": res.ok, "summary": res.summary, **res.data}
        return {"ok": False, "error": f"unknown workspace op {op_clean!r}"}

    async def tool_watch(
        self,
        op: str = "status",
        condition: str = "",
        target: str = "",
        action: str = "",
        interval_s: int = 300,
        rule_id: str = "",
        enabled: bool = True,
    ) -> dict:
        from ..tasks.triggers import TriggerError

        s = self.s
        op_clean = (op or "").strip().lower()
        monitor = s.ensure_watch()
        store = s.trigger_store()
        if op_clean == "start_screen":
            try:
                job = monitor.add(condition)
                return {"ok": True, "watch_id": job.id, "condition": job.condition}
            except ValueError as exc:
                return {"ok": False, "error": str(exc)}
        if op_clean == "clear":
            cleared = monitor.clear()
            return {"ok": True, "cleared": cleared}
        if op_clean == "status":
            return {
                "ok": True,
                "watches": monitor.list_jobs(),
                "triggers": [r.to_dict() for r in store.load()],
            }
        if s.mode == "guide":
            return {"ok": False, "error": "Guide mode never modifies persistent triggers"}
        if op_clean == "add_folder":
            try:
                r = store.add_folder(target, action)
                return {"ok": True, "trigger": r.to_dict()}
            except TriggerError as exc:
                return {"ok": False, "error": str(exc)}
        if op_clean == "add_interval":
            try:
                r = store.add_interval(float(interval_s), action)
                return {"ok": True, "trigger": r.to_dict()}
            except TriggerError as exc:
                return {"ok": False, "error": str(exc)}
        if op_clean == "toggle_trigger":
            r = store.toggle(rule_id, bool(enabled))
            if r is None:
                return {"ok": False, "error": f"unknown trigger id {rule_id!r}"}
            return {"ok": True, "trigger": r.to_dict()}
        if op_clean == "remove_trigger":
            ok = store.remove(rule_id)
            return {"ok": ok, **({"error": f"unknown trigger id {rule_id!r}"} if not ok else {})}
        return {"ok": False, "error": f"unknown watch op {op_clean!r}"}

    async def tool_profile(
        self,
        op: str = "get",
        key: str = "",
        value: str = "",
        fields: list[str] | None = None,
    ) -> dict:
        from ..profile import ProfileError, ProfileStore, default_profile_path

        s = self.s
        store = ProfileStore(default_profile_path(getattr(s.cfg, "data_dir", "") or None))
        op_clean = (op or "").strip().lower()
        try:
            if op_clean == "get":
                return {"ok": True, "profile": store.load()}
            if op_clean == "set":
                if s.mode == "guide":
                    return {"ok": False, "error": "Guide mode never edits profile"}
                if s.mode == "dry-run":
                    return {"ok": True, "dry_run": True, "would_set": key}
                updated = store.set_field(key, value)
                return {"ok": True, "keys": sorted(updated)}
            if op_clean == "delete":
                if s.mode == "guide":
                    return {"ok": False, "error": "Guide mode never edits profile"}
                removed = store.delete_field(key)
                return {"ok": removed, **({"error": f"unknown profile key {key!r}"} if not removed else {})}
            if op_clean == "fill_form":
                if s.mode == "guide":
                    return {"ok": False, "error": "Guide mode never fills forms"}
                pairs = store.build_fill_pairs(fields)
                if not pairs:
                    return {"ok": False, "error": "no matching saved profile fields to fill"}
                out = await s.live_act([f"browser fill_batch {json.dumps(pairs)}"])
                status = out[-1] if out else "no result"
                return {"ok": not act_failed(status), "filled_count": len(pairs), "result": status}
            return {"ok": False, "error": f"unknown profile op {op_clean!r}"}
        except ProfileError as exc:
            return {"ok": False, "error": str(exc)}

    async def tool_mcp(
        self,
        op: str = "servers",
        server: str = "",
        tool: str = "",
        args: dict[str, Any] | None = None,
    ) -> dict:
        from ..mcp_client import (
            MCPError,
            call_server_tool,
            default_mcp_path,
            list_server_tools,
            load_mcp_servers,
            tool_needs_confirmation,
        )

        s = self.s
        mcp_path = default_mcp_path(getattr(s.cfg, "data_dir", "") or None)
        op_clean = (op or "").strip().lower()
        try:
            servers = load_mcp_servers(mcp_path)
            if op_clean == "servers":
                return {
                    "ok": True,
                    "servers": [
                        {"name": k, "readonly": v.readonly}
                        for k, v in sorted(servers.items())
                    ],
                }
            if op_clean == "tools":
                tools = await list_server_tools(server, mcp_path=mcp_path)
                return {"ok": True, "server": server, "tools": tools}
            if op_clean == "call":
                if s.mode == "guide":
                    return {"ok": False, "error": "Guide mode never invokes external MCP actions"}
                cfg_srv = servers.get(server)
                if cfg_srv is None:
                    return {"ok": False, "error": f"unknown MCP server {server!r}"}
                if s.mode == "dry-run":
                    return {"ok": True, "dry_run": True, "server": server, "tool": tool}
                if tool_needs_confirmation(cfg_srv, tool):
                    ok = await s.confirm_action(f"Run MCP tool {server}.{tool}")
                    if not ok:
                        return {"ok": False, "error": "denied by user"}
                res = await call_server_tool(server, tool, args or {}, mcp_path=mcp_path)
                return {"ok": True, "result": res}
            return {"ok": False, "error": f"unknown mcp op {op_clean!r}"}
        except MCPError as exc:
            return {"ok": False, "error": str(exc)}

    async def tool_headless(self, op: str = "read", url: str = "", target: str = "", text: str = "") -> dict:
        from ..headless_browser import HeadlessBrowserError

        s = self.s
        op_clean = (op or "").strip().lower()
        browser = s.ensure_headless()
        if s.mode == "guide" and op_clean in {"click", "fill", "eval"}:
            return {"ok": False, "error": "Guide mode never mutates headless pages"}
        if s.mode == "dry-run" and op_clean in {"open", "click", "fill", "eval"}:
            return {"ok": True, "dry_run": True, "op": op_clean, "url": url, "target": target}
        try:
            if op_clean == "open":
                return {"ok": True, **(await browser.open_url(url))}
            if op_clean == "read":
                return {"ok": True, **(await browser.read_page())}
            if op_clean == "click":
                return await browser.click(target)
            if op_clean == "fill":
                return await browser.fill(target, text)
            if op_clean == "eval":
                if not target.strip():
                    return {"ok": False, "error": "eval needs target expression"}
                ok = await s.confirm_action("Evaluate JavaScript in headless browser")
                if not ok:
                    return {"ok": False, "error": "denied by user"}
                val = await browser.eval_js(target)
                return {"ok": True, "value": val}
            if op_clean == "close":
                await browser.close()
                return {"ok": True}
            return {"ok": False, "error": f"unknown headless op {op_clean!r}"}
        except HeadlessBrowserError as exc:
            return {"ok": False, "error": str(exc)}

    async def tool_sandbox(
        self,
        op: str = "summarize_folder",
        code: str = "",
        folder: str = "Downloads",
        dest_file: str = "",
        query: str = "",
    ) -> dict:
        from ..sandbox_exec import (
            SandboxError,
            default_sandbox_dir,
            images_to_pdf,
            merge_csv_files,
            run_sandbox_python,
            summarize_user_folder,
        )
        from ..semantic_index import search_local_files

        s = self.s
        op_clean = (op or "").strip().lower()
        dry = s.mode == "dry-run"
        try:
            if op_clean == "summarize_folder":
                return summarize_user_folder(folder or "Downloads")
            if op_clean == "search_files":
                return search_local_files(query, folder=folder)
            if s.mode == "guide":
                return {"ok": False, "error": "Guide mode never runs sandbox scripts or builds files"}
            if op_clean == "run_python":
                wdir = default_sandbox_dir(getattr(s.cfg, "data_dir", "") or None)
                return run_sandbox_python(code, work_dir=wdir, dry_run=dry)
            if op_clean == "merge_csv":
                out_dest = dest_file or f"{folder or 'Downloads'}/merged.csv"
                return merge_csv_files(folder or "Downloads", out_dest, dry_run=dry)
            if op_clean == "images_to_pdf":
                out_dest = dest_file or f"{folder or 'Desktop'}/combined_images.pdf"
                return images_to_pdf(folder or "Desktop", out_dest, dry_run=dry)
            return {"ok": False, "error": f"unknown sandbox op {op_clean!r}"}
        except SandboxError as exc:
            return {"ok": False, "error": str(exc)}

    async def tool_automate(
        self,
        op: str = "plan_list",
        id: str = "",
        goal: str = "",
        steps: list[dict] | None = None,
        status: str = "",
        result: str = "",
        to: str = "",
        subject: str = "",
        body: str = "",
        channel: str = "mail",
        name: str = "",
        lines: list[str] | None = None,
        params: dict[str, Any] | None = None,
        target: str = "",
        action: str = "",
        category: str = "",
        tier: str = "",
    ) -> dict:
        from ..copilot_inbox import CopilotError, read_mail_inbox
        from ..safety.autonomy import AutonomyPolicyError
        from ..tasks.dag import DAGError
        from ..tasks.macros import MacroError
        from ..tasks.triggers import TriggerError

        s = self.s
        op_clean = (op or "").strip().lower()
        dry = s.mode == "dry-run"
        try:
            if op_clean == "plan_list":
                return {"ok": True, "plans": s.dag_store().list_plans()}
            if op_clean == "plan_create":
                if s.mode == "guide":
                    return {"ok": False, "error": "Guide mode never creates persistent plans"}
                pl = s.dag_store().create(goal, steps or [])
                return {"ok": True, "plan": pl.to_dict()}
            if op_clean == "plan_step":
                store = s.dag_store()
                pl = store.load(id)
                node = pl.mark(target, status or "done", result=result)
                store.save(pl)
                return {"ok": True, "node": node.to_dict(), "ready": [n.id for n in pl.ready_nodes()], "plan_status": pl.status}
            if op_clean == "mail_inbox":
                return read_mail_inbox()
            if op_clean == "draft_list":
                return {"ok": True, "drafts": [d.to_dict() for d in s.draft_store().load()]}
            if op_clean == "draft_add":
                if s.mode == "guide":
                    return {"ok": False, "error": "Guide mode never queues drafts"}
                d = s.draft_store().add(to=to, subject=subject, body=body, channel=channel or "mail")
                return {"ok": True, "draft": d.to_dict()}
            if op_clean == "draft_approve":
                if s.mode == "guide":
                    return {"ok": False, "error": "Guide mode never opens drafts"}
                if not dry:
                    ok = await s.confirm_action(f"Open draft to {to or 'recipient'}")
                    if not ok:
                        return {"ok": False, "error": "denied by user"}
                return s.draft_store().open_approved(id, dry_run=dry)
            if op_clean == "macro_list":
                return {"ok": True, "macros": [m.to_dict() for m in s.macro_store().load()]}
            if op_clean == "macro_save":
                if s.mode == "guide":
                    return {"ok": False, "error": "Guide mode never saves macros"}
                m = s.macro_store().upsert(name, lines or [], description=goal)
                return {"ok": True, "macro": m.to_dict()}
            if op_clean == "macro_record_start":
                if s.mode == "guide":
                    return {"ok": False, "error": "Guide mode never records mutating macros"}
                clean_name = " ".join((name or goal or "Recorded Macro").strip().split())
                s.recording_macro = (clean_name[:80], [])
                return {"ok": True, "recording": clean_name[:80]}
            if op_clean == "macro_record_stop":
                rec = getattr(s, "recording_macro", None)
                s.recording_macro = None
                if rec is None:
                    return {"ok": False, "error": "no active macro recording"}
                rec_name, rec_steps = rec
                if not rec_steps:
                    return {"ok": False, "error": "no steps were recorded"}
                m = s.macro_store().upsert(rec_name, rec_steps, description=goal)
                return {"ok": True, "macro": m.to_dict()}
            if op_clean == "macro_run":
                if s.mode == "guide":
                    return {"ok": False, "error": "Guide mode cannot run macros"}
                m = s.macro_store().get(name)
                rendered = m.render({str(k): str(v) for k, v in (params or {}).items()})
                out = await s.live_act(rendered)
                last = out[-1] if out else "no result"
                return {"ok": not act_failed(last), "steps": rendered, "results": out}
            if op_clean == "swarm_status":
                return {"ok": True, "workers": s.swarm.status_list()}
            if op_clean == "swarm_run":
                if s.mode == "guide":
                    return {"ok": False, "error": "Guide mode cannot run background workers"}
                task_text = goal or action

                async def _job() -> str:
                    if target.startswith("http"):
                        page = await s.ensure_headless().open_url(target)
                        return str(page.get("text", "")[:400])
                    res = await s.live_act([task_text])
                    return str(res[-1] if res else "done")

                async def _done_cb(job) -> None:
                    with suppress(Exception):
                        await self.backend.send_text(f"[Swarm worker {job.id} {job.status}] {job.goal}: {job.result}"[:450])

                job = s.swarm.submit(task_text, _job, on_done=_done_cb)
                return {"ok": True, "worker": job.to_dict()}
            if op_clean == "add_clipboard_trigger":
                if s.mode == "guide":
                    return {"ok": False, "error": "Guide mode never adds triggers"}
                r = s.trigger_store().add_clipboard(target, action)
                return {"ok": True, "trigger": r.to_dict()}
            if op_clean == "add_app_trigger":
                if s.mode == "guide":
                    return {"ok": False, "error": "Guide mode never adds triggers"}
                r = s.trigger_store().add_app_trigger(target, action)
                return {"ok": True, "trigger": r.to_dict()}
            if op_clean == "autonomy_get":
                return {"ok": True, "policy": s.autonomy_store().load()}
            if op_clean == "autonomy_set":
                if s.mode == "guide":
                    return {"ok": False, "error": "Guide mode cannot change autonomy policy"}
                pol = s.autonomy_store().set_tier(category, tier)
                return {"ok": True, "policy": pol}
            return {"ok": False, "error": f"unknown automate op {op_clean!r}"}
        except (DAGError, CopilotError, MacroError, TriggerError, AutonomyPolicyError, ValueError) as exc:
            return {"ok": False, "error": str(exc)}

    async def tool_undo(self, op: str = "undo", steps: int = 1) -> dict:
        s = self.s
        op_clean = (op or "").strip().lower()
        if op_clean == "history":
            return {"ok": True, "history": s.undo.history()}
        if op_clean == "undo":
            if s.mode == "guide":
                return {"ok": False, "error": "Guide mode cannot undo actions"}
            return s.undo.undo(steps=steps, dry_run=(s.mode == "dry-run"))
        return {"ok": False, "error": f"unknown undo op {op_clean!r}"}

    async def tool_superbrain(
        self,
        op: str = "status",
        id: str = "",
        goal: str = "",
        query: str = "",
        target: str = "",
        kind: str = "",
        strategy: str = "",
        name: str = "",
        lines: list[str] | None = None,
        code: str = "",
        test_code: str = "",
        params: dict[str, Any] | None = None,
        dry_run: bool | None = None,
    ) -> dict:
        from ..tool_forge import ToolForgeError

        s = self.s
        op_clean = (op or "").strip().lower()
        dry = (s.mode == "dry-run") if dry_run is None else bool(dry_run)
        try:
            if op_clean == "status":
                return {
                    "ok": True,
                    "router": s.router.status(),
                    "memory": s.memory_graph().stats(),
                    "critic": s.critic.summary(limit=5),
                    "skills_count": len(s.skill_cache().load()),
                    "forged_tools_count": len(s.tool_forge().list_tools()),
                    "council_runs_count": len(s.council_engine().list_runs()),
                    "ambient": s.ambient.snapshot(),
                    "self_improve": s.self_improve().report(),
                }
            if op_clean == "route":
                dec = s.router.route(goal or query, history_len=len(getattr(s, "_history", [])))
                return {"ok": True, "decision": dec.to_dict()}
            if op_clean == "memory_query":
                return {"ok": True, **s.memory_graph().query(query or goal)}
            if op_clean == "memory_add":
                if s.mode == "guide":
                    return {"ok": False, "error": "Guide mode never writes persistent memory"}
                summary = goal or query
                ents = [(kind or "topic", target)] if target else None
                ep_id = s.memory_graph().remember_episode(summary, kind=kind or "note", entities=ents)
                if ep_id is None:
                    return {"ok": False, "error": "rejected empty or sensitive memory content"}
                return {"ok": True, "episode_id": ep_id, "stats": s.memory_graph().stats()}
            if op_clean == "critic_status":
                return {"ok": True, **s.critic.summary()}
            if op_clean == "skill_lookup":
                app_name = target or str((s.state or {}).get("frontmost_app") or "")
                hits = s.skill_cache().lookup(goal or query, app=app_name)
                return {"ok": True, "skills": [sk.to_dict() for sk in hits]}
            if op_clean == "skill_record":
                if s.mode == "guide":
                    return {"ok": False, "error": "Guide mode never compiles persistent skills"}
                app_name = target or str((s.state or {}).get("frontmost_app") or "*")
                sk = s.skill_cache().record_success(
                    app=app_name,
                    intent=goal or name,
                    commands=lines or [],
                    strategy=strategy or "act_lines",
                )
                return {"ok": True, "skill": sk.to_dict()}
            if op_clean == "skill_run":
                if s.mode == "guide":
                    return {"ok": False, "error": "Guide mode cannot execute skills"}
                app_name = target or str((s.state or {}).get("frontmost_app") or "")
                hits = s.skill_cache().lookup(goal or query, app=app_name, limit=1)
                if not hits:
                    return {"ok": False, "error": "no matching compiled skill found"}
                t0 = time.monotonic()
                out = await s.live_act(hits[0].commands)
                last = out[-1] if out else "no result"
                ok = not act_failed(last)
                if ok:
                    s.skill_cache().record_success(
                        app=hits[0].app,
                        intent=hits[0].intent,
                        commands=hits[0].commands,
                        strategy=hits[0].strategy,
                        elapsed_ms=(time.monotonic() - t0) * 1000.0,
                    )
                else:
                    s.skill_cache().record_failure(app=hits[0].app, intent=hits[0].intent)
                return {"ok": ok, "skill": hits[0].intent, "results": out}
            if op_clean == "council_run":
                run = await s.council_engine().deliberate(goal or query)
                return {"ok": run.status == "done", "run": run.to_dict()}
            if op_clean == "council_status":
                if id:
                    run = s.council_engine().get(id)
                    if run is None:
                        return {"ok": False, "error": f"unknown council run {id!r}"}
                    return {"ok": True, "run": run.to_dict()}
                return {"ok": True, "runs": s.council_engine().list_runs()}
            if op_clean == "forge_list":
                return {"ok": True, "tools": [t.to_dict() for t in s.tool_forge().list_tools()]}
            if op_clean == "forge_create":
                if s.mode == "guide":
                    return {"ok": False, "error": "Guide mode cannot forge tools"}
                if not dry and hasattr(s, "autonomy_store") and s.autonomy_store().load().get("tool_forge") == "always_ask":
                    ok = await s.confirm_action(f"Forge & test custom tool '{name}'")
                    if not ok:
                        return {"ok": False, "error": "denied by user"}
                return s.tool_forge().create_and_verify(
                    name,
                    description=goal or name,
                    code=code,
                    test_code=test_code,
                    dry_run=dry,
                )
            if op_clean == "forge_run":
                if s.mode == "guide":
                    return {"ok": False, "error": "Guide mode cannot execute forged tools"}
                return s.tool_forge().execute(name, params or {}, dry_run=dry)
            if op_clean == "ambient_status":
                return {"ok": True, **s.ambient.snapshot()}
            if op_clean == "ambient_dismiss":
                return {"ok": s.ambient.dismiss(id), "snapshot": s.ambient.snapshot()}
            if op_clean == "fuse_context":
                fused = s.fusion.fuse(
                    goal or query,
                    state=s.state,
                    recall=s.recall,
                    memory=s.memory_graph(),
                    skills=s.skill_cache(),
                )
                s.last_fused = fused
                return {"ok": True, "fused": fused.to_dict(), "hint": fused.compact_hint()}
            if op_clean == "improve_cycle":
                return s.self_improve().run_cycle(dry_run=dry)
            if op_clean == "improve_report":
                return {"ok": True, **s.self_improve().report()}
            if op_clean == "improve_replay":
                return {"ok": True, "cases": s.self_improve().export_replay_cases()}
            return {"ok": False, "error": f"unknown superbrain op {op_clean!r}"}
        except (ToolForgeError, ValueError) as exc:
            return {"ok": False, "error": str(exc)}

    async def tool_task(self, op: str = "status", text: str = "") -> dict:
        s = self.s
        if op == "takeover":
            if self.last_guide is None:
                return {"ok": False, "error": "no highlighted target yet; find or draw on a target first"}
            if s.mode == "guide":
                return {"ok": False, "error": "switch mode from Guide to Background or Drive, then say 'do it'"}
            f = self.last_guide
            out = await self.s.live_act([f"click {f.x} {f.y}"])
            status = out[-1] if out else "no result"
            return {"ok": not act_failed(status), "target": f.label, "result": status}
        if op == "delegate":
            if not text.strip():
                return {"ok": False, "error": "delegate needs text"}
            try:
                # The live model wrote this text: never a user task for memory.
                t = await s.start(text, user=False)
            except ValueError as exc:
                return {"ok": False, "error": str(exc)}
            watcher = asyncio.create_task(self._watch_delegate(t["task_id"]))
            self.tasks.add(watcher)
            watcher.add_done_callback(self.tasks.discard)
            return {
                "ok": True,
                "task_id": t["task_id"],
                "state": t["state"],
                "note": "the planner is working; you will get a note when it ends",
            }
        if op == "add":
            t = s.tasks.add(text)
            await s.publish_tasks()
            return {"ok": True, "task_id": t.id}
        if op == "stop":
            await s.stop()
            return {"ok": True}
        return {"ok": True, "tasks": [s.describe(t) for t in s.tasks.recent(8)]}

    async def _watch_delegate(self, task_id: int) -> None:
        job = self.s.job
        if job is not None:
            await asyncio.gather(job, return_exceptions=True)
        d = self.s.describe(self.s.tasks.get(task_id))
        note = (d.get("notes") or [""])[-1]
        if d.get("state") == "stopped" and note:
            with suppress(Exception):
                await self.s.emit("say", text=note[:300])
        await self.backend.send_text(f"[Freefall note] Delegated task #{task_id} ended ({d['state']}): {note}"[:500])

    # ----------------------------------------------------------------- report
    def summary(self) -> dict[str, Any]:
        m = self.metrics
        mins = max(1e-6, (self.s.clock.now() - m.started_t) / 60)
        return {
            "provider": self.backend.name,
            "frames_sent": m.frames_sent,
            "frames_per_min": round(m.frames_sent / mins, 1),
            "crops_sent": m.crops_sent,
            "audio_s": round(m.audio_s, 1),
            "tool_calls": len(m.tool_calls),
            "usage": json.loads(json.dumps(m.usage.__dict__)),
            "cost_usd": round(m.usage.cost(self.backend.model), 5),
            "resolver": dict(self.resolver.stats),
            "decisions": m.decisions,
            "interrupts": m.interrupts,
            "errors": m.errors[-5:],
        }
