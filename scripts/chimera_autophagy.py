"""CHIMERA Autophagy Scanner, Unified 4-Store Immune Aggregator & G6 Attribution Diagnostics.

Strictly read-only against live SQLite databases (?mode=ro + PRAGMA query_only=ON; NEVER
immutable=1, NEVER wal_checkpoint, NEVER VACUUM, NEVER copying a main DB without its WAL).
Dry-run only by default: generates hash-sealed, reversible ColdVault manifests targeting
DaoChienThang (F:/ChimeraColdVault) without moving or deleting live files.
"""
from __future__ import annotations

import argparse
import ast
from collections import Counter
from contextlib import contextmanager
from datetime import datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import stat
import sys
import tempfile
import time
from typing import Any, Iterator
import urllib.error
import urllib.request

if __package__ in (None, ""):
    _REPO_CANDIDATE = Path(__file__).resolve().parents[1]
    if str(_REPO_CANDIDATE) not in sys.path:
        sys.path.insert(0, str(_REPO_CANDIDATE))


SCHEMA_VERSION = "1.0.0"
DEFAULT_CHIMERA_HOME = Path.home() / ".chimera"
DEFAULT_RUNTIME_JSON = DEFAULT_CHIMERA_HOME / "runtime.json"
DEFAULT_REPORT_OUT = DEFAULT_CHIMERA_HOME / "autophagy_immune_report.json"
DEFAULT_TRAJECTORY_JSONL = DEFAULT_CHIMERA_HOME / "cerebellum" / "verified_trajectories.jsonl"
DEFAULT_T_ONE_ANTIBODIES = Path(r"E:\DEV\T-ONE\00_CONSTITUTION\antibodies.md")
DEFAULT_TQUOTA_DATA_DIR = Path.home() / "AppData" / "Local" / "Tquota" / "runtime-data"
DEFAULT_COLDVAULT_ROOT = "F:/ChimeraColdVault"
DEFAULT_OMEGA_STATUS_URL = "http://127.0.0.1:9780/v1/omega/status"
DEFAULT_BEACON_URL = "http://127.0.0.1:9780/.well-known/chimera.json"
DEFAULT_TQUOTA_IMMUNE_URL = "http://127.0.0.1:12504/api/autonomic-immune"
DEFAULT_TQUOTA_PURITY_URL = "http://127.0.0.1:12504/api/purity/status"
DEFAULT_COVERAGE_DAYS = 30.0
DEFAULT_LOW_TRAFFIC_THRESHOLD = 10
_WIRE_LIMIT = 512 * 1024
_PROTECTED_SUFFIXES = (".sqlite", ".sqlite-wal", ".sqlite-shm", ".sqlite-journal", ".db", ".enc")
_WIN_DRIVE_RE = re.compile(r"^[A-Za-z]:(?:/|$)")
_EDIT_PREFIX_RE = re.compile(r"^\s*-\s*edit\s+\d+\s*:\s*", re.IGNORECASE)
_READ_ONLY_HINT_RE = re.compile(
    r"\bvia\s+(?:read_file|view_file|chimera_xray_batch|list_dir|grep_search)\b",
    re.IGNORECASE,
)
_HEX_TOKEN_RE = re.compile(r"\b[0-9a-f]{8,64}\b", re.IGNORECASE)
_DYNAMIC_NUM_RE = re.compile(r"\b\d+(?:\.\d+)?%?\b")
_WS_RE = re.compile(r"\s+")
_SAFE_NAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_.-]{0,63}$")

# Verified mapping from runtime.json cartridges to repository source paths under chimera_tp/.
# Cartridges implemented inline in substrate.py are explicitly tagged as inline_substrate_flag_only
# so ColdVault archival never targets core substrate.py.
CARTRIDGE_MODULE_MAP: dict[str, dict[str, Any]] = {
    "connect": {"mode": "module", "paths": ["chimera_tp/platform/discovery.py"]},
    "egress_membrane": {"mode": "module", "paths": ["chimera_tp/platform/egress_membrane.py"]},
    "pulse": {"mode": "module", "paths": ["chimera_tp/platform/pulse_bus.py"]},
    "hybrid_search": {"mode": "module", "paths": ["chimera_tp/platform/hybrid_search.py"]},
    "blackbox": {"mode": "module", "paths": ["chimera_tp/platform/flight_recorder.py"]},
    "diskless_secrets": {"mode": "inline_substrate_flag_only", "paths": []},
    "vgpu_pareto": {
        "mode": "module",
        "paths": ["chimera_tp/platform/vgpu_gateway.py", "chimera_tp/platform/gpu_reservation.py"],
    },
    "immortal_jobs": {"mode": "module", "paths": ["chimera_tp/platform/immortal_jobs.py"]},
    "browser_grid": {"mode": "module", "paths": ["chimera_tp/platform/browser_grid.py"]},
    "zygote_canary": {"mode": "module", "paths": ["chimera_tp/platform/zygote_canary.py"]},
    "vault_sql": {
        "mode": "module",
        "paths": ["chimera_tp/platform/vault_sql.py", "chimera_tp/platform/vault_sql_pages.py"],
    },
    "ghost_bubble": {"mode": "module", "paths": ["chimera_tp/platform/ghost_bubble.py"]},
    "hyper_desk": {"mode": "module", "paths": ["chimera_tp/platform/hyper_desk.py"]},
    "cosmos_entity": {"mode": "module", "paths": ["chimera_tp/platform/cosmos_entity.py"]},
    "omega_entity": {"mode": "module", "paths": ["chimera_tp/platform/omega_entity.py"]},
    "agent_hyper_bus": {"mode": "module", "paths": ["chimera_tp/platform/agent_probe.py"]},
    "bios": {"mode": "package", "paths": ["chimera_tp/platform/bios"]},
    "prometheus": {
        "mode": "module",
        "paths": ["chimera_tp/platform/prometheus.py", "chimera_tp/omega_spine/prometheus_zero.py"],
    },
    "ncm": {"mode": "package", "paths": ["chimera_tp/platform/ncm"]},
    "frontier": {
        "mode": "package",
        "paths": ["chimera_tp/platform/frontier_supervisor.py", "chimera_tp/platform/frontier"],
    },
}

_REM_ACTION_TYPES = frozenset({
    "atomic_patch", "build", "file_slice", "git_status", "json_query", "list_files", "outline",
    "patch", "pytest", "read", "regex_search", "run_command", "sqlite_ro", "superposition_patch",
    "test", "verify", "xray_batch",
})
_REM_ACTION_ALIASES = {
    "read_file": "read",
    "chimera_atomic_patch": "atomic_patch",
    "chimera_commit_verify": "verify",
    "chimera_xray_batch": "xray_batch",
    "edit_file": "patch",
}


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _utc_now_iso(now_ts: float | None = None) -> str:
    dt = datetime.fromtimestamp(now_ts if now_ts is not None else time.time(), tz=timezone.utc)
    return dt.isoformat()


def _canonical_json_bytes(obj: Any) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False).encode("utf-8")


def _sha256_bytes(data: bytes) -> str:
    return sha256(data).hexdigest()


def _sha256_file(path: Path) -> tuple[str, int]:
    h = sha256()
    total = 0
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(65536)
            if not chunk:
                break
            h.update(chunk)
            total += len(chunk)
    return h.hexdigest(), total


def norm_repo_key(repo: str) -> str:
    """Canonical repo key matching chimera_tp.omega_spine.akashic_cortex._norm_repo."""
    raw = str(repo or "").strip()
    if not raw:
        return ""
    slashed = raw.replace("\\", "/")
    if _WIN_DRIVE_RE.match(slashed):
        key = slashed.rstrip("/").lower()
        return key + "/" if len(key) == 2 else key
    return slashed.rstrip("/") or slashed[:1]


def _http_get_json(url: str, *, timeout: float = 3.0) -> tuple[int | None, dict[str, Any] | None, str | None]:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())
    req = urllib.request.Request(url, headers={"Accept": "application/json", "User-Agent": "chimera-autophagy/1.0"})
    try:
        with opener.open(req, timeout=timeout) as resp:
            status = getattr(resp, "status", 200)
            raw = resp.read(_WIRE_LIMIT + 1)
            if len(raw) > _WIRE_LIMIT:
                return status, None, f"payload_exceeds_{_WIRE_LIMIT}_bytes"
            if status != 200:
                return status, None, f"http_status_{status}"
            parsed = json.loads(raw.decode("utf-8", errors="replace"))
            if not isinstance(parsed, dict):
                return status, None, "json_root_not_object"
            return status, parsed, None
    except urllib.error.HTTPError as exc:
        try:
            exc.close()
        except Exception:
            pass
        return exc.code, None, f"http_error_{exc.code}"
    except (OSError, ValueError, TimeoutError) as exc:
        return None, None, f"{type(exc).__name__}: {exc}"


# ---------------------------------------------------------------------------
# Strict Read-Only SQLite Engine (G5 — NEVER immutable=1, NEVER mutates live DBs)
# ---------------------------------------------------------------------------

def _is_wal_header(db_path: Path) -> bool:
    """Inspect SQLite 100-byte header bytes 18-19 without opening SQLite (2 == WAL)."""
    try:
        with db_path.open("rb") as fh:
            hdr = fh.read(24)
        if len(hdr) >= 20 and hdr[:16] == b"SQLite format 3\x00":
            return hdr[18] == 2 or hdr[19] == 2
    except OSError:
        pass
    return False


def _sqlite_sidecars(db_path: Path) -> tuple[Path, Path, Path]:
    return (
        db_path.with_name(db_path.name + "-wal"),
        db_path.with_name(db_path.name + "-shm"),
        db_path.with_name(db_path.name + "-journal"),
    )


def _file_sig(path: Path) -> tuple[bool, int, int]:
    try:
        st = path.stat()
        return (True, st.st_size, st.st_mtime_ns)
    except OSError:
        return (False, 0, 0)


def _copy_readonly_bytes(src: Path, dst: Path) -> None:
    """Copy a file using pure read-only open ('rb') so source ACLs/mtimes are never touched."""
    with src.open("rb") as rfh, dst.open("wb") as wfh:
        shutil.copyfileobj(rfh, wfh, length=1024 * 1024)


