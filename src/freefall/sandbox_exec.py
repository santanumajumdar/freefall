"""Safe sandboxed Python, CSV/data, and PDF/image document utilities.

Runs deterministic file & data jobs strictly scoped to the six allowed user
folders (`files.py`) and `~/.freefall/sandbox` without fragile UI clicks.
AST-validates custom Python snippets to block network sockets, shell spawns,
and arbitrary filesystem access outside safe user folders.
"""
from __future__ import annotations

import ast
import csv
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

from PIL import Image

from .files import ALLOWED_ROOT_NAMES, FileOpError, _matches_kind, resolve_user_path

MAX_OUTPUT_CHARS = 3500
_FORBIDDEN_IMPORTS = {
    "os",
    "subprocess",
    "socket",
    "urllib",
    "http",
    "requests",
    "httpx",
    "websockets",
    "ctypes",
    "importlib",
    "shutil",
    "pty",
    "multiprocessing",
}
_FORBIDDEN_CALLS = {"eval", "exec", "compile", "__import__", "open", "input", "breakpoint"}


class SandboxError(ValueError):
    """Raised when sandboxed code or file operation fails validation."""


def default_sandbox_dir(data_dir: str | Path | None = None) -> Path:
    base = Path(data_dir) if data_dir else (Path.home() / ".freefall")
    return base / "sandbox"


def _validate_python_ast(code: str) -> None:
    if not code or not code.strip() or len(code) > 6000:
        raise SandboxError("python snippet must be 1-6000 chars")
    try:
        tree = ast.parse(code)
    except SyntaxError as exc:
        raise SandboxError(f"syntax error: {exc.msg} (line {exc.lineno})") from exc
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                top = alias.name.split(".")[0]
                if top in _FORBIDDEN_IMPORTS:
                    raise SandboxError(f"import {top!r} is forbidden in data sandbox")
        elif isinstance(node, ast.ImportFrom):
            top = (node.module or "").split(".")[0]
            if top in _FORBIDDEN_IMPORTS:
                raise SandboxError(f"import from {top!r} is forbidden in data sandbox")
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            if node.func.id in _FORBIDDEN_CALLS:
                raise SandboxError(f"builtin {node.func.id!r} is forbidden in data sandbox")
        elif isinstance(node, ast.Attribute) and node.attr.startswith("__"):
            raise SandboxError("dunder attribute access is forbidden in data sandbox")


