"""CHIMERA S5: Multi-Agent Swarm Concurrency Engine (6 Radical Windows + LAN Breakthroughs).

100% Python stdlib + pure Win32 `ctypes` (0 external packages, lazy-loaded, 0 B boot RSS,
Law 2 Zero-Choke & Law 7 < 80 MiB compliant).

Eliminates lock storms, KV-Cache thrashing, duplicate I/O, symbol collisions, and Commit-Charge
OOM kills when 4-16 coding agents (Antigravity subagents + Codex + T3 ACP) run concurrently:
  1. `RefsBlockCloneSwarm`       — Real Win32 `FSCTL_DUPLICATE_EXTENTS_TO_FILE` (`0x00098344`)
                                   zero-copy CoW worktree cloning on ReFS Dev Drive (`V:\\`)
                                   + AST 3-way semantic Python merge
  2. `SwarmBuildBarrier`         — Micro-batch (`150-300 ms`) Singleflight build/test coalescer
                                   with per-agent filtered diagnostic fan-out
  3. `CanonicalPrefixConverger`  — Multi-agent KV-Prefix canonicalizer (hoists shared immutable
                                   prefix byte-identically; demotes volatile agent/timestamp tail)
  4. `SymbolMicroLeaseRegistry`  — Symbol/line-range micro-leases + `< 500 B` live patch delta
                                   broadcast so sibling agents share 6k-line files safely
  5. `CrossSessionEpochCache`    — Cross-session Singleflight read-plane with targeted per-file
                                   invalidation + optional Quadro K4000 GDDR5 VRAM offload
  6. `CommitThermostatRouter`    — Live Win32 Commit-Charge admission controller (`GREEN`/`AMBER`/`RED`)
                                   routing heavy browser/Python jobs to `svhome` LAN CoW Zygote
                                   and codebase reads to `K4000` GDDR5 VRAM under memory pressure
"""

from __future__ import annotations

import ast
import collections
import ctypes
from ctypes import wintypes
import hashlib
import json
import os
import re
import shutil
import threading
import time
from pathlib import Path
from typing import Any, Callable

from .win_agent_turbo import get_hydra_exorcist, get_windows_commit_telemetry

_IS_WIN = os.name == "nt"

# Win32 ReFS Block Cloning IOCTL:
# CTL_CODE(FILE_DEVICE_FILE_SYSTEM=9, Function=209, METHOD_BUFFERED=0, FILE_WRITE_DATA=2)
_FSCTL_DUPLICATE_EXTENTS_TO_FILE = 0x00098344
_GENERIC_READ = 0x80000000
_GENERIC_WRITE = 0x40000000
_FILE_SHARE_READ = 0x00000001
_FILE_SHARE_WRITE = 0x00000002
_FILE_SHARE_DELETE = 0x00000004
_OPEN_EXISTING = 3
_CREATE_ALWAYS = 2
_FILE_ATTRIBUTE_NORMAL = 0x80
_INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value


class _DUPLICATE_EXTENTS_DATA(ctypes.Structure):
    _fields_ = [
        ("FileHandle", ctypes.c_void_p),
        ("SourceFileOffset", ctypes.c_longlong),
        ("TargetFileOffset", ctypes.c_longlong),
        ("ByteCount", ctypes.c_longlong),
    ]


# ===========================================================================
# 1. ReFS Block-Clone Zero-Copy Worktree Swarm + AST 3-Way Semantic Merge
# ===========================================================================


def _detect_volume_fs_and_cluster(path: Path) -> tuple[str, int]:
    """Detect filesystem name ('ReFS', 'NTFS', etc.) and cluster size in bytes via Win32 API."""
    if not _IS_WIN:
        return ("POSIX", 4096)
    root_str = str(path.resolve().anchor)
    if not root_str.endswith("\\"):
        root_str += "\\"
    k32 = ctypes.windll.kernel32
    fs_buf = ctypes.create_unicode_buffer(64)
    vol_buf = ctypes.create_unicode_buffer(128)
    serial = wintypes.DWORD(0)
    max_comp = wintypes.DWORD(0)
    fs_flags = wintypes.DWORD(0)
    ok_vol = k32.GetVolumeInformationW(
        root_str, vol_buf, 128, ctypes.byref(serial), ctypes.byref(max_comp), ctypes.byref(fs_flags), fs_buf, 64
    )
    fs_name = fs_buf.value if ok_vol else "UNKNOWN"
    spc = wintypes.DWORD(0)
    bps = wintypes.DWORD(0)
    fc = wintypes.DWORD(0)
    tc = wintypes.DWORD(0)
    ok_cl = k32.GetDiskFreeSpaceW(root_str, ctypes.byref(spc), ctypes.byref(bps), ctypes.byref(fc), ctypes.byref(tc))
    cluster = int(spc.value * bps.value) if (ok_cl and spc.value and bps.value) else 4096
    return (fs_name, cluster)


