"""Safe, user-folder-scoped file and folder organizer operations.

Restricts every read/mkdir/move strictly inside standard visible user folders
(Desktop, Documents, Downloads, Pictures, Movies, Music). Never deletes files,
never overwrites existing paths, and rejects hidden files, symlinks escaping
allowed roots, and system/library paths.
"""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any

ALLOWED_ROOT_NAMES = ("Desktop", "Documents", "Downloads", "Pictures", "Movies", "Music")

ROOT_ALIASES = {
    "desktop": "Desktop",
    "desktop folder": "Desktop",
    "document": "Documents",
    "documents": "Documents",
    "document folder": "Documents",
    "documents folder": "Documents",
    "download": "Downloads",
    "downloads": "Downloads",
    "download folder": "Downloads",
    "downloads folder": "Downloads",
    "picture": "Pictures",
    "pictures": "Pictures",
    "picture folder": "Pictures",
    "pictures folder": "Pictures",
    "movie": "Movies",
    "movies": "Movies",
    "movie folder": "Movies",
    "movies folder": "Movies",
    "music": "Music",
    "music folder": "Music",
}

KIND_EXTENSIONS: dict[str, frozenset[str]] = {
    "images": frozenset({".png", ".jpg", ".jpeg", ".gif", ".webp", ".heic", ".heif", ".bmp", ".tiff", ".tif", ".svg"}),
    "documents": frozenset({".pdf", ".doc", ".docx", ".txt", ".md", ".rtf", ".csv", ".xls", ".xlsx", ".ppt", ".pptx", ".pages", ".numbers", ".key"}),
    "videos": frozenset({".mp4", ".mov", ".m4v", ".mkv", ".avi", ".webm"}),
    "audio": frozenset({".mp3", ".m4a", ".wav", ".aac", ".flac", ".ogg"}),
    "archives": frozenset({".zip", ".tar", ".gz", ".tgz", ".bz2", ".7z", ".rar", ".dmg"}),
}


class FileOpError(ValueError):
    """Raised when a requested file operation is invalid or outside allowed folders."""


def allowed_roots(home: Path | None = None) -> list[Path]:
    base = (home or Path.home()).resolve()
    return [(base / name).resolve() for name in ALLOWED_ROOT_NAMES]


def resolve_user_path(raw: str, *, home: Path | None = None, allow_root_exact: bool = True) -> Path:
    """Resolve `raw` inside one of the allowed user folders, rejecting escapes/hidden parts."""
    text = (raw or "").strip()
    if not text or "\x00" in text:
        raise FileOpError("empty or invalid path")
    base = (home or Path.home()).resolve()
    low = text.lower()
    if low in ROOT_ALIASES:
        candidate = base / ROOT_ALIASES[low]
    elif "/" in text:
        first, _, rest = text.partition("/")
        mapped = ROOT_ALIASES.get(first.lower())
        if mapped and not text.startswith(("~", "/")):
            candidate = base / mapped / rest
        elif text.startswith("~/"):
            candidate = base / text[2:]
        elif text == "~":
            raise FileOpError("path must target a specific user folder (e.g. Downloads, Desktop)")
        else:
            candidate = Path(text)
    else:
        raise FileOpError("use a folder path like Downloads/Photos or ~/Desktop/Name")

    # Reject hidden segments on the un-resolved relative path as well.
    try:
        rel = candidate.relative_to(base)
    except ValueError as exc:
        raise FileOpError("path must stay inside your Desktop, Documents, Downloads, Pictures, Movies, or Music folder") from exc
    if any(part.startswith(".") or part == ".." for part in rel.parts):
        raise FileOpError("hidden paths and '..' traversal are not allowed")

    resolved = candidate.resolve(strict=False)
    roots = allowed_roots(base)
    inside = any(resolved == root or resolved.is_relative_to(root) for root in roots)
    if not inside:
        raise FileOpError("path resolves outside allowed user folders")
    if not allow_root_exact and resolved in roots:
        raise FileOpError("cannot move or overwrite a top-level user folder")
    return resolved


def list_folder(path: str, *, home: Path | None = None, limit: int = 100) -> dict[str, Any]:
    target = resolve_user_path(path, home=home, allow_root_exact=True)
    if not target.is_dir():
        raise FileOpError(f"not a folder: {path}")
    folders: list[str] = []
    files: list[str] = []
    for entry in sorted(target.iterdir(), key=lambda p: p.name.lower()):
        if entry.name.startswith("."):
            continue
        if entry.is_symlink():
            try:
                resolved = entry.resolve()
                if not any(resolved.is_relative_to(r) for r in allowed_roots(home)):
                    continue
            except OSError:
                continue
        if entry.is_dir():
            folders.append(entry.name)
        elif entry.is_file():
            files.append(entry.name)
        if len(folders) + len(files) >= limit:
            break
    return {"path": str(target), "folders": folders, "files": files}


