"""Wake-word matching for local hands-free voice sessions."""

from __future__ import annotations

import re

_DEFAULT_ALIASES = (
    "hey freefall",
    "hey free fall",
    "freefall",
    "free fall",
    "ok freefall",
    "okay freefall",
)

_LEAD_NOISE = re.compile(r"^[\s,.;:!?\"'“”‘’\-]+")


def _variants(wake_word: str) -> tuple[str, ...]:
    norm = " ".join((wake_word or "").strip().lower().split())
    if not norm:
        return ()
    if norm in ("hey freefall", "freefall"):
        return _DEFAULT_ALIASES
    return (norm,)


def extract_command(
    text: str,
    wake_word: str = "hey freefall",
    *,
    follow_up_active: bool = False,
) -> tuple[bool, str]:
    """Return `(triggered, command_text)` for a transcribed utterance.

    When `wake_word` is empty, every non-empty utterance triggers. Otherwise it
    must begin with a wake phrase (or arrive during an active follow-up window).
    """
    cleaned = " ".join((text or "").strip().split())
    if not cleaned:
        return False, ""
    prefixes = _variants(wake_word)
    if not prefixes:
        return True, cleaned
    low = cleaned.lower()
    for prefix in sorted(prefixes, key=len, reverse=True):
        if low == prefix:
            return True, ""
        if low.startswith(prefix):
            rest = cleaned[len(prefix) :]
            if rest and not rest[0].isalnum():
                cmd = _LEAD_NOISE.sub("", rest).strip()
                return True, cmd
    if follow_up_active:
        return True, cleaned
    return False, ""


_BARGE_IN_PREFIX = re.compile(
    r"^(?:actually|wait(?:\s+a\s+second)?|hold\s+on|instead|sorry|scratch\s+that|never\s+mind|no)\b[\s,.:;!\-]*",
    re.I,
)


def extract_barge_in(text: str) -> tuple[bool, str]:
    """True when `text` corrects or redirects a currently running task."""
    cleaned = " ".join((text or "").strip().split())
    if not cleaned:
        return False, ""
    m = _BARGE_IN_PREFIX.match(cleaned)
    if not m:
        return False, cleaned
    rest = cleaned[m.end() :].strip()
    return True, rest

