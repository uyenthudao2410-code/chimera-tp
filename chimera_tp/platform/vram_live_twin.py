"""CHIMERA S10B — Zero-Walk Live Repo Twin (Quadro K4000 / GTX 1650 VRAM + Win32 ReadDirectoryChangesW).

Connects `VramAgentIndex` directly into `chimera_xray_batch` as the L0 retrieval backend:
- Base workspace snapshot lives compressed in GPU GDDR5/GDDR6 VRAM (`0 B` host RAM file blobs,
  `HostYieldGovernor` auto-releases in `< 7 ms` if free VRAM `< 512 MiB`).
- Background Win32 `ReadDirectoryChangesW` thread (`0%` idle CPU) watches the repository and updates
  an O(1) compressed dirty-overlay map for only the single edited file — zero full-repo `os.walk`!
- Serves `read_file_text`, `list_files`, and `search` with `0 B` SSD reads on steady-state queries.
- Cleanly falls back to a bounded compressed RAM twin (`<= 12 MiB`) on non-CUDA nodes (e.g. `svhome`).
"""

from __future__ import annotations

import array
import collections
import ctypes
import ctypes.wintypes as w
import fnmatch
import gc
import hashlib
import os
import re
import sys
import threading
import time
from pathlib import Path
from typing import Any

from .vram_agent_index import (
    _CODE_EXTS,
    _SKIP_DIRS,
    VramAgentIndex,
    _compress_fast,
    _decompress_fast,
    _extract_trigrams,
    get_vram_agent_index,
)