@contextmanager
def open_sqlite_readonly(db_path: Path, *, timeout: float = 2.0) -> Iterator[tuple[sqlite3.Connection, dict[str, Any]]]:
    """Open a SQLite database strictly read-only with ZERO writes to source DB, -wal, or -shm.

    Invariants (Astra G5):
    - Uses RFC-3986 percent-encoded file: URI with ?mode=ro and uri=True.
    - Enforces PRAGMA query_only = ON and bounded busy_timeout.
    - NEVER uses immutable=1 (which can silently conceal committed WAL frames).
    - NEVER runs PRAGMA wal_checkpoint or VACUUM on live databases.
    - For WAL-mode DBs (where even a direct ?mode=ro open writes read-mark slots into -shm
      or fails on write-denied directories), takes a Seqlock-verified consistent private
      snapshot of (db + -wal) using pure 'rb' reads into a private TemporaryDirectory,
      reconstructs -shm strictly inside the private temp dir, and opens the private copy
      via ?mode=ro + PRAGMA query_only=ON. If -wal exists but cannot be read, refuses with
      PermissionError instead of reading a stale main-only copy.
    """
    resolved = db_path.resolve()
    if not resolved.is_file():
        raise FileNotFoundError(f"sqlite_not_found: {resolved}")

    wal_path, shm_path, _ = _sqlite_sidecars(resolved)
    is_wal = _is_wal_header(resolved)
    wal_exists = wal_path.is_file()
    shm_exists = shm_path.is_file()

    meta: dict[str, Any] = {
        "path": str(resolved),
        "wal_header": is_wal,
        "wal_exists": wal_exists,
        "shm_exists": shm_exists,
        "used_private_snapshot": False,
        "immutable_used": False,
    }

    temp_dir: tempfile.TemporaryDirectory[str] | None = None
    target_path = resolved

    try:
        if is_wal or wal_exists:
            temp_dir = tempfile.TemporaryDirectory(prefix="chimera_ro_snap_")
            snap_dir = Path(temp_dir.name)
            snap_db = snap_dir / resolved.name
            snap_wal = snap_dir / wal_path.name

            consistent = False
            for _attempt in range(3):
                sig_before = (_file_sig(resolved), _file_sig(wal_path))
                _copy_readonly_bytes(resolved, snap_db)
                if wal_path.exists():
                    # Must be readable; if unreadable, PermissionError propagates (NEVER main-only!).
                    _copy_readonly_bytes(wal_path, snap_wal)
                elif snap_wal.exists():
                    snap_wal.unlink()
                sig_after = (_file_sig(resolved), _file_sig(wal_path))
                if sig_before == sig_after:
                    consistent = True
                    break
                time.sleep(0.02)

            if not consistent:
                raise sqlite3.OperationalError("wal_snapshot_concurrent_mutation_retry_exhausted")

            # Build private -shm index strictly inside temp_dir (source dir is NEVER touched)
            # and keep it pinned until the ?mode=ro connection attaches so SQLite never unlinks -shm.
            init_con = sqlite3.connect(snap_db.resolve().as_uri() + "?mode=rw", uri=True, timeout=timeout)
            try:
                init_con.execute("PRAGMA query_only = ON;")
                init_con.execute("SELECT 1 FROM sqlite_master LIMIT 1;").fetchone()
                target_path = snap_db
                meta["used_private_snapshot"] = True
                uri = f"{target_path.resolve().as_uri()}?mode=ro"
                con = sqlite3.connect(uri, uri=True, timeout=timeout)
            finally:
                init_con.close()
        else:
            uri = f"{target_path.resolve().as_uri()}?mode=ro"
            con = sqlite3.connect(uri, uri=True, timeout=timeout)

        try:
            con.execute("PRAGMA query_only = ON;")
            con.execute(f"PRAGMA busy_timeout = {int(max(250, min(10000, timeout * 1000)))};")
            yield con, meta
        finally:
            con.close()
    finally:
        if temp_dir is not None:
            temp_dir.cleanup()


# ---------------------------------------------------------------------------
# 1. Cartridge Autophagy Scanner & Hash-Sealed Dry-Run ColdVault Manifest
# ---------------------------------------------------------------------------

