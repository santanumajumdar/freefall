"""Persistent checkpoint Task Graph (DAG) engine for long-horizon workflows.

Stores structured multi-step plans under `<data_dir>/runs/<plan_id>.json` (0o600)
so multi-step workflows survive restarts, retry transient failures cleanly,
and execute steps strictly in dependency order.
"""
from __future__ import annotations

import json
import os
import time
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

MAX_NODES = 30
VALID_NODE_STATUS = {"pending", "running", "done", "failed", "blocked"}


class DAGError(ValueError):
    """Raised when a task plan or node transition is invalid."""


@dataclass
class TaskNode:
    id: str
    title: str
    action: str
    deps: list[str] = field(default_factory=list)
    status: str = "pending"
    result: str = ""
    retries: int = 0
    max_retries: int = 2
    updated_t: float = field(default_factory=time.time)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> TaskNode:
        nid = str(raw.get("id") or "").strip()
        title = str(raw.get("title") or "").strip()
        action = str(raw.get("action") or "").strip()
        if not nid or not title or not action:
            raise DAGError("node requires id, title, and action")
        status = str(raw.get("status") or "pending").lower()
        if status not in VALID_NODE_STATUS:
            status = "pending"
        deps = [str(d).strip() for d in (raw.get("deps") or []) if isinstance(d, str) and d.strip()]
        return cls(
            id=nid[:40],
            title=title[:160],
            action=action[:500],
            deps=deps,
            status=status,
            result=str(raw.get("result") or "")[:600],
            retries=max(0, int(raw.get("retries") or 0)),
            max_retries=max(0, min(5, int(raw.get("max_retries") if raw.get("max_retries") is not None else 2))),
            updated_t=float(raw.get("updated_t") or time.time()),
        )


@dataclass
class TaskPlan:
    id: str
    goal: str
    nodes: list[TaskNode]
    created_t: float = field(default_factory=time.time)
    updated_t: float = field(default_factory=time.time)

    @property
    def status(self) -> str:
        if not self.nodes:
            return "done"
        states = {n.status for n in self.nodes}
        if states == {"done"}:
            return "done"
        if "running" in states:
            return "running"
        if "failed" in states and not self.ready_nodes():
            return "failed"
        return "active"

    def ready_nodes(self) -> list[TaskNode]:
        done_ids = {n.id for n in self.nodes if n.status == "done"}
        out: list[TaskNode] = []
        for n in self.nodes:
            if n.status in {"pending", "blocked"} and all(d in done_ids for d in n.deps):
                out.append(n)
        return out

    def get_node(self, node_id: str) -> TaskNode:
        for n in self.nodes:
            if n.id == node_id:
                return n
        raise DAGError(f"unknown node id {node_id!r}")

    def mark(self, node_id: str, status: str, result: str = "") -> TaskNode:
        if status not in VALID_NODE_STATUS:
            raise DAGError(f"invalid status {status!r}")
        node = self.get_node(node_id)
        if status == "failed" and node.retries < node.max_retries:
            node.retries += 1
            node.status = "pending"
            node.result = f"retry {node.retries}/{node.max_retries}: {result}"[:600]
        else:
            node.status = status
            if result:
                node.result = result[:600]
        node.updated_t = time.time()
        self.updated_t = node.updated_t
        return node

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "goal": self.goal,
            "status": self.status,
            "created_t": self.created_t,
            "updated_t": self.updated_t,
            "nodes": [n.to_dict() for n in self.nodes],
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> TaskPlan:
        pid = str(raw.get("id") or "").strip()
        goal = str(raw.get("goal") or "").strip()
        if not pid or not goal:
            raise DAGError("plan requires id and goal")
        nodes = [TaskNode.from_dict(n) for n in (raw.get("nodes") or [])[:MAX_NODES]]
        return cls(
            id=pid,
            goal=goal[:300],
            nodes=nodes,
            created_t=float(raw.get("created_t") or time.time()),
            updated_t=float(raw.get("updated_t") or time.time()),
        )


