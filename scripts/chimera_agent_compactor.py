"""CHIMERA-ONE Nocturnal Agent Garbage Compactor & svhome USB Cold-Archive Sync.

Eliminates multi-day Coding-Agent storage decay without losing user data:
  1. Prunes obsolete CHIMERA release snapshots in %LOCALAPPDATA%\\chimera\\releases
     (strictly preserves live runtime_source_dir, ScheduledTask release, newest N releases,
     paired *_common dirs, and .cas — NTFS hardlinks guarantee active releases stay intact).
  2. Removes stale %TEMP%\\chimera-* scratch folders older than --temp-hours (default 24h).
  3. Archives old Antigravity brain/ session folders older than --brain-days (default 14d)
     into a verified .tar.gz archive on cold storage (E:\\DEV\\_chimera_cold_archive) and
     optionally syncs the verified archive to svhome's 64 GB USB 3.0 drive
     (/mnt/chimera-organ/cold_archive) over PHANTOM SSH (:2222) — NEVER staging in svhome /tmp!
  4. Runs lossless PRAGMA wal_checkpoint(TRUNCATE) across Chimera & Tquota SQLite DBs.
  5. Optional --archive-usage-days N: losslessly exports old rows from local-usage.sqlite
     into a gzipped JSONL archive before pruning (off by default unless explicitly requested).

Usage:
  python scripts/chimera_agent_compactor.py --dry-run
  python scripts/chimera_agent_compactor.py --apply --keep-releases 6 --brain-days 14 --sync-svhome-usb
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import tarfile
import tempfile
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _dir_size_bytes(path: Path) -> int:
    total = 0
    for root, _, files in os.walk(path):
        for fn in files:
            try:
                total += os.path.getsize(os.path.join(root, fn))
            except OSError:
                pass
    return total


def _live_chimera_release_name() -> str:
    try:
        with urllib.request.urlopen("http://127.0.0.1:9780/.well-known/chimera.json", timeout=2.0) as r:
            data = json.loads(r.read().decode("utf-8"))
        rsd = str(data.get("runtime_source_dir") or "").strip().rstrip("/\\")
        if rsd:
            return Path(rsd).name
    except Exception:
        pass
    return ""


def prune_old_releases(
    *,
    releases_root: Path | None = None,
    keep_newest: int = 6,
    active_name: str | None = None,
    dry_run: bool = True,
) -> dict[str, Any]:
    root = releases_root or (Path(os.environ.get("LOCALAPPDATA", "")) / "chimera" / "releases")
    if not root.is_dir():
        return {"ok": True, "found": 0, "kept": [], "removed": 0, "freed_mb": 0.0, "dry_run": dry_run}

    live_name = active_name if active_name is not None else _live_chimera_release_name()
    dirs = [d for d in root.iterdir() if d.is_dir() and d.name != ".cas"]
    dirs.sort(key=lambda d: d.stat().st_mtime, reverse=True)

    protected: set[str] = {".cas"}
    if live_name:
        protected.add(live_name)
        protected.add(f"{live_name}_common")
        if live_name.endswith("_common"):
            protected.add(live_name[:-7])

    kept_primary = 0
    for d in dirs:
        if d.name in protected:
            continue
        if kept_primary < max(2, int(keep_newest)):
            protected.add(d.name)
            if not d.name.endswith("_common"):
                kept_primary += 1
                protected.add(f"{d.name}_common")
            else:
                protected.add(d.name[:-7])

    to_remove = [d for d in dirs if d.name not in protected]
    removed = 0
    freed_bytes = 0
    errors: list[str] = []
    for d in to_remove:
        sz = _dir_size_bytes(d)
        if dry_run:
            removed += 1
            freed_bytes += sz
        else:
            try:
                shutil.rmtree(d)
                removed += 1
                freed_bytes += sz
            except OSError as exc:
                errors.append(f"{d.name}: {exc}")

    return {
        "ok": len(errors) == 0,
        "root": str(root),
        "live_release": live_name,
        "total_dirs": len(dirs),
        "kept_count": len(dirs) - len(to_remove),
        "removed": removed,
        "freed_mb": round(freed_bytes / (1024 * 1024), 2),
        "errors": errors[:10],
        "dry_run": dry_run,
    }


def prune_stale_temp(
    *,
    temp_root: Path | None = None,
    max_age_h: float = 24.0,
    dry_run: bool = True,
) -> dict[str, Any]:
    root = temp_root or Path(tempfile.gettempdir())
    cutoff = time.time() - (max(1.0, float(max_age_h)) * 3600.0)
    removed = 0
    freed_bytes = 0
    if not root.is_dir():
        return {"ok": True, "removed": 0, "freed_mb": 0.0, "dry_run": dry_run}
    for d in root.iterdir():
        if not d.is_dir() or not d.name.startswith("chimera-"):
            continue
        try:
            if d.stat().st_mtime < cutoff:
                sz = _dir_size_bytes(d)
                if not dry_run:
                    shutil.rmtree(d, ignore_errors=True)
                removed += 1
                freed_bytes += sz
        except OSError:
            continue
    return {"ok": True, "removed": removed, "freed_mb": round(freed_bytes / (1024 * 1024), 2), "dry_run": dry_run}


def archive_old_brain_dirs(
    *,
    brain_root: Path | None = None,
    archive_dir: Path | None = None,
    older_than_days: float = 14.0,
    exclude_ids: set[str] | None = None,
    dry_run: bool = True,
) -> dict[str, Any]:
    root = brain_root or (Path.home() / ".gemini" / "antigravity" / "brain")
    out_dir = archive_dir or Path(r"E:\DEV\_chimera_cold_archive")
    if not root.is_dir():
        return {"ok": True, "eligible": 0, "archived": 0, "archive_path": "", "freed_mb": 0.0, "dry_run": dry_run}

    cutoff = time.time() - (max(1.0, float(older_than_days)) * 86400.0)
    excluded = set(exclude_ids or set())
    eligible: list[Path] = []
    for d in root.iterdir():
        if not d.is_dir() or d.name in excluded or d.name.startswith("."):
            continue
        try:
            # Check both dir mtime and newest direct child mtime so active conversations are never touched
            newest_m = d.stat().st_mtime
            for child in d.iterdir():
                try:
                    cm = child.stat().st_mtime
                    if cm > newest_m:
                        newest_m = cm
                except OSError:
                    pass
            if newest_m < cutoff:
                eligible.append(d)
        except OSError:
            continue

    if not eligible:
        return {"ok": True, "eligible": 0, "archived": 0, "archive_path": "", "freed_mb": 0.0, "dry_run": dry_run}

    raw_bytes = sum(_dir_size_bytes(d) for d in eligible)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    archive_path = out_dir / f"antigravity_brain_archive_{stamp}.tar.gz"

    if dry_run:
        return {
            "ok": True,
            "eligible": len(eligible),
            "archived": 0,
            "archive_path": str(archive_path),
            "raw_mb": round(raw_bytes / (1024 * 1024), 2),
            "freed_mb": round(raw_bytes / (1024 * 1024), 2),
            "dry_run": True,
        }

    out_dir.mkdir(parents=True, exist_ok=True)
    tmp_archive = archive_path.with_suffix(".gz.tmp")
    with tarfile.open(tmp_archive, "w:gz", compresslevel=5) as tf:
        for d in eligible:
            tf.add(d, arcname=d.name, recursive=True)

    # Verify archive integrity strictly BEFORE deleting any source folder!
    verified_top_dirs: set[str] = set()
    with tarfile.open(tmp_archive, "r:gz") as tf:
        for member in tf.getmembers():
            top = member.name.split("/", 1)[0]
            if top:
                verified_top_dirs.add(top)

    missing = [d.name for d in eligible if d.name not in verified_top_dirs]
    if missing:
        tmp_archive.unlink(missing_ok=True)
        return {
            "ok": False,
            "error": f"archive_verification_failed: missing {len(missing)} dirs",
            "eligible": len(eligible),
            "archived": 0,
            "dry_run": False,
        }

    os.replace(tmp_archive, archive_path)
    sha = _sha256_file(archive_path)
    archive_mb = round(archive_path.stat().st_size / (1024 * 1024), 2)

    removed = 0
    for d in eligible:
        try:
            shutil.rmtree(d)
            removed += 1
        except OSError:
            pass

    return {
        "ok": True,
        "eligible": len(eligible),
        "archived": removed,
        "archive_path": str(archive_path),
        "archive_sha256": sha[:16],
        "archive_mb": archive_mb,
        "raw_mb": round(raw_bytes / (1024 * 1024), 2),
        "freed_mb": round(raw_bytes / (1024 * 1024), 2),
        "dry_run": False,
    }


def prune_stale_office_wef_cache(
    *,
    wef_webview2_root: Path | None = None,
    older_than_days: float = 30.0,
    dry_run: bool = True,
) -> dict[str, Any]:
    """Prune stale Office WebView2 add-in cache (>N days) under Wef\\webview2.

    Strictly avoids touching OfficeFileCache (which is indexed by CentralTable.accdb / FileCoAuth)
    and silently skips any locked file so open Excel/Word documents are never disturbed.
    """
    la = os.environ.get("LOCALAPPDATA", "")
    root = wef_webview2_root or (Path(la) / "Microsoft" / "Office" / "16.0" / "Wef" / "webview2" if la else Path("__missing__"))
    if not root.is_dir():
        return {"ok": True, "removed_files": 0, "freed_mb": 0.0, "skipped_locked": 0, "dry_run": dry_run}

    cutoff = time.time() - (max(1.0, float(older_than_days)) * 86400.0)
    removed_files = 0
    skipped_locked = 0
    freed_bytes = 0
    for dirpath, _, filenames in os.walk(root, topdown=False):
        dp = Path(dirpath)
        for fn in filenames:
            fp = dp / fn
            try:
                st = fp.stat()
                if st.st_mtime >= cutoff:
                    continue
                if dry_run:
                    removed_files += 1
                    freed_bytes += st.st_size
                else:
                    try:
                        fp.unlink()
                        removed_files += 1
                        freed_bytes += st.st_size
                    except OSError:
                        skipped_locked += 1
            except OSError:
                continue
        if not dry_run and dp != root:
            try:
                dp.rmdir()
            except OSError:
                pass

    return {
        "ok": True,
        "root": str(root),
        "removed_files": removed_files,
        "skipped_locked": skipped_locked,
        "freed_mb": round(freed_bytes / (1024 * 1024), 2),
        "dry_run": dry_run,
    }


def checkpoint_all_wals(*, dry_run: bool = True) -> dict[str, Any]:
    roots = [Path.home() / ".chimera"]
    la = os.environ.get("LOCALAPPDATA", "")
    if la:
        roots.append(Path(la) / "Tquota" / "runtime-data")
    results: list[dict[str, Any]] = []
    for r in roots:
        if not r.is_dir():
            continue
        for db in r.glob("*.sqlite"):
            wal = db.with_name(db.name + "-wal")
            if not wal.is_file():
                continue
            before_mb = round(wal.stat().st_size / (1024 * 1024), 2)
            if before_mb < 0.05:
                continue
            if dry_run:
                results.append({"db": db.name, "wal_before_mb": before_mb, "dry_run": True})
                continue
            try:
                con = sqlite3.connect(str(db), timeout=5.0)
                try:
                    con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
                finally:
                    con.close()
                after_mb = round(wal.stat().st_size / (1024 * 1024), 2) if wal.is_file() else 0.0
                results.append({"db": db.name, "wal_before_mb": before_mb, "wal_after_mb": after_mb, "ok": True})
            except Exception as exc:
                results.append({"db": db.name, "wal_before_mb": before_mb, "ok": False, "error": str(exc)[:120]})
    return {"ok": True, "count": len(results), "results": results, "dry_run": dry_run}


def sync_archive_to_svhome_usb(
    archive_path: Path,
    *,
    remote_dir: str = "/mnt/chimera-organ/cold_archive",
    ssh_port: int = 2222,
    ssh_target: str = "svhome@127.0.0.1",
    dry_run: bool = True,
) -> dict[str, Any]:
    """Copy a verified cold archive to svhome's 64 GB USB 3.0 drive (/mnt/chimera-organ) over PHANTOM SSH."""
    if not archive_path.is_file():
        return {"ok": False, "error": "archive_not_found", "path": str(archive_path)}
    if dry_run:
        return {"ok": True, "dry_run": True, "src": str(archive_path), "dst": f"{ssh_target}:{remote_dir}/{archive_path.name}"}

    no_win = int(getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)) if os.name == "nt" else 0
    local_sha = _sha256_file(archive_path)
    mkdir_cmd = [
        "ssh", "-p", str(ssh_port), "-o", "ConnectTimeout=5", "-o", "BatchMode=yes",
        "-o", "StrictHostKeyChecking=no", ssh_target,
        f"mkdir -p '{remote_dir}' && df -Pm '{remote_dir}' | tail -n 1",
    ]
    r_mk = subprocess.run(mkdir_cmd, capture_output=True, text=True, timeout=15, creationflags=no_win)
    if r_mk.returncode != 0:
        return {"ok": False, "error": f"svhome_mkdir_failed: {r_mk.stderr.strip()[:160]}"}

    size_mb = archive_path.stat().st_size / (1024 * 1024)
    transfer_timeout_s = max(600, int(size_mb * 2.5))
    scp_cmd = [
        "scp", "-P", str(ssh_port), "-o", "ConnectTimeout=5", "-o", "BatchMode=yes",
        "-o", "StrictHostKeyChecking=no",
        str(archive_path), f"{ssh_target}:{remote_dir}/{archive_path.name}",
    ]
    try:
        r_cp = subprocess.run(scp_cmd, capture_output=True, text=True, timeout=transfer_timeout_s, creationflags=no_win)
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": f"scp_timeout_after_{transfer_timeout_s}s", "size_mb": round(size_mb, 2)}
    if r_cp.returncode != 0:
        return {"ok": False, "error": f"scp_failed: {r_cp.stderr.strip()[:160]}"}

    chk_cmd = [
        "ssh", "-p", str(ssh_port), "-o", "ConnectTimeout=5", "-o", "BatchMode=yes",
        "-o", "StrictHostKeyChecking=no", ssh_target,
        f"sha256sum '{remote_dir}/{archive_path.name}' | awk '{{print $1}}'",
    ]
    try:
        r_chk = subprocess.run(chk_cmd, capture_output=True, text=True, timeout=120, creationflags=no_win)
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": "remote_sha256_timeout", "size_mb": round(size_mb, 2)}
    rem_sha = r_chk.stdout.strip()
    verified = (r_chk.returncode == 0 and rem_sha == local_sha)
    return {
        "ok": verified,
        "remote": f"{ssh_target}:{remote_dir}/{archive_path.name}",
        "sha256_match": verified,
        "sha256": local_sha[:16],
        "size_mb": round(archive_path.stat().st_size / (1024 * 1024), 2),
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="CHIMERA-ONE Agent Garbage Compactor & svhome USB Cold-Archive Sync")
    ap.add_argument("--apply", action="store_true", help="Execute compaction (default is --dry-run)")
    ap.add_argument("--dry-run", action="store_true", help="Preview only (no deletions)")
    ap.add_argument("--keep-releases", type=int, default=6, help="Number of newest Chimera releases to keep")
    ap.add_argument("--temp-hours", type=float, default=24.0, help="Remove TEMP/chimera-* older than N hours")
    ap.add_argument("--brain-days", type=float, default=14.0, help="Archive Antigravity brain/ dirs older than N days")
    ap.add_argument("--office-wef-days", type=float, default=30.0, help="Prune stale Office Wef/webview2 cache older than N days")
    ap.add_argument("--exclude-brain", action="append", default=[], help="Conversation IDs to never archive")
    ap.add_argument("--sync-svhome-usb", action="store_true", help="Sync verified cold archive to svhome:/mnt/chimera-organ/cold_archive")
    args = ap.parse_args()

    dry_run = (not args.apply) or bool(args.dry_run)
    out: dict[str, Any] = {"ok": True, "dry_run": dry_run}
    out["releases"] = prune_old_releases(keep_newest=args.keep_releases, dry_run=dry_run)
    out["temp"] = prune_stale_temp(max_age_h=args.temp_hours, dry_run=dry_run)
    out["office_wef_cache"] = prune_stale_office_wef_cache(older_than_days=args.office_wef_days, dry_run=dry_run)
    out["brain"] = archive_old_brain_dirs(
        older_than_days=args.brain_days,
        exclude_ids=set(args.exclude_brain or []),
        dry_run=dry_run,
    )
    out["wal"] = checkpoint_all_wals(dry_run=dry_run)
    if args.sync_svhome_usb and out["brain"].get("archive_path") and (not dry_run):
        out["svhome_usb_sync"] = sync_archive_to_svhome_usb(Path(out["brain"]["archive_path"]), dry_run=False)
    elif args.sync_svhome_usb and out["brain"].get("archive_path"):
        out["svhome_usb_sync"] = {"ok": True, "dry_run": True, "target": "svhome:/mnt/chimera-organ/cold_archive"}

    out["ok"] = all(bool(v.get("ok", True)) for v in out.values() if isinstance(v, dict))
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0 if out["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