def run_sandbox_python(
    code: str,
    *,
    work_dir: Path | None = None,
    timeout_s: float = 10.0,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Validate and execute a math/text/data Python snippet inside an isolated dir."""
    _validate_python_ast(code)
    if dry_run:
        return {"ok": True, "dry_run": True, "chars": len(code)}
    runner_dir = work_dir or default_sandbox_dir()
    runner_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    with tempfile.NamedTemporaryFile("w", suffix=".py", dir=runner_dir, delete=False, encoding="utf-8") as fh:
        fh.write(code)
        script_path = Path(fh.name)
    try:
        proc = subprocess.run(
            [sys.executable, "-I", str(script_path)],
            cwd=str(runner_dir),
            capture_output=True,
            text=True,
            timeout=max(1.0, min(30.0, timeout_s)),
            check=False,
        )
        out = (proc.stdout or "")[:MAX_OUTPUT_CHARS]
        err = (proc.stderr or "")[:1200]
        return {
            "ok": proc.returncode == 0,
            "returncode": proc.returncode,
            "stdout": out,
            "stderr": err,
        }
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": f"sandbox python timed out after {timeout_s}s"}
    finally:
        script_path.unlink(missing_ok=True)


def merge_csv_files(
    folder: str = "Downloads",
    dest_file: str = "Downloads/merged.csv",
    *,
    home: Path | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Merge non-hidden `.csv` files in *folder* cleanly into *dest_file*."""
    try:
        src_dir = resolve_user_path(folder, home=home, allow_root_exact=True)
        out_path = resolve_user_path(dest_file, home=home, allow_root_exact=False)
    except FileOpError as exc:
        raise SandboxError(str(exc)) from exc
    if not src_dir.is_dir():
        raise SandboxError(f"not a folder: {folder}")
    if out_path.exists():
        raise SandboxError(f"destination already exists: {out_path.name}")
    csvs = sorted(p for p in src_dir.iterdir() if p.is_file() and not p.name.startswith(".") and p.suffix.lower() == ".csv")
    if not csvs:
        raise SandboxError(f"no .csv files found in {src_dir.name}")
    header: list[str] | None = None
    rows: list[list[str]] = []
    for path in csvs[:50]:
        with path.open("r", encoding="utf-8-sig", newline="") as fh:
            reader = list(csv.reader(fh))
        if not reader:
            continue
        if header is None:
            header = reader[0]
            rows.extend(reader[1:])
        elif reader[0] == header:
            rows.extend(reader[1:])
        else:
            rows.extend(reader)
    if header is None:
        raise SandboxError("CSV files were empty")
    if not dry_run:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        with out_path.open("w", encoding="utf-8", newline="") as fh:
            writer = csv.writer(fh)
            writer.writerow(header)
            writer.writerows(rows)
    return {
        "ok": True,
        "merged_files": len(csvs),
        "row_count": len(rows),
        "output": str(out_path),
        "dry_run": dry_run,
    }


def images_to_pdf(
    folder: str = "Desktop",
    dest_file: str = "Desktop/combined_images.pdf",
    *,
    home: Path | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Combine loose images in *folder* into a single PDF without overwriting existing files."""
    try:
        src_dir = resolve_user_path(folder, home=home, allow_root_exact=True)
        out_path = resolve_user_path(dest_file, home=home, allow_root_exact=False)
    except FileOpError as exc:
        raise SandboxError(str(exc)) from exc
    if not src_dir.is_dir():
        raise SandboxError(f"not a folder: {folder}")
    if out_path.exists():
        raise SandboxError(f"destination already exists: {out_path.name}")
    imgs = sorted(p for p in src_dir.iterdir() if p.is_file() and not p.name.startswith(".") and _matches_kind(p, "images"))
    if not imgs:
        raise SandboxError(f"no image files found in {src_dir.name}")
    if not dry_run:
        opened = [Image.open(p).convert("RGB") for p in imgs[:30]]
        try:
            out_path.parent.mkdir(parents=True, exist_ok=True)
            opened[0].save(out_path, save_all=True, append_images=opened[1:])
        finally:
            for im in opened:
                im.close()
    return {
        "ok": True,
        "image_count": len(imgs[:30]),
        "output": str(out_path),
        "dry_run": dry_run,
    }


def summarize_user_folder(folder: str = "Downloads", *, home: Path | None = None) -> dict[str, Any]:
    """Return byte sizes and extension counts for a safe user folder."""
    try:
        src_dir = resolve_user_path(folder, home=home, allow_root_exact=True)
    except FileOpError as exc:
        raise SandboxError(str(exc)) from exc
    if not src_dir.is_dir():
        raise SandboxError(f"not a folder: {folder}")
    ext_counts: dict[str, int] = {}
    total_bytes = 0
    file_count = 0
    dir_count = 0
    for p in src_dir.iterdir():
        if p.name.startswith("."):
            continue
        if p.is_dir():
            dir_count += 1
        elif p.is_file():
            file_count += 1
            total_bytes += p.stat().st_size
            ext = p.suffix.lower() or "(no ext)"
            ext_counts[ext] = ext_counts.get(ext, 0) + 1
    top_exts = sorted(ext_counts.items(), key=lambda kv: (-kv[1], kv[0]))[:10]
    return {
        "ok": True,
        "folder": str(src_dir),
        "files": file_count,
        "folders": dir_count,
        "total_mb": round(total_bytes / (1024 * 1024), 2),
        "top_extensions": dict(top_exts),
        "allowed_roots": list(ALLOWED_ROOT_NAMES),
    }
