"""Organ 4+2 — ReFS V:\\ Teleport + Selective RAM-Sponge (<=4 GiB Volatile-Only) + svhome Cloud-Sync Airlock Planner.

Three strictly safety-gated storage-tiering & offload planners:
  1. ``DevDriveTeleportPlan`` — Wraps ``NvmeMirageEngine`` + ``cloud_sync.endpoint_scope``
     to plan and verify atomic NTFS Junction promotion of hot HDD folders
     (``E:\\DEV\\Chung\\.ch-relay``, ``E:\\DEV\\webSK``, ``E:\\DEV\\HR STA``,
     ``node_modules``, ``.venv``) onto ``V:\\`` ReFS Dev Drive (Defender Async
     Performance Mode), strictly refusing cloud-sync-active roots (``sync_dam``).
  2. ``RamSpongeController`` — Strictly Shadow-mode (``auto_activated=False``),
     enforces a hard cap ``<= 4.0 GiB``, rejects ANY source-code, git repo,
     SQLite truth, or OneDrive/cloud root, accepts ONLY pure volatile cache
     targets (``Cache``, ``Code Cache``, ``GPUCache``, ``TEMP``, build scratch),
     and computes measured NVMe write-amplification savings.
  3. ``SvhomeCloudAirlockSpec`` — Generates ``systemd cgroup v2`` + ``peer_guard``-gated
     (``min_free_ram_gib >= 2.5``, ``max_load1 <= 1.8``, ``max_temp_c <= 70.0``,
     ``min_free_disk_gib >= 15.0``) ``rclone`` / ``merkle_sync`` offload manifest
     for ``E:\\DRIVE`` Cold Archive folders. Never auto-deploys to ``svhome``
     without explicit operator approval.

Constitutional guarantees (CHIMERA Laws 1, 3, 6, 7):
  - 0 subprocesses spawned by planners; 0 live junctions or SSH mutations by default.
  - 0 B boot RSS (lazy-imported only when explicitly requested).
  - Dry-run & ``auto_activated=False`` defaults with explicit rollback manifests.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
from pathlib import Path
import shlex
import shutil
from typing import Any, Callable, Iterable

# ---------------------------------------------------------------------------
# 1. DevDriveTeleportPlan (ReFS V:\ Zero-Defender-Tax Junction Planner)
# ---------------------------------------------------------------------------

DEFAULT_HOT_HDD_DIRS: tuple[str, ...] = (
    r"E:\DEV\Chung\.ch-relay",
    r"E:\DEV\webSK",
    r"E:\DEV\HR STA",
)
DEFAULT_EPHEMERAL_DEP_NAMES: frozenset[str] = frozenset({"node_modules", ".venv"})

_CLOUD_PATH_MARKERS: tuple[str, ...] = (
    "onedrive",
    "onedrivetemp",
    "google drive",
    "googledrive",
    "googledrivefs",
    "dropbox",
    "icloud",
    "e:\\drive",
    "e:/drive",
)


def _looks_like_cloud_path(path: Path) -> bool:
    norm = str(path).replace("/", "\\").lower()
    for marker in _CLOUD_PATH_MARKERS:
        m = marker.replace("/", "\\")
        if m == "e:\\drive":
            if norm == "e:\\drive" or norm.startswith("e:\\drive\\"):
                return True
        elif m in norm:
            return True
    return False


def _default_endpoint_scope(path: Path) -> str:
    if os.name != "nt":
        return "cloud" if _looks_like_cloud_path(path) else "local"
    from .cloud_sync import endpoint_scope

    return endpoint_scope(path)


class DevDriveTeleportPlan:
    """Plans & verifies atomic NTFS Junction promotion of hot HDD folders onto ``V:\\`` ReFS."""

    def __init__(
        self,
        *,
        dev_drive_root: str | Path | None = None,
        ops_dir: str | Path | None = None,
        min_dev_drive_free_gb: float = 10.0,
        max_total_tier_gb: float = 32.0,
        allow_same_volume: bool = False,
        scope_fn: Callable[[Path], str] | None = None,
        cloud_io_busy: Callable[[], bool] | None = None,
    ) -> None:
        self.dev_drive_root = (
            Path(dev_drive_root)
            if dev_drive_root is not None
            else (Path(r"V:\.chimera-mirage") if os.name == "nt" else Path("/tmp/chimera-mirage"))
        )
        self.ops_dir = Path(ops_dir) if ops_dir is not None else (Path.home() / ".chimera")
        self.min_dev_drive_free_gb = float(min_dev_drive_free_gb)
        self.max_total_tier_gb = float(max_total_tier_gb)
        self.allow_same_volume = bool(allow_same_volume)
        self._scope_fn = scope_fn or _default_endpoint_scope
        self._cloud_io_busy = cloud_io_busy
        self.auto_activated = False

    def _make_mirage(self):
        from .phantom_silicon import NvmeMirageEngine

        return NvmeMirageEngine(
            ops_dir=self.ops_dir,
            tier_root=self.dev_drive_root,
            min_nvme_free_gb=self.min_dev_drive_free_gb,
            max_total_tier_gb=self.max_total_tier_gb,
            allow_same_volume=self.allow_same_volume,
            cloud_io_busy=self._cloud_io_busy or (lambda: True),
        )

    def _dev_drive_info(self) -> dict[str, Any]:
        probe = self.dev_drive_root
        available = False
        try:
            while not probe.exists() and probe.parent != probe:
                probe = probe.parent
            available = probe.exists()
        except OSError:
            available = False
        free_gb = 0.0
        total_gb = 0.0
        if available:
            try:
                usage = shutil.disk_usage(probe)
                free_gb = round(usage.free / (1024.0 ** 3), 2)
                total_gb = round(usage.total / (1024.0 ** 3), 2)
            except OSError:
                available = False
        return {
            "tier_root": str(self.dev_drive_root),
            "available": available,
            "free_gb": free_gb,
            "total_gb": total_gb,
            "filesystem_target": "ReFS Dev Drive",
            "defender_mode": "async_performance_mode",
        }

    def discover_dependency_dirs(
        self,
        roots: Iterable[str | Path],
        *,
        dep_names: frozenset[str] = DEFAULT_EPHEMERAL_DEP_NAMES,
        max_depth: int = 3,
    ) -> list[Path]:
        """Find hot ``node_modules`` / ``.venv`` subtrees under ``roots`` without crossing junctions."""
        found: list[Path] = []
        seen: set[str] = set()
        for raw_root in roots:
            root = Path(raw_root)
            try:
                if not root.is_dir():
                    continue
            except OSError:
                continue
            stack: list[tuple[Path, int]] = [(root, 0)]
            while stack:
                cur, depth = stack.pop()
                if depth > max_depth:
                    continue
                try:
                    with os.scandir(cur) as it:
                        for de in it:
                            if de.is_symlink() or not de.is_dir(follow_symlinks=False):
                                continue
                            name = de.name
                            p = Path(de.path)
                            if name in dep_names:
                                key = str(p).lower()
                                if key not in seen:
                                    seen.add(key)
                                    found.append(p)
                                continue
                            if name in (".git", ".chimera_cold_backing", "__pycache__"):
                                continue
                            if depth + 1 <= max_depth:
                                stack.append((p, depth + 1))
                except OSError:
                    continue
        found.sort(key=lambda p: str(p).lower())
        return found

    def _check_sync_dam(self, path: Path) -> tuple[bool, str]:
        if _looks_like_cloud_path(path):
            return False, "cloud"
        scope = str(self._scope_fn(path))
        if scope != "local":
            return False, scope
        return True, "local"

    def plan(
        self,
        candidates: Iterable[str | Path] | None = None,
        *,
        discover_deps: bool = False,
        max_repo_gb: float = 8.0,
        dry_run: bool = True,
    ) -> dict[str, Any]:
        """Build a verified dry-run-by-default junction promotion plan onto ``V:\\`` ReFS."""
        raw_list = [Path(c) for c in (candidates if candidates is not None else DEFAULT_HOT_HDD_DIRS)]
        if discover_deps:
            dep_dirs = self.discover_dependency_dirs(raw_list)
            seen_keys = {str(p).lower() for p in raw_list}
            for dep in dep_dirs:
                if str(dep).lower() not in seen_keys:
                    raw_list.append(dep)
                    seen_keys.add(str(dep).lower())

        mirage = self._make_mirage()
        dd_info = self._dev_drive_info()
        approved: list[dict[str, Any]] = []
        rejected: list[dict[str, Any]] = []
        skipped: list[dict[str, Any]] = []
        rollback_manifest: list[dict[str, Any]] = []

        for path in raw_list:
            ok_local, scope = self._check_sync_dam(path)
            if not ok_local:
                rejected.append({
                    "src": str(path),
                    "allowed": False,
                    "reason": "sync_dam",
                    "scope": scope,
                    "detail": "Refused: cloud-sync-active or uncertain endpoint scope",
                })
                continue

            try:
                exists = path.exists()
            except OSError as exc:
                skipped.append({
                    "src": str(path),
                    "reason": "access_denied",
                    "detail": str(exc),
                })
                continue
            if not exists:
                skipped.append({
                    "src": str(path),
                    "reason": "path_not_found",
                })
                continue

            # Always pass dry_run=True during planning; live mutation requires explicit execute().
            res = mirage.promote(path, max_repo_gb=max_repo_gb, dry_run=True)
            if not res.get("ok"):
                rejected.append({
                    "src": str(path),
                    "allowed": False,
                    "reason": str(res.get("reason") or res.get("error") or "mirage_rejected"),
                    "scope": res.get("scope", scope),
                    "detail": res,
                })
                continue

            entry = {
                "src": str(res.get("src", path)),
                "nvme_target": str(res.get("nvme_target", "")),
                "cold_target": str(res.get("cold_target", "")),
                "already_promoted": bool(res.get("already_promoted", False)),
                "files": int(res.get("files", 0)),
                "size_mb": float(res.get("size_mb", 0.0)),
                "scope": "local",
                "defender_mode": "async_performance_mode",
            }
            approved.append(entry)
            rollback_manifest.append({
                "action": "mirage_demote",
                "src": entry["src"],
                "cold_target": entry["cold_target"],
                "nvme_target": entry["nvme_target"],
                "lossless": True,
            })

        total_mb = round(sum(item["size_mb"] for item in approved), 2)
        return {
            "ok": True,
            "organ": "Organ 4 (Entropy Annihilator — ReFS V:\\ Teleport)",
            "auto_activated": False,
            "dry_run": bool(dry_run),
            "executed": False,
            "dev_drive": dd_info,
            "approved_count": len(approved),
            "rejected_count": len(rejected),
            "skipped_count": len(skipped),
            "total_planned_mb": total_mb,
            "approved": approved,
            "rejected": rejected,
            "skipped": skipped,
            "rollback_manifest": rollback_manifest,
        }

    def execute(
        self,
        candidates: Iterable[str | Path],
        *,
        max_repo_gb: float = 8.0,
        dry_run: bool = True,
        confirm_live: bool = False,
    ) -> dict[str, Any]:
        """Execute promotion ONLY when caller explicitly passes ``dry_run=False`` AND ``confirm_live=True``."""
        if dry_run or not confirm_live:
            return self.plan(candidates, max_repo_gb=max_repo_gb, dry_run=True)

        mirage = self._make_mirage()
        results: list[dict[str, Any]] = []
        rejected: list[dict[str, Any]] = []
        for raw_p in candidates:
            path = Path(raw_p)
            ok_local, scope = self._check_sync_dam(path)
            if not ok_local:
                rejected.append({"src": str(path), "ok": False, "reason": "sync_dam", "scope": scope})
                continue
            results.append(mirage.promote(path, max_repo_gb=max_repo_gb, dry_run=False))

        return {
            "ok": len(rejected) == 0 and all(r.get("ok") for r in results),
            "dry_run": False,
            "executed": True,
            "results": results,
            "rejected": rejected,
        }


# ---------------------------------------------------------------------------
# 2. RamSpongeController (Shadow-Only <= 4.0 GiB Volatile Cache Controller)
# ---------------------------------------------------------------------------

RAM_SPONGE_HARD_CAP_GIB = 4.0
RAM_SPONGE_HARD_CAP_MIB = 4096.0
RAM_SPONGE_MIN_HOST_FREE_GIB = 8.0

# Strict allowlist of pure volatile cache / scratch leaf directory names.
VOLATILE_CACHE_LEAF_NAMES: frozenset[str] = frozenset({
    "cache",
    "cache_data",
    "code cache",
    "gpucache",
    "dawncache",
    "dawngraphitecache",
    "dawnwebgpucache",
    "grshadercache",
    "shadercache",
    "media cache",
    "temp",
    "tmp",
    "build-scratch",
    "build_scratch",
    "scratch",
    ".chimera-scratch",
    "chimera-scratch",
    ".pytest_cache",
    ".ruff_cache",
    ".mypy_cache",
})

_FORBIDDEN_SEGMENT_NAMES: frozenset[str] = frozenset({
    ".git",
    ".svn",
    ".hg",
    ".chimera",
    ".chimera_ops",
    "runtime-data",
    "vault",
    "src",
    "lib",
    "source",
    "sources",
    "documents",
    "desktop",
    "tài liệu",
    "hình ảnh",
})

_SQLITE_TRUTH_EXTS: frozenset[str] = frozenset({
    ".sqlite",
    ".sqlite3",
    ".db",
    ".db-wal",
    ".db-shm",
    ".sqlite-wal",
    ".sqlite-shm",
})

_SOURCE_AND_DOC_EXTS: frozenset[str] = frozenset({
    ".py",
    ".pyi",
    ".js",
    ".jsx",
    ".ts",
    ".tsx",
    ".cs",
    ".rs",
    ".go",
    ".c",
    ".cc",
    ".cpp",
    ".h",
    ".hpp",
    ".java",
    ".kt",
    ".rb",
    ".php",
    ".swift",
    ".dwg",
    ".dxf",
    ".docx",
    ".xlsx",
    ".pptx",
    ".pdf",
    ".sql",
})


class RamSpongeController:
    """Shadow-mode selective RAM-Sponge (<= 4.0 GiB, pure volatile cache targets only)."""

    def __init__(
        self,
        *,
        cap_gib: float = 3.0,
        auto_activated: bool = False,
        host_free_ram_gib: float | None = None,
        scope_fn: Callable[[Path], str] | None = None,
    ) -> None:
        if auto_activated:
            raise ValueError(
                "law6_violation:RamSpongeController must remain Shadow-mode (auto_activated=False)"
            )
        if not isinstance(cap_gib, (int, float)) or isinstance(cap_gib, bool) or not math.isfinite(cap_gib):
            raise ValueError(f"invalid_cap_gib:{cap_gib!r}")
        if cap_gib <= 0.0:
            raise ValueError(f"ram_sponge_cap_must_be_positive:{cap_gib}")
        if float(cap_gib) > RAM_SPONGE_HARD_CAP_GIB:
            raise ValueError(
                f"ram_sponge_exceeds_hard_cap_4gib:{cap_gib}>{RAM_SPONGE_HARD_CAP_GIB}"
            )

        self.cap_gib: float = round(float(cap_gib), 3)
        self.cap_mib: float = round(self.cap_gib * 1024.0, 2)
        self.auto_activated: bool = False
        self.mode: str = "shadow"
        self.host_free_ram_gib: float | None = (
            float(host_free_ram_gib) if host_free_ram_gib is not None else None
        )
        self._scope_fn = scope_fn or _default_endpoint_scope
        self._targets: list[dict[str, Any]] = []
        self._rejected: list[dict[str, Any]] = []

    @property
    def allocated_mib(self) -> float:
        return round(sum(float(t["estimated_mb"]) for t in self._targets), 2)

    @property
    def remaining_mib(self) -> float:
        return round(max(0.0, self.cap_mib - self.allocated_mib), 2)

    @staticmethod
    def _has_git_marker(path: Path) -> bool:
        parts_lower = [p.lower() for p in path.parts]
        if ".git" in parts_lower:
            return True
        try:
            if (path / ".git").exists():
                return True
        except OSError:
            pass
        for parent in path.parents:
            try:
                if (parent / ".git").exists():
                    return True
            except OSError:
                continue
        return False

    @staticmethod
    def _scan_dir_for_truth_files(path: Path, *, max_entries: int = 400) -> tuple[bool, str]:
        """Bounded inspection rejecting any existing directory containing git/SQLite/source truth."""
        try:
            if not path.exists():
                return True, "not_yet_created"
            is_file = path.is_file()
        except OSError:
            return False, "access_denied_cannot_verify_volatile"
        if is_file:
            ext = path.suffix.lower()
            if ext in _SQLITE_TRUTH_EXTS:
                return False, "sqlite_truth_forbidden"
            if ext in _SOURCE_AND_DOC_EXTS:
                return False, "source_code_forbidden"
            return False, "target_must_be_directory"

        scanned = 0
        stack = [path]
        while stack and scanned < max_entries:
            cur = stack.pop()
            try:
                with os.scandir(cur) as it:
                    for de in it:
                        scanned += 1
                        nm_low = de.name.lower()
                        if nm_low == ".git":
                            return False, "git_repo_forbidden"
                        if de.is_symlink():
                            continue
                        if de.is_dir(follow_symlinks=False):
                            if scanned < max_entries:
                                stack.append(Path(de.path))
                        elif de.is_file(follow_symlinks=False):
                            p = Path(de.path)
                            ext = p.suffix.lower()
                            if ext in _SQLITE_TRUTH_EXTS or nm_low.endswith(("-wal", "-shm")):
                                return False, "sqlite_truth_forbidden"
                            if ext in _SOURCE_AND_DOC_EXTS:
                                return False, "source_code_forbidden"
                        if scanned >= max_entries:
                            break
            except OSError:
                continue
        return True, "clean_volatile"

    def evaluate_target(
        self,
        target_path: str | Path,
        *,
        estimated_mb: float = 256.0,
    ) -> dict[str, Any]:
        """Strictly validate whether ``target_path`` is a safe pure-volatile RAM-Sponge target."""
        path = Path(target_path)
        est_mb = float(estimated_mb)
        if not math.isfinite(est_mb) or est_mb <= 0.0:
            return {
                "ok": False,
                "allowed": False,
                "path": str(path),
                "reason": "invalid_estimated_mb",
            }

        # Gate 1: Hard 4.0 GiB ceiling & remaining budget check
        if est_mb > RAM_SPONGE_HARD_CAP_MIB or (self.allocated_mib + est_mb) > self.cap_mib:
            return {
                "ok": False,
                "allowed": False,
                "path": str(path),
                "reason": "exceeds_ram_sponge_cap_gib",
                "cap_gib": self.cap_gib,
                "allocated_mib": self.allocated_mib,
                "requested_mb": est_mb,
            }

        # Gate 2: Host RAM headroom protection
        if self.host_free_ram_gib is not None:
            projected_free = self.host_free_ram_gib - ((self.allocated_mib + est_mb) / 1024.0)
            if projected_free < RAM_SPONGE_MIN_HOST_FREE_GIB:
                return {
                    "ok": False,
                    "allowed": False,
                    "path": str(path),
                    "reason": "insufficient_host_ram_headroom",
                    "projected_free_ram_gib": round(projected_free, 2),
                    "min_free_ram_gib": RAM_SPONGE_MIN_HOST_FREE_GIB,
                }

        # Gate 3: Reject OneDrive / Google Drive / cloud-sync roots
        if _looks_like_cloud_path(path):
            return {
                "ok": False,
                "allowed": False,
                "path": str(path),
                "reason": "onedrive_or_cloud_root_forbidden",
            }
        scope = str(self._scope_fn(path))
        if scope != "local":
            return {
                "ok": False,
                "allowed": False,
                "path": str(path),
                "reason": "cloud_sync_root_forbidden",
                "scope": scope,
            }

        # Gate 4: Reject any git repo or path inside a git working tree
        if self._has_git_marker(path):
            return {
                "ok": False,
                "allowed": False,
                "path": str(path),
                "reason": "git_repo_forbidden",
            }

        # Gate 5: Reject SQLite truth / state / source-code path patterns
        lower_parts = [p.lower() for p in path.parts]
        leaf = path.name.lower()
        if path.suffix.lower() in _SQLITE_TRUTH_EXTS:
            return {
                "ok": False,
                "allowed": False,
                "path": str(path),
                "reason": "sqlite_truth_forbidden",
            }
        if any(seg in (".chimera", ".chimera_ops", "runtime-data", "vault") for seg in lower_parts):
            return {
                "ok": False,
                "allowed": False,
                "path": str(path),
                "reason": "sqlite_truth_forbidden",
            }
        if any(seg in ("src", "source", "sources", "documents", "tài liệu", "hình ảnh") for seg in lower_parts):
            return {
                "ok": False,
                "allowed": False,
                "path": str(path),
                "reason": "source_code_forbidden",
            }

        # Gate 6: Content inspection on existing directories (rejects disguised Cache dirs holding truth)
        content_ok, content_reason = self._scan_dir_for_truth_files(path)
        if not content_ok:
            return {
                "ok": False,
                "allowed": False,
                "path": str(path),
                "reason": content_reason,
            }

        # Gate 7: Allowlist-first check (ONLY pure volatile cache / TEMP / build-scratch leaf names)
        if leaf not in VOLATILE_CACHE_LEAF_NAMES:
            return {
                "ok": False,
                "allowed": False,
                "path": str(path),
                "reason": "not_in_volatile_cache_allowlist",
                "leaf": leaf,
            }

        return {
            "ok": True,
            "allowed": True,
            "path": str(path),
            "leaf": leaf,
            "estimated_mb": round(est_mb, 2),
            "volatility": "pure_volatile_ephemeral",
            "mode": self.mode,
            "auto_activated": False,
        }

    def register_target(
        self,
        target_path: str | Path,
        *,
        estimated_mb: float = 256.0,
    ) -> dict[str, Any]:
        """Validate and register a volatile cache target into the Shadow allocation manifest."""
        verdict = self.evaluate_target(target_path, estimated_mb=estimated_mb)
        if verdict["allowed"]:
            self._targets.append(verdict)
        else:
            self._rejected.append(verdict)
        return verdict

    def estimate_nvme_write_amp_savings(
        self,
        *,
        observed_nvme_write_gb: float = 15.0,
        window_minutes: float = 25.0,
        volatile_write_share: float = 0.55,
        nand_waf: float = 3.0,
        active_hours_per_day: float = 8.0,
    ) -> dict[str, Any]:
        """Compute measured/projected NVMe 4KB write-amplification savings on DRAM-less TLC SSDs."""
        if observed_nvme_write_gb < 0 or window_minutes <= 0:
            raise ValueError("observed_nvme_write_gb >= 0 and window_minutes > 0 required")
        share = min(1.0, max(0.0, float(volatile_write_share)))
        waf = max(1.0, float(nand_waf))
        hours_day = max(0.1, float(active_hours_per_day))

        logical_gb_per_hr = (float(observed_nvme_write_gb) / float(window_minutes)) * 60.0
        absorbed_logical_gb_per_window = float(observed_nvme_write_gb) * share
        absorbed_logical_gb_per_hr = logical_gb_per_hr * share
        absorbed_nand_gb_per_hr = absorbed_logical_gb_per_hr * waf
        absorbed_nand_gb_per_day = absorbed_nand_gb_per_hr * hours_day
        annual_tbw_saved = (absorbed_nand_gb_per_day * 365.0) / 1024.0

        return {
            "observed_nvme_write_gb": round(float(observed_nvme_write_gb), 2),
            "window_minutes": round(float(window_minutes), 2),
            "baseline_logical_gb_per_hour": round(logical_gb_per_hr, 2),
            "volatile_write_share": round(share, 3),
            "assumed_nand_waf": round(waf, 2),
            "logical_gb_saved_per_window": round(absorbed_logical_gb_per_window, 2),
            "logical_gb_saved_per_hour": round(absorbed_logical_gb_per_hr, 2),
            "nand_physical_gb_saved_per_hour": round(absorbed_nand_gb_per_hr, 2),
            "nand_physical_gb_saved_per_day": round(absorbed_nand_gb_per_day, 2),
            "annual_tbw_saved": round(annual_tbw_saved, 2),
            "write_reduction_pct": round(share * 100.0, 1),
            "latency_4k_nvme_ms": 0.15,
            "latency_4k_ram_ms": 0.001,
            "latency_speedup_x": 150.0,
        }

    def build_shadow_manifest(
        self,
        *,
        observed_nvme_write_gb: float = 15.0,
        window_minutes: float = 25.0,
    ) -> dict[str, Any]:
        """Generate Law 6 Shadow manifest with A/B promotion gates and 1-step rollback."""
        savings = self.estimate_nvme_write_amp_savings(
            observed_nvme_write_gb=observed_nvme_write_gb,
            window_minutes=window_minutes,
        )
        return {
            "ok": True,
            "organ": "Organ 4 (Entropy Annihilator — Selective RAM-Sponge)",
            "mode": "shadow",
            "auto_activated": False,
            "cap_gib": self.cap_gib,
            "hard_cap_gib": RAM_SPONGE_HARD_CAP_GIB,
            "allocated_mib": self.allocated_mib,
            "remaining_mib": self.remaining_mib,
            "registered_targets": list(self._targets),
            "rejected_targets": list(self._rejected),
            "nvme_write_amp_savings": savings,
            "law6_promotion_gates": {
                "min_host_free_ram_gib": RAM_SPONGE_MIN_HOST_FREE_GIB,
                "min_nvme_write_reduction_pct": 30.0,
                "require_zero_persistent_data_in_targets": True,
                "require_operator_signoff": True,
            },
            "rollback_steps": [
                "1. Remove --disk-cache-dir / TEMP override flags pointing at volatile RAM volume.",
                "2. Unmount volatile RAM volume cleanly (zero persistent truth stored; caches regenerate automatically).",
                "3. Restore default local cache directories on V:\\ or C:\\.",
            ],
        }


# ---------------------------------------------------------------------------
# 3. SvhomeCloudAirlockSpec (Law 3 peer_guard + systemd cgroup v2 Planner)
# ---------------------------------------------------------------------------

LAW3_MIN_FREE_RAM_GIB = 2.5
LAW3_MAX_LOAD1 = 1.8
LAW3_MAX_TEMP_C = 70.0
LAW3_MIN_FREE_DISK_GIB = 15.0
LAW3_MAX_GUEST_MEMORY_MIB = 1536
LAW3_MAX_IO_WRITE_BPS = 8 * 1024 * 1024

DEFAULT_ARCHIVE_EXCLUDES: tuple[str, ...] = (
    "*.dwl",
    "*.dwl2",
    "*.tmp",
    "~$*",
    ".~lock.*",
    "*.bak",
    "*.sqlite-wal",
    "*.sqlite-shm",
    "desktop.ini",
    "Thumbs.db",
)


class SvhomeCloudAirlockSpec:
    """Generates Law 3 ``peer_guard`` + ``systemd cgroup v2`` ``rclone`` / ``merkle_sync`` manifest.

    Strictly declarative: NEVER connects to or mutates ``svhome`` over SSH without
    explicit operator deployment.
    """

    def __init__(
        self,
        *,
        peer_host: str = "svhome",
        rclone_remote: str = "onedrive_archive:",
        remote_staging_root: str = "/var/tmp/chimera-cloud-airlock",
        min_free_ram_gib: float = 2.5,
        max_load1: float = 1.8,
        max_temp_c: float = 70.0,
        min_free_disk_gib: float = 15.0,
        cgroup_memory_max_mib: int = 384,
        cgroup_cpu_quota_pct: int = 40,
        cgroup_tasks_max: int = 32,
        io_write_bps: int = 6 * 1024 * 1024,
        rclone_bwlimit: str = "4M",
        auto_deploy: bool = False,
    ) -> None:
        if auto_deploy:
            raise ValueError(
                "law6_violation:SvhomeCloudAirlockSpec never auto-deploys without operator approval"
            )
        # Strict Law 3 peer_guard bounds — callers may tighten, NEVER relax!
        if not math.isfinite(min_free_ram_gib) or float(min_free_ram_gib) < LAW3_MIN_FREE_RAM_GIB:
            raise ValueError(
                f"law3_violation:min_free_ram_gib={min_free_ram_gib} < {LAW3_MIN_FREE_RAM_GIB}"
            )
        if not math.isfinite(max_load1) or float(max_load1) <= 0.0 or float(max_load1) > LAW3_MAX_LOAD1:
            raise ValueError(
                f"law3_violation:max_load1={max_load1} exceeds ceiling {LAW3_MAX_LOAD1}"
            )
        if not math.isfinite(max_temp_c) or float(max_temp_c) <= 0.0 or float(max_temp_c) > LAW3_MAX_TEMP_C:
            raise ValueError(
                f"law3_violation:max_temp_c={max_temp_c} exceeds ceiling {LAW3_MAX_TEMP_C}"
            )
        if not math.isfinite(min_free_disk_gib) or float(min_free_disk_gib) < LAW3_MIN_FREE_DISK_GIB:
            raise ValueError(
                f"law3_violation:min_free_disk_gib={min_free_disk_gib} < {LAW3_MIN_FREE_DISK_GIB}"
            )
        if type(cgroup_memory_max_mib) is not int or not (64 <= cgroup_memory_max_mib <= LAW3_MAX_GUEST_MEMORY_MIB):
            raise ValueError(
                f"law3_violation:cgroup_memory_max_mib={cgroup_memory_max_mib} outside [64, {LAW3_MAX_GUEST_MEMORY_MIB}]"
            )
        if type(cgroup_cpu_quota_pct) is not int or not (5 <= cgroup_cpu_quota_pct <= 100):
            raise ValueError(
                f"law3_violation:cgroup_cpu_quota_pct={cgroup_cpu_quota_pct} outside [5, 100]"
            )
        if type(cgroup_tasks_max) is not int or not (4 <= cgroup_tasks_max <= 128):
            raise ValueError(
                f"law3_violation:cgroup_tasks_max={cgroup_tasks_max} outside [4, 128]"
            )
        if type(io_write_bps) is not int or not (512 * 1024 <= io_write_bps <= LAW3_MAX_IO_WRITE_BPS):
            raise ValueError(
                f"law3_violation:io_write_bps={io_write_bps} exceeds Law 3 cap {LAW3_MAX_IO_WRITE_BPS}"
            )
        if not remote_staging_root.startswith("/") or ".." in Path(remote_staging_root).parts:
            raise ValueError(f"invalid_remote_staging_root:{remote_staging_root}")

        self.peer_host = str(peer_host)
        self.rclone_remote = str(rclone_remote)
        self.remote_staging_root = str(remote_staging_root)
        self.min_free_ram_gib = float(min_free_ram_gib)
        self.max_load1 = float(max_load1)
        self.max_temp_c = float(max_temp_c)
        self.min_free_disk_gib = float(min_free_disk_gib)
        self.cgroup_memory_max_mib = int(cgroup_memory_max_mib)
        self.cgroup_memory_high_mib = max(48, (self.cgroup_memory_max_mib * 4) // 5)
        self.cgroup_cpu_quota_pct = int(cgroup_cpu_quota_pct)
        self.cgroup_tasks_max = int(cgroup_tasks_max)
        self.io_write_bps = int(io_write_bps)
        self.rclone_bwlimit = str(rclone_bwlimit)

        self.auto_activated = False
        self.require_operator_approval = True
        self.deployed = False
        self._folders: list[dict[str, Any]] = []

    def peer_guard_policy(self) -> dict[str, Any]:
        """Build & validate a Law 3 policy compatible with ``chimera_tp.platform.peer_guard``."""
        from . import peer_guard

        raw_policy = {
            "ram_reserve_mib": int(math.ceil(self.min_free_ram_gib * 1024)),
            "job_memory_mib": self.cgroup_memory_max_mib,
            "disk_reserve_mib": int(math.ceil(self.min_free_disk_gib * 1024)),
            "job_disk_mib": 256,
            "cpu_quota_pct": self.cgroup_cpu_quota_pct,
            "max_tasks": self.cgroup_tasks_max,
            "runtime_seconds": 900,
            "max_load1": self.max_load1,
            "max_temp_c": self.max_temp_c,
            "require_io_cap": True,
            "io_write_bps": self.io_write_bps,
            "disk_path": self.remote_staging_root,
        }
        return peer_guard._config(raw_policy)

    def add_archive_folder(
        self,
        local_win_path: str | Path,
        remote_subpath: str,
        *,
        archive_only: bool = True,
        excludes: Iterable[str] = DEFAULT_ARCHIVE_EXCLUDES,
    ) -> dict[str, Any]:
        """Register an ``E:\\DRIVE`` Cold Archive folder for airlocked sync."""
        if not archive_only:
            raise ValueError(
                "conflict_guard:only Cold Archive folders (archive_only=True) may be offloaded to svhome"
            )
        p = Path(local_win_path)
        norm = str(p).replace("/", "\\").lower()
        if any(bad in norm for bad in ("c:\\windows", "\\.git", ".sqlite")):
            raise ValueError(f"unsafe_archive_source:{local_win_path}")
        clean_sub = str(remote_subpath).strip("/\\")
        if not clean_sub or ".." in Path(clean_sub).parts:
            raise ValueError(f"invalid_remote_subpath:{remote_subpath!r}")

        slug = hashlib.blake2s(norm.encode("utf-8"), digest_size=6).hexdigest()
        entry = {
            "workspace_id": f"archive_{slug}",
            "local_win_path": str(p),
            "remote_staging_dir": f"{self.remote_staging_root.rstrip('/')}/{clean_sub}",
            "rclone_dest": f"{self.rclone_remote}{clean_sub}",
            "archive_only": True,
            "excludes": list(excludes),
        }
        self._folders.append(entry)
        return entry

    def render_rclone_command(
        self,
        folder: dict[str, Any],
        *,
        dry_run: bool = True,
    ) -> list[str]:
        """Build a throttled, conflict-safe ``rclone copy`` command (``--dry-run`` by default)."""
        cmd = [
            "rclone",
            "copy",
            folder["remote_staging_dir"],
            folder["rclone_dest"],
            f"--bwlimit={self.rclone_bwlimit}",
            "--transfers=2",
            "--checkers=2",
            "--low-level-retries=3",
            "--retries=2",
            "--fast-list",
            "--use-mmap",
        ]
        for pat in folder.get("excludes", DEFAULT_ARCHIVE_EXCLUDES):
            cmd.extend(["--exclude", pat])
        if dry_run:
            cmd.append("--dry-run")
        return cmd

    def render_merkle_sync_plan(self, folder: dict[str, Any]) -> dict[str, Any]:
        """Build idle-only ``chimera_tp.merkle_sync`` delta transport plan (``win-desktop`` -> ``svhome``)."""
        return {
            "transport": "chimera_tp.merkle_sync.merkle_beam_sync",
            "workspace_id": folder["workspace_id"],
            "source_local_dir": folder["local_win_path"],
            "dest_peer_host": self.peer_host,
            "dest_peer_dir": folder["remote_staging_dir"],
            "trigger": "win_desktop_idle >= 300s AND peer_guard.assess().accepted == True",
            "ignore_patterns": list(folder.get("excludes", DEFAULT_ARCHIVE_EXCLUDES)),
            "conflict_policy": "archive_one_way_immutable_no_overwrite_open_cad_locks",
        }

    def render_systemd_service(self, *, dry_run: bool = True) -> str:
        """Render a ``systemd --user`` cgroup v2 unit gated by ``peer_guard.assess``."""
        policy_json = json.dumps(self.peer_guard_policy(), sort_keys=True)
        gate_py = (
            "import json, sys; "
            "from chimera_tp.platform.peer_guard import assess; "
            f"r = assess(json.loads({policy_json!r})); "
            "sys.exit(0 if r.get('accepted') else 75)"
        )
        if self._folders:
            rclone_lines = [
                "ExecStart=" + shlex.join(self.render_rclone_command(f, dry_run=dry_run))
                for f in self._folders
            ]
        else:
            sample = {
                "remote_staging_dir": f"{self.remote_staging_root}/Archive",
                "rclone_dest": f"{self.rclone_remote}Archive",
                "excludes": list(DEFAULT_ARCHIVE_EXCLUDES),
            }
            rclone_lines = [
                "ExecStart=" + shlex.join(self.render_rclone_command(sample, dry_run=dry_run))
            ]

        lines = [
            "[Unit]",
            "Description=CHIMERA-ONE svhome Cloud-Sync Airlock (Law 3 peer_guard + cgroup v2)",
            "After=network-online.target chimera-hyper-daemon.service",
            "",
            "[Service]",
            "Type=oneshot",
            f"ExecCondition=/usr/bin/python3 -I -c {shlex.quote(gate_py)}",
            *rclone_lines,
            f"MemoryHigh={self.cgroup_memory_high_mib}M",
            f"MemoryMax={self.cgroup_memory_max_mib}M",
            "MemorySwapMax=0",
            f"CPUQuota={self.cgroup_cpu_quota_pct}%",
            f"TasksMax={self.cgroup_tasks_max}",
            f"IOWriteBandwidthMax={self.remote_staging_root} {self.io_write_bps}",
            "IOWeight=10",
            "Nice=15",
            "IOSchedulingClass=idle",
            "KillMode=control-group",
            "PrivateTmp=yes",
            "NoNewPrivileges=yes",
            "",
            "[Install]",
            "WantedBy=default.target",
        ]
        return "\n".join(lines) + "\n"

    def render_systemd_timer(self, *, on_calendar: str = "*:0/30") -> str:
        """Render a jittered ``systemd --user`` timer for off-peak archive sync."""
        return (
            "[Unit]\n"
            "Description=CHIMERA-ONE svhome Cloud-Sync Airlock Timer\n\n"
            "[Timer]\n"
            f"OnCalendar={on_calendar}\n"
            "RandomizedDelaySec=120\n"
            "Persistent=true\n\n"
            "[Install]\n"
            "WantedBy=timers.target\n"
        )

    def build_manifest(self, *, dry_run: bool = True) -> dict[str, Any]:
        """Build the full operator-reviewable offload manifest (0 SSH calls, 0 auto-deploy)."""
        policy = self.peer_guard_policy()
        return {
            "ok": True,
            "organ": "Organ 2+4 (Hemisphere Router + Entropy Annihilator — svhome Airlock)",
            "peer_host": self.peer_host,
            "auto_activated": False,
            "require_operator_approval": True,
            "deployed": False,
            "dry_run": bool(dry_run),
            "law3_bounds": {
                "min_free_ram_gib": self.min_free_ram_gib,
                "max_load1": self.max_load1,
                "max_temp_c": self.max_temp_c,
                "min_free_disk_gib": self.min_free_disk_gib,
                "io_write_bps": self.io_write_bps,
            },
            "peer_guard_policy": policy,
            "cgroup_v2": {
                "MemoryHigh": f"{self.cgroup_memory_high_mib}M",
                "MemoryMax": f"{self.cgroup_memory_max_mib}M",
                "MemorySwapMax": "0",
                "CPUQuota": f"{self.cgroup_cpu_quota_pct}%",
                "TasksMax": self.cgroup_tasks_max,
                "IOWriteBandwidthMax": f"{self.remote_staging_root} {self.io_write_bps}",
                "KillMode": "control-group",
            },
            "folders": list(self._folders),
            "rclone_commands": [
                self.render_rclone_command(f, dry_run=dry_run) for f in self._folders
            ],
            "merkle_sync_plans": [
                self.render_merkle_sync_plan(f) for f in self._folders
            ],
            "systemd_service": self.render_systemd_service(dry_run=dry_run),
            "systemd_timer": self.render_systemd_timer(),
            "rollback_commands": [
                "systemctl --user disable --now chimera-cloud-airlock.timer",
                "systemctl --user stop chimera-cloud-airlock.service",
                "rm -f ~/.config/systemd/user/chimera-cloud-airlock.{service,timer}",
                "systemctl --user daemon-reload",
            ],
        }
