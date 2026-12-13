#!/usr/bin/env python3
"""CHIMERA S4: Windows -> svhome Kioxia 64GB USB Cold-Tiering + Auto-Phoenix SoulCrystals.

Safely archives COLD (> min_age_days old, NEVER touching active/recent sessions or the
protected conversation ID list) Antigravity `conversations/`, `brain/`, and Codex `sessions/`
to svhome's 64GB Kioxia USB Organ (`/mnt/chimera-organ/win_agent_vault/`):
  1. Distills each archived item into a `<= 2 KB` Auto-Phoenix local SoulCrystal in
     `~/.chimera/phoenix_crystals/` so agents retain instant `< 1 ms` recall.
  2. Streams compressed `.tar.gz` bundles over LAN SSH directly to `/mnt/chimera-organ/win_agent_vault/`
     with end-to-end SHA-256 verification.
  3. ONLY prunes local cold files AFTER exact remote SHA-256 attestation passes (unless `--dry-run`).
  4. Runs safe SQLite `PRAGMA wal_checkpoint(TRUNCATE); PRAGMA optimize;` on Codex DBs when unlocked.
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import shutil
import sqlite3
import subprocess
import tarfile
import time
from pathlib import Path
from typing import Any

REMOTE_VAULT = "/mnt/chimera-organ/win_agent_vault"


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _dir_size_bytes(p: Path) -> int:
    if p.is_file():
        try:
            return p.stat().st_size
        except OSError:
            return 0
    total = 0
    for root, _, files in os.walk(p):
        for fn in files:
            try:
                total += os.path.getsize(os.path.join(root, fn))
            except OSError:
                pass
    return total


def _latest_mtime(p: Path) -> float:
    try:
        mt = p.stat().st_mtime
    except OSError:
        return time.time()
    if p.is_dir():
        for root, _, files in os.walk(p):
            for fn in files[:200]:
                try:
                    fmt = os.path.getmtime(os.path.join(root, fn))
                    if fmt > mt:
                        mt = fmt
                except OSError:
                    pass
    return mt


def _distill_soul_crystal(item_path: Path, kind: str, size_bytes: int, remote_archive: str) -> dict[str, Any]:
    """Create a <= 2 KB Phoenix SoulCrystal summary preserving searchable metadata."""
    snippets: list[str] = []
    if item_path.is_dir():
        for md in sorted(item_path.glob("*.md"))[:3]:
            try:
                txt = md.read_text(encoding="utf-8", errors="ignore")[:300].strip()
                if txt:
                    snippets.append(f"{md.name}: {txt[:220]}")
            except OSError:
                pass
        files_sample = [f.name for f in sorted(item_path.iterdir())[:10]]
    else:
        files_sample = [item_path.name]
        if item_path.suffix.lower() in (".jsonl", ".json", ".md", ".txt"):
            try:
                txt = item_path.read_text(encoding="utf-8", errors="ignore")[:300].strip()
                if txt:
                    snippets.append(txt[:240])
            except OSError:
                pass

    crystal = {
        "schema": "chimera.phoenix_crystal.v1",
        "kind": kind,
        "id": item_path.name,
        "orig_path": str(item_path),
        "orig_bytes": size_bytes,
        "archived_to": f"svhome:{remote_archive}",
        "archived_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "files_sample": files_sample,
        "snippets": snippets[:3],
    }
    raw = json.dumps(crystal, ensure_ascii=False)
    if len(raw.encode("utf-8")) > 1950:
        crystal["snippets"] = [s[:120] for s in snippets[:2]]
    return crystal


def _stream_tar_gz_to_svhome(items: list[Path], base_dir: Path, remote_name: str, ssh_host: str = "svhome") -> dict[str, Any]:
    """Pack items into in-memory/temp .tar.gz, upload to svhome USB organ, verify SHA-256."""
    buf_path = Path(os.environ.get("TEMP", ".")) / f".chimera_tier_{remote_name}"
    try:
        raw_bytes = 0
        with tarfile.open(buf_path, "w:gz", compresslevel=3) as tf:
            for item in items:
                raw_bytes += _dir_size_bytes(item)
                arcname = str(item.relative_to(base_dir)).replace("\\", "/")
                tf.add(item, arcname=arcname)
        gz_bytes = buf_path.stat().st_size
        h = hashlib.sha256()
        with open(buf_path, "rb") as f:
            while True:
                chunk = f.read(262144)
                if not chunk:
                    break
                h.update(chunk)
        local_sha = h.hexdigest()

        remote_path = f"{REMOTE_VAULT}/{remote_name}"
        t0 = time.perf_counter()
        # Stream over SSH + atomic write + sha256sum verification on svhome
        remote_cmd = (
            f"mkdir -p {REMOTE_VAULT} && "
            f"cat > {remote_path}.tmp && "
            f"mv -f {remote_path}.tmp {remote_path} && "
            f"sha256sum {remote_path} | awk '{{print $1}}'"
        )
        with open(buf_path, "rb") as fin:
            proc = subprocess.run(
                ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8", ssh_host, remote_cmd],
                stdin=fin,
                capture_output=True,
                timeout=300,
            )
        dt_s = max(1e-3, time.perf_counter() - t0)
        remote_sha = proc.stdout.decode("utf-8", errors="ignore").strip().splitlines()
        remote_sha_str = remote_sha[-1].strip() if remote_sha else ""
        verified = proc.returncode == 0 and remote_sha_str == local_sha
        return {
            "ok": verified,
            "remote_path": remote_path,
            "items_count": len(items),
            "raw_mb": round(raw_bytes / 1048576.0, 2),
            "gz_mb": round(gz_bytes / 1048576.0, 2),
            "compression_ratio": round(raw_bytes / max(1, gz_bytes), 2),
            "local_sha256": local_sha,
            "remote_sha256": remote_sha_str,
            "upload_mbps": round((gz_bytes / 1048576.0) / dt_s, 2),
            "elapsed_s": round(dt_s, 2),
            "stderr": proc.stderr.decode("utf-8", errors="ignore").strip()[:200],
        }
    finally:
        try:
            buf_path.unlink(missing_ok=True)
        except OSError:
            pass


def optimize_codex_sqlites(codex_dir: Path) -> list[dict[str, Any]]:
    """Run safe WAL checkpoint + PRAGMA optimize on unlocked Codex SQLite databases."""
    results: list[dict[str, Any]] = []
    for name in ("thread_history_1.sqlite", "logs_2.sqlite", "state_5.sqlite", "memories_1.sqlite"):
        db = codex_dir / name
        if not db.is_file():
            continue
        before_mb = round(db.stat().st_size / 1048576.0, 2)
        wal = codex_dir / f"{name}-wal"
        wal_before = round(wal.stat().st_size / 1048576.0, 2) if wal.is_file() else 0.0
        try:
            con = sqlite3.connect(str(db), timeout=2.0)
            cp = con.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
            con.execute("PRAGMA optimize")
            con.commit()
            con.close()
            after_mb = round(db.stat().st_size / 1048576.0, 2)
            wal_after = round(wal.stat().st_size / 1048576.0, 2) if wal.is_file() else 0.0
            results.append({
                "db": name,
                "ok": True,
                "before_mb": before_mb,
                "after_mb": after_mb,
                "wal_before_mb": wal_before,
                "wal_after_mb": wal_after,
                "checkpoint": list(cp) if cp else [],
            })
        except Exception as exc:
            results.append({"db": name, "ok": False, "before_mb": before_mb, "error": str(exc)[:120]})
    return results


def run_cold_tiering(
    *,
    min_age_days: float = 7.0,
    max_mb_per_run: float = 1500.0,
    protect_ids: set[str] | None = None,
    dry_run: bool = True,
    prune_after_verify: bool = False,
) -> dict[str, Any]:
    home = Path.home()
    agy_dir = home / ".gemini" / "antigravity"
    codex_dir = home / ".codex"
    crystals_dir = home / ".chimera" / "phoenix_crystals"
    catalog_path = home / ".chimera" / "svhome_cold_catalog.json"
    crystals_dir.mkdir(parents=True, exist_ok=True)

    protect = set(protect_ids or set())
    cutoff = time.time() - (float(min_age_days) * 86400.0)
    max_bytes = int(max_mb_per_run * 1048576)

    targets = [
        ("agy_conversations", agy_dir / "conversations"),
        ("agy_brain", agy_dir / "brain"),
        ("codex_sessions", codex_dir / "sessions"),
    ]

    summary: dict[str, Any] = {
        "ok": True,
        "dry_run": dry_run,
        "prune_after_verify": prune_after_verify,
        "min_age_days": min_age_days,
        "tiers": [],
        "total_candidates_mb": 0.0,
        "total_archived_raw_mb": 0.0,
        "total_archived_gz_mb": 0.0,
        "total_pruned_mb": 0.0,
        "crystals_written": 0,
    }

    catalog = json.loads(catalog_path.read_text(encoding="utf-8")) if catalog_path.is_file() else {"schema": "chimera.cold_catalog.v1", "bundles": []}
    budget_left = max_bytes
    ts_tag = time.strftime("%Y%m%d_%H%M%S")

    for kind, base_dir in targets:
        if not base_dir.is_dir():
            continue
        cold_items: list[tuple[float, int, Path]] = []
        if kind == "codex_sessions":
            # Walk individual rollout files so current/recent sessions inside nested YYYY/MM/DD dirs stay untouched
            entries_iter = [f for f in base_dir.rglob("*") if f.is_file() and f.suffix.lower() in (".jsonl", ".json", ".log")]
        else:
            entries_iter = list(base_dir.iterdir())
        for entry in entries_iter:
            if any(pid and pid in str(entry) for pid in protect):
                continue
            mt = _latest_mtime(entry)
            if mt < cutoff:
                sz = _dir_size_bytes(entry)
                if sz > 0:
                    cold_items.append((mt, sz, entry))
        # Oldest first
        cold_items.sort(key=lambda x: x[0])
        chosen: list[tuple[int, Path]] = []
        chosen_bytes = 0
        for _, sz, ep in cold_items:
            if chosen_bytes + sz <= budget_left or not chosen:
                if sz <= budget_left:
                    chosen.append((sz, ep))
                    chosen_bytes += sz
                    budget_left -= sz

        tier_rec: dict[str, Any] = {
            "kind": kind,
            "cold_found": len(cold_items),
            "cold_found_mb": round(sum(x[1] for x in cold_items) / 1048576.0, 2),
            "selected_count": len(chosen),
            "selected_mb": round(chosen_bytes / 1048576.0, 2),
        }
        summary["total_candidates_mb"] = round(summary["total_candidates_mb"] + tier_rec["cold_found_mb"], 2)

        if chosen and not dry_run:
            remote_name = f"{kind}_{ts_tag}.tar.gz"
            up = _stream_tar_gz_to_svhome([p for _, p in chosen], base_dir, remote_name)
            tier_rec["upload"] = up
            if up.get("ok"):
                summary["total_archived_raw_mb"] = round(summary["total_archived_raw_mb"] + up["raw_mb"], 2)
                summary["total_archived_gz_mb"] = round(summary["total_archived_gz_mb"] + up["gz_mb"], 2)
                # Write <= 2 KB SoulCrystals locally
                for sz, ep in chosen:
                    cry = _distill_soul_crystal(ep, kind, sz, up["remote_path"])
                    cfile = crystals_dir / f"{kind}__{ep.name[:64]}.json"
                    cfile.write_text(json.dumps(cry, ensure_ascii=False, indent=2), encoding="utf-8")
                    summary["crystals_written"] += 1
                catalog["bundles"].append({
                    "kind": kind,
                    "remote_path": up["remote_path"],
                    "sha256": up["local_sha256"],
                    "raw_mb": up["raw_mb"],
                    "gz_mb": up["gz_mb"],
                    "items": [ep.name for _, ep in chosen],
                    "archived_at": ts_tag,
                })
                if prune_after_verify:
                    pruned_b = 0
                    pruned_n = 0
                    for sz, ep in chosen:
                        try:
                            if ep.is_dir():
                                shutil.rmtree(ep)
                            else:
                                ep.unlink()
                            pruned_b += sz
                            pruned_n += 1
                        except OSError:
                            pass
                    tier_rec["pruned_count"] = pruned_n
                    tier_rec["pruned_mb"] = round(pruned_b / 1048576.0, 2)
                    summary["total_pruned_mb"] = round(summary["total_pruned_mb"] + tier_rec["pruned_mb"], 2)
            else:
                summary["ok"] = False
        summary["tiers"].append(tier_rec)

    if not dry_run:
        catalog_path.write_text(json.dumps(catalog, ensure_ascii=False, indent=2), encoding="utf-8")
    summary["sqlite_optimize"] = optimize_codex_sqlites(codex_dir)
    return summary


def main() -> int:
    ap = argparse.ArgumentParser(description="Archive cold Windows agent state to svhome Kioxia USB Organ.")
    ap.add_argument("--min-age-days", type=float, default=7.0)
    ap.add_argument("--max-mb", type=float, default=1500.0)
    ap.add_argument("--protect", action="append", default=[])
    ap.add_argument("--apply", action="store_true", help="Upload archives and write Phoenix crystals")
    ap.add_argument("--prune", action="store_true", help="Prune local cold items ONLY after SHA-256 verify on svhome")
    args = ap.parse_args()
    res = run_cold_tiering(
        min_age_days=args.min_age_days,
        max_mb_per_run=args.max_mb,
        protect_ids=set(args.protect),
        dry_run=not args.apply,
        prune_after_verify=bool(args.apply and args.prune),
    )
    print(json.dumps(res, indent=2))
    return 0 if res.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