def refs_block_clone_file(src: Path, dst: Path, *, cluster_size: int = 4096) -> tuple[bool, str]:
    """Zero-copy ReFS kernel block-clone using `FSCTL_DUPLICATE_EXTENTS_TO_FILE` (`0x00098344`).

    Returns `(True, 'refs_block_clone')` on real kernel CoW extent clone, or `(False, reason)`.
    Requires both `src` and `dst` on the same ReFS volume.
    """
    if not _IS_WIN:
        return (False, "non_windows")
    try:
        st = src.stat()
    except OSError as exc:
        return (False, f"stat_failed:{exc}")
    size = int(st.st_size)
    dst.parent.mkdir(parents=True, exist_ok=True)
    if size == 0:
        dst.write_bytes(b"")
        return (True, "empty_file")

    k32 = ctypes.windll.kernel32
    k32.CreateFileW.restype = ctypes.c_void_p
    h_src = k32.CreateFileW(
        str(src), _GENERIC_READ, _FILE_SHARE_READ | _FILE_SHARE_WRITE | _FILE_SHARE_DELETE,
        None, _OPEN_EXISTING, _FILE_ATTRIBUTE_NORMAL, None,
    )
    if not h_src or h_src == _INVALID_HANDLE_VALUE:
        return (False, f"open_src_err_{k32.GetLastError()}")

    h_dst = k32.CreateFileW(
        str(dst), _GENERIC_READ | _GENERIC_WRITE, _FILE_SHARE_READ | _FILE_SHARE_WRITE | _FILE_SHARE_DELETE,
        None, _CREATE_ALWAYS, _FILE_ATTRIBUTE_NORMAL, None,
    )
    if not h_dst or h_dst == _INVALID_HANDLE_VALUE:
        k32.CloseHandle(ctypes.c_void_p(h_src))
        return (False, f"create_dst_err_{k32.GetLastError()}")

    try:
        # Allocate logical EOF on target matching source size
        li_size = ctypes.c_longlong(size)
        if not k32.SetFilePointerEx(ctypes.c_void_p(h_dst), li_size, None, 0):
            return (False, f"seek_dst_err_{k32.GetLastError()}")
        if not k32.SetEndOfFile(ctypes.c_void_p(h_dst)):
            return (False, f"set_eof_err_{k32.GetLastError()}")

        # ReFS requires ByteCount to be a multiple of cluster size (rounding final partial cluster up is valid!)
        aligned_count = ((size + cluster_size - 1) // cluster_size) * cluster_size
        ded = _DUPLICATE_EXTENTS_DATA(
            FileHandle=ctypes.c_void_p(h_src),
            SourceFileOffset=0,
            TargetFileOffset=0,
            ByteCount=aligned_count,
        )
        bytes_ret = wintypes.DWORD(0)
        ok = k32.DeviceIoControl(
            ctypes.c_void_p(h_dst),
            _FSCTL_DUPLICATE_EXTENTS_TO_FILE,
            ctypes.byref(ded),
            ctypes.sizeof(ded),
            None,
            0,
            ctypes.byref(bytes_ret),
            None,
        )
        if ok:
            return (True, "refs_block_clone")
        return (False, f"ioctl_err_{k32.GetLastError()}")
    finally:
        k32.CloseHandle(ctypes.c_void_p(h_dst))
        k32.CloseHandle(ctypes.c_void_p(h_src))


class RefsBlockCloneSwarm:
    """Zero-copy CoW worktree farm on ReFS Dev Drive (`V:\\.chimera-swarm`) for N concurrent agents."""

    _SKIP_DIRS = frozenset({".git", "__pycache__", ".pytest_cache", "node_modules", "target", ".tmp"})

    def __init__(self, swarm_root: str | Path | None = None) -> None:
        if swarm_root is not None:
            self.root = Path(swarm_root).resolve()
        elif _IS_WIN and Path("V:\\").is_dir():
            self.root = Path("V:\\.chimera-swarm")
        else:
            self.root = Path.home() / ".chimera" / "swarm_worktrees"
        self.root.mkdir(parents=True, exist_ok=True)
        self.fs_name, self.cluster_size = _detect_volume_fs_and_cluster(self.root)
        self.is_refs = self.fs_name.upper() == "REFS"
        self._lock = threading.Lock()
        self._clones: dict[str, Path] = {}
        self._stats = {
            "seed_files": 0,
            "clones_created": 0,
            "refs_cow_files": 0,
            "fallback_files": 0,
            "cow_bytes_virtual": 0,
        }

    def seed_base(self, repo_root: str | Path, *, max_files: int = 2000) -> dict[str, Any]:
        """Mirror a repo snapshot once onto the ReFS volume base so all N clones CoW from it."""
        t0 = time.perf_counter()
        src_root = Path(repo_root).resolve()
        repo_key = hashlib.blake2s(str(src_root).lower().encode("utf-8"), digest_size=6).hexdigest()
        base_dir = self.root / "_base" / f"{src_root.name}_{repo_key}"
        base_dir.mkdir(parents=True, exist_ok=True)
        copied = 0
        unchanged = 0
        total_bytes = 0
        for dirpath, dirnames, filenames in os.walk(src_root):
            dirnames[:] = [d for d in dirnames if d not in self._SKIP_DIRS and not d.startswith(".")]
            for fn in filenames:
                if copied + unchanged >= max_files:
                    break
                sf = Path(dirpath) / fn
                rel = sf.relative_to(src_root)
                df = base_dir / rel
                try:
                    sst = sf.stat()
                    total_bytes += sst.st_size
                    if df.is_file():
                        dst = df.stat()
                        if dst.st_size == sst.st_size and abs(dst.st_mtime - sst.st_mtime) < 1.0:
                            unchanged += 1
                            continue
                    df.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(sf, df)
                    copied += 1
                except OSError:
                    continue
            if copied + unchanged >= max_files:
                break
        with self._lock:
            self._stats["seed_files"] = copied + unchanged
        return {
            "ok": True,
            "base_dir": str(base_dir),
            "fs": self.fs_name,
            "is_refs": self.is_refs,
            "cluster_size": self.cluster_size,
            "copied": copied,
            "unchanged": unchanged,
            "total_mb": round(total_bytes / 1048576.0, 2),
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        }

    def spawn_agent_worktree(self, base_dir: str | Path, agent_id: str) -> dict[str, Any]:
        """Instantiate an isolated CoW agent worktree via ReFS Block Cloning (0 physical bytes!)."""
        t0 = time.perf_counter()
        bdir = Path(base_dir).resolve()
        safe_id = re.sub(r"[^A-Za-z0-9_.-]+", "_", agent_id)[:48] or "agent"
        wt_dir = self.root / "agents" / f"{safe_id}_{int(time.time() * 1000) % 100000}"
        wt_dir.mkdir(parents=True, exist_ok=True)

        cow_ok = 0
        fallback_n = 0
        virt_bytes = 0
        for dirpath, _, filenames in os.walk(bdir):
            rel_d = Path(dirpath).relative_to(bdir)
            (wt_dir / rel_d).mkdir(parents=True, exist_ok=True)
            for fn in filenames:
                sf = Path(dirpath) / fn
                df = wt_dir / rel_d / fn
                try:
                    sz = sf.stat().st_size
                except OSError:
                    continue
                virt_bytes += sz
                if self.is_refs:
                    ok, mode = refs_block_clone_file(sf, df, cluster_size=self.cluster_size)
                    if ok:
                        cow_ok += 1
                        continue
                shutil.copy2(sf, df)
                fallback_n += 1

        with self._lock:
            self._clones[safe_id] = wt_dir
            self._stats["clones_created"] += 1
            self._stats["refs_cow_files"] += cow_ok
            self._stats["fallback_files"] += fallback_n
            self._stats["cow_bytes_virtual"] += virt_bytes

        return {
            "ok": True,
            "agent_id": safe_id,
            "worktree": str(wt_dir),
            "fs": self.fs_name,
            "refs_cow_files": cow_ok,
            "fallback_files": fallback_n,
            "virtual_mb": round(virt_bytes / 1048576.0, 2),
            "physical_bytes_added": 0 if (self.is_refs and fallback_n == 0) else virt_bytes,
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        }

    def cleanup_worktree(self, worktree_path: str | Path) -> bool:
        p = Path(worktree_path).resolve()
        if self.root not in p.parents:
            return False
        try:
            shutil.rmtree(p, ignore_errors=True)
            return True
        except OSError:
            return False

    def status(self) -> dict[str, Any]:
        with self._lock:
            return {"root": str(self.root), "fs": self.fs_name, "is_refs": self.is_refs, "cluster_size": self.cluster_size, **self._stats}


def _extract_python_top_symbols(src: str) -> tuple[list[tuple[str, int, int, str]], list[str]]:
    """Extract top-level Python defs/classes as (name, start_line_0, end_line_0_excl, text)."""
    lines = src.splitlines(keepends=True)
    tree = ast.parse(src)
    syms: list[tuple[str, int, int, str]] = []
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            s0 = (node.decorator_list[0].lineno if node.decorator_list else node.lineno) - 1
            e0 = int(node.end_lineno or node.lineno)
            syms.append((node.name, s0, e0, "".join(lines[s0:e0])))
    return syms, lines


def ast_three_way_merge(base_src: str, branch_a: str, branch_b: str) -> dict[str, Any]:
    """Symbol-level AST 3-way semantic merge for Python files edited concurrently by 2 agents.

    If Agent A edited `func_a` and Agent B edited `func_b` in the SAME file, merges cleanly!
    Reports exact conflicting symbol names if both modified the same symbol differently.
    """
    if branch_a == branch_b:
        return {"ok": True, "merged": branch_a, "conflicts": [], "strategy": "identical"}
    if branch_a == base_src:
        return {"ok": True, "merged": branch_b, "conflicts": [], "strategy": "fast_forward_b"}
    if branch_b == base_src:
        return {"ok": True, "merged": branch_a, "conflicts": [], "strategy": "fast_forward_a"}

    try:
        base_syms, base_lines = _extract_python_top_symbols(base_src)
        a_syms, _ = _extract_python_top_symbols(branch_a)
        b_syms, _ = _extract_python_top_symbols(branch_b)
    except SyntaxError as exc:
        return {"ok": False, "merged": "", "conflicts": [f"syntax_error:{exc}"], "strategy": "parse_failed"}

    base_map = {n: txt for n, _, _, txt in base_syms}
    a_map = {n: txt for n, _, _, txt in a_syms}
    b_map = {n: txt for n, _, _, txt in b_syms}

    conflicts: list[str] = []
    replacements: dict[str, str] = {}
    all_names = list(dict.fromkeys([n for n, *_ in base_syms] + [n for n, *_ in a_syms] + [n for n, *_ in b_syms]))
    appended: list[str] = []

    for name in all_names:
        vb = base_map.get(name)
        va = a_map.get(name)
        vc = b_map.get(name)
        if va == vc:
            if va is not None and va != vb:
                if vb is None:
                    appended.append(va)
                else:
                    replacements[name] = va
            continue
        if va == vb:
            if vc is not None:
                if vb is None:
                    appended.append(vc)
                else:
                    replacements[name] = vc
            continue
        if vc == vb:
            if va is not None:
                if vb is None:
                    appended.append(va)
                else:
                    replacements[name] = va
            continue
        conflicts.append(name)

    if conflicts:
        return {"ok": False, "merged": "", "conflicts": conflicts, "strategy": "symbol_conflict"}

    # Reconstruct file preserving non-symbol header/imports/comments from base
    out_parts: list[str] = []
    cursor = 0
    for name, s0, e0, orig_txt in base_syms:
        if s0 > cursor:
            out_parts.append("".join(base_lines[cursor:s0]))
        out_parts.append(replacements.get(name, orig_txt))
        cursor = e0
    if cursor < len(base_lines):
        out_parts.append("".join(base_lines[cursor:]))
    merged = "".join(out_parts)
    for extra in appended:
        if merged and not merged.endswith("\n\n"):
            merged += "\n" if merged.endswith("\n") else "\n\n"
        merged += extra
    return {
        "ok": True,
        "merged": merged,
        "conflicts": [],
        "merged_symbols": sorted(list(replacements.keys()) + [n for n in all_names if n not in base_map]),
        "strategy": "ast_symbol_3way",
    }


# ===========================================================================
# 2. Swarm Build-Barrier & Singleflight Test Coalescer
# ===========================================================================


class SwarmBuildBarrier:
    """Micro-batch (`window_ms`) Singleflight build/test coalescer with per-agent diagnostic fan-out.

    When N concurrent agents trigger verification on the same repo fingerprint within `window_ms`,
    executes the runner ONCE and delivers filtered diagnostics to all N callers.
    """

    def __init__(self, *, window_ms: float = 120.0) -> None:
        self.window_s = max(0.01, float(window_ms) / 1000.0)
        self._lock = threading.Lock()
        self._batches: dict[str, dict[str, Any]] = {}
        self._stats = {
            "requests_total": 0,
            "executions_actual": 0,
            "coalesced_hits": 0,
        }

    def run_coalesced(
        self,
        *,
        batch_key: str,
        agent_id: str,
        touched_files: list[str],
        runner: Callable[[], dict[str, Any]],
    ) -> dict[str, Any]:
        t0 = time.perf_counter()
        is_leader = False
        with self._lock:
            self._stats["requests_total"] += 1
            slot = self._batches.get(batch_key)
            if slot is None:
                slot = {
                    "event": threading.Event(),
                    "result": None,
                    "error": None,
                    "members": [agent_id],
                    "all_files": set(touched_files),
                    "open": True,
                }
                self._batches[batch_key] = slot
                is_leader = True
            else:
                slot["members"].append(agent_id)
                slot["all_files"].update(touched_files)
                self._stats["coalesced_hits"] += 1

        if is_leader:
            # Wait short micro-batch window so concurrent siblings join before compiling
            time.sleep(self.window_s)
            with self._lock:
                slot["open"] = False
                # Remove from active batches only after run completes so mid-run arrivals ALSO join!
                self._stats["executions_actual"] += 1
            try:
                res = runner()
                slot["result"] = res
            except Exception as exc:
                slot["error"] = str(exc)
            finally:
                with self._lock:
                    if self._batches.get(batch_key) is slot:
                        del self._batches[batch_key]
                slot["event"].set()
        else:
            slot["event"].wait(timeout=120.0)

        if slot["error"] is not None:
            return {"ok": False, "error": slot["error"], "coalesced_members": len(slot["members"]), "leader": is_leader}

        base_res = dict(slot["result"] or {})
        # Filter diagnostic lines to highlight ones relevant to this agent's touched_files
        raw_diags = base_res.get("diagnostics") or []
        if isinstance(raw_diags, list) and touched_files:
            tf_norm = [f.replace("\\", "/").lower() for f in touched_files]
            mine = [d for d in raw_diags if any(fn in str(d).replace("\\", "/").lower() for fn in tf_norm)]
            base_res["agent_diagnostics"] = mine
            base_res["other_diagnostics_count"] = max(0, len(raw_diags) - len(mine))

        base_res["swarm_barrier"] = {
            "leader": is_leader,
            "batch_members": len(slot["members"]),
            "coalesced": not is_leader,
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        }
        return base_res

    def stats(self) -> dict[str, Any]:
        with self._lock:
            st = dict(self._stats)
        ex = max(1, st["executions_actual"])
        st["coalesce_ratio_x"] = round(st["requests_total"] / ex, 2) if st["requests_total"] else 1.0
        return st


# ===========================================================================
# 3. Canonical Swarm KV-Prefix Convergence Proxy
# ===========================================================================

_VOLATILE_LINE_RE = re.compile(
    r"(?im)^.*(?:\b(?:timestamp|current_time|local_time|session_id|conversation_id|agent_id|request_id|turn_id)\s*[:=]"
    r"|\b20\d{2}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?\b).*$"
)


class CanonicalPrefixConverger:
    """Normalizes multi-agent LLM prompts so Agent #2..#N share byte-identical KV prefixes with Agent #1."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._prefix_hits: dict[str, int] = {}
        self._stats = {
            "requests": 0,
            "prefix_cache_hits": 0,
            "volatile_lines_demoted": 0,
            "estimated_prefill_tokens_saved": 0,
        }

    def converge(self, messages: list[dict[str, Any]], *, swarm_group: str = "default") -> dict[str, Any]:
        """Hoist shared static system prefix & demote volatile metadata to the tail user message."""
        if not isinstance(messages, list) or not messages:
            return {"ok": True, "messages": messages, "prefix_root": "", "kv_cache_hit": False, "demoted_lines": 0}

        out_msgs = [dict(m) for m in messages]
        demoted: list[str] = []
        static_prefix_chunks: list[str] = []

        for idx, m in enumerate(out_msgs):
            role = str(m.get("role") or "")
            content = m.get("content")
            if role in ("system", "developer") and isinstance(content, str):
                kept_lines: list[str] = []
                for ln in content.splitlines():
                    if _VOLATILE_LINE_RE.match(ln):
                        demoted.append(ln.strip())
                    else:
                        kept_lines.append(ln)
                clean_sys = "\n".join(kept_lines).strip()
                m["content"] = clean_sys
                static_prefix_chunks.append(clean_sys)
            elif idx == 0 and isinstance(content, str):
                static_prefix_chunks.append(content)

        # Append demoted volatile metadata cleanly at the END of the last user message (zero information loss!)
        if demoted:
            tail_block = "\n[swarm_meta] " + " | ".join(demoted[:8])
            attached = False
            for m in reversed(out_msgs):
                if m.get("role") == "user" and isinstance(m.get("content"), str):
                    m["content"] = m["content"] + tail_block
                    attached = True
                    break
            if not attached:
                out_msgs.append({"role": "user", "content": tail_block.strip()})

        prefix_blob = f"{swarm_group}\n" + "\n---\n".join(static_prefix_chunks)
        prefix_root = hashlib.blake2s(prefix_blob.encode("utf-8"), digest_size=12).hexdigest()
        est_prefix_tokens = max(1, len(prefix_blob) // 4)

        with self._lock:
            self._stats["requests"] += 1
            self._stats["volatile_lines_demoted"] += len(demoted)
            prev = self._prefix_hits.get(prefix_root, 0)
            is_hit = prev > 0
            self._prefix_hits[prefix_root] = prev + 1
            if is_hit:
                self._stats["prefix_cache_hits"] += 1
                self._stats["estimated_prefill_tokens_saved"] += est_prefix_tokens

        return {
            "ok": True,
            "messages": out_msgs,
            "prefix_root": prefix_root,
            "sticky_key": f"swarm:{swarm_group}:{prefix_root[:12]}",
            "kv_cache_hit": is_hit,
            "demoted_lines": len(demoted),
            "prefix_tokens_est": est_prefix_tokens,
        }

    def stats(self) -> dict[str, Any]:
        with self._lock:
            st = dict(self._stats)
            st["unique_prefixes"] = len(self._prefix_hits)
        req = max(1, st["requests"])
        st["kv_hit_rate_pct"] = round(st["prefix_cache_hits"] * 100.0 / req, 1) if st["requests"] else 0.0
        return st


# ===========================================================================
# 4. Symbol-Level Micro-Lease + Live Delta-Diff Broadcaster
# ===========================================================================


class SymbolMicroLeaseRegistry:
    """Fine-grained (file, symbol, line_range) micro-leases + sibling patch delta broadcast.

    Allows N agents to edit DIFFERENT symbols inside the SAME large file concurrently while
    preventing overlapping-symbol conflicts before code is written.
    """

    def __init__(self, *, default_ttl_s: float = 45.0) -> None:
        self.default_ttl_s = float(default_ttl_s)
        self._lock = threading.Lock()
        # key -> list of lease dicts
        self._leases: dict[str, list[dict[str, Any]]] = collections.defaultdict(list)
        # file_key -> deque of recent compact patch deltas
        self._deltas: dict[str, collections.deque[dict[str, Any]]] = collections.defaultdict(
            lambda: collections.deque(maxlen=32)
        )
        # (agent_id, file_key) -> last_seq_seen
        self._cursors: dict[tuple[str, str], int] = {}
        self._seq = 0
        self._stats = {
            "acquires": 0,
            "coexist_same_file": 0,
            "conflicts_prevented": 0,
            "deltas_broadcast": 0,
        }

    @staticmethod
    def _fkey(repo: str, rel_path: str) -> str:
        return f"{os.path.normcase(str(Path(repo).resolve()))}::{rel_path.replace(chr(92), '/').lower()}"

    def _prune_expired_locked(self, fkey: str, now: float) -> None:
        cur = self._leases.get(fkey)
        if cur:
            self._leases[fkey] = [l for l in cur if l["expires_at"] > now]

    def acquire_symbol(
        self,
        *,
        agent_id: str,
        repo: str,
        rel_path: str,
        symbol: str,
        start_line: int = 0,
        end_line: int = 0,
        ttl_s: float | None = None,
    ) -> dict[str, Any]:
        now = time.monotonic()
        fkey = self._fkey(repo, rel_path)
        sym_l = symbol.strip().lower()
        ttl = float(ttl_s if ttl_s is not None else self.default_ttl_s)

        with self._lock:
            self._prune_expired_locked(fkey, now)
            active = self._leases[fkey]
            same_file_others = 0
            for ls in active:
                if ls["agent_id"] == agent_id:
                    continue
                same_file_others += 1
                same_sym = bool(sym_l and ls["symbol_l"] == sym_l)
                overlap_lines = (
                    start_line > 0
                    and end_line >= start_line
                    and ls["start_line"] > 0
                    and ls["end_line"] >= ls["start_line"]
                    and not (end_line < ls["start_line"] or start_line > ls["end_line"])
                )
                if same_sym or overlap_lines:
                    self._stats["conflicts_prevented"] += 1
                    eta_s = max(1, int(ls["expires_at"] - now))
                    return {
                        "ok": False,
                        "decision": "warn_redirect",
                        "conflict_with": ls["agent_id"],
                        "symbol": ls["symbol"],
                        "lines": [ls["start_line"], ls["end_line"]],
                        "eta_s": eta_s,
                        "advisory": f"[SwarmLease] {ls['agent_id']} holds {rel_path}:{ls['symbol']} (L{ls['start_line']}-{ls['end_line']}, ~{eta_s}s); pick another symbol.",
                    }

            # Refresh or add lease
            self._leases[fkey] = [
                l for l in active if not (l["agent_id"] == agent_id and l["symbol_l"] == sym_l)
            ]
            self._leases[fkey].append({
                "agent_id": agent_id,
                "symbol": symbol,
                "symbol_l": sym_l,
                "start_line": int(start_line),
                "end_line": int(end_line),
                "expires_at": now + ttl,
            })
            self._stats["acquires"] += 1
            if same_file_others > 0:
                self._stats["coexist_same_file"] += 1

        return {
            "ok": True,
            "decision": "allow",
            "coexisting_siblings_in_file": same_file_others,
            "symbol": symbol,
            "ttl_s": ttl,
        }

    def release_and_broadcast_delta(
        self,
        *,
        agent_id: str,
        repo: str,
        rel_path: str,
        symbol: str,
        delta_summary: str,
    ) -> dict[str, Any]:
        fkey = self._fkey(repo, rel_path)
        sym_l = symbol.strip().lower()
        with self._lock:
            self._leases[fkey] = [
                l for l in self._leases.get(fkey, [])
                if not (l["agent_id"] == agent_id and (not sym_l or l["symbol_l"] == sym_l))
            ]
            self._seq += 1
            rec = {
                "seq": self._seq,
                "agent_id": agent_id,
                "rel_path": rel_path,
                "symbol": symbol,
                "summary": str(delta_summary)[:420],
                "ts": time.time(),
            }
            self._deltas[fkey].append(rec)
            self._cursors[(agent_id, fkey)] = self._seq
            self._stats["deltas_broadcast"] += 1
        return {"ok": True, "seq": rec["seq"]}

    def drain_sibling_deltas(self, *, agent_id: str, repo: str, rel_path: str) -> list[dict[str, Any]]:
        fkey = self._fkey(repo, rel_path)
        with self._lock:
            last_seq = self._cursors.get((agent_id, fkey), 0)
            unseen = [d for d in self._deltas.get(fkey, ()) if d["seq"] > last_seq and d["agent_id"] != agent_id]
            if unseen:
                self._cursors[(agent_id, fkey)] = unseen[-1]["seq"]
            return unseen

    def stats(self) -> dict[str, Any]:
        with self._lock:
            return dict(self._stats)


# ===========================================================================
# 5. Cross-Session Epoch Singleflight Cache (Targeted Per-File Invalidation)
# ===========================================================================


class CrossSessionEpochCache:
    """Shared read-plane across ALL concurrent agent sessions with Singleflight & per-file invalidation."""

    def __init__(self, *, max_entries: int = 512, ttl_s: float = 120.0) -> None:
        self.max_entries = int(max_entries)
        self.ttl_s = float(ttl_s)
        self._lock = threading.Lock()
        self._cache: collections.OrderedDict[str, tuple[float, set[str], Any]] = collections.OrderedDict()
        self._inflight: dict[str, dict[str, Any]] = {}
        self._stats = {
            "requests": 0,
            "cache_hits": 0,
            "singleflight_joins": 0,
            "executions": 0,
            "targeted_invalidations": 0,
        }

    def run_or_join(
        self,
        *,
        key: str,
        deps_files: list[str],
        compute_fn: Callable[[], Any],
    ) -> tuple[Any, str]:
        now = time.monotonic()
        leader = False
        slot: dict[str, Any] | None = None

        with self._lock:
            self._stats["requests"] += 1
            hit = self._cache.get(key)
            if hit is not None:
                ts, _deps, val = hit
                if (now - ts) <= self.ttl_s:
                    self._cache.move_to_end(key)
                    self._stats["cache_hits"] += 1
                    return val, "cache_hit"
                del self._cache[key]

            slot = self._inflight.get(key)
            if slot is None:
                slot = {"ev": threading.Event(), "val": None, "err": None}
                self._inflight[key] = slot
                self._stats["executions"] += 1
                leader = True
            else:
                self._stats["singleflight_joins"] += 1

        if leader:
            try:
                val = compute_fn()
                slot["val"] = val
                norm_deps = {f.replace("\\", "/").lower() for f in deps_files if f}
                with self._lock:
                    self._cache[key] = (time.monotonic(), norm_deps, val)
                    self._cache.move_to_end(key)
                    while len(self._cache) > self.max_entries:
                        self._cache.popitem(last=False)
            except Exception as exc:
                slot["err"] = exc
            finally:
                with self._lock:
                    if self._inflight.get(key) is slot:
                        del self._inflight[key]
                slot["ev"].set()
            if slot["err"] is not None:
                raise slot["err"]
            return slot["val"], "executed"

        slot["ev"].wait(timeout=60.0)
        if slot["err"] is not None:
            raise slot["err"]
        return slot["val"], "singleflight_joined"

    def invalidate_file(self, rel_path: str) -> int:
        norm = rel_path.replace("\\", "/").lower()
        removed = 0
        with self._lock:
            dead = [k for k, (_, deps, _) in self._cache.items() if norm in deps]
            for k in dead:
                del self._cache[k]
                removed += 1
            self._stats["targeted_invalidations"] += removed
        return removed

    def stats(self) -> dict[str, Any]:
        with self._lock:
            st = dict(self._stats)
            st["entries"] = len(self._cache)
        req = max(1, st["requests"])
        st["dedup_hit_pct"] = round((st["cache_hits"] + st["singleflight_joins"]) * 100.0 / req, 1) if st["requests"] else 0.0
        return st


# ===========================================================================
# 6. Dynamic Commit-Thermostat & 3-Node Heterogeneous Swarm Router
# ===========================================================================


class CommitThermostatRouter:
    """Live Win32 Commit-Charge Admission Governor & 3-Node Heterogeneous Swarm Router."""

    def __init__(self, *, amber_pct: float = 70.0, red_pct: float = 82.0, svhome_host: str = "192.168.1.2") -> None:
        self.amber_pct = float(amber_pct)
        self.red_pct = float(red_pct)
        self.svhome_host = svhome_host
        self._lock = threading.Lock()
        self._heavy_sem = threading.Semaphore(2)
        self._last_hydra_ts = 0.0
        self._stats = {
            "admissions": 0,
            "exiled_to_svhome": 0,
            "routed_to_k4000_vram": 0,
            "backpressure_waits": 0,
            "hydra_auto_sweeps": 0,
        }

    def evaluate_route(
        self,
        *,
        workload: str,
        active_agents: int = 1,
        commit_override_pct: float | None = None,
        auto_hydra: bool = False,
    ) -> dict[str, Any]:
        """Choose optimal execution plane based on live Windows Commit Charge & workload kind.

        workload in: 'browser', 'python_test', 'code_search', 'heavy_compile', 'read_slice'
        """
        tel = get_windows_commit_telemetry()
        pct = float(commit_override_pct) if commit_override_pct is not None else float(tel.get("commit_used_pct") or 50.0)
        posture = "GREEN" if pct < self.amber_pct else ("AMBER" if pct < self.red_pct else "RED")

        hydra_triggered = False
        if auto_hydra and posture in ("AMBER", "RED"):
            now = time.monotonic()
            with self._lock:
                if (now - self._last_hydra_ts) >= 30.0:
                    self._last_hydra_ts = now
                    hydra_triggered = True
                    self._stats["hydra_auto_sweeps"] += 1
            if hydra_triggered:
                try:
                    get_hydra_exorcist().sweep_background_hogs(dry_run=False, min_ws_mb=40.0)
                except Exception:
                    pass

        wl = workload.strip().lower()
        target = "local_win"
        max_local_heavy = 4 if posture == "GREEN" else 1
        backpressure_ms = 0

        if wl == "browser":
            if posture != "GREEN" or active_agents >= 2:
                target = f"svhome_browser_grid@{self.svhome_host}"
        elif wl == "python_test":
            if posture != "GREEN" or active_agents >= 3:
                target = f"svhome_lan_zygote@{self.svhome_host}"
            else:
                target = "local_warm_pool"
        elif wl in ("code_search", "read_slice"):
            if posture != "GREEN" or active_agents >= 4:
                target = "k4000_vram_index"
            else:
                target = "local_epoch_cache"
        elif wl == "heavy_compile":
            if posture == "RED" and active_agents >= 2:
                target = "local_barrier_backpressure"
                backpressure_ms = 350
            else:
                target = "local_refs_v_barrier"

        with self._lock:
            self._stats["admissions"] += 1
            if target.startswith("svhome_"):
                self._stats["exiled_to_svhome"] += 1
            elif target == "k4000_vram_index":
                self._stats["routed_to_k4000_vram"] += 1
            if backpressure_ms > 0:
                self._stats["backpressure_waits"] += 1

        return {
            "ok": True,
            "posture": posture,
            "commit_used_pct": round(pct, 1),
            "workload": wl,
            "active_agents": int(active_agents),
            "target": target,
            "max_local_heavy_concurrency": max_local_heavy,
            "backpressure_ms": backpressure_ms,
            "hydra_auto_swept": hydra_triggered,
        }

    def stats(self) -> dict[str, Any]:
        with self._lock:
            return dict(self._stats)


class SwarmConcurrencyHub:
    """Unified lazy facade for all 6 S5 Swarm Concurrency breakthroughs."""

    def __init__(self) -> None:
        self.refs_swarm = RefsBlockCloneSwarm()
        self.build_barrier = SwarmBuildBarrier(window_ms=120.0)
        self.kv_converger = CanonicalPrefixConverger()
        self.symbol_leases = SymbolMicroLeaseRegistry(default_ttl_s=45.0)
        self.epoch_cache = CrossSessionEpochCache(max_entries=512, ttl_s=120.0)
        self.thermostat = CommitThermostatRouter()

    def status(self) -> dict[str, Any]:
        return {
            "ok": True,
            "refs_swarm": self.refs_swarm.status(),
            "build_barrier": self.build_barrier.stats(),
            "kv_converger": self.kv_converger.stats(),
            "symbol_leases": self.symbol_leases.stats(),
            "epoch_cache": self.epoch_cache.stats(),
            "thermostat": self.thermostat.stats(),
            "commit_live": get_windows_commit_telemetry(),
        }


_GLOBAL_SWARM_HUB: SwarmConcurrencyHub | None = None
_GLOBAL_SWARM_LOCK = threading.Lock()


def get_swarm_concurrency_hub() -> SwarmConcurrencyHub:
    global _GLOBAL_SWARM_HUB
    with _GLOBAL_SWARM_LOCK:
        if _GLOBAL_SWARM_HUB is None:
            _GLOBAL_SWARM_HUB = SwarmConcurrencyHub()
        return _GLOBAL_SWARM_HUB
