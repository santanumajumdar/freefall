"""Local Knowledge Graph + Vector-Similarity Episodic Memory (`memory_graph.db`).

Persists non-sensitive user context as an owner-only (0o600) SQLite database of
entities, weighted relationships, and L2-normalized character/token vector episodes
so Freefall can resolve references across apps, files, people, and past tasks.
Never stores passwords, OTPs, CVVs, SSNs, API keys, or private window markers.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import sqlite3
import time
from pathlib import Path
from typing import Any

VECTOR_DIMS = 128
_SENSITIVE_RE = re.compile(
    r"(password|passcode|otp|pin\s*code|cvv|ssn|api[_\s-]?key|bearer\s+[A-Za-z0-9._-]+|"
    r"\bsk-[A-Za-z0-9_-]{12,}\b|\bAIza[0-9A-Za-z_-]{16,}\b|1password|bitwarden|keychain|"
    r"incognito|inprivate)",
    re.I,
)
_WORD_RE = re.compile(r"[a-z0-9_./:-]{2,}", re.I)


def contains_sensitive_data(text: str) -> bool:
    """Return True if *text* contains credentials or private browsing markers."""
    return bool(_SENSITIVE_RE.search(text or ""))


def _embed_text(text: str) -> dict[int, float]:
    """Compute a sparse L2-normalized token + 3-gram hash vector."""
    clean = " ".join((text or "").lower().split())
    if not clean:
        return {}
    buckets: dict[int, float] = {}
    for token in _WORD_RE.findall(clean):
        idx = int.from_bytes(hashlib.blake2b(token.encode("utf-8"), digest_size=4).digest(), "little") % VECTOR_DIMS
        buckets[idx] = buckets.get(idx, 0.0) + 1.5
        if len(token) >= 4:
            for i in range(len(token) - 2):
                tri = token[i : i + 3]
                t_idx = int.from_bytes(hashlib.blake2b(tri.encode("utf-8"), digest_size=4).digest(), "little") % VECTOR_DIMS
                buckets[t_idx] = buckets.get(t_idx, 0.0) + 0.5
    norm = math.sqrt(sum(v * v for v in buckets.values()))
    if norm <= 0:
        return {}
    return {k: round(v / norm, 5) for k, v in buckets.items()}


def _cosine(a: dict[int, float], b: dict[int, float]) -> float:
    if not a or not b:
        return 0.0
    if len(a) > len(b):
        a, b = b, a
    return sum(v * b[k] for k, v in a.items() if k in b)


class MemoryGraph:
    """0o600 SQLite knowledge graph and semantic episode memory."""

    def __init__(self, data_dir: str | Path | None = None) -> None:
        base = Path(data_dir) if data_dir else (Path.home() / ".freefall")
        self.path = base / "memory_graph.db"
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        existed = self.path.exists()
        conn = sqlite3.connect(str(self.path), timeout=5.0)
        conn.row_factory = sqlite3.Row
        if not existed and self.path.exists():
            os.chmod(self.path, 0o600)
        return conn

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS entities (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    kind TEXT NOT NULL,
                    name TEXT NOT NULL,
                    name_cf TEXT NOT NULL,
                    attrs_json TEXT NOT NULL DEFAULT '{}',
                    mention_count INTEGER NOT NULL DEFAULT 1,
                    updated_t REAL NOT NULL,
                    UNIQUE(kind, name_cf)
                );
                CREATE TABLE IF NOT EXISTS edges (
                    src_id INTEGER NOT NULL,
                    rel TEXT NOT NULL,
                    dst_id INTEGER NOT NULL,
                    weight REAL NOT NULL DEFAULT 1.0,
                    updated_t REAL NOT NULL,
                    PRIMARY KEY(src_id, rel, dst_id)
                );
                CREATE TABLE IF NOT EXISTS episodes (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    kind TEXT NOT NULL,
                    summary TEXT NOT NULL,
                    vector_json TEXT NOT NULL,
                    entities_json TEXT NOT NULL DEFAULT '[]',
                    created_t REAL NOT NULL
                );
                """
            )
        if self.path.exists():
            os.chmod(self.path, 0o600)

    def upsert_entity(
        self,
        kind: str,
        name: str,
        attrs: dict[str, Any] | None = None,
    ) -> int | None:
        clean_kind = (kind or "topic").strip().lower()[:32]
        clean_name = " ".join((name or "").strip().split())[:160]
        if not clean_name or contains_sensitive_data(clean_name):
            return None
        now = time.time()
        safe_attrs = {
            str(k)[:40]: str(v)[:160]
            for k, v in (attrs or {}).items()
            if not contains_sensitive_data(f"{k} {v}")
        }
        with self._connect() as conn:
            row = conn.execute(
                "SELECT id, attrs_json FROM entities WHERE kind = ? AND name_cf = ?",
                (clean_kind, clean_name.casefold()),
            ).fetchone()
            if row is not None:
                merged = json.loads(row["attrs_json"] or "{}")
                merged.update(safe_attrs)
                conn.execute(
                    "UPDATE entities SET name = ?, attrs_json = ?, mention_count = mention_count + 1, updated_t = ? WHERE id = ?",
                    (clean_name, json.dumps(merged), now, row["id"]),
                )
                return int(row["id"])
            cur = conn.execute(
                "INSERT INTO entities(kind, name, name_cf, attrs_json, mention_count, updated_t) VALUES (?, ?, ?, ?, 1, ?)",
                (clean_kind, clean_name, clean_name.casefold(), json.dumps(safe_attrs), now),
            )
            return int(cur.lastrowid)

    def link(
        self,
        src_kind: str,
        src_name: str,
        rel: str,
        dst_kind: str,
        dst_name: str,
        *,
        weight: float = 1.0,
    ) -> bool:
        src_id = self.upsert_entity(src_kind, src_name)
        dst_id = self.upsert_entity(dst_kind, dst_name)
        clean_rel = "_".join((rel or "related_to").strip().lower().split())[:40]
        if src_id is None or dst_id is None or src_id == dst_id or not clean_rel:
            return False
        now = time.time()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO edges(src_id, rel, dst_id, weight, updated_t) VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(src_id, rel, dst_id) DO UPDATE SET weight = weight + ?, updated_t = ?
                """,
                (src_id, clean_rel, dst_id, weight, now, weight, now),
            )
        return True

    def remember_episode(
        self,
        summary: str,
        *,
        kind: str = "task",
        entities: list[tuple[str, str]] | None = None,
    ) -> int | None:
        clean = " ".join((summary or "").strip().split())[:500]
        if not clean or contains_sensitive_data(clean):
            return None
        ent_pairs: list[tuple[str, str]] = []
        for ek, ev in entities or []:
            eid = self.upsert_entity(ek, ev)
            if eid is not None:
                ent_pairs.append((ek, ev))
        for i in range(len(ent_pairs) - 1):
            self.link(ent_pairs[i][0], ent_pairs[i][1], "co_occurred", ent_pairs[i + 1][0], ent_pairs[i + 1][1], weight=0.5)
        vec = {str(k): v for k, v in _embed_text(clean).items()}
        now = time.time()
        with self._connect() as conn:
            cur = conn.execute(
                "INSERT INTO episodes(kind, summary, vector_json, entities_json, created_t) VALUES (?, ?, ?, ?, ?)",
                ((kind or "task").strip().lower()[:32], clean, json.dumps(vec), json.dumps(ent_pairs), now),
            )
            # Keep DB bounded to newest 1500 episodes
            conn.execute(
                "DELETE FROM episodes WHERE id NOT IN (SELECT id FROM episodes ORDER BY id DESC LIMIT 1500)"
            )
            return int(cur.lastrowid)

    def query(self, query_text: str, *, limit: int = 6) -> dict[str, Any]:
        q_clean = " ".join((query_text or "").strip().split())
        q_vec = _embed_text(q_clean)
        q_tokens = set(_WORD_RE.findall(q_clean.lower()))
        with self._connect() as conn:
            ep_rows = conn.execute("SELECT id, kind, summary, vector_json, entities_json, created_t FROM episodes ORDER BY id DESC LIMIT 400").fetchall()
            scored_eps: list[tuple[float, dict[str, Any]]] = []
            for row in ep_rows:
                raw_vec = json.loads(row["vector_json"] or "{}")
                vec = {int(k): float(v) for k, v in raw_vec.items()}
                cos = _cosine(q_vec, vec)
                ep_tokens = set(_WORD_RE.findall(row["summary"].lower()))
                overlap = (len(q_tokens & ep_tokens) / max(1, len(q_tokens))) if q_tokens else 0.0
                score = 0.65 * cos + 0.35 * overlap
                if not q_clean or score >= 0.12 or overlap > 0:
                    scored_eps.append(
                        (
                            round(score, 3),
                            {
                                "id": row["id"],
                                "kind": row["kind"],
                                "summary": row["summary"],
                                "entities": json.loads(row["entities_json"] or "[]"),
                                "score": round(score, 3),
                            },
                        )
                    )
            scored_eps.sort(key=lambda item: (-item[0], -item[1]["id"]))

            ent_rows = conn.execute(
                "SELECT id, kind, name, attrs_json, mention_count FROM entities ORDER BY mention_count DESC, updated_t DESC LIMIT 100"
            ).fetchall()
            matched_entities = []
            matched_ids = set()
            for row in ent_rows:
                hay = f"{row['kind']} {row['name']} {row['attrs_json']}".lower()
                if not q_tokens or any(t in hay for t in q_tokens):
                    matched_entities.append(
                        {
                            "id": row["id"],
                            "kind": row["kind"],
                            "name": row["name"],
                            "mentions": row["mention_count"],
                            "attrs": json.loads(row["attrs_json"] or "{}"),
                        }
                    )
                    matched_ids.add(row["id"])
                    if len(matched_entities) >= limit:
                        break

            relations = []
            if matched_ids:
                placeholders = ",".join("?" for _ in matched_ids)
                ids_list = list(matched_ids)
                edge_rows = conn.execute(
                    f"""
                    SELECT s.kind AS sk, s.name AS sn, e.rel AS rel, d.kind AS dk, d.name AS dn, e.weight AS w
                    FROM edges e
                    JOIN entities s ON s.id = e.src_id
                    JOIN entities d ON d.id = e.dst_id
                    WHERE e.src_id IN ({placeholders}) OR e.dst_id IN ({placeholders})
                    ORDER BY e.weight DESC, e.updated_t DESC
                    LIMIT ?
                    """,
                    (*ids_list, *ids_list, limit * 2),
                ).fetchall()
                for er in edge_rows:
                    relations.append(
                        {
                            "from": f"{er['sk']}:{er['sn']}",
                            "rel": er["rel"],
                            "to": f"{er['dk']}:{er['dn']}",
                            "weight": round(float(er["w"]), 2),
                        }
                    )

        return {
            "episodes": [ep for _, ep in scored_eps[:limit]],
            "entities": matched_entities,
            "relations": relations,
        }

    def stats(self) -> dict[str, Any]:
        with self._connect() as conn:
            ent_c = conn.execute("SELECT COUNT(*) FROM entities").fetchone()[0]
            edge_c = conn.execute("SELECT COUNT(*) FROM edges").fetchone()[0]
            ep_c = conn.execute("SELECT COUNT(*) FROM episodes").fetchone()[0]
        return {
            "entities": int(ent_c),
            "edges": int(edge_c),
            "episodes": int(ep_c),
            "db_path": str(self.path),
        }
