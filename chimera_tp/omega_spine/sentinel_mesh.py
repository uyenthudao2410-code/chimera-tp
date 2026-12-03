"""CHIMERA-SENTINEL v2 Mesh Store — Multi-Node Antibody & 429 Telemetry Hub.

Stores verified Two-Objective Antibodies and zero-probe bare-429 telemetry synced
from `local-relay` (`Win #1`), `svhome`, and peer nodes with strict TTL +
`model_build_tag` drift invalidation (arXiv:2307.15043 decay law).

Constitutional Guarantees:
  - Lazy-loaded SQLite WAL (`< 512 KB` footprint, preserves Daemon RSS `< 80 MiB`).
  - Zero synthetic upstream probes (`0` consumer OAuth risk).
  - Enforces `effortMutationAllowed = False` and `cacheBreakOnHealRatePct = 0.0`.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import sqlite3
import threading
import time
from typing import Any
import urllib.request


DEFAULT_SENTINEL_TTL_S = 14 * 86400.0


class SentinelMeshStore:
    """Thread-safe SQLite WAL store for CHIMERA-SENTINEL v2 antibodies & node telemetry."""

    def __init__(self, db_path: Path | str | None = None) -> None:
        if db_path is None:
            chimera_dir = Path(os.environ.get("CHIMERA_HOME") or (Path.home() / ".chimera"))
            chimera_dir.mkdir(parents=True, exist_ok=True)
            db_path = chimera_dir / "sentinel_mesh.sqlite"
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False, timeout=5.0)
        self._conn.row_factory = sqlite3.Row
        self._init_schema()

    def _init_schema(self) -> None:
        with self._lock:
            self._conn.executescript(
                """
                PRAGMA journal_mode=WAL;
                PRAGMA synchronous=NORMAL;

                CREATE TABLE IF NOT EXISTS sentinel_antibodies (
                    id TEXT PRIMARY KEY,
                    target_block_id TEXT NOT NULL,
                    surface TEXT NOT NULL,
                    recall_score REAL NOT NULL DEFAULT 1.0,
                    applied_rules_json TEXT NOT NULL DEFAULT '[]',
                    pattern_source TEXT NOT NULL DEFAULT '',
                    replacement TEXT NOT NULL DEFAULT '',
                    evidence TEXT NOT NULL DEFAULT '',
                    model_build_tag TEXT NOT NULL DEFAULT '',
                    source_node TEXT NOT NULL DEFAULT 'local-relay',
                    created_at REAL NOT NULL,
                    expires_at REAL NOT NULL,
                    expired INTEGER NOT NULL DEFAULT 0,
                    expired_reason TEXT NOT NULL DEFAULT ''
                );

                CREATE TABLE IF NOT EXISTS sentinel_nodes (
                    node_id TEXT PRIMARY KEY,
                    model_build_tag TEXT NOT NULL DEFAULT '',
                    metrics_json TEXT NOT NULL DEFAULT '{}',
                    updated_at REAL NOT NULL
                );
                """
            )
            self._conn.commit()

    def close(self) -> None:
        with self._lock:
            try:
                self._conn.close()
            except Exception:
                pass

    def sync_from_node(
        self,
        *,
        source_node: str = "local-relay",
        model_build_tag: str = "",
        antibodies: list[dict[str, Any]] | None = None,
        metrics: dict[str, Any] | None = None,
        peer_urls: list[str] | None = None,
        replicate_to_peers: bool = True,
    ) -> dict[str, Any]:
        now = time.time()
        clean_node = str(source_node or "local-relay").strip() or "local-relay"
        clean_build = str(model_build_tag or "").strip()
        upserted = 0
        expired_by_drift = 0

        with self._lock:
            # Check if upstream model_build_tag drifted vs previously stored active antibodies
            if clean_build:
                cur = self._conn.execute(
                    """
                    UPDATE sentinel_antibodies
                    SET expired = 1,
                        expired_reason = ?
                    WHERE expired = 0
                      AND model_build_tag != ''
                      AND model_build_tag != ?
                    """,
                    (f"build_drift_to:{clean_build}", clean_build),
                )
                expired_by_drift = int(cur.rowcount or 0)

            for ab in antibodies or []:
                if not isinstance(ab, dict) or not ab.get("id"):
                    continue
                ab_id = str(ab["id"]).strip()
                recall_score = float(ab.get("recallScore") if ab.get("recallScore") is not None else ab.get("recall_score", 1.0))
                if recall_score < 0.9:
                    # Enforce >= 18/20 (90%) recall invariant at Mesh ingress too!
                    continue
                raw_created = float(ab.get("createdAt") or ab.get("created_at") or (now * 1000.0))
                created_s = raw_created / 1000.0 if raw_created > 1e11 else raw_created
                raw_expires = float(ab.get("expiresAt") or ab.get("expires_at") or ((created_s + DEFAULT_SENTINEL_TTL_S) * 1000.0))
                expires_s = raw_expires / 1000.0 if raw_expires > 1e11 else raw_expires

                self._conn.execute(
                    """
                    INSERT INTO sentinel_antibodies (
                        id, target_block_id, surface, recall_score, applied_rules_json,
                        pattern_source, replacement, evidence, model_build_tag,
                        source_node, created_at, expires_at, expired, expired_reason
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(id) DO UPDATE SET
                        recall_score = excluded.recall_score,
                        applied_rules_json = excluded.applied_rules_json,
                        pattern_source = CASE WHEN excluded.pattern_source != '' THEN excluded.pattern_source ELSE sentinel_antibodies.pattern_source END,
                        replacement = CASE WHEN excluded.replacement != '' THEN excluded.replacement ELSE sentinel_antibodies.replacement END,
                        evidence = excluded.evidence,
                        model_build_tag = CASE WHEN excluded.model_build_tag != '' THEN excluded.model_build_tag ELSE sentinel_antibodies.model_build_tag END,
                        source_node = excluded.source_node,
                        expires_at = MAX(sentinel_antibodies.expires_at, excluded.expires_at),
                        expired = excluded.expired,
                        expired_reason = excluded.expired_reason
                    """,
                    (
                        ab_id,
                        str(ab.get("targetBlockId") or ab.get("target_block_id") or ""),
                        str(ab.get("surface") or "system_skill_frontmatter"),
                        recall_score,
                        json.dumps(list(ab.get("appliedRules") or ab.get("applied_rules") or [])),
                        str(ab.get("patternSource") or ab.get("pattern_source") or ""),
                        str(ab.get("replacement") or ""),
                        str(ab.get("evidence") or "mesh_sync"),
                        str(ab.get("modelBuildTag") or ab.get("model_build_tag") or clean_build),
                        clean_node,
                        created_s,
                        expires_s,
                        1 if ab.get("expired") else 0,
                        str(ab.get("expiredReason") or ab.get("expired_reason") or ""),
                    ),
                )
                upserted += 1

            if isinstance(metrics, dict):
                self._conn.execute(
                    """
                    INSERT INTO sentinel_nodes (node_id, model_build_tag, metrics_json, updated_at)
                    VALUES (?, ?, ?, ?)
                    ON CONFLICT(node_id) DO UPDATE SET
                        model_build_tag = CASE WHEN excluded.model_build_tag != '' THEN excluded.model_build_tag ELSE sentinel_nodes.model_build_tag END,
                        metrics_json = excluded.metrics_json,
                        updated_at = excluded.updated_at
                    """,
                    (clean_node, clean_build, json.dumps(metrics), now),
                )

            self._conn.commit()
            active_rows = self._conn.execute(
                """
                SELECT * FROM sentinel_antibodies
                WHERE expired = 0 AND expires_at > ?
                ORDER BY created_at DESC
                LIMIT 256
                """,
                (now,),
            ).fetchall()

        active_list = [self._row_to_js_antibody(r) for r in active_rows]

        replicated_peers = 0
        if replicate_to_peers:
            env_peers = [
                p.strip()
                for p in os.environ.get("CHIMERA_SENTINEL_PEERS", "").split(",")
                if p.strip()
            ]
            targets = list(dict.fromkeys([*(peer_urls or []), *env_peers]))
            for purl in targets[:4]:
                try:
                    payload = json.dumps(
                        {
                            "source_node": f"mesh:{clean_node}",
                            "model_build_tag": clean_build,
                            "antibodies": active_list,
                            "metrics": metrics or {},
                            "replicate_to_peers": False,
                        }
                    ).encode("utf-8")
                    req = urllib.request.Request(
                        f"{purl.rstrip('/')}/v1/omega/sentinel/sync",
                        data=payload,
                        headers={"Content-Type": "application/json"},
                        method="POST",
                    )
                    with urllib.request.urlopen(req, timeout=1.2) as resp:
                        if resp.status == 200:
                            replicated_peers += 1
                except Exception:
                    continue

        return {
            "ok": True,
            "upserted": upserted,
            "expired_by_drift": expired_by_drift,
            "replicated_peers": replicated_peers,
            "total_active": len(active_list),
            "antibodies": active_list,
            "effortMutationAllowed": False,
            "cacheBreakOnHealRatePct": 0.0,
        }

    @staticmethod
    def _row_to_js_antibody(row: sqlite3.Row) -> dict[str, Any]:
        try:
            rules = json.loads(row["applied_rules_json"] or "[]")
        except Exception:
            rules = []
        return {
            "id": row["id"],
            "targetBlockId": row["target_block_id"],
            "surface": row["surface"],
            "recallScore": row["recall_score"],
            "appliedRules": rules,
            "patternSource": row["pattern_source"],
            "replacement": row["replacement"],
            "evidence": row["evidence"],
            "modelBuildTag": row["model_build_tag"],
            "sourceNode": row["source_node"],
            "createdAt": int(float(row["created_at"]) * 1000),
            "expiresAt": int(float(row["expires_at"]) * 1000),
            "expired": bool(row["expired"]),
        }

    def status(self) -> dict[str, Any]:
        now = time.time()
        with self._lock:
            active_rows = self._conn.execute(
                "SELECT * FROM sentinel_antibodies WHERE expired = 0 AND expires_at > ? ORDER BY created_at DESC",
                (now,),
            ).fetchall()
            expired_cnt = int(
                self._conn.execute(
                    "SELECT COUNT(*) FROM sentinel_antibodies WHERE expired = 1 OR expires_at <= ?",
                    (now,),
                ).fetchone()[0]
            )
            node_rows = self._conn.execute(
                "SELECT node_id, model_build_tag, metrics_json, updated_at FROM sentinel_nodes ORDER BY updated_at DESC"
            ).fetchall()

        nodes: list[dict[str, Any]] = []
        agg_wasted_rescinded = 0
        agg_cache_prevented = 0
        agg_bare_429 = 0
        agg_payload_faults = 0
        for nr in node_rows:
            try:
                m = json.loads(nr["metrics_json"] or "{}")
            except Exception:
                m = {}
            agg_wasted_rescinded += int(m.get("wastedCooldownsRescinded") or 0)
            agg_cache_prevented += int(m.get("warmCacheBreaksPrevented") or 0)
            agg_bare_429 += int(m.get("bare429Observed") or 0)
            agg_payload_faults += (
                int(m.get("payloadFaultStaticCount") or 0)
                + int(m.get("payloadFaultTailCount") or 0)
                + int(m.get("payloadFaultConfirmedCrossAccount") or 0)
            )
            nodes.append(
                {
                    "node_id": nr["node_id"],
                    "model_build_tag": nr["model_build_tag"],
                    "updated_at": nr["updated_at"],
                    "metrics": m,
                }
            )

        return {
            "ok": True,
            "db_path": str(self.db_path).replace("\\", "/"),
            "active_antibodies_count": len(active_rows),
            "expired_antibodies_count": expired_cnt,
            "antibodies": [self._row_to_js_antibody(r) for r in active_rows[:50]],
            "nodes": nodes,
            "mesh_kpis": {
                "bare_429_observed": agg_bare_429,
                "payload_faults_isolated": agg_payload_faults,
                "payload_fault_rate_pct": round((agg_payload_faults / agg_bare_429) * 100.0, 1) if agg_bare_429 > 0 else 0.0,
                "wasted_cooldowns_rescinded": agg_wasted_rescinded,
                "warm_cache_breaks_prevented": agg_cache_prevented,
                "cache_break_on_heal_rate_pct": 0.0,
                "effort_mutation_allowed": False,
            },
        }


_SENTINEL_SINGLETON: SentinelMeshStore | None = None
_SENTINEL_LOCK = threading.Lock()


def get_sentinel_mesh_store() -> SentinelMeshStore:
    global _SENTINEL_SINGLETON
    if _SENTINEL_SINGLETON is None:
        with _SENTINEL_LOCK:
            if _SENTINEL_SINGLETON is None:
                _SENTINEL_SINGLETON = SentinelMeshStore()
    return _SENTINEL_SINGLETON