def _validate_acyclic(nodes: list[TaskNode]) -> None:
    by_id = {n.id: n for n in nodes}
    if len(by_id) != len(nodes):
        raise DAGError("duplicate node ids in task plan")
    for n in nodes:
        for d in n.deps:
            if d not in by_id:
                raise DAGError(f"node {n.id!r} depends on unknown node {d!r}")
    visiting: set[str] = set()
    visited: set[str] = set()

    def dfs(nid: str) -> None:
        if nid in visited:
            return
        if nid in visiting:
            raise DAGError("cycle detected in task plan")
        visiting.add(nid)
        for dep in by_id[nid].deps:
            dfs(dep)
        visiting.remove(nid)
        visited.add(nid)

    for n in nodes:
        dfs(n.id)


class DAGStore:
    """0o600 persistence for TaskPlan checkpoints in `<data_dir>/runs/dag_*.json`."""

    def __init__(self, data_dir: str | Path | None = None) -> None:
        base = Path(data_dir) if data_dir else (Path.home() / ".freefall")
        self.runs_dir = base / "runs"

    def _path(self, plan_id: str) -> Path:
        clean = "".join(c for c in plan_id if c.isalnum() or c in "-_")
        if not clean:
            raise DAGError("invalid plan id")
        return self.runs_dir / f"dag_{clean}.json"

    def create(self, goal: str, raw_steps: list[dict[str, Any]]) -> TaskPlan:
        clean_goal = " ".join((goal or "").strip().split())
        if not clean_goal:
            raise DAGError("plan goal cannot be empty")
        if not raw_steps or len(raw_steps) > MAX_NODES:
            raise DAGError(f"plan needs 1-{MAX_NODES} steps")
        nodes: list[TaskNode] = []
        for idx, item in enumerate(raw_steps, 1):
            if isinstance(item, str):
                item = {"id": f"s{idx}", "title": item, "action": item, "deps": [f"s{idx-1}"] if idx > 1 else []}
            if not isinstance(item, dict):
                raise DAGError("invalid step specification")
            item_copy = dict(item)
            item_copy.setdefault("id", f"s{idx}")
            item_copy.setdefault("title", item_copy.get("action", f"Step {idx}"))
            nodes.append(TaskNode.from_dict(item_copy))
        _validate_acyclic(nodes)
        plan = TaskPlan(id=uuid.uuid4().hex[:10], goal=clean_goal[:300], nodes=nodes)
        self.save(plan)
        return plan

    def save(self, plan: TaskPlan) -> None:
        self.runs_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        path = self._path(plan.id)
        tmp = path.with_suffix(".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(plan.to_dict(), fh, indent=2)
            os.replace(tmp, path)
            os.chmod(path, 0o600)
        except Exception:
            if tmp.exists():
                tmp.unlink(missing_ok=True)
            raise

    def load(self, plan_id: str) -> TaskPlan:
        path = self._path(plan_id)
        if not path.exists():
            raise DAGError(f"unknown plan id {plan_id!r}")
        return TaskPlan.from_dict(json.loads(path.read_text("utf-8")))

    def list_plans(self, limit: int = 12) -> list[dict[str, Any]]:
        if not self.runs_dir.exists():
            return []
        plans: list[TaskPlan] = []
        for p in sorted(self.runs_dir.glob("dag_*.json"), key=lambda x: x.stat().st_mtime, reverse=True):
            try:
                plans.append(TaskPlan.from_dict(json.loads(p.read_text("utf-8"))))
            except Exception:
                continue
            if len(plans) >= limit:
                break
        return [
            {
                "id": pl.id,
                "goal": pl.goal,
                "status": pl.status,
                "done": sum(1 for n in pl.nodes if n.status == "done"),
                "total": len(pl.nodes),
            }
            for pl in plans
        ]