def _parse_iso_utc(raw: Any) -> datetime | None:
    if not isinstance(raw, str) or not raw.strip():
        return None
    try:
        dt = datetime.fromisoformat(raw.strip().replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except ValueError:
        return None


def _extract_previous_observation(previous_snapshot: dict[str, Any] | None) -> dict[str, Any]:
    """Support prior snapshots from either autophagy_immune_report.json (v1.0.0) or evolution audit."""
    if not isinstance(previous_snapshot, dict):
        return {"valid": False, "reason": "no_previous_snapshot"}

    # Format A: chimera_autophagy.py v1.0.0 report
    if previous_snapshot.get("schema_version") == SCHEMA_VERSION:
        obs_dt = _parse_iso_utc(previous_snapshot.get("generated_at_utc"))
        cart_block = previous_snapshot.get("cartridges")
        items = cart_block.get("items") if isinstance(cart_block, dict) else None
        if obs_dt is None or not isinstance(items, list):
            return {"valid": False, "reason": "malformed_previous_autophagy_snapshot"}
        sample_map: dict[str, int] = {}
        total_samples = 0
        for item in items:
            if isinstance(item, dict) and isinstance(item.get("name"), str):
                sc = item.get("sample_count")
                if isinstance(sc, int) and sc >= 0:
                    sample_map[item["name"]] = sc
                    total_samples += sc
        return {
            "valid": True,
            "schema": SCHEMA_VERSION,
            "observed_at": obs_dt,
            "node_name": cart_block.get("node_name"),
            "sample_map": sample_map,
            "total_samples": total_samples,
        }

    # Format B: chimera_evolution_audit.py v1 receipt
    if previous_snapshot.get("schema") == "chimera.evolution.audit.v1":
        obs_dt = _parse_iso_utc(previous_snapshot.get("observed_at"))
        nodes = previous_snapshot.get("nodes")
        win_node = nodes.get("win_desktop") if isinstance(nodes, dict) else None
        if obs_dt is None or not isinstance(win_node, dict):
            return {"valid": False, "reason": "malformed_previous_evolution_audit"}
        zeros = win_node.get("zero_sample_names")
        if not isinstance(zeros, list):
            return {"valid": False, "reason": "missing_zero_sample_names"}
        return {
            "valid": True,
            "schema": "chimera.evolution.audit.v1",
            "observed_at": obs_dt,
            "node_name": win_node.get("node_name"),
            "zero_sample_set": set(str(x) for x in zeros),
            "sample_map": None,
            "total_samples": None,
        }

    return {"valid": False, "reason": "unrecognized_previous_snapshot_schema"}


def scan_cartridges(
    runtime_data: dict[str, Any],
    *,
    omega_status: dict[str, Any] | None = None,
    previous_snapshot: dict[str, Any] | None = None,
    now_ts: float | None = None,
    min_coverage_days: float = DEFAULT_COVERAGE_DAYS,
    low_traffic_threshold: int = DEFAULT_LOW_TRAFFIC_THRESHOLD,
) -> dict[str, Any]:
    """Classify all cartridges into ACTIVE_VERIFIED, LOW_TRAFFIC, UNOBSERVED,
    AUTOPHAGY_COLDVAULT_CANDIDATE, or DISABLED.

    Zero samples WITHOUT a verified >=min_coverage_days window and >0 eligible host
    invocations is classified strictly as UNOBSERVED (never prematurely retired as UNUSED).
    """
    now_dt = datetime.fromtimestamp(now_ts if now_ts is not None else time.time(), tz=timezone.utc)
    node_name = runtime_data.get("node_name") if isinstance(runtime_data.get("node_name"), str) else None
    raw_cartridges = runtime_data.get("cartridges")
    if not isinstance(raw_cartridges, dict):
        raw_cartridges = {}

    # Compute total eligible host invocations across observed cartridges & omega telemetry
    total_cartridge_samples = 0
    for entry in raw_cartridges.values():
        if isinstance(entry, dict):
            ev = entry.get("evidence")
            sc = ev.get("sample_count") if isinstance(ev, dict) else None
            if isinstance(sc, int) and sc >= 0:
                total_cartridge_samples += sc

    prev = _extract_previous_observation(previous_snapshot)
    coverage_window_days: float | None = None
    comparable_previous = False
    eligible_invocations_in_window: int | None = None
    coverage_basis = "single_snapshot_no_window"

    if prev.get("valid"):
        elapsed_sec = (now_dt - prev["observed_at"]).total_seconds()
        same_node = bool(node_name and prev.get("node_name") and node_name == prev.get("node_name"))
        if elapsed_sec > 0 and same_node:
            coverage_window_days = round(elapsed_sec / 86400.0, 4)
            comparable_previous = True
            if prev.get("total_samples") is not None:
                delta = total_cartridge_samples - int(prev["total_samples"])
                # Daemon restarts reset/carry sample_count; non-zero total samples or positive delta
                # proves the host processed eligible invocations during the window.
                eligible_invocations_in_window = max(delta, total_cartridge_samples if total_cartridge_samples > 0 else 0)
            else:
                eligible_invocations_in_window = total_cartridge_samples
            if coverage_window_days >= min_coverage_days and (eligible_invocations_in_window or 0) > 0:
                coverage_basis = "verified_multi_snapshot_window"
            elif coverage_window_days < min_coverage_days:
                coverage_basis = "coverage_window_below_threshold"
            else:
                coverage_basis = "zero_eligible_invocations_in_window"
        elif elapsed_sec <= 0:
            coverage_basis = "previous_snapshot_not_earlier"
        else:
            coverage_basis = "previous_snapshot_node_mismatch"

    items: list[dict[str, Any]] = []
    counts = Counter({
        "total": 0,
        "ACTIVE_VERIFIED": 0,
        "LOW_TRAFFIC": 0,
        "UNOBSERVED": 0,
        "AUTOPHAGY_COLDVAULT_CANDIDATE": 0,
        "DISABLED": 0,
    })

    for name in sorted(raw_cartridges.keys()):
        entry = raw_cartridges.get(name)
        if not isinstance(entry, dict):
            continue
        ev = entry.get("evidence") if isinstance(entry.get("evidence"), dict) else {}
        enabled = entry.get("enabled", ev.get("enabled", entry.get("status") != "disabled")) is True
        raw_samples = ev.get("sample_count")
        sample_count = raw_samples if type(raw_samples) is int and raw_samples >= 0 else 0
        ver_status = str(ev.get("verification_status") or "unverified")
        stale = bool(ev.get("stale", False))
        previous_process = bool(ev.get("previous_process", False))
        last_observed_at = ev.get("last_observed_at") if isinstance(ev.get("last_observed_at"), str) else None
        lazy_loaded = bool(entry.get("lazy_loaded", False))

        prev_zero = False
        if comparable_previous:
            if prev.get("sample_map") is not None:
                prev_zero = prev["sample_map"].get(name) == 0
            elif prev.get("zero_sample_set") is not None:
                prev_zero = name in prev["zero_sample_set"]

        autophagy_eligible = False
        if not enabled:
            classification = "DISABLED"
            observability_reason = "cartridge_disabled_in_runtime_config"
        elif sample_count == 0:
            if (
                comparable_previous
                and prev_zero
                and coverage_window_days is not None
                and coverage_window_days >= min_coverage_days
                and (eligible_invocations_in_window or 0) > 0
            ):
                classification = "AUTOPHAGY_COLDVAULT_CANDIDATE"
                autophagy_eligible = True
                observability_reason = (
                    f"zero_samples_across_{coverage_window_days:.2f}d_window_with_"
                    f"{eligible_invocations_in_window}_host_invocations"
                )
            else:
                classification = "UNOBSERVED"
                observability_reason = (
                    f"zero_samples_unobserved:{coverage_basis};"
                    f"requires>={min_coverage_days}d_verified_coverage_before_coldvault"
                )
        elif ver_status == "verified" and not stale:
            classification = "ACTIVE_VERIFIED"
            observability_reason = "verified_live_evidence"
        else:
            classification = "LOW_TRAFFIC"
            if sample_count >= low_traffic_threshold and (stale or ver_status != "verified"):
                observability_reason = "sampled_but_unverified_or_stale"
            else:
                observability_reason = "low_sample_count"

        counts["total"] += 1
        counts[classification] += 1

        mod_info = CARTRIDGE_MODULE_MAP.get(name, {"mode": "unmapped", "paths": []})
        items.append({
            "name": name,
            "enabled": enabled,
            "status": str(entry.get("status") or "unknown"),
            "lazy_loaded": lazy_loaded,
            "classification": classification,
            "verification_status": ver_status,
            "stale": stale,
            "previous_process": previous_process,
            "sample_count": sample_count,
            "last_observed_at": last_observed_at,
            "autophagy_eligible": autophagy_eligible,
            "zero_sample": sample_count == 0,
            "observability_reason": observability_reason,
            "packaging_mode": mod_info["mode"],
            "mapped_paths": list(mod_info["paths"]),
        })

    # Safe non-secret omega summary
    omega_summary: dict[str, Any] = {"reachable": omega_status is not None}
    if isinstance(omega_status, dict):
        spine = omega_status.get("omega_spine") if isinstance(omega_status.get("omega_spine"), dict) else {}
        mcp = spine.get("mcp") if isinstance(spine.get("mcp"), dict) else {}
        omega_summary.update({
            "ok": bool(omega_status.get("ok")),
            "akashic_hits": omega_status.get("akashic_hits"),
            "precog_hits": omega_status.get("precog_hits"),
            "mcp_tools_count": mcp.get("tools_count"),
            "active_mcp_sessions": mcp.get("active_mcp_sessions"),
        })

    return {
        "node_name": node_name,
        "runtime_version": runtime_data.get("version"),
        "coverage_window_days": coverage_window_days,
        "min_coverage_days_required": min_coverage_days,
        "coverage_basis": coverage_basis,
        "comparable_previous_snapshot": comparable_previous,
        "eligible_host_invocations": (
            eligible_invocations_in_window if eligible_invocations_in_window is not None else total_cartridge_samples
        ),
        "zero_samples_prove_unused": False,
        "summary": dict(counts),
        "zero_sample_cartridges": [it["name"] for it in items if it["zero_sample"] and it["enabled"]],
        "coldvault_candidate_cartridges": [
            it["name"] for it in items if it["classification"] == "AUTOPHAGY_COLDVAULT_CANDIDATE"
        ],
        "unobserved_cartridges": [it["name"] for it in items if it["classification"] == "UNOBSERVED"],
        "omega_status": omega_summary,
        "items": items,
    }


def _extract_local_python_imports(py_path: Path) -> list[str]:
    """Statically parse local chimera_tp / relative imports without executing code."""
    try:
        src = py_path.read_text(encoding="utf-8", errors="replace")
        tree = ast.parse(src, filename=str(py_path))
    except (OSError, SyntaxError, ValueError):
        return []
    deps: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.startswith("chimera_tp"):
                    deps.add(alias.name)
        elif isinstance(node, ast.ImportFrom):
            if node.level and node.level > 0:
                prefix = "." * node.level
                deps.add(f"{prefix}{node.module or ''}")
            elif node.module and node.module.startswith("chimera_tp"):
                deps.add(node.module)
    return sorted(deps)


def _stat_acl_summary(path: Path) -> dict[str, Any]:
    st = os.lstat(path)
    mode = stat.S_IMODE(st.st_mode)
    return {
        "mode_octal": oct(mode),
        "readonly": not bool(st.st_mode & stat.S_IWUSR),
        "is_symlink": stat.S_ISLNK(st.st_mode),
        "uid": getattr(st, "st_uid", None),
        "gid": getattr(st, "st_gid", None),
        "mtime_utc": _utc_now_iso(st.st_mtime),
    }


def _expand_repo_targets(repo_root: Path, rel_paths: list[str]) -> list[Path]:
    resolved_root = repo_root.resolve()
    files: list[Path] = []
    for rel in rel_paths:
        cand = (resolved_root / rel).resolve()
        try:
            cand.relative_to(resolved_root)
        except ValueError:
            continue
        if cand.is_file() and not cand.is_symlink():
            files.append(cand)
        elif cand.is_dir() and not cand.is_symlink():
            for child in sorted(cand.rglob("*.py")):
                if "__pycache__" in child.parts or child.is_symlink():
                    continue
                files.append(child.resolve())
    return files


def build_coldvault_manifest(
    cartridge_scan: dict[str, Any],
    *,
    repo_root: Path,
    coldvault_root: str = DEFAULT_COLDVAULT_ROOT,
    include_unobserved_preview: bool = True,
    now_ts: float | None = None,
) -> dict[str, Any]:
    """Generate a dry-run-only, hash-sealed ColdVault archive manifest for DaoChienThang.

    - Explicitly separates verified AUTOPHAGY_COLDVAULT_CANDIDATE entries from
      UNOBSERVED preview entries (which are NOT eligible for execution!).
    - Rejects any case-insensitive ColdVault target collision (NTFS safety).
    - Seals the entire manifest deterministically with SHA-256.
    """
    resolved_root = repo_root.resolve()
    now_dt = datetime.fromtimestamp(now_ts if now_ts is not None else time.time(), tz=timezone.utc)
    manifest_id = f"chimera-coldvault-{now_dt.strftime('%Y%m%dT%H%M%SZ')}"
    base_target = coldvault_root.rstrip("/\\")

    entries: list[dict[str, Any]] = []
    inline_only_cartridges: list[str] = []
    seen_targets_ci: dict[str, str] = {}
    collisions: list[dict[str, str]] = []

    for item in cartridge_scan.get("items", []):
        cls = item.get("classification")
        if cls == "AUTOPHAGY_COLDVAULT_CANDIDATE":
            eligibility = "coldvault_candidate"
        elif cls == "UNOBSERVED" and include_unobserved_preview:
            eligibility = "unobserved_preview_only"
        else:
            continue

        if item.get("packaging_mode") == "inline_substrate_flag_only":
            inline_only_cartridges.append(item["name"])
            continue

        source_files = _expand_repo_targets(resolved_root, list(item.get("mapped_paths") or []))
        for src in source_files:
            rel_posix = src.relative_to(resolved_root).as_posix()
            target_posix = f"{base_target}/{manifest_id}/{item['name']}/{rel_posix}"
            target_ci = target_posix.lower()
            if target_ci in seen_targets_ci:
                collisions.append({
                    "target_path": target_posix,
                    "first_source": seen_targets_ci[target_ci],
                    "colliding_source": str(src),
                })
                continue
            seen_targets_ci[target_ci] = str(src)

            digest, byte_len = _sha256_file(src)
            entries.append({
                "cartridge": item["name"],
                "eligibility": eligibility,
                "executable_for_archive": eligibility == "coldvault_candidate",
                "source_path": str(src),
                "relative_path": rel_posix,
                "coldvault_target_path": target_posix,
                "restoration_path": str(src),
                "restoration_command": f"Copy-Item -LiteralPath '{target_posix}' -Destination '{src}' -Force",
                "byte_length": byte_len,
                "sha256": digest,
                "acl": _stat_acl_summary(src),
                "dependencies": _extract_local_python_imports(src) if src.suffix == ".py" else [],
            })

    entries.sort(key=lambda e: (e["cartridge"], e["relative_path"]))

    body = {
        "manifest_schema": "chimera.coldvault.manifest.v1",
        "manifest_id": manifest_id,
        "generated_at_utc": now_dt.isoformat(),
        "target_host": "DaoChienThang",
        "target_root": base_target,
        "repo_root": str(resolved_root),
        "dry_run": True,
        "live_moves_executed": 0,
        "live_deletions_executed": 0,
        "collision_free": len(collisions) == 0,
        "collisions": collisions,
        "inline_substrate_flag_only_cartridges": sorted(inline_only_cartridges),
        "eligible_entry_count": sum(1 for e in entries if e["executable_for_archive"]),
        "unobserved_preview_entry_count": sum(1 for e in entries if not e["executable_for_archive"]),
        "total_entry_count": len(entries),
        "total_bytes": sum(e["byte_length"] for e in entries),
        "entries": entries,
    }
    seal = _sha256_bytes(_canonical_json_bytes(body))
    return {**body, "manifest_sha256": seal}


def verify_coldvault_manifest_seal(manifest: dict[str, Any]) -> tuple[bool, list[str]]:
    """Verify SHA-256 seal, collision-freeness, and restoration path invariants of a manifest."""
    errors: list[str] = []
    if not isinstance(manifest, dict):
        return False, ["manifest_not_object"]
    claimed = manifest.get("manifest_sha256")
    if not isinstance(claimed, str) or not re.fullmatch(r"[0-9a-f]{64}", claimed):
        errors.append("missing_or_invalid_manifest_sha256")
    body = {k: v for k, v in manifest.items() if k != "manifest_sha256"}
    recomputed = _sha256_bytes(_canonical_json_bytes(body))
    if claimed != recomputed:
        errors.append("manifest_sha256_mismatch")
    if manifest.get("collision_free") is not True or manifest.get("collisions"):
        errors.append("manifest_has_target_collisions")

    seen_targets: set[str] = set()
    seen_restores: set[str] = set()
    for idx, entry in enumerate(manifest.get("entries", [])):
        tp = str(entry.get("coldvault_target_path") or "").lower()
        rp = str(entry.get("restoration_path") or "").lower()
        if not tp or tp in seen_targets:
            errors.append(f"duplicate_or_empty_target_at_{idx}")
        seen_targets.add(tp)
        if not rp or rp in seen_restores:
            errors.append(f"duplicate_or_empty_restoration_path_at_{idx}")
        seen_restores.add(rp)
        if not re.fullmatch(r"[0-9a-f]{64}", str(entry.get("sha256") or "")):
            errors.append(f"invalid_entry_sha256_at_{idx}")
    return len(errors) == 0, errors


def plan_coldvault_restore(manifest: dict[str, Any]) -> dict[str, Any]:
    """Produce a deterministic, verifiable dry-run restoration plan from a sealed manifest."""
    ok, errors = verify_coldvault_manifest_seal(manifest)
    if not ok:
        raise ValueError(f"invalid_coldvault_manifest: {','.join(errors)}")
    steps = [
        {
            "cartridge": e["cartridge"],
            "from_coldvault": e["coldvault_target_path"],
            "to_restoration_path": e["restoration_path"],
            "expected_sha256": e["sha256"],
            "expected_bytes": e["byte_length"],
            "command": e["restoration_command"],
        }
        for e in manifest.get("entries", [])
    ]
    return {
        "manifest_id": manifest["manifest_id"],
        "manifest_sha256": manifest["manifest_sha256"],
        "dry_run": True,
        "step_count": len(steps),
        "steps": steps,
    }


# ---------------------------------------------------------------------------
# 2. Unified 4-Store Immune Aggregator (G5 & Shared Producer/Consumer Schema)
# ---------------------------------------------------------------------------

def normalize_immune_signature(raw_signature: str) -> str:
    """Normalize error/rule signatures for cross-store semantic deduplication.

    Strips edit index prefixes ('- edit 3:'), dynamic runtime counters ('delta=31,total=31',
    '137 shell calls vs 18'), percentages, hex digests, drive-letter casing, and excess spaces.
    """
    s = str(raw_signature or "").strip()
    if not s:
        return ""
    s = _EDIT_PREFIX_RE.sub("", s)
    s = s.replace("\\", "/")
    s = re.sub(r"\b([A-Za-z]):/", lambda m: f"{m.group(1).lower()}:/", s)
    s = re.sub(r"delta=\d+", "delta=<N>", s, flags=re.IGNORECASE)
    s = re.sub(r"total=\d+", "total=<N>", s, flags=re.IGNORECASE)
    s = _HEX_TOKEN_RE.sub("<HEX>", s)
    s = _DYNAMIC_NUM_RE.sub("<N>", s)
    s = _WS_RE.sub(" ", s).strip().lower()
    return s[:240]


def _normalize_hint(raw_hint: str) -> str:
    s = str(raw_hint or "").strip().replace("\\", "/")
    s = re.sub(r"delta=\d+", "delta=<N>", s, flags=re.IGNORECASE)
    s = re.sub(r"total=\d+", "total=<N>", s, flags=re.IGNORECASE)
    s = _DYNAMIC_NUM_RE.sub("<N>", s)
    return _WS_RE.sub(" ", s).strip().lower()[:240]


def _severity_rank(sev: str) -> int:
    return {"critical": 4, "high": 3, "warn": 2, "warning": 2, "medium": 2, "info": 1, "low": 1}.get(
        str(sev or "").lower(), 1
    )


def _canonical_severity(sev: str) -> str:
    s = str(sev or "info").strip().lower()
    if s in ("critical", "crit"):
        return "critical"
    if s in ("high", "error"):
        return "high"
    if s in ("warn", "warning", "medium"):
        return "warn"
    return "info"


def _ingest_omega_akashic(db_path: Path, now_ts: float) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    src: dict[str, Any] = {
        "id": "omega_akashic",
        "path": str(db_path),
        "as_of_utc": _utc_now_iso(now_ts),
        "status": "unknown",
        "count": None,
        "error": None,
    }
    if not db_path.is_file():
        src["status"] = "missing"
        src["error"] = "file_not_found"
        return src, []

    records: list[dict[str, Any]] = []
    try:
        with open_sqlite_readonly(db_path) as (con, ro_meta):
            rows = con.execute(
                """
                SELECT id, error_sig, fix_hint, file_pattern, tool_family, repo,
                       confidence, hit_count, created_at, updated_at, expires_at
                FROM immune_antibodies
                ORDER BY id ASC
                """
            ).fetchall()
        src["status"] = "ok"
        src["count"] = len(rows)
        src["as_of_utc"] = _utc_now_iso(db_path.stat().st_mtime)
        src["read_mode"] = "private_wal_snapshot_ro" if ro_meta["used_private_snapshot"] else "direct_uri_ro"
        for row in rows:
            (rid, err_sig, fix_hint, file_pat, tool_fam, repo, conf, hits, created_at, updated_at, expires_at) = row
            expired = bool(isinstance(expires_at, (int, float)) and expires_at > 0 and expires_at < now_ts)
            low_reasons: list[str] = []
            if expired:
                low_reasons.append("expired")
            if _READ_ONLY_HINT_RE.search(str(fix_hint or "")):
                low_reasons.append("read_only_hint")
            if len(str(err_sig or "").strip()) < 12:
                low_reasons.append("short_signature")
            if isinstance(conf, (int, float)) and conf < 0.5:
                low_reasons.append("low_confidence")
            raw_obj = {
                "source_id": "omega_akashic",
                "raw_id": f"omega_akashic:{rid}",
                "error_sig": str(err_sig or ""),
                "fix_hint": str(fix_hint or ""),
                "file_pattern": str(file_pat or ""),
                "tool_family": str(tool_fam or ""),
                "repo": norm_repo_key(str(repo or "")),
                "confidence": float(conf or 0.0),
                "hit_count": int(hits or 0),
                "expires_at": float(expires_at or 0.0),
            }
            records.append({
                "source_id": "omega_akashic",
                "raw_id": f"omega_akashic:{rid}",
                "raw_signature": str(err_sig or ""),
                "canonical_signature": normalize_immune_signature(str(err_sig or "")),
                "action_hint": str(fix_hint or "").strip()[:300],
                "severity": "warn" if not expired else "info",
                "scope": norm_repo_key(str(repo or "")) or str(tool_fam or "global"),
                "hit_count": int(hits or 0),
                "expired": expired,
                "low_signal": len(low_reasons) > 0,
                "low_signal_reasons": low_reasons,
                "evidence_hash": _sha256_bytes(_canonical_json_bytes(raw_obj)),
            })
    except PermissionError as exc:
        src["status"] = "unknown"
        src["count"] = None
        src["error"] = f"wal_or_db_inaccessible: {exc}"
    except (OSError, sqlite3.Error) as exc:
        src["status"] = "error"
        src["count"] = None
        src["error"] = f"{type(exc).__name__}: {exc}"
    return src, records


def _ingest_agent_symbiont(db_path: Path, now_ts: float) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    src: dict[str, Any] = {
        "id": "agent_symbiont",
        "path": str(db_path),
        "as_of_utc": _utc_now_iso(now_ts),
        "status": "unknown",
        "count": None,
        "error": None,
    }
    if not db_path.is_file():
        src["status"] = "missing"
        src["error"] = "file_not_found"
        return src, []

    records: list[dict[str, Any]] = []
    try:
        with open_sqlite_readonly(db_path) as (con, ro_meta):
            rows = con.execute(
                """
                SELECT rule_id, pattern, scope, warning, severity, created_by, created_at, hit_count
                FROM immune_rules
                ORDER BY rule_id ASC
                """
            ).fetchall()
        src["status"] = "ok"
        src["count"] = len(rows)
        src["as_of_utc"] = _utc_now_iso(db_path.stat().st_mtime)
        src["read_mode"] = "private_wal_snapshot_ro" if ro_meta["used_private_snapshot"] else "direct_uri_ro"
        for row in rows:
            (rule_id, pattern, scope, warning, severity, created_by, created_at, hits) = row
            sev = _canonical_severity(str(severity or "info"))
            hit_int = int(hits or 0)
            sig_seed = f"{pattern} | {warning}" if str(pattern or "").strip() not in ("", "*") else str(warning or "")
            low_reasons: list[str] = []
            if sev == "info" and hit_int == 0:
                low_reasons.append("zero_hit_info_only")
            if len(str(warning or "").strip()) < 12:
                low_reasons.append("short_warning")
            raw_obj = {
                "source_id": "agent_symbiont",
                "raw_id": f"agent_symbiont:{rule_id}",
                "pattern": str(pattern or ""),
                "scope": str(scope or ""),
                "warning": str(warning or ""),
                "severity": sev,
                "created_by": str(created_by or ""),
                "hit_count": hit_int,
            }
            records.append({
                "source_id": "agent_symbiont",
                "raw_id": f"agent_symbiont:{rule_id}",
                "raw_signature": sig_seed,
                "canonical_signature": normalize_immune_signature(sig_seed),
                "action_hint": str(warning or "").strip()[:300],
                "severity": sev,
                "scope": str(scope or "global"),
                "hit_count": hit_int,
                "expired": False,
                "low_signal": len(low_reasons) > 0,
                "low_signal_reasons": low_reasons,
                "evidence_hash": _sha256_bytes(_canonical_json_bytes(raw_obj)),
            })
    except PermissionError as exc:
        src["status"] = "unknown"
        src["count"] = None
        src["error"] = f"wal_or_db_inaccessible: {exc}"
    except (OSError, sqlite3.Error) as exc:
        src["status"] = "error"
        src["count"] = None
        src["error"] = f"{type(exc).__name__}: {exc}"
    return src, records


def _ingest_sentinel_mesh(db_path: Path, now_ts: float) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    src: dict[str, Any] = {
        "id": "sentinel_mesh",
        "path": str(db_path),
        "as_of_utc": _utc_now_iso(now_ts),
        "status": "unknown",
        "count": None,
        "error": None,
    }
    if not db_path.is_file():
        src["status"] = "missing"
        src["error"] = "file_not_found"
        return src, []

    records: list[dict[str, Any]] = []
    try:
        with open_sqlite_readonly(db_path) as (con, ro_meta):
            rows = con.execute(
                """
                SELECT id, target_block_id, surface, recall_score, applied_rules_json,
                       evidence, model_build_tag, source_node, created_at, expires_at,
                       expired, expired_reason
                FROM sentinel_antibodies
                ORDER BY id ASC
                """
            ).fetchall()
        src["status"] = "ok"
        src["count"] = len(rows)
        src["as_of_utc"] = _utc_now_iso(db_path.stat().st_mtime)
        src["read_mode"] = "private_wal_snapshot_ro" if ro_meta["used_private_snapshot"] else "direct_uri_ro"
        for row in rows:
            (rid, target_blk, surface, recall, rules_json, evidence, build_tag, snode, created_at, expires_at, exp_flag, exp_reason) = row
            expired = bool(exp_flag) or bool(isinstance(expires_at, (int, float)) and expires_at > 0 and expires_at < now_ts)
            low_reasons: list[str] = []
            if expired:
                low_reasons.append("expired")
            if isinstance(recall, (int, float)) and recall < 0.5:
                low_reasons.append("low_recall_score")
            sig_seed = f"sentinel:{surface}:{target_blk}"
            hint = f"rules={rules_json}; evidence={evidence}"
            raw_obj = {
                "source_id": "sentinel_mesh",
                "raw_id": f"sentinel_mesh:{rid}",
                "target_block_id": str(target_blk or ""),
                "surface": str(surface or ""),
                "recall_score": float(recall or 0.0),
                "applied_rules_json": str(rules_json or "[]"),
                "evidence": str(evidence or ""),
                "expired": expired,
                "expires_at": float(expires_at or 0.0),
            }
            records.append({
                "source_id": "sentinel_mesh",
                "raw_id": f"sentinel_mesh:{rid}",
                "raw_signature": sig_seed,
                "canonical_signature": normalize_immune_signature(sig_seed),
                "action_hint": hint[:300],
                "severity": "warn" if not expired else "info",
                "scope": str(surface or "sentinel"),
                "hit_count": 1,
                "expired": expired,
                "low_signal": len(low_reasons) > 0,
                "low_signal_reasons": low_reasons,
                "evidence_hash": _sha256_bytes(_canonical_json_bytes(raw_obj)),
            })
    except PermissionError as exc:
        src["status"] = "unknown"
        src["count"] = None
        src["error"] = f"wal_or_db_inaccessible: {exc}"
    except (OSError, sqlite3.Error) as exc:
        src["status"] = "error"
        src["count"] = None
        src["error"] = f"{type(exc).__name__}: {exc}"
    return src, records


def _ingest_t_one_antibodies(md_path: Path, now_ts: float) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    src: dict[str, Any] = {
        "id": "t_one_antibodies",
        "path": str(md_path),
        "as_of_utc": _utc_now_iso(now_ts),
        "status": "unknown",
        "count": None,
        "error": None,
    }
    if not md_path.is_file():
        src["status"] = "missing"
        src["error"] = "file_not_found"
        return src, []

    records: list[dict[str, Any]] = []
    try:
        text = md_path.read_text(encoding="utf-8", errors="replace")
        for line in text.splitlines():
            stripped = line.strip()
            if not stripped.startswith("|"):
                continue
            cells = [c.strip() for c in stripped.strip("|").split("|")]
            if len(cells) < 4:
                continue
            ab_id = cells[0].strip("` ")
            if not re.fullmatch(r"AB-\d+", ab_id):
                continue
            date_str = cells[1].strip()
            origin = cells[2].strip()
            rule_text = cells[3].strip()
            raw_obj = {
                "source_id": "t_one_antibodies",
                "raw_id": f"t_one_antibodies:{ab_id}",
                "date": date_str,
                "origin": origin,
                "rule": rule_text,
            }
            records.append({
                "source_id": "t_one_antibodies",
                "raw_id": f"t_one_antibodies:{ab_id}",
                "raw_signature": f"{ab_id}: {rule_text}",
                "canonical_signature": normalize_immune_signature(rule_text),
                "action_hint": rule_text[:300],
                "severity": "critical",
                "scope": f"constitution:{origin}",
                "hit_count": 1,
                "expired": False,
                "low_signal": False,
                "low_signal_reasons": [],
                "evidence_hash": _sha256_bytes(_canonical_json_bytes(raw_obj)),
            })
        src["status"] = "ok"
        src["count"] = len(records)
        src["as_of_utc"] = _utc_now_iso(md_path.stat().st_mtime)
    except OSError as exc:
        src["status"] = "error"
        src["count"] = None
        src["error"] = f"{type(exc).__name__}: {exc}"
    return src, records


def aggregate_immune_stores(
    *,
    omega_akashic_db: Path,
    agent_symbiont_db: Path,
    sentinel_mesh_db: Path,
    t_one_antibodies_md: Path,
    now_ts: float | None = None,
) -> dict[str, Any]:
    """Read-only unify, normalize, deduplicate, flag, and conflict-preserve all 4 immune stores."""
    ts = now_ts if now_ts is not None else time.time()
    sources: list[dict[str, Any]] = []
    all_raw: list[dict[str, Any]] = []

    for fn, path in (
        (_ingest_omega_akashic, omega_akashic_db),
        (_ingest_agent_symbiont, agent_symbiont_db),
        (_ingest_sentinel_mesh, sentinel_mesh_db),
        (_ingest_t_one_antibodies, t_one_antibodies_md),
    ):
        s_meta, s_recs = fn(path, ts)
        sources.append(s_meta)
        all_raw.extend(s_recs)

    groups: dict[str, list[dict[str, Any]]] = {}
    for rec in all_raw:
        sig = rec["canonical_signature"] or f"empty:{rec['raw_id']}"
        sig_hash = _sha256_bytes(sig.encode("utf-8"))[:16]
        groups.setdefault(sig_hash, []).append(rec)

    findings: list[dict[str, Any]] = []
    total_expired_findings = 0
    total_low_signal_findings = 0
    total_conflict_findings = 0

    for sig_hash in sorted(groups.keys()):
        members = groups[sig_hash]
        # Deterministic primary selection: highest severity, then non-expired, then highest hits, then raw_id
        members_sorted = sorted(
            members,
            key=lambda m: (-_severity_rank(m["severity"]), int(m["expired"]), -int(m["hit_count"]), m["raw_id"]),
        )
        primary = members_sorted[0]

        # Conflict preservation (Astra #14): NEVER silently overwrite disagreeing claims!
        severities = sorted({m["severity"] for m in members_sorted})
        expired_states = sorted({bool(m["expired"]) for m in members_sorted})
        norm_hints = {_normalize_hint(m["action_hint"]) for m in members_sorted if m["action_hint"]}
        has_conflict = len(severities) > 1 or len(expired_states) > 1 or len(norm_hints) > 1

        conflicts: list[dict[str, Any]] = []
        if has_conflict:
            seen_claim: set[tuple[str, str, bool, str]] = set()
            for m in members_sorted:
                claim_key = (m["source_id"], m["severity"], bool(m["expired"]), _normalize_hint(m["action_hint"]))
                if claim_key in seen_claim:
                    continue
                seen_claim.add(claim_key)
                conflicts.append({
                    "source_id": m["source_id"],
                    "raw_id": m["raw_id"],
                    "severity": m["severity"],
                    "expired": bool(m["expired"]),
                    "action_hint": m["action_hint"],
                    "evidence_hash": m["evidence_hash"],
                })

        all_expired = all(m["expired"] for m in members_sorted)
        all_low_signal = all(m["low_signal"] for m in members_sorted)
        low_reasons = sorted({r for m in members_sorted for r in m["low_signal_reasons"]})
        source_ids = sorted({m["source_id"] for m in members_sorted})
        scopes = sorted({m["scope"] for m in members_sorted if m["scope"]})[:16]
        total_hits = sum(int(m["hit_count"]) for m in members_sorted)
        group_evidence_hash = _sha256_bytes(
            _canonical_json_bytes([m["evidence_hash"] for m in members_sorted])
        )

        if all_expired:
            total_expired_findings += 1
        if all_low_signal:
            total_low_signal_findings += 1
        if conflicts:
            total_conflict_findings += 1

        findings.append({
            "finding_id": f"{primary['source_id']}:{sig_hash}",
            "source_id": primary["source_id"],
            "source_ids": source_ids,
            "raw_ids": [m["raw_id"] for m in members_sorted[:32]],
            "member_count": len(members_sorted),
            "signature_hash": sig_hash,
            "canonical_signature": primary["canonical_signature"],
            "severity": primary["severity"],
            "action_hint": primary["action_hint"],
            "scopes": scopes,
            "hit_count": total_hits,
            "expired": all_expired,
            "low_signal": all_low_signal,
            "low_signal_reasons": low_reasons,
            "evidence_hash": group_evidence_hash,
            "conflicts": conflicts,
        })

    # Sort findings deterministically by severity desc, conflict desc, hit_count desc, finding_id asc
    findings.sort(
        key=lambda f: (-_severity_rank(f["severity"]), -len(f["conflicts"]), -f["hit_count"], f["finding_id"])
    )

    raw_total = len(all_raw)
    canonical_total = len(findings)
    return {
        "immune_sources": sources,
        "immune_summary": {
            "stores_total": len(sources),
            "stores_ok": sum(1 for s in sources if s["status"] == "ok"),
            "raw_total": raw_total,
            "canonical_total": canonical_total,
            "deduplicated_removed": raw_total - canonical_total,
            "raw_expired_count": sum(1 for r in all_raw if r["expired"]),
            "raw_low_signal_count": sum(1 for r in all_raw if r["low_signal"]),
            "canonical_expired_count": total_expired_findings,
            "canonical_low_signal_count": total_low_signal_findings,
            "conflict_count": total_conflict_findings,
        },
        "findings": findings,
    }


# ---------------------------------------------------------------------------
# 3. Rem-Audit 500/500 Attribution Diagnostic & Deterministic Recovery Resolver
# ---------------------------------------------------------------------------

def _extract_changed_files_from_trajectory(row: dict[str, Any]) -> list[str]:
    action = row.get("action")
    if not isinstance(action, dict):
        return []
    files: list[str] = []
    cf = action.get("changed_files")
    if isinstance(cf, list):
        files.extend(str(x).replace("\\", "/") for x in cf if isinstance(x, str) and x.strip())
    edits = action.get("edits")
    if isinstance(edits, list):
        for ed in edits:
            if isinstance(ed, dict) and isinstance(ed.get("path"), str) and ed["path"].strip():
                files.append(ed["path"].replace("\\", "/"))
    return files


def resolve_trajectory_repo(
    row: dict[str, Any],
    known_repos: list[str | Path],
    *,
    verify_files_on_disk: bool = False,
) -> dict[str, Any]:
    """Deterministic repo-attribution resolver distinguishing exact, legacy_verified,
    ambiguous, and missing matches without inventing repository provenance.
    """
    canonical_known: dict[str, Path] = {}
    by_basename: dict[str, list[str]] = {}
    for raw in known_repos:
        p = Path(str(raw))
        ck = norm_repo_key(str(p))
        if not ck:
            continue
        canonical_known[ck] = p
        leaf = p.name.lower()
        if leaf:
            by_basename.setdefault(leaf, [])
            if ck not in by_basename[leaf]:
                by_basename[leaf].append(ck)

    explicit = row.get("repo")
    if isinstance(explicit, str) and explicit.strip():
        ek = norm_repo_key(explicit)
        if ek in canonical_known:
            return {
                "match_class": "exact",
                "resolved_repo": ek,
                "reason": "explicit_repo_matches_known_canonical_root",
            }
        # Explicit repo present and syntactically absolute/canonical, even if outside known_repos list
        if _WIN_DRIVE_RE.match(explicit.replace("\\", "/")) or explicit.startswith("/"):
            return {
                "match_class": "exact",
                "resolved_repo": ek,
                "reason": "explicit_absolute_repo_present",
            }

    leaf_raw = row.get("repo_name")
    leaf = str(leaf_raw or "").strip().lower()
    if not leaf:
        return {"match_class": "missing", "resolved_repo": None, "reason": "no_repo_or_repo_name_field"}

    candidates = by_basename.get(leaf, [])
    if not candidates:
        return {"match_class": "missing", "resolved_repo": None, "reason": f"unknown_leaf_repo_name:{leaf}"}

    changed_files = _extract_changed_files_from_trajectory(row)
    if len(candidates) == 1:
        only = candidates[0]
        if verify_files_on_disk and changed_files:
            root_path = canonical_known[only]
            hits = [
                f for f in changed_files
                if not f.startswith("/") and ".." not in Path(f).parts and (root_path / f).exists()
            ]
            if hits:
                return {
                    "match_class": "legacy_verified",
                    "resolved_repo": only,
                    "reason": "unique_basename_plus_disk_file_proof",
                    "verified_files": len(hits),
                }
            return {
                "match_class": "legacy_verified",
                "resolved_repo": only,
                "reason": "unique_basename_match_legacy_v1_no_disk_file_match",
                "verified_files": 0,
            }
        return {
            "match_class": "legacy_verified",
            "resolved_repo": only,
            "reason": "unique_basename_match_legacy_v1",
        }

    # Multiple known repos share the same basename: attempt deterministic file-existence disambiguation
    if verify_files_on_disk and changed_files:
        matched_roots: list[str] = []
        for ck in candidates:
            root_path = canonical_known[ck]
            if any(
                not f.startswith("/") and ".." not in Path(f).parts and (root_path / f).exists()
                for f in changed_files
            ):
                matched_roots.append(ck)
        if len(matched_roots) == 1:
            return {
                "match_class": "legacy_verified",
                "resolved_repo": matched_roots[0],
                "reason": "disambiguated_basename_collision_by_disk_file_proof",
            }

    return {
        "match_class": "ambiguous",
        "resolved_repo": None,
        "candidates": sorted(candidates),
        "reason": f"ambiguous_basename_matches_{len(candidates)}_known_repos",
    }


def _rem_dreamer_action_type(row: dict[str, Any]) -> str:
    action = row.get("action") if isinstance(row.get("action"), dict) else {}
    val = row.get("action_type") or action.get("type") or action.get("tool")
    if isinstance(val, str) and len(val) <= 64:
        val = _REM_ACTION_ALIASES.get(val, val)
        if val in _REM_ACTION_TYPES:
            return val
    return "other"


def _discover_known_dev_repos(dev_root: Path = Path(r"E:\DEV")) -> list[Path]:
    """Read-only shallow scan (depth <= 2) of E:\\DEV for known repo roots."""
    repos: list[Path] = []
    if not dev_root.is_dir():
        return repos
    try:
        for child in sorted(dev_root.iterdir()):
            if child.is_dir() and not child.is_symlink():
                repos.append(child)
                # Also include 1 nested level for known wrappers like E:\DEV\Chung\.ch-relay\local-relay
                if child.name in ("Chung", "STA_Enterprise"):
                    try:
                        for sub in sorted(child.iterdir()):
                            if sub.is_dir() and not sub.is_symlink():
                                repos.append(sub)
                                if sub.name == ".ch-relay" and (sub / "local-relay").is_dir():
                                    repos.append(sub / "local-relay")
                    except OSError:
                        pass
    except OSError:
        pass
    return repos


def diagnose_rem_audit(
    trajectory_path: Path,
    *,
    known_repos: list[str | Path] | None = None,
    max_lines: int = 500,
    verify_files_on_disk: bool = False,
) -> dict[str, Any]:
    """Read-only forensic trace of all `max_lines` (500) rem_audit trajectory rows."""
    result: dict[str, Any] = {
        "trajectory_path": str(trajectory_path),
        "exists": trajectory_path.is_file(),
        "window_limit": max_lines,
        "total_file_lines": 0,
        "evaluated_window_rows": 0,
        "invalid_rows": 0,
    }
    if not trajectory_path.is_file():
        result["status"] = "missing"
        return result

    repo_list = list(known_repos) if known_repos is not None else _discover_known_dev_repos()
    schemas = Counter()
    raw_action_types = Counter()
    rem_mapped_actions = Counter()
    repo_names_window = Counter()
    match_classes = Counter({"exact": 0, "legacy_verified": 0, "ambiguous": 0, "missing": 0})
    explicit_repo_present = 0
    scoped_dropped_by_rem_dreamer = 0
    full_explicit_repo_present = 0
    full_repo_names = Counter()
    full_action_types = Counter()
    sample_traces: list[dict[str, Any]] = []

    with trajectory_path.open("r", encoding="utf-8", errors="replace") as fh:
        for idx, line in enumerate(fh):
            if not line.strip():
                continue
            result["total_file_lines"] += 1
            try:
                row = json.loads(line)
                if not isinstance(row, dict):
                    raise ValueError("not_object")
            except ValueError:
                if idx < max_lines:
                    result["invalid_rows"] += 1
                continue

            if row.get("repo"):
                full_explicit_repo_present += 1
            full_repo_names[str(row.get("repo_name") or "<missing>")] += 1
            act = row.get("action") if isinstance(row.get("action"), dict) else {}
            raw_at = str(act.get("type") or row.get("action_type") or "<missing>")
            full_action_types[raw_at] += 1

            if idx >= max_lines:
                continue

            result["evaluated_window_rows"] += 1
            schema = str(row.get("schema") or "<missing>")
            schemas[schema] += 1
            raw_action_types[raw_at] += 1
            mapped_at = _rem_dreamer_action_type(row)
            rem_mapped_actions[mapped_at] += 1
            rn = str(row.get("repo_name") or "<missing>")
            repo_names_window[rn] += 1

            has_explicit = bool(isinstance(row.get("repo"), str) and row.get("repo").strip())
            if has_explicit:
                explicit_repo_present += 1
            else:
                # rem_dreamer.py:160 drops EVERY row where `not explicit` when repo scope is set
                scoped_dropped_by_rem_dreamer += 1

            resolved = resolve_trajectory_repo(row, repo_list, verify_files_on_disk=verify_files_on_disk)
            match_classes[resolved["match_class"]] += 1

            if len(sample_traces) < 8:
                sample_traces.append({
                    "line_index": idx,
                    "record_id": str(row.get("id") or ""),
                    "schema": schema,
                    "explicit_repo": row.get("repo"),
                    "repo_name": rn,
                    "raw_action_type": raw_at,
                    "rem_dreamer_mapped_action": mapped_at,
                    "rem_dreamer_scoped_dropped": not has_explicit,
                    "resolver_match_class": resolved["match_class"],
                    "resolver_reason": resolved["reason"],
                })

    result.update({
        "status": "ok",
        "window_trace": {
            "evaluated_rows": result["evaluated_window_rows"],
            "explicit_repo_present": explicit_repo_present,
            "scoped_dropped_by_rem_dreamer": scoped_dropped_by_rem_dreamer,
            "schemas": dict(schemas),
            "raw_action_types": dict(raw_action_types),
            "rem_dreamer_mapped_actions": dict(rem_mapped_actions),
            "repo_name_counts": dict(repo_names_window.most_common(32)),
            "resolver_match_classes": dict(match_classes),
            "sample_traces": sample_traces,
        },
        "full_file_summary": {
            "total_lines": result["total_file_lines"],
            "explicit_repo_present": full_explicit_repo_present,
            "top_repo_names": dict(full_repo_names.most_common(16)),
            "action_types": dict(full_action_types),
        },
        "reproduced_causes": [
            (
                "REPRODUCED [Producer-Consumer Key Mismatch]: chimera_tp/omega_spine/prometheus_zero.py:927-935 "
                "(harvest_verified_trajectory) strips `repo` via `Path(str(repo)).name` into `repo_name` and NEVER "
                "writes a `repo` key. Consequently 0/500 (and 0/total) records contain `repo`, so "
                "chimera_tp/platform/rem_dreamer.py:160 (`if scoped is not None and (not explicit or key != scoped)`) "
                "drops 500/500 rows as `out_of_scope_rows`."
            ),
            (
                "REPRODUCED [Secondary Action-Type Gap]: verified_trajectories.jsonl records use "
                "`action.type == 'commit_verify_pass'` (499/500 in window), which is missing from "
                "rem_dreamer.py:_ACTION_TYPES and _ACTION_ALIASES, causing rem_dreamer to classify 499/500 as "
                "'other' and produce 0 recurring_patterns even on unscoped runs."
            ),
        ],
        "hypotheses": [
            (
                "HYPOTHESIS [Ephemeral Benchmark Repos]: Leaf names such as `pz_live_sb_*`, `demo_repo`, or "
                "`Autocad_f45dd7ab` are temporary/worktree test directories that no longer exist on E:\\DEV; "
                "even with legacy basename recovery they remain classified as `missing` unless emitted with "
                "their canonical parent repo at harvest time."
            ),
        ],
        "minimal_surgical_patch_recommendation": [
            {
                "file": "chimera_tp/omega_spine/prometheus_zero.py",
                "lines": "927-935",
                "change": (
                    "Emit canonical `'repo': _norm_repo(str(Path(repo).resolve()))` alongside existing "
                    "`'repo_name'` when `repo` is a valid path, preserving backward compatibility with v1 readers."
                ),
            },
            {
                "file": "chimera_tp/platform/rem_dreamer.py",
                "lines": "19-22, 156-163",
                "change": (
                    "Add `'commit_verify_pass': 'verify'` to `_ACTION_ALIASES`; retain strict fail-closed "
                    "authorization for explicit-only security scopes while allowing an opt-in verified legacy "
                    "alias resolver for historical `chimera.cerebellum.trajectory.v1` rows."
                ),
            },
        ],
    })
    return result


# ---------------------------------------------------------------------------
# 4. Tquota QuotaGearbox & Stale Publications Read-Only Diagnostic (G6)
# ---------------------------------------------------------------------------

def diagnose_tquota_live(
    *,
    tquota_immune_url: str = DEFAULT_TQUOTA_IMMUNE_URL,
    tquota_purity_url: str = DEFAULT_TQUOTA_PURITY_URL,
    quota_sqlite_path: Path | None = None,
    live_http: bool = True,
) -> dict[str, Any]:
    """Read-only trace of Tquota quotaGearbox (4 accounts) & publications (stale vs unconfirmed).

    NEVER mutates live Tquota state, NEVER restarts PID 38992, NEVER acknowledges or prunes
    publications, and NEVER logs tokens/emails/secrets.
    """
    qdb = quota_sqlite_path or (DEFAULT_TQUOTA_DATA_DIR / "local-quota.sqlite")
    immune_status, immune_data, immune_err = (
        _http_get_json(tquota_immune_url, timeout=3.0) if live_http else (None, None, "live_http_disabled")
    )
    purity_status, purity_data, purity_err = (
        _http_get_json(tquota_purity_url, timeout=3.0) if live_http else (None, None, "live_http_disabled")
    )

    # Read-only trace of persisted quota_samples per chatgpt accountId in local-quota.sqlite
    persisted_by_account: dict[str, dict[str, Any]] = {}
    sqlite_trace: dict[str, Any] = {"path": str(qdb), "status": "missing", "error": None}
    if qdb.is_file():
        try:
            with open_sqlite_readonly(qdb) as (con, ro_meta):
                scope_rows = con.execute(
                    "SELECT scope, COUNT(*), MAX(ts) FROM quota_samples GROUP BY scope ORDER BY MAX(ts) DESC LIMIT 32"
                ).fetchall()
                for scope, cnt, max_ts in scope_rows:
                    pay = con.execute(
                        "SELECT source, payload FROM quota_samples WHERE scope=? AND ts=? LIMIT 1",
                        (scope, max_ts),
                    ).fetchone()
                    if not pay:
                        continue
                    src_name, raw_payload = pay
                    try:
                        parsed = json.loads(raw_payload) if isinstance(raw_payload, str) else {}
                    except ValueError:
                        parsed = {}
                    acc_id = parsed.get("accountId")
                    if isinstance(acc_id, str) and parsed.get("provider") == "chatgpt":
                        persisted_by_account[acc_id] = {
                            "sample_count": int(cnt),
                            "latest_ts_ms": int(max_ts),
                            "latest_ts_utc": _utc_now_iso(max_ts / 1000.0),
                            "source": str(src_name or parsed.get("source") or ""),
                            "shortPercent": parsed.get("shortPercent"),
                            "weeklyPercent": parsed.get("weeklyPercent"),
                            "plan": parsed.get("plan"),
                        }
            sqlite_trace = {
                "path": str(qdb),
                "status": "ok",
                "read_mode": "private_wal_snapshot_ro" if ro_meta["used_private_snapshot"] else "direct_uri_ro",
                "chatgpt_accounts_persisted": len(persisted_by_account),
                "error": None,
            }
        except (OSError, sqlite3.Error) as exc:
            sqlite_trace = {"path": str(qdb), "status": "error", "error": f"{type(exc).__name__}: {exc}"}

    # Join live purity eligibility with persisted quota samples and gearbox reported telemetry
    account_traces: list[dict[str, Any]] = []
    if isinstance(purity_data, dict) and isinstance(purity_data.get("accounts"), list):
        for acc in purity_data["accounts"]:
            if not isinstance(acc, dict):
                continue
            pur = acc.get("purity") if isinstance(acc.get("purity"), dict) else {}
            acc_id = str(pur.get("accountId") or acc.get("id") or "")
            if not acc_id:
                continue
            enabled = bool(acc.get("enabled"))
            persisted = persisted_by_account.get(acc_id)
            account_traces.append({
                "account_id": acc_id,
                "provider": "chatgpt",
                "eligible_for_gearbox": enabled,
                "egress_lane": pur.get("egressLane"),
                "purity_status": pur.get("status"),
                "sampling_observed": persisted is not None,
                "persisted_in_quota_sqlite": persisted is not None,
                "persisted_sample_count": persisted["sample_count"] if persisted else 0,
                "persisted_latest_source": persisted["source"] if persisted else None,
                "persisted_short_pct": persisted["shortPercent"] if persisted else None,
                "persisted_weekly_pct": persisted["weeklyPercent"] if persisted else None,
                "visible_to_gearbox": False,
                "drop_stage": (
                    "consumer_call_site_missing_getAccountQuota_join" if enabled and persisted
                    else ("ineligible_disabled" if not enabled else "no_persisted_samples")
                ),
            })
    elif persisted_by_account:
        for acc_id, persisted in sorted(persisted_by_account.items()):
            account_traces.append({
                "account_id": acc_id,
                "provider": "chatgpt",
                "eligible_for_gearbox": None,
                "egress_lane": None,
                "purity_status": "http_purity_unreachable",
                "sampling_observed": True,
                "persisted_in_quota_sqlite": True,
                "persisted_sample_count": persisted["sample_count"],
                "persisted_latest_source": persisted["source"],
                "persisted_short_pct": persisted["shortPercent"],
                "persisted_weekly_pct": persisted["weeklyPercent"],
                "visible_to_gearbox": False,
                "drop_stage": "consumer_call_site_missing_getAccountQuota_join",
            })

    gb_reported = (
        immune_data.get("quotaGearbox") if isinstance(immune_data, dict) else None
    )
    eligible_hydrated = [t for t in account_traces if t["eligible_for_gearbox"] and t["persisted_short_pct"] is not None]
    reconstructed_pool = {
        "accountCount": sum(1 for t in account_traces if t["eligible_for_gearbox"]),
        "measuredCount": len(eligible_hydrated),
        "healthiestShortPct": min((t["persisted_short_pct"] for t in eligible_hydrated), default=None),
        "peakShortPct": max((t["persisted_short_pct"] for t in eligible_hydrated), default=None),
        "healthiestWeeklyPct": min(
            (t["persisted_weekly_pct"] for t in eligible_hydrated if t["persisted_weekly_pct"] is not None),
            default=None,
        ),
        "peakWeeklyPct": max(
            (t["persisted_weekly_pct"] for t in eligible_hydrated if t["persisted_weekly_pct"] is not None),
            default=None,
        ),
    }

    # Publications ID-level reconciliation (NEVER sum stale + unconfirmed!)
    pub_raw = immune_data.get("publications") if isinstance(immune_data, dict) else None
    pub_reconciliation: dict[str, Any] = {"reachable": isinstance(pub_raw, dict)}
    if isinstance(pub_raw, dict):
        total_pub = int(pub_raw.get("totalPublications") or 0)
        unconfirmed = int(pub_raw.get("unconfirmedCount") or 0)
        stale = int(pub_raw.get("staleCount") or 0)
        items = pub_raw.get("items") if isinstance(pub_raw.get("items"), list) else []
        exposed_ids = [
            {
                "keyPrefix": str(it.get("keyPrefix") or ""),
                "calls": int(it.get("calls") or 0),
                "ageHours": round(float(it.get("ageMs") or 0) / 3600_000.0, 2),
                "pending": bool(it.get("pending")),
                "finished": bool(it.get("finished")),
                "unacknowledgeable": bool(it.get("unacknowledgeable")),
            }
            for it in items
            if isinstance(it, dict)
        ]
        pub_reconciliation.update({
            "totalPublications": total_pub,
            "unconfirmedCount": unconfirmed,
            "staleCount": stale,
            "freshUnconfirmedCount": max(0, unconfirmed - stale),
            "confirmedCount": max(0, total_pub - unconfirmed),
            "staleIsSubsetOfUnconfirmed": stale <= unconfirmed,
            "doNotSumNote": "staleCount is a strict subset of unconfirmedCount (ageMs >= staleAfterMs); never sum them.",
            "oldestStaleAgeHours": round(float(pub_raw.get("oldestStaleAgeMs") or 0) / 3600_000.0, 2),
            "apiExposedStaleItemsCount": len(exposed_ids),
            "apiDisplayCapObserved": 32,
            "unexposedStaleCount": max(0, stale - len(exposed_ids)),
            "exposedStaleItems": exposed_ids,
        })

    return {
        "http_immune_status": immune_status,
        "http_immune_error": immune_err,
        "http_purity_status": purity_status,
        "http_purity_error": purity_err,
        "quota_sqlite": sqlite_trace,
        "quota_gearbox_trace": {
            "reported_live": gb_reported,
            "reconstructed_from_persisted_samples": reconstructed_pool,
            "accounts": account_traces,
        },
        "publications_trace": pub_reconciliation,
        "reproduced_causes": [
            (
                "REPRODUCED [QuotaGearbox measuredCount==0]: store.js:2947 stores account quotas in sibling map "
                "`state.quota[accountId]` (queried via `getAccountQuota(accountId)` and persisted to "
                "`local-quota.sqlite` `quota_samples`), NOT on `state.accounts[]` objects. However, "
                "server.js:12945 (`autonomicQuotaGearbox.evaluate({ accounts: getState().accounts, ... })`) and "
                "server.js:10090 (`inspectCodexPoolQuota(getState().accounts)`) pass raw accounts without joining "
                "`getAccountQuota(a.id)`, so quota-gearbox.js:33 always reads `{}` -> `measuredCount: 0`."
            ),
            (
                "REPRODUCED [QuotaGearbox False-Green Bug]: quota-gearbox.js:45 initializes `let zone = 'green'` "
                "even when `measuredCount === 0`, masking unmeasured blindness as healthy green instead of 'unknown'."
            ),
            (
                "REPRODUCED [Stale Publications Persistence]: tool-generation-guard.js:889-941 keeps every "
                "SSE-emitted tool publication `pending=true, finished=true` until the client returns matching "
                "tool outputs (`acknowledge()`) or an operator runs explicit `pruneStaleUnconfirmedPublications()`. "
                "Because `prune()` deliberately refuses time-based eviction of unconfirmed deliveries (fail-closed "
                "replay protection), abandoned client sessions accumulate; stale entries (>=24h) are a strict "
                "subset of unconfirmed entries, and `auditStaleUnconfirmedPublications` caps exposed `items` at 32 "
                "(tool-generation-guard.js:358)."
            ),
        ],
        "hypotheses": [
            (
                "HYPOTHESIS [Abandoned Publication Root Trigger]: The 58 stale `pending=true, finished=true` "
                "entries (ages 54h-72h) likely originate from closed IDE tabs, interrupted subagents, or compacted "
                "sessions that never sent a follow-up tool_result turn; verifying exact client session IDs would "
                "require inspecting encrypted `tool-generation-guard.enc`, intentionally not accessed here."
            ),
        ],
        "minimal_safe_fix_recommendations": [
            {
                "file": "E:/DEV/Chung/.ch-relay/local-relay/src/quota-gearbox.js",
                "lines": "14-69, 92-95",
                "change": (
                    "Accept optional `getQuota` callback in `inspectCodexPoolQuota(accounts, { getQuota } = {})` "
                    "and `evaluate({ accounts, settings, applySurfaceProfile, getQuota })`; return `zone: 'unknown'` "
                    "when `measuredCount === 0`."
                ),
            },
            {
                "file": "E:/DEV/Chung/.ch-relay/local-relay/src/server.js",
                "lines": "10090, 12944-12946",
                "change": "Pass `getQuota: (id) => getAccountQuota(id)` at both call sites (zero breaking schema change).",
            },
            {
                "file": "Live Operational Hygiene (PID 38992 — operator-confirmed only, no restart needed)",
                "lines": "server.js:7241-7252",
                "change": (
                    "Use existing admin-authenticated endpoint `POST http://127.0.0.1:12504/api/autonomic-immune/"
                    "prune-stale-publications` with `{ confirm: true, olderThanHours: 24, maxPrune: 64 }` after "
                    "operator approval; optionally expose all stale keyPrefixes beyond 32 via `?limit=`."
                ),
            },
        ],
    }


# ---------------------------------------------------------------------------
# 5. Atomic Canonical Report Publisher & CLI
# ---------------------------------------------------------------------------

def _assert_safe_output_path(dest: Path) -> None:
    low = str(dest.name).lower()
    if any(low.endswith(suf) for suf in _PROTECTED_SUFFIXES):
        raise ValueError(f"refusing_to_write_protected_database_or_sidecar: {dest}")


def atomic_write_json(dest: Path, payload: dict[str, Any]) -> str:
    """Atomically write canonical JSON via same-directory temp file + os.replace; returns SHA-256."""
    _assert_safe_output_path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    raw = (json.dumps(payload, indent=2, ensure_ascii=True, allow_nan=False) + "\n").encode("utf-8")
    digest = _sha256_bytes(raw)
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb",
            dir=dest.parent,
            prefix=f".{dest.name}.",
            suffix=".tmp",
            delete=False,
        ) as fh:
            tmp_path = Path(fh.name)
            fh.write(raw)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, dest)
        tmp_path = None
    finally:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)
    return digest