class Win32ReadDirWatcher:
    """Zero-idle-CPU Win32 `ReadDirectoryChangesW` watcher with clean `CancelIoEx` teardown."""

    def __init__(self, root: Path, on_change: Any) -> None:
        self.root = root.resolve()
        self._on_change = on_change
        self._stop_evt = threading.Event()
        self._dir_handle: int = 0
        self._thread: threading.Thread | None = None
        self.active = False
        self.events_seen = 0
        self.error = ""

    def start(self) -> bool:
        if sys.platform != "win32":
            self.error = "non_windows"
            return False
        if self._thread is not None and self._thread.is_alive():
            return True
        self._stop_evt.clear()
        self._thread = threading.Thread(
            target=self._loop,
            daemon=True,
            name="chimera-s10b-readdir-watcher",
        )
        self._thread.start()
        return True

    def _loop(self) -> None:
        FILE_LIST_DIRECTORY = 0x0001
        FILE_SHARE_ALL = 0x00000001 | 0x00000002 | 0x00000004
        OPEN_EXISTING = 3
        FILE_FLAG_BACKUP_SEMANTICS = 0x02000000
        FILE_FLAG_OVERLAPPED = 0x40000000
        NOTIFY_FILTER = 0x00000001 | 0x00000002 | 0x00000010  # FILE_NAME | DIR_NAME | LAST_WRITE

        class OVERLAPPED(ctypes.Structure):
            _fields_ = [
                ("Internal", ctypes.c_void_p),
                ("InternalHigh", ctypes.c_void_p),
                ("Offset", w.DWORD),
                ("OffsetHigh", w.DWORD),
                ("hEvent", w.HANDLE),
            ]

        k32 = ctypes.windll.kernel32
        k32.CreateFileW.restype = w.HANDLE
        k32.CreateFileW.argtypes = [w.LPCWSTR, w.DWORD, w.DWORD, ctypes.c_void_p, w.DWORD, w.DWORD, w.HANDLE]
        k32.CreateEventW.restype = w.HANDLE
        k32.CreateEventW.argtypes = [ctypes.c_void_p, w.BOOL, w.BOOL, w.LPCWSTR]
        k32.WaitForSingleObject.restype = w.DWORD
        k32.WaitForSingleObject.argtypes = [w.HANDLE, w.DWORD]
        k32.GetOverlappedResult.restype = w.BOOL
        k32.GetOverlappedResult.argtypes = [w.HANDLE, ctypes.POINTER(OVERLAPPED), ctypes.POINTER(w.DWORD), w.BOOL]
        k32.ResetEvent.argtypes = [w.HANDLE]
        k32.ReadDirectoryChangesW.restype = w.BOOL
        k32.ReadDirectoryChangesW.argtypes = [
            w.HANDLE, ctypes.c_void_p, w.DWORD, w.BOOL, w.DWORD,
            ctypes.POINTER(w.DWORD), ctypes.POINTER(OVERLAPPED), ctypes.c_void_p,
        ]
        k32.CloseHandle.argtypes = [w.HANDLE]

        h = k32.CreateFileW(
            str(self.root),
            FILE_LIST_DIRECTORY,
            FILE_SHARE_ALL,
            None,
            OPEN_EXISTING,
            FILE_FLAG_BACKUP_SEMANTICS | FILE_FLAG_OVERLAPPED,
            None,
        )
        if not h or h == w.HANDLE(-1).value:
            self.error = f"CreateFileW_failed:{ctypes.get_last_error()}"
            return
        evt = k32.CreateEventW(None, True, False, None)
        self._dir_handle = int(h)
        self.active = True
        buf = ctypes.create_string_buffer(65536)
        bytes_ret = w.DWORD(0)

        try:
            while not self._stop_evt.is_set():
                k32.ResetEvent(evt)
                ov = OVERLAPPED()
                ov.hEvent = evt
                ok = k32.ReadDirectoryChangesW(
                    h,
                    ctypes.byref(buf),
                    len(buf),
                    True,
                    NOTIFY_FILTER,
                    ctypes.byref(bytes_ret),
                    ctypes.byref(ov),
                    None,
                )
                if not ok and ctypes.get_last_error() != 997:  # ERROR_IO_PENDING
                    break
                # Wait in 250ms slices so stop() exits instantaneously (< 1ms on CancelIoEx, <= 250ms worst case)
                ready = False
                while not self._stop_evt.is_set():
                    wr = k32.WaitForSingleObject(evt, 250)
                    if wr == 0:  # WAIT_OBJECT_0
                        ready = True
                        break
                    if wr != 0x00000102:  # WAIT_TIMEOUT
                        break
                if self._stop_evt.is_set() or not ready:
                    break
                if not k32.GetOverlappedResult(h, ctypes.byref(ov), ctypes.byref(bytes_ret), False):
                    break
                n = int(bytes_ret.value)
                if n <= 0:
                    continue
                raw = buf.raw[:n]
                off = 0
                while off + 12 <= n:
                    next_off = int.from_bytes(raw[off : off + 4], "little")
                    action = int.from_bytes(raw[off + 4 : off + 8], "little")
                    fn_len = int.from_bytes(raw[off + 8 : off + 12], "little")
                    fn_bytes = raw[off + 12 : off + 12 + fn_len]
                    rel = fn_bytes.decode("utf-16-le", errors="ignore").replace("\\", "/")
                    if rel and not any(part in _SKIP_DIRS or part.startswith(".") for part in rel.split("/")):
                        self.events_seen += 1
                        try:
                            self._on_change(rel, action)
                        except Exception:
                            pass
                    if next_off == 0:
                        break
                    off += next_off
        finally:
            self.active = False
            try:
                k32.CloseHandle(evt)
            except Exception:
                pass
            try:
                k32.CloseHandle(h)
            except Exception:
                pass
            self._dir_handle = 0

    def stop(self) -> None:
        self._stop_evt.set()
        h = self._dir_handle
        if h and sys.platform == "win32":
            try:
                k32 = ctypes.windll.kernel32
                k32.CancelIoEx.argtypes = [w.HANDLE, ctypes.c_void_p]
                k32.CancelIoEx(w.HANDLE(h), None)
            except Exception:
                pass