def make_folder(path: str, *, home: Path | None = None, dry_run: bool = False) -> dict[str, Any]:
    target = resolve_user_path(path, home=home, allow_root_exact=True)
    if target.exists():
        if target.is_dir():
            return {"path": str(target), "created": False, "already_exists": True}
        raise FileOpError(f"a file already exists at {target.name}")
    if not dry_run:
        target.mkdir(parents=True, exist_ok=True)
    return {"path": str(target), "created": not dry_run, "dry_run": dry_run}


def _matches_kind(path: Path, kind: str) -> bool:
    k = kind.strip().lower()
    if k in {"all", "all_files", "files", "*"}:
        return True
    if k in {"image", "images", "photo", "photos", "pictures"}:
        return path.suffix.lower() in KIND_EXTENSIONS["images"]
    if k in {"doc", "docs", "document", "documents"}:
        return path.suffix.lower() in KIND_EXTENSIONS["documents"]
    if k in {"video", "videos", "movie", "movies"}:
        return path.suffix.lower() in KIND_EXTENSIONS["videos"]
    if k in {"audio", "music", "sound", "sounds"}:
        return path.suffix.lower() in KIND_EXTENSIONS["audio"]
    if k in {"archive", "archives", "zip", "zips"}:
        return path.suffix.lower() in KIND_EXTENSIONS["archives"]
    ext = k if k.startswith(".") else f".{k}"
    return path.suffix.lower() == ext


def move_items(
    src: str,
    dest: str,
    *,
    kind: str = "",
    home: Path | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Move a file/folder or matching loose files inside `src` into `dest`."""
    kind_clean = (kind or "").strip()
    if kind_clean:
        src_dir = resolve_user_path(src, home=home, allow_root_exact=True)
        if not src_dir.is_dir():
            raise FileOpError(f"source folder not found: {src}")
        dest_dir = resolve_user_path(dest, home=home, allow_root_exact=True)
        if dest_dir.exists() and not dest_dir.is_dir():
            raise FileOpError(f"destination is a file: {dest}")
        candidates = [
            p
            for p in sorted(src_dir.iterdir(), key=lambda x: x.name.lower())
            if not p.name.startswith(".") and p.is_file() and _matches_kind(p, kind_clean)
        ]
        moved: list[str] = []
        skipped: list[str] = []
        if not dry_run and candidates:
            dest_dir.mkdir(parents=True, exist_ok=True)
        for item in candidates:
            target = dest_dir / item.name
            if target.exists():
                skipped.append(item.name)
                continue
            if not dry_run:
                shutil.move(str(item), str(target))
            moved.append(item.name)
        return {
            "moved_count": len(moved),
            "moved": moved[:25],
            "skipped_existing": skipped[:10],
            "dest": str(dest_dir),
            "dry_run": dry_run,
        }

    src_path = resolve_user_path(src, home=home, allow_root_exact=False)
    if not src_path.exists():
        raise FileOpError(f"source not found: {src}")
    dest_path = resolve_user_path(dest, home=home, allow_root_exact=True)
    # Prevent moving a directory into itself or its own descendant.
    if src_path.is_dir() and (dest_path == src_path or dest_path.is_relative_to(src_path)):
        raise FileOpError("cannot move a folder into itself")
    if dest_path.is_dir():
        target = dest_path / src_path.name
    elif dest_path.exists():
        raise FileOpError(f"destination already exists: {dest_path.name}")
    else:
        # Treat trailing slash or non-existing path whose parent matches as either
        # a target folder (when dest ends with /) or rename/move target.
        if dest.rstrip().endswith("/"):
            target = dest_path / src_path.name
        else:
            target = dest_path
    if target.exists():
        raise FileOpError(f"destination already exists: {target.name}")
    if not dry_run:
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(src_path), str(target))
    return {"moved": [src_path.name], "moved_count": 1, "dest": str(target), "dry_run": dry_run}


def stage_latest_file(
    path: str = "Downloads",
    *,
    kind: str = "",
    home: Path | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Find the newest matching non-hidden file in `path` and copy its path to clipboard."""
    import subprocess

    src_dir = resolve_user_path(path, home=home, allow_root_exact=True)
    if not src_dir.is_dir():
        raise FileOpError(f"not a folder: {path}")
    kind_clean = (kind or "").strip()
    candidates = [
        p
        for p in src_dir.iterdir()
        if not p.name.startswith(".") and p.is_file() and (not kind_clean or _matches_kind(p, kind_clean))
    ]
    if not candidates:
        raise FileOpError(f"no matching files in {src_dir.name}")
    newest = max(candidates, key=lambda p: p.stat().st_mtime)
    if not dry_run:
        try:
            subprocess.run(["/usr/bin/pbcopy"], input=str(newest).encode("utf-8"), check=True, timeout=3)
        except Exception as exc:
            raise FileOpError(f"clipboard copy failed: {exc}") from exc
    return {"path": str(newest), "name": newest.name, "copied_to_clipboard": not dry_run, "dry_run": dry_run}
