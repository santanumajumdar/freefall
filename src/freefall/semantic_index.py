"""Local Spotlight + filename/snippet semantic search across safe Home folders.

Searches strictly inside Desktop, Documents, Downloads, Pictures, Movies, and
Music (skipping hidden files and credential patterns like .env/.pem/.key).
"""
from __future__ import annotations

import math
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

from .files import ALLOWED_ROOT_NAMES, resolve_user_path

_SKIP_PATTERN = re.compile(r"(\.env|\.pem|\.key|id_rsa|secret|password|credential|keychain)", re.I)
_TEXT_EXTS = {".txt", ".md", ".csv", ".json", ".py", ".swift", ".js", ".ts", ".yaml", ".yml", ".log"}


def _tokenize(text: str) -> list[str]:
    return [t for t in re.findall(r"[a-z0-9]{2,}", text.lower())]


def _snippet(path: Path, query_tokens: set[str]) -> str:
    if path.suffix.lower() not in _TEXT_EXTS:
        return ""
    try:
        raw = path.read_text("utf-8", errors="ignore")[:8000]
    except Exception:
        return ""
    for line in raw.splitlines():
        low = line.lower()
        if any(tok in low for tok in query_tokens):
            return " ".join(line.strip().split())[:160]
    return " ".join(raw.split())[:120]


def search_local_files(
    query: str,
    *,
    folder: str = "",
    home: Path | None = None,
    limit: int = 10,
) -> dict[str, Any]:
    """Search filenames and text snippets across safe user directories + Spotlight."""
    q = " ".join((query or "").strip().split())
    if not q:
        return {"ok": False, "error": "search query cannot be empty"}
    q_tokens = set(_tokenize(q))
    base_home = (home or Path.home()).resolve()

    if folder.strip():
        roots = [resolve_user_path(folder, home=base_home, allow_root_exact=True)]
    else:
        roots = [base_home / r for r in ALLOWED_ROOT_NAMES if (base_home / r).is_dir()]

    candidates: dict[Path, int] = {}
    # 1) Fast Spotlight (`mdfind`) pass on macOS when available
    if sys.platform == "darwin" and not _SKIP_PATTERN.search(q):
        for root in roots[:6]:
            try:
                proc = subprocess.run(
                    ["mdfind", "-onlyin", str(root), q],
                    capture_output=True,
                    text=True,
                    timeout=1.8,
                    check=False,
                )
                if proc.returncode == 0:
                    for ln in (proc.stdout or "").splitlines()[:25]:
                        p = Path(ln.strip())
                        if p.exists() and not p.name.startswith(".") and not _SKIP_PATTERN.search(p.name):
                            candidates[p] = candidates.get(p, 0) + 4
            except Exception:
                pass

    # 2) Direct walk up to bounded depth 3 inside allowed roots
    def _walk(root: Path, depth: int = 0) -> None:
        if depth > 3 or len(candidates) > 250:
            return
        try:
            items = list(root.iterdir())
        except OSError:
            return
        for p in items[:150]:
            if p.name.startswith(".") or _SKIP_PATTERN.search(p.name):
                continue
            if p.is_file():
                name_tokens = set(_tokenize(p.stem))
                overlap = len(q_tokens & name_tokens)
                substring = q.lower() in p.name.lower()
                if overlap or substring or p.suffix.lower() in _TEXT_EXTS:
                    score = overlap * 3 + (5 if substring else 0)
                    if p.suffix.lower() in _TEXT_EXTS and score == 0:
                        try:
                            head = p.read_text("utf-8", errors="ignore")[:3000].lower()
                            hits = sum(1 for tok in q_tokens if tok in head)
                            score += hits
                        except Exception:
                            pass
                    if score > 0:
                        candidates[p] = max(candidates.get(p, 0), score)
            elif p.is_dir():
                _walk(p, depth + 1)

    for root in roots:
        _walk(root)

    ranked: list[tuple[float, Path]] = []
    for p, base_score in candidates.items():
        try:
            age_days = max(0.0, (p.stat().st_mtime))
        except OSError:
            age_days = 0.0
        recency_bonus = math.log1p(age_days) * 0.01
        ranked.append((base_score + recency_bonus, p))
    ranked.sort(key=lambda item: -item[0])

    results = []
    for _score, p in ranked[: max(1, min(25, limit))]:
        results.append(
            {
                "name": p.name,
                "path": str(p),
                "snippet": _snippet(p, q_tokens),
            }
        )
    return {"ok": True, "query": q, "count": len(results), "results": results}