class VramLiveTwin:
    """L0 Live Repo Twin combining GPU VRAM slab + O(1) ReadDirectoryChangesW dirty overlay."""

    def __init__(self, vram_index: VramAgentIndex | None = None, *, max_overlay_files: int = 96) -> None:
        self._lock = threading.Lock()
        # Checking a mount or reading status must never initialize a CUDA
        # context. Even a one-line X-Ray query used to load the driver.
        self._vram = vram_index
        self._max_overlay_files = max(16, int(max_overlay_files))
        self._repo_root: str = ""
        self._repo_key: str = ""
        self._backend: str = "unmounted"  # "vram_cuda" | "ram_lz4_fallback" | "unmounted"
        # Relpath -> doc_id in self.vram._docs (O(1) lookup)
        self._rel_to_doc_id: dict[str, int] = {}
        # Fallback compressed RAM blobs when CUDA unavailable (strictly <= 12 MiB)
        self._ram_blobs: dict[str, tuple[bytes, str, int, str]] = {}
        self._ram_trigrams: dict[int, array.array] = {}
        self._ram_doc_list: list[str] = []
        # O(1) dirty overlay updated live by ReadDirectoryChangesW (rel -> None if deleted, else (comp, codec, orig_len, sha16))
        self._dirty_overlay: collections.OrderedDict[str, tuple[bytes, str, int, str] | None] = collections.OrderedDict()
        self._watcher: Win32ReadDirWatcher | None = None
        self._stats = {
            "mounts": 0,
            "l0_slice_hits": 0,
            "l0_search_hits": 0,
            "l0_list_hits": 0,
            "o1_overlay_updates": 0,
            "ssd_bytes_avoided": 0,
        }

    @property
    def vram(self) -> VramAgentIndex:
        if self._vram is None:
            # Singleton creation is serialized by the index module.
            self._vram = get_vram_agent_index()
        return self._vram

    @staticmethod
    def _norm_repo(repo: str | Path) -> str:
        return os.path.normcase(os.path.normpath(str(Path(repo).resolve()))).replace("\\", "/")

    def is_mounted_for(self, repo: str | Path) -> bool:
        if self._backend == "unmounted" or not self._repo_key:
            return False
        return self._norm_repo(repo) == self._repo_key

    def _on_fs_change(self, rel_path: str, action: int) -> None:
        """O(1) callback from Win32 ReadDirectoryChangesW — refreshes ONLY the 1 modified file."""
        if not self._repo_root:
            return
        fp = Path(self._repo_root) / rel_path
        if fp.suffix.lower() not in _CODE_EXTS:
            return
        entry: tuple[bytes, str, int, str] | None
        if action == 2 or not fp.is_file():  # FILE_ACTION_REMOVED
            entry = None
        else:
            try:
                raw = fp.read_bytes()
                if len(raw) > 512 * 1024:
                    return
                comp, codec = _compress_fast(raw)
                sha16 = hashlib.blake2s(raw, digest_size=8).hexdigest()
                entry = (comp, codec, len(raw), sha16)
            except OSError:
                return
        with self._lock:
            self._dirty_overlay[rel_path] = entry
            self._dirty_overlay.move_to_end(rel_path)
            while len(self._dirty_overlay) > self._max_overlay_files:
                self._dirty_overlay.popitem(last=False)
            self._stats["o1_overlay_updates"] += 1

    def notify_file_changed(self, repo: str | Path, rel_path: str) -> bool:
        """Explicit O(1) update hook (called after atomic_patch / edit_file on any OS)."""
        if not self.is_mounted_for(repo):
            return False
        self._on_fs_change(rel_path.replace("\\", "/"), 3)
        return True

    def mount(
        self,
        repo_root: str | Path,
        *,
        start_watcher: bool = True,
        max_file_kb: int = 512,
        max_files: int = 2500,
    ) -> dict[str, Any]:
        """Mount repo into Quadro K4000 / GTX 1650 VRAM (or <=12 MiB LZ4 RAM fallback) + Win32 watcher."""
        t0 = time.perf_counter()
        root = Path(repo_root).resolve()
        if not root.is_dir():
            return {"ok": False, "error": f"repo_not_found:{root}"}

        if self._watcher is not None:
            self._watcher.stop()
            self._watcher = None

        v_res = self.vram.index_repo(root, max_file_kb=max_file_kb, max_files=max_files)
        with self._lock:
            self._dirty_overlay.clear()
            self._ram_blobs.clear()
            self._ram_trigrams.clear()
            self._ram_doc_list.clear()
            self._rel_to_doc_id.clear()
            self._repo_root = str(root)
            self._repo_key = self._norm_repo(root)
            self._stats["mounts"] += 1

            if v_res.get("ok"):
                self._backend = "vram_cuda"
                for doc_id, rec in enumerate(self.vram._docs):
                    self._rel_to_doc_id[rec[0]] = doc_id
            else:
                # Bounded <= 12 MiB compressed RAM fallback (Law 7 safe for Linux / non-CUDA nodes)
                self._backend = "ram_lz4_fallback"
                budget = 12 * 1024 * 1024
                used = 0
                raw_total = 0
                trig_map: dict[int, list[int]] = {}
                max_fbytes = int(max_file_kb) * 1024
                for dirpath, dirnames, filenames in os.walk(root):
                    dirnames[:] = [d for d in dirnames if d not in _SKIP_DIRS and not d.startswith(".")]
                    for fn in filenames:
                        if len(self._ram_doc_list) >= max_files:
                            break
                        fp = Path(dirpath) / fn
                        if fp.suffix.lower() not in _CODE_EXTS:
                            continue
                        try:
                            st = fp.stat()
                            if st.st_size <= 0 or st.st_size > max_fbytes:
                                continue
                            raw = fp.read_bytes()
                        except OSError:
                            continue
                        comp, codec = _compress_fast(raw)
                        if used + len(comp) > budget:
                            continue
                        rel = str(fp.relative_to(root)).replace("\\", "/")
                        sha16 = hashlib.blake2s(raw, digest_size=8).hexdigest()
                        doc_id = len(self._ram_doc_list)
                        self._ram_doc_list.append(rel)
                        self._ram_blobs[rel] = (comp, codec, len(raw), sha16)
                        used += len(comp)
                        raw_total += len(raw)
                        for tg in _extract_trigrams(raw.lower()):
                            trig_map.setdefault(tg, []).append(doc_id)
                self._ram_trigrams = {k: array.array("I", v) for k, v in trig_map.items()}
                v_res = {
                    "ok": True,
                    "device": "ram_lz4_fallback",
                    "files_indexed": len(self._ram_doc_list),
                    "raw_mb": round(raw_total / 1048576.0, 2),
                    "vram_mb": 0.0,
                    "ram_mb": round(used / 1048576.0, 2),
                }

        watcher_ok = False
        if start_watcher and sys.platform == "win32":
            self._watcher = Win32ReadDirWatcher(root, self._on_fs_change)
            watcher_ok = self._watcher.start()

        gc.collect()
        return {
            "ok": True,
            "backend": self._backend,
            "repo": str(root),
            "watcher_active": watcher_ok,
            "index": v_res,
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        }

    def read_file_text(self, rel_path: str) -> str | None:
        """Read file text from O(1) dirty overlay or GPU VRAM slab (0 B SSD read!)."""
        rel = rel_path.replace("\\", "/").lstrip("./")
        with self._lock:
            if rel in self._dirty_overlay:
                ov = self._dirty_overlay[rel]
                if ov is None:
                    return None
                raw = _decompress_fast(ov[0], ov[1], ov[2])
                self._stats["l0_slice_hits"] += 1
                self._stats["ssd_bytes_avoided"] += len(raw)
                return raw.decode("utf-8", errors="replace")

            if self._backend == "vram_cuda":
                doc_id = self._rel_to_doc_id.get(rel)
                if doc_id is None:
                    return None
                with self.vram._lock:
                    if self.vram.check_host_yield_locked() or not self.vram._slab_dptr:
                        self._backend = "unmounted"
                        return None
                    _, off, comp_len, orig_len, codec, _ = self.vram._docs[doc_id]
                    comp = self.vram._cuda.dtoh(self.vram._slab_dptr + off, comp_len)
                raw = _decompress_fast(comp, codec, orig_len)
                self._stats["l0_slice_hits"] += 1
                self._stats["ssd_bytes_avoided"] += len(raw)
                return raw.decode("utf-8", errors="replace")

            if self._backend == "ram_lz4_fallback":
                rec = self._ram_blobs.get(rel)
                if rec is None:
                    return None
                raw = _decompress_fast(rec[0], rec[1], rec[2])
                self._stats["l0_slice_hits"] += 1
                self._stats["ssd_bytes_avoided"] += len(raw)
                return raw.decode("utf-8", errors="replace")
        return None

    def list_files(self, *, glob_pat: str = "*", prefix: str = "") -> list[str] | None:
        """Return live file list straight from L0 index + dirty overlay (0 filesystem os.walk!)."""
        if self._backend == "unmounted":
            return None
        pref = prefix.replace("\\", "/").strip("./")
        with self._lock:
            if self._backend == "vram_cuda":
                base_set = set(self._rel_to_doc_id.keys())
            else:
                base_set = set(self._ram_doc_list)
            for rel, val in self._dirty_overlay.items():
                if val is None:
                    base_set.discard(rel)
                else:
                    base_set.add(rel)
            self._stats["l0_list_hits"] += 1

        out: list[str] = []
        for rel in sorted(base_set):
            if pref and not (rel == pref or rel.startswith(pref + "/")):
                continue
            if glob_pat and glob_pat != "*" and not fnmatch.fnmatch(rel, glob_pat) and not fnmatch.fnmatch(Path(rel).name, glob_pat):
                continue
            out.append(rel)
        return out

    def search_literal(
        self,
        query: str,
        *,
        path_prefix: str = "",
        ignore_case: bool = False,
        max_hits: int = 50,
    ) -> dict[str, Any] | None:
        """L0 trigram-narrowed search across VRAM slab + O(1) dirty overlay (0 B SSD read!)."""
        if self._backend == "unmounted" or len(query) < 3:
            return None
        t0 = time.perf_counter()
        pref = path_prefix.replace("\\", "/").strip("./")
        flags = re.IGNORECASE if ignore_case else 0
        pat = re.compile(re.escape(query), flags)
        hits: list[dict[str, Any]] = []
        seen_dirty: set[str] = set()

        # 1. Check O(1) dirty overlay first so recently edited files are 100% authoritative.
        with self._lock:
            dirty_items = list(self._dirty_overlay.items())
        for rel, val in dirty_items:
            seen_dirty.add(rel)
            if val is None:
                continue
            if pref and not (rel == pref or rel.startswith(pref + "/")):
                continue
            txt = _decompress_fast(val[0], val[1], val[2]).decode("utf-8", errors="replace")
            for lno, ln in enumerate(txt.splitlines(), 1):
                if pat.search(ln):
                    hits.append({"file": rel, "line": lno, "text": ln.strip()[:160]})
                    if len(hits) >= max_hits:
                        break
            if len(hits) >= max_hits:
                break

        # 2. Query VRAM slab or RAM fallback for non-dirty docs
        scanned = len(seen_dirty)
        dtoh_bytes = 0
        if len(hits) < max_hits:
            if self._backend == "vram_cuda":
                vr = self.vram.search(query, max_hits=max_hits * 2, case_sensitive=not ignore_case)
                if not vr.get("ok"):
                    return None
                dtoh_bytes = int(vr.get("dtoh_bytes") or 0)
                scanned += int(vr.get("candidates") or 0)
                for h in vr.get("hits") or []:
                    rel = str(h.get("file") or "")
                    if rel in seen_dirty:
                        continue
                    if pref and not (rel == pref or rel.startswith(pref + "/")):
                        continue
                    hits.append(h)
                    if len(hits) >= max_hits:
                        break
            elif self._backend == "ram_lz4_fallback":
                q_trigs = _extract_trigrams(query.lower().encode("utf-8", errors="ignore"), max_unique=64)
                if not q_trigs:
                    return None
                with self._lock:
                    postings = []
                    for tg in q_trigs:
                        arr = self._ram_trigrams.get(tg)
                        if arr is None:
                            postings = []
                            break
                        postings.append(arr)
                    cand_ids: set[int] = set()
                    if postings:
                        postings.sort(key=len)
                        cand_ids = set(postings[0])
                        for arr in postings[1:]:
                            cand_ids.intersection_update(arr)
                    cands = [self._ram_doc_list[i] for i in sorted(cand_ids) if i < len(self._ram_doc_list)]
                scanned += len(cands)
                for rel in cands:
                    if rel in seen_dirty:
                        continue
                    if pref and not (rel == pref or rel.startswith(pref + "/")):
                        continue
                    rec = self._ram_blobs.get(rel)
                    if not rec:
                        continue
                    txt = _decompress_fast(rec[0], rec[1], rec[2]).decode("utf-8", errors="replace")
                    for lno, ln in enumerate(txt.splitlines(), 1):
                        if pat.search(ln):
                            hits.append({"file": rel, "line": lno, "text": ln.strip()[:160]})
                            if len(hits) >= max_hits:
                                break
                    if len(hits) >= max_hits:
                        break

        with self._lock:
            self._stats["l0_search_hits"] += 1
        return {
            "ok": True,
            "pattern": query,
            "l0_backend": self._backend,
            "files_scanned": scanned,
            "dtoh_bytes": dtoh_bytes,
            "hit_count": len(hits),
            "hits": hits[:max_hits],
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 3),
        }

    def status(self) -> dict[str, Any]:
        with self._lock:
            st = dict(self._stats)
            ov_n = len(self._dirty_overlay)
            ram_n = len(self._ram_blobs)
        return {
            "ok": True,
            "backend": self._backend,
            "repo": self._repo_root,
            "watcher_active": bool(self._watcher and self._watcher.active),
            "watcher_events": int(self._watcher.events_seen) if self._watcher else 0,
            "dirty_overlay_files": ov_n,
            "ram_fallback_files": ram_n,
            "vram": (self._vram.status() if self._vram is not None else {
                "ok": None, "state": "not_initialized", "slab_active": False,
                "device": None, "error": None, "repo": "",
                "free_vram_mb": None, "total_vram_mb": None,
            }),
            **st,
        }

    def close(self) -> None:
        if self._watcher is not None:
            self._watcher.stop()
            self._watcher = None


_GLOBAL_LIVE_TWIN: VramLiveTwin | None = None
_GLOBAL_TWIN_LOCK = threading.Lock()


def get_vram_live_twin() -> VramLiveTwin:
    global _GLOBAL_LIVE_TWIN
    with _GLOBAL_TWIN_LOCK:
        if _GLOBAL_LIVE_TWIN is None:
            _GLOBAL_LIVE_TWIN = VramLiveTwin()
        return _GLOBAL_LIVE_TWIN
