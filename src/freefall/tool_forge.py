"""Self-Healing Tool Forge (`forged_tools/manifest.json`, mode 0o600).

Synthesizes, AST-validates, self-tests inside `sandbox_exec`, and promotes
reusable Python helper tools (`def run(args: dict) -> dict`) so Freefall can
permanently expand its own deterministic capabilities without brittle UI clicks.
"""
from __future__ import annotations

import json
import os
import re
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from .sandbox_exec import SandboxError, _validate_python_ast, run_sandbox_python

_NAME_RE = re.compile(r"^[a-z][a-z0-9_]{1,40}$")
MAX_FORGED_TOOLS = 40


class ToolForgeError(ValueError):
    """Raised when a forged tool fails validation or self-testing."""


@dataclass
class ForgedTool:
    """Single verified custom sandbox helper promoted to Freefall's local belt."""

    name: str
    description: str
    code: str
    test_code: str
    verified: bool = True
    created_t: float = 0.0
    runs: int = 0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> ForgedTool | None:
        if not isinstance(raw, dict):
            return None
        name = str(raw.get("name") or "").strip()
        code = str(raw.get("code") or "")
        test_code = str(raw.get("test_code") or "")
        if not _NAME_RE.match(name) or not code:
            return None
        return cls(
            name=name,
            description=str(raw.get("description") or "")[:200],
            code=code,
            test_code=test_code,
            verified=bool(raw.get("verified", True)),
            created_t=float(raw.get("created_t") or 0.0),
            runs=max(0, int(raw.get("runs") or 0)),
        )


class ToolForgeStore:
    """Manages AST-validated, self-tested Python helpers under `<data_dir>/forged_tools`."""

    def __init__(self, data_dir: str | Path | None = None) -> None:
        base = Path(data_dir) if data_dir else (Path.home() / ".freefall")
        self.dir = base / "forged_tools"
        self.manifest_path = self.dir / "manifest.json"
        self._work_dir = base / "sandbox"

    def list_tools(self) -> list[ForgedTool]:
        if not self.manifest_path.exists():
            return []
        try:
            raw = json.loads(self.manifest_path.read_text("utf-8"))
        except Exception:
            return []
        if not isinstance(raw, list):
            return []
        out = []
        for item in raw:
            t = ForgedTool.from_dict(item)
            if t is not None:
                out.append(t)
        return out[:MAX_FORGED_TOOLS]

    def _save_manifest(self, tools: list[ForgedTool]) -> None:
        self.dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        tmp = self.manifest_path.with_suffix(".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump([t.to_dict() for t in tools[:MAX_FORGED_TOOLS]], fh, indent=2)
            os.replace(tmp, self.manifest_path)
            os.chmod(self.manifest_path, 0o600)
        except Exception:
            if tmp.exists():
                tmp.unlink(missing_ok=True)
            raise

    def create_and_verify(
        self,
        name: str,
        *,
        description: str,
        code: str,
        test_code: str,
        dry_run: bool = False,
    ) -> dict[str, Any]:
        clean_name = (name or "").strip().lower()
        if not _NAME_RE.match(clean_name):
            raise ToolForgeError("tool name must match ^[a-z][a-z0-9_]{1,40}$")
        if "def run(" not in code:
            raise ToolForgeError("forged tool code must define `def run(args: dict) -> dict:`")
        if "assert " not in test_code:
            raise ToolForgeError("forged tool requires `test_code` containing at least one `assert`")
        try:
            _validate_python_ast(code)
            _validate_python_ast(test_code)
        except SandboxError as exc:
            raise ToolForgeError(str(exc)) from exc

        if dry_run:
            return {"ok": True, "dry_run": True, "name": clean_name, "verified": False}

        # Run self-test in isolated sandbox before promotion
        harness = f"{code.rstrip()}\n\n{test_code.rstrip()}\nprint('TOOL_FORGE_TEST_OK')\n"
        res = run_sandbox_python(harness, work_dir=self._work_dir, timeout_s=10.0)
        if not res.get("ok") or "TOOL_FORGE_TEST_OK" not in (res.get("stdout") or ""):
            err = res.get("stderr") or res.get("error") or res.get("stdout") or "self-test failed"
            raise ToolForgeError(f"forged tool self-test failed: {str(err)[:300]}")

        self.dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        py_path = self.dir / f"{clean_name}.py"
        fd = os.open(py_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(code.rstrip() + "\n")
        os.chmod(py_path, 0o600)

        tool = ForgedTool(
            name=clean_name,
            description=(description or clean_name)[:200],
            code=code,
            test_code=test_code,
            verified=True,
            created_t=time.time(),
            runs=0,
        )
        tools = [t for t in self.list_tools() if t.name != clean_name]
        tools.insert(0, tool)
        self._save_manifest(tools)
        return {"ok": True, "tool": tool.to_dict()}

    def execute(self, name: str, args: dict[str, Any] | None = None, *, dry_run: bool = False) -> dict[str, Any]:
        clean_name = (name or "").strip().lower()
        target = next((t for t in self.list_tools() if t.name == clean_name), None)
        if target is None:
            raise ToolForgeError(f"unknown forged tool {name!r}")
        if dry_run:
            return {"ok": True, "dry_run": True, "name": clean_name, "args": args or {}}
        payload_json = json.dumps(args or {})
        wrapper = (
            "import json\n"
            f"{target.code.rstrip()}\n"
            f"_args = json.loads({payload_json!r})\n"
            "_out = run(_args)\n"
            "print(json.dumps(_out))\n"
        )
        res = run_sandbox_python(wrapper, work_dir=self._work_dir, timeout_s=10.0)
        if not res.get("ok"):
            return {"ok": False, "error": res.get("stderr") or res.get("error") or "forged tool failed"}
        tools = self.list_tools()
        for t in tools:
            if t.name == clean_name:
                t.runs += 1
        self._save_manifest(tools)
        stdout = (res.get("stdout") or "").strip().splitlines()
        last = stdout[-1] if stdout else "{}"
        try:
            parsed = json.loads(last)
            return {"ok": True, "result": parsed}
        except Exception:
            return {"ok": True, "stdout": res.get("stdout", "")}