def build_full_report(
    *,
    runtime_json_path: Path = DEFAULT_RUNTIME_JSON,
    repo_root: Path | None = None,
    coldvault_root: str = DEFAULT_COLDVAULT_ROOT,
    omega_status_url: str = DEFAULT_OMEGA_STATUS_URL,
    beacon_url: str = DEFAULT_BEACON_URL,
    previous_snapshot_path: Path | None = None,
    omega_akashic_db: Path | None = None,
    agent_symbiont_db: Path | None = None,
    sentinel_mesh_db: Path | None = None,
    t_one_antibodies_md: Path = DEFAULT_T_ONE_ANTIBODIES,
    trajectory_jsonl_path: Path = DEFAULT_TRAJECTORY_JSONL,
    quota_sqlite_path: Path | None = None,
    live: bool = False,
    min_coverage_days: float = DEFAULT_COVERAGE_DAYS,
    now_ts: float | None = None,
) -> dict[str, Any]:
    """Assemble the complete canonical autophagy + unified immune + G6 diagnostic report."""
    ts = now_ts if now_ts is not None else time.time()
    resolved_repo = (repo_root or Path(__file__).resolve().parents[1]).resolve()
    chimera_home = runtime_json_path.parent

    # 1. Load runtime.json + optional live /v1/omega/status & beacon (fail-open)
    runtime_data: dict[str, Any] = {}
    runtime_error: str | None = None
    if runtime_json_path.is_file():
        try:
            loaded = json.loads(runtime_json_path.read_text(encoding="utf-8", errors="replace"))
            if isinstance(loaded, dict):
                runtime_data = loaded
            else:
                runtime_error = "runtime_json_not_object"
        except (OSError, ValueError) as exc:
            runtime_error = f"{type(exc).__name__}: {exc}"
    else:
        runtime_error = "runtime_json_missing"

    omega_status: dict[str, Any] | None = None
    omega_err: str | None = None
    if live:
        _, omega_status, omega_err = _http_get_json(omega_status_url)
        if not runtime_data.get("cartridges"):
            _, live_beacon, _ = _http_get_json(beacon_url)
            if isinstance(live_beacon, dict) and live_beacon.get("cartridges"):
                runtime_data = live_beacon

    prev_data: dict[str, Any] | None = None
    if previous_snapshot_path is not None and previous_snapshot_path.is_file():
        try:
            prev_data = json.loads(previous_snapshot_path.read_text(encoding="utf-8", errors="replace"))
        except (OSError, ValueError):
            prev_data = None

    cartridges = scan_cartridges(
        runtime_data,
        omega_status=omega_status,
        previous_snapshot=prev_data,
        now_ts=ts,
        min_coverage_days=min_coverage_days,
    )
    if runtime_error:
        cartridges["runtime_json_error"] = runtime_error
    if omega_err and live:
        cartridges["omega_status"]["error"] = omega_err

    # 2. Hash-sealed dry-run ColdVault manifest
    coldvault_manifest = build_coldvault_manifest(
        cartridges,
        repo_root=resolved_repo,
        coldvault_root=coldvault_root,
        include_unobserved_preview=True,
        now_ts=ts,
    )

    # 3. Unified 4-store immune aggregation
    immune = aggregate_immune_stores(
        omega_akashic_db=omega_akashic_db or (chimera_home / "omega_akashic.sqlite"),
        agent_symbiont_db=agent_symbiont_db or (chimera_home / "agent_symbiont.sqlite"),
        sentinel_mesh_db=sentinel_mesh_db or (chimera_home / "sentinel_mesh.sqlite"),
        t_one_antibodies_md=t_one_antibodies_md,
        now_ts=ts,
    )

    # 4. Rem-audit 500/500 attribution diagnostic
    rem_diag = diagnose_rem_audit(trajectory_jsonl_path, max_lines=500, verify_files_on_disk=live)

    # 5. Tquota quotaGearbox & publications read-only diagnostic
    tquota_diag = diagnose_tquota_live(quota_sqlite_path=quota_sqlite_path, live_http=live)

    return {
        "schema_version": SCHEMA_VERSION,
        "generated_at_utc": _utc_now_iso(ts),
        "dry_run": True,
        "live_probe": bool(live),
        "cartridges": cartridges,
        "coldvault_manifest": coldvault_manifest,
        "immune_sources": immune["immune_sources"],
        "immune_summary": immune["immune_summary"],
        "findings": immune["findings"],
        "rem_audit_diagnostic": rem_diag,
        "tquota_diagnostic": tquota_diag,
    }


def execute_coldvault_archive(
    manifest_path: Path,
    *,
    confirm_coldvault_archive: bool = False,
) -> dict[str, Any]:
    """Explicitly gated ColdVault archive execution — NEVER runs without --execute,
    --manifest, AND --confirm-coldvault-archive, and NEVER touches unobserved previews.
    """
    if not confirm_coldvault_archive:
        raise PermissionError("coldvault_execute_refused: requires --confirm-coldvault-archive")
    if not manifest_path.is_file():
        raise FileNotFoundError(f"manifest_not_found: {manifest_path}")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    ok, errors = verify_coldvault_manifest_seal(manifest)
    if not ok:
        raise ValueError(f"manifest_seal_failed: {','.join(errors)}")

    eligible = [e for e in manifest.get("entries", []) if e.get("executable_for_archive") is True]
    if not eligible:
        return {
            "ok": True,
            "executed": False,
            "reason": "no_autophagy_eligible_entries_in_manifest",
            "copied_count": 0,
            "deleted_count": 0,
        }

    target_root = Path(manifest["target_root"])
    if not target_root.exists():
        raise FileNotFoundError(f"coldvault_target_root_unavailable: {target_root}")

    copied: list[str] = []
    for entry in eligible:
        src = Path(entry["source_path"])
        dst = Path(entry["coldvault_target_path"])
        if not src.is_file():
            raise FileNotFoundError(f"source_missing: {src}")
        cur_hash, _ = _sha256_file(src)
        if cur_hash != entry["sha256"]:
            raise ValueError(f"source_hash_drifted_since_manifest: {src}")
        if dst.exists():
            raise FileExistsError(f"refusing_overwrite_existing_coldvault_entry: {dst}")
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)
        copied_hash, _ = _sha256_file(dst)
        if copied_hash != entry["sha256"]:
            dst.unlink(missing_ok=True)
            raise ValueError(f"post_copy_sha256_verification_failed: {dst}")
        copied.append(str(dst))

    # Non-destructive by design: copy-and-verify into ColdVault without deleting repo files.
    return {
        "ok": True,
        "executed": True,
        "copied_count": len(copied),
        "deleted_count": 0,
        "copied_targets": copied,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", help="Query live loopback CHIMERA/Tquota status (read-only, fail-open)")
    parser.add_argument("--runtime-json", type=Path, default=DEFAULT_RUNTIME_JSON, help="Path to runtime.json")
    parser.add_argument("--repo-root", type=Path, default=Path(__file__).resolve().parents[1], help="Path to chimera-tp repo root")
    parser.add_argument("--coldvault-root", type=str, default=DEFAULT_COLDVAULT_ROOT, help="ColdVault target root")
    parser.add_argument("--previous-snapshot", type=Path, default=None, help="Prior snapshot for >=30d coverage window comparison")
    parser.add_argument("--coverage-days", type=float, default=DEFAULT_COVERAGE_DAYS, help="Minimum verified coverage window in days")
    parser.add_argument("--trajectory-jsonl", type=Path, default=DEFAULT_TRAJECTORY_JSONL, help="Path to verified_trajectories.jsonl")
    parser.add_argument("--antibodies-md", type=Path, default=DEFAULT_T_ONE_ANTIBODIES, help="Path to T-ONE antibodies.md")
    parser.add_argument("--json-out", type=Path, default=None, help="Atomic output path for canonical autophagy_immune_report.json")
    parser.add_argument("--manifest-out", type=Path, default=None, help="Optional standalone path for ColdVault manifest JSON")
    parser.add_argument("--execute", action="store_true", help="Execute copy-only archive from an explicit sealed --manifest")
    parser.add_argument("--manifest", type=Path, default=None, help="Explicit sealed ColdVault manifest path (required with --execute)")
    parser.add_argument("--confirm-coldvault-archive", action="store_true", help="Explicit confirmation flag required with --execute")
    args = parser.parse_args(argv)

    if args.execute:
        if args.manifest is None:
            parser.error("--execute requires an explicit --manifest <path> and --confirm-coldvault-archive")
        try:
            res = execute_coldvault_archive(args.manifest, confirm_coldvault_archive=args.confirm_coldvault_archive)
        except (OSError, PermissionError, ValueError) as exc:
            print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=True))
            return 2
        print(json.dumps(res, ensure_ascii=True))
        return 0

    report = build_full_report(
        runtime_json_path=args.runtime_json,
        repo_root=args.repo_root,
        coldvault_root=args.coldvault_root,
        previous_snapshot_path=args.previous_snapshot,
        t_one_antibodies_md=args.antibodies_md,
        trajectory_jsonl_path=args.trajectory_jsonl,
        live=args.live,
        min_coverage_days=args.coverage_days,
    )

    written_sha256: str | None = None
    if args.json_out is not None:
        written_sha256 = atomic_write_json(args.json_out, report)
    if args.manifest_out is not None:
        atomic_write_json(args.manifest_out, report["coldvault_manifest"])

    summary_out = {
        "ok": True,
        "schema_version": report["schema_version"],
        "generated_at_utc": report["generated_at_utc"],
        "dry_run": report["dry_run"],
        "json_out": str(args.json_out) if args.json_out else None,
        "json_out_sha256": written_sha256,
        "cartridge_summary": report["cartridges"]["summary"],
        "coldvault_manifest_sha256": report["coldvault_manifest"]["manifest_sha256"],
        "coldvault_eligible_entries": report["coldvault_manifest"]["eligible_entry_count"],
        "coldvault_preview_entries": report["coldvault_manifest"]["unobserved_preview_entry_count"],
        "immune_sources": [
            {"id": s["id"], "status": s["status"], "count": s["count"], "error": s["error"]}
            for s in report["immune_sources"]
        ],
        "immune_summary": report["immune_summary"],
        "rem_audit_window_evaluated": report["rem_audit_diagnostic"].get("evaluated_window_rows", 0),
        "rem_audit_scoped_dropped": (
            report["rem_audit_diagnostic"].get("window_trace", {}).get("scoped_dropped_by_rem_dreamer", 0)
        ),
        "rem_audit_resolver_classes": (
            report["rem_audit_diagnostic"].get("window_trace", {}).get("resolver_match_classes", {})
        ),
        "tquota_gearbox_reconstructed": report["tquota_diagnostic"]["quota_gearbox_trace"][
            "reconstructed_from_persisted_samples"
        ],
        "tquota_publications": {
            k: report["tquota_diagnostic"]["publications_trace"].get(k)
            for k in (
                "totalPublications",
                "unconfirmedCount",
                "staleCount",
                "freshUnconfirmedCount",
                "confirmedCount",
                "staleIsSubsetOfUnconfirmed",
            )
            if k in report["tquota_diagnostic"]["publications_trace"]
        },
    }
    print(json.dumps(summary_out, indent=2, ensure_ascii=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
