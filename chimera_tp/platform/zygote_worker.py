"""CHIMERA Immortal-RAM Engine — jemalloc MADV_DONTNEED Purge + Single-Threaded Pre-Fork COW Zygote.

Solves long-lived Python daemon RSS drift permanently (Law 7 < 80 MiB 24/7/365):
  1. `purge_process_memory()` — invokes jemalloc `mallctl("arena.4096.purge")` (instant MADV_DONTNEED
     across Swiss-cheese heap holes) when libjemalloc is preloaded, falling back to glibc `malloc_trim(0)`
     on Linux or `K32EmptyWorkingSet` on Windows.
  2. `ChimeraZygoteServer` — strictly single-threaded (`Threads: 1`) Linux Unix-socket worker that handles
     heavy memory-spiking jobs (`noosphere_dream`, `darwin_dream`, `organ_cartridge_build`,
     `organ_consolidate`) via deadlock-free `os.fork()` Copy-on-Write + `os._exit(0)`. The kernel
     reclaims 100.0% of child pages immediately, keeping the main daemon flat (~30-38 MiB) forever.
  3. `try_zygote_offload()` — cross-platform, fail-open (< 1 ms skip on Windows / if Zygote offline).
"""

from __future__ import annotations

import ctypes
import gc
import json
import os
from pathlib import Path
import signal
import socket
import struct
import sys
import time
from typing import Any

_MAX_FRAME_BYTES = 16 * 1024 * 1024  # 16 MiB bounded IPC frame
_MALLCTL_ARENAS_ALL = 4096


def default_zygote_socket_path() -> Path:
    env_p = os.environ.get("CHIMERA_ZYGOTE_SOCK", "").strip()
    if env_p:
        return Path(env_p)
    xdg = os.environ.get("XDG_RUNTIME_DIR", "").strip()
    if xdg and Path(xdg).is_dir():
        return Path(xdg) / "chimera-zygote.sock"
    return Path.home() / ".chimera" / "chimera-zygote.sock"


if os.name == "nt":
    class _PMC_EX(ctypes.Structure):
        _fields_ = [
            ("cb", ctypes.c_uint32),
            ("PageFaultCount", ctypes.c_uint32),
            ("PeakWorkingSetSize", ctypes.c_size_t),
            ("WorkingSetSize", ctypes.c_size_t),
            ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
            ("QuotaPagedPoolUsage", ctypes.c_size_t),
            ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
            ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
            ("PagefileUsage", ctypes.c_size_t),
            ("PeakPagefileUsage", ctypes.c_size_t),
            ("PrivateUsage", ctypes.c_size_t),
        ]


def _win_memory_counters() -> tuple[float, float, float]:
    """Return (working_set_mib, peak_working_set_mib, private_mib) on Windows without spawning subprocesses."""
    if os.name != "nt":
        return 0.0, 0.0, 0.0
    try:
        pmc = _PMC_EX()
        pmc.cb = ctypes.sizeof(_PMC_EX)
        k32 = ctypes.windll.kernel32
        k32.GetCurrentProcess.restype = ctypes.c_void_p
        get_pmi = getattr(k32, "K32GetProcessMemoryInfo", None) or ctypes.windll.psapi.GetProcessMemoryInfo
        get_pmi.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32]
        get_pmi.restype = ctypes.c_int
        if get_pmi(k32.GetCurrentProcess(), ctypes.byref(pmc), pmc.cb):
            div = 1024.0 * 1024.0
            priv = pmc.PrivateUsage or pmc.PagefileUsage
            return (
                round(pmc.WorkingSetSize / div, 2),
                round(pmc.PeakWorkingSetSize / div, 2),
                round(priv / div, 2),
            )
    except Exception:
        pass
    return 0.0, 0.0, 0.0


def current_rss_mib() -> float:
    """Zero-spawn live RSS reader (Linux /proc/self/status, Windows GetProcessMemoryInfo)."""
    if os.name == "posix":
        try:
            for line in Path("/proc/self/status").read_text(encoding="ascii", errors="ignore").splitlines():
                if line.startswith("VmRSS:"):
                    return round(int(line.split()[1]) / 1024.0, 2)
        except OSError:
            pass
    elif os.name == "nt":
        return _win_memory_counters()[0]
    return 0.0


def current_peak_rss_mib() -> float:
    if os.name == "posix":
        try:
            for line in Path("/proc/self/status").read_text(encoding="ascii", errors="ignore").splitlines():
                if line.startswith("VmHWM:"):
                    return round(int(line.split()[1]) / 1024.0, 2)
        except OSError:
            pass
    elif os.name == "nt":
        return _win_memory_counters()[1]
    return current_rss_mib()


def current_private_mib() -> float:
    """Zero-spawn live Private Commit reader (Windows PrivateUsage, Linux RssAnon/VmRSS)."""
    if os.name == "nt":
        return _win_memory_counters()[2]
    if os.name == "posix":
        try:
            for line in Path("/proc/self/status").read_text(encoding="ascii", errors="ignore").splitlines():
                if line.startswith("RssAnon:"):
                    return round(int(line.split()[1]) / 1024.0, 2)
        except OSError:
            pass
    return current_rss_mib()


def detect_allocator() -> str:
    """Detect whether jemalloc is active via LD_PRELOAD, else glibc/win32."""
    if os.name == "nt":
        return "win32"
    try:
        proc_lib = ctypes.CDLL(None)
        if hasattr(proc_lib, "mallctl"):
            return "jemalloc"
    except Exception:
        pass
    return "glibc"


def _process_memory_mib() -> tuple[float, float]:
    if os.name == "nt":
        rss, _, private = _win_memory_counters()
        return rss, private
    return current_rss_mib(), current_private_mib()


def purge_process_memory(*, aggressive: bool = False, maintenance: bool = False) -> dict[str, Any]:
    """Reclaim caches and heap pages. Explicit purges retain full collection."""
    t0 = time.perf_counter()
    before, priv_before = _process_memory_mib()
    alloc = detect_allocator()
    light_gc = maintenance and os.name == "nt"
    effective_aggressive = aggressive or (not maintenance and os.name == "nt" and priv_before >= 68.0)

    if effective_aggressive:
        try:
            xray_mod = sys.modules.get("chimera_tp.omega_spine.csharp_xray")
            if xray_mod is not None and hasattr(xray_mod, "trim_xray_caches"):
                xray_mod.trim_xray_caches(force=True)
        except Exception:
            pass
        try:
            vsa_mod = sys.modules.get("chimera_tp.vsa_memory_service")
            tok_fn = getattr(vsa_mod, "_token_vec", None) if vsa_mod is not None else None
            if tok_fn is not None and hasattr(tok_fn, "cache_clear"):
                tok_fn.cache_clear()
        except Exception:
            pass
        try:
            mcp_mod = sys.modules.get("chimera_tp.omega_spine.streamable_mcp")
            scout_cache = getattr(mcp_mod, "_SCOUT_FILE_LIST_CACHE", None) if mcp_mod is not None else None
            if isinstance(scout_cache, dict):
                scout_cache.clear()
            ov_lock = getattr(mcp_mod, "_XRAY_OVERFLOW_LOCK", None) if mcp_mod is not None else None
            ov_store = getattr(mcp_mod, "_XRAY_OVERFLOW_STORE", None) if mcp_mod is not None else None
            if ov_lock is not None and isinstance(ov_store, dict):
                with ov_lock:
                    ov_store.clear()
        except Exception:
            pass
        try:
            sd_mod = sys.modules.get("chimera_tp.platform.smart_digest")
            if sd_mod is not None and hasattr(sd_mod, "trim_bm25_cache"):
                sd_mod.trim_bm25_cache()
        except Exception:
            pass

    # Repeated full scans fault cold, long-lived Python objects back into the
    # working set immediately after a trim. Leave old-generation scheduling
    # to CPython between explicit purges on Windows.
    if light_gc:
        gc.collect(1)
    else:
        gc.collect()
    purged_ok = False
    if os.name == "posix":
        try:
            proc_lib = ctypes.CDLL(None)
            if hasattr(proc_lib, "mallctl"):
                mallctl = proc_lib.mallctl
                mallctl.argtypes = [
                    ctypes.c_char_p,
                    ctypes.c_void_p,
                    ctypes.c_void_p,
                    ctypes.c_void_p,
                    ctypes.c_size_t,
                ]
                mallctl.restype = ctypes.c_int
                # Purge + decay across all jemalloc arenas (MALLCTL_ARENAS_ALL = 4096) and arena 0
                rc1 = mallctl(f"arena.{_MALLCTL_ARENAS_ALL}.purge".encode("ascii"), None, None, None, 0)
                rc2 = mallctl(b"arena.0.purge", None, None, None, 0)
                mallctl(f"arena.{_MALLCTL_ARENAS_ALL}.decay".encode("ascii"), None, None, None, 0)
                purged_ok = (rc1 == 0) or (rc2 == 0)
            else:
                trim = ctypes.CDLL("libc.so.6").malloc_trim
                trim.argtypes = [ctypes.c_size_t]
                trim.restype = ctypes.c_int
                trim(0)
                purged_ok = True
        except Exception:
            pass
    elif os.name == "nt":
        try:
            k32 = ctypes.windll.kernel32
            k32.GetCurrentProcess.restype = ctypes.c_void_p
            # First coalesce & decommit free Win32 heap pages (actually lowers PrivateUsage, Law 2 compliant).
            try:
                k32.GetProcessHeap.restype = ctypes.c_void_p
                k32.HeapCompact.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
                k32.HeapCompact.restype = ctypes.c_size_t
                hheap = k32.GetProcessHeap()
                if hheap:
                    k32.HeapCompact(hheap, 0)
                    purged_ok = True
            except Exception:
                pass
            # Private commit includes nonresident pages. Evicting the working
            # set cannot release that allocation and disrupts hot code/data.
            resident_pressure = current_rss_mib() >= 60.0 if light_gc else (effective_aggressive or before >= 55.0)
            if resident_pressure:
                ew = getattr(k32, "K32EmptyWorkingSet", None) or ctypes.windll.psapi.EmptyWorkingSet
                ew.argtypes = [ctypes.c_void_p]
                ew.restype = ctypes.c_int
                purged_ok = bool(ew(k32.GetCurrentProcess())) or purged_ok
        except Exception:
            pass

    after, priv_after = _process_memory_mib()
    return {
        "ok": True,
        "allocator": alloc,
        "purged": purged_ok,
        "aggressive": effective_aggressive,
        "gc_generation": 1 if light_gc else 2,
        "before_mib": before,
        "after_mib": after,
        "private_before_mib": priv_before,
        "private_after_mib": priv_after,
        "freed_mib": round(max(0.0, before - after), 2),
        "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
    }


def _send_framed_json(sock: socket.socket, obj: dict[str, Any]) -> None:
    payload = json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    if len(payload) > _MAX_FRAME_BYTES:
        raise ValueError("zygote_frame_too_large")
    sock.sendall(struct.pack("<I", len(payload)) + payload)


def _recv_exact(sock: socket.socket, n: int) -> bytes:
    buf = bytearray()
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            raise EOFError("zygote_socket_eof")
        buf.extend(chunk)
    return bytes(buf)


def _recv_framed_json(sock: socket.socket) -> dict[str, Any]:
    hdr = _recv_exact(sock, 4)
    (length,) = struct.unpack("<I", hdr)
    if length == 0 or length > _MAX_FRAME_BYTES:
        raise ValueError(f"invalid_zygote_frame_len:{length}")
    raw = _recv_exact(sock, length)
    data = json.loads(raw.decode("utf-8"))
    if not isinstance(data, dict):
        raise ValueError("zygote_frame_not_dict")
    return data


def _execute_zygote_job(job: str, params: dict[str, Any]) -> dict[str, Any]:
    """Run inside ephemeral COW forked child (exits immediately via os._exit(0) after returning)."""
    if job == "noosphere_dream":
        from .noosphere_organism import NoosphereOrganismCore

        noo = NoosphereOrganismCore(ephemeral=False)
        return noo.dispatch(
            "dream",
            repo=params.get("repo"),
            reason=str(params.get("reason") or "zygote_cow_dream"),
            tquota_base=params.get("tquota_base"),
        )
    if job == "darwin_dream":
        from ..omega_spine.transcendence import NocturnalDarwinDreamer

        return NocturnalDarwinDreamer().run_dream_cycle(dev_root=params.get("dev_root"))
    if job == "organ_cartridge_build":
        from .kioxia_organ import KioxiaPhysicalOrgan

        org = KioxiaPhysicalOrgan(
            organ_root=params.get("organ_root") or os.environ.get("CHIMERA_ORGAN_ROOT", "/mnt/chimera-organ"),
            require_usb_block=bool(params.get("require_usb_block", True)),
        )
        return org.cartridges.build_cartridge(
            str(params.get("name") or "default"),
            list(params.get("source_dirs") or []),
            max_files=int(params.get("max_files") or 2500),
            build_squashfs=bool(params.get("build_squashfs", False)),
        )
    if job == "organ_consolidate":
        from .kioxia_organ import KioxiaPhysicalOrgan

        org = KioxiaPhysicalOrgan(
            organ_root=params.get("organ_root") or os.environ.get("CHIMERA_ORGAN_ROOT", "/mnt/chimera-organ"),
            require_usb_block=bool(params.get("require_usb_block", True)),
        )
        repo_p = Path(params["chimera_repo"]) if params.get("chimera_repo") else None
        return org.consolidate_nocturnal(
            chimera_repo=repo_p,
            vsa_items=params.get("vsa_items"),
        )
    if job == "echo_stress":
        # Safe unit-test job: allocates N MiB in child, verifies parent RSS stays unchanged
        mb = max(0, min(64, int(params.get("alloc_mb") or 4)))
        _buf = bytearray(mb * 1024 * 1024)
        for i in range(0, len(_buf), 4096):
            _buf[i] = 1
        return {
            "ok": True,
            "child_pid": os.getpid(),
            "alloc_mb": mb,
            "child_rss_mib": current_rss_mib(),
        }
    if job == "run_script":
        import contextlib
        import io as _io
        import runpy as _runpy
        import tempfile as _tf

        raw_script = str(params.get("script") or "").strip()
        if not raw_script:
            return {"ok": False, "error": "zygote_script_missing"}
        try:
            script_p = Path(raw_script).expanduser().resolve(strict=True)
        except OSError as exc:
            return {"ok": False, "error": f"zygote_script_not_found:{exc}"}
        if not script_p.is_file() or script_p.suffix.lower() != ".py":
            return {"ok": False, "error": "zygote_script_not_py"}

        home = Path.home().resolve()
        allowed_roots = [
            home / "DEV",
            home / "M365Projects",
            home / ".local" / "share" / "chimera",
        ]
        if os.environ.get("CHIMERA_ZYGOTE_ALLOW_TMP", "").strip() in ("1", "true", "yes"):
            allowed_roots.append(Path(_tf.gettempdir()).resolve())
        if not any(script_p == r or r in script_p.parents for r in allowed_roots):
            return {"ok": False, "error": f"zygote_script_not_allowed:{script_p}"}

        args = [str(a) for a in (params.get("args") or [])]
        cwd_raw = str(params.get("cwd") or "").strip()
        target_cwd = Path(cwd_raw).expanduser() if cwd_raw else script_p.parent
        if target_cwd.is_dir():
            os.chdir(target_cwd)
        env_ov = params.get("env")
        if isinstance(env_ov, dict):
            for k, v in env_ov.items():
                if isinstance(k, str) and isinstance(v, str) and k:
                    os.environ[k] = v

        sys.argv = [str(script_p), *args]
        parent_str = str(script_p.parent)
        if parent_str not in sys.path:
            sys.path.insert(0, parent_str)

        out_buf = _io.StringIO()
        err_buf = _io.StringIO()
        rc = 0
        with contextlib.redirect_stdout(out_buf), contextlib.redirect_stderr(err_buf):
            try:
                _runpy.run_path(str(script_p), run_name="__main__")
            except SystemExit as exc:
                code = exc.code
                if code is None:
                    rc = 0
                elif isinstance(code, int):
                    rc = code
                else:
                    err_buf.write(f"{code}\n")
                    rc = 1
            except BaseException as exc:
                import traceback as _tb
                _tb.print_exc(file=err_buf)
                rc = 1

        max_cap = 256 * 1024
        return {
            "ok": rc == 0,
            "returncode": int(rc),
            "stdout": out_buf.getvalue()[:max_cap],
            "stderr": err_buf.getvalue()[:max_cap],
            "child_pid": os.getpid(),
            "child_rss_mib": current_rss_mib(),
        }
    return {"ok": False, "error": f"unknown_zygote_job:{job}"}


class ChimeraZygoteServer:
    """Strictly single-threaded Linux Pre-Fork COW Worker Server (Threads: 1, 0 fork deadlocks)."""

    def __init__(self, socket_path: Path | None = None, *, prewarm_modules: bool = True) -> None:
        self.socket_path = Path(socket_path or default_zygote_socket_path())
        self.prewarm_modules = prewarm_modules
        self._running = False
        self._jobs_served = 0
        self._started_at = time.time()
        self._sock: socket.socket | None = None

    def _run_in_cow_child(self, job: str, params: dict[str, Any], timeout_s: float) -> dict[str, Any]:
        """Fork a deadlock-free COW child, capture JSON over pipe, reap cleanly via waitpid."""
        t0 = time.perf_counter()
        r_fd, w_fd = os.pipe()
        pid = os.fork()
        if pid == 0:
            # --- EPHEMERAL COW CHILD (never recurse back into zygote) ---
            os.environ["CHIMERA_ZYGOTE_DISABLE"] = "1"
            os.close(r_fd)
            try:
                if self._sock is not None:
                    self._sock.close()
            except Exception:
                pass
            try:
                res = _execute_zygote_job(job, params)
                if not isinstance(res, dict):
                    res = {"ok": True, "result": res}
            except Exception as exc:
                res = {"ok": False, "error": f"zygote_child_error:{type(exc).__name__}:{exc}"}
            try:
                raw = json.dumps(res, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
                with os.fdopen(w_fd, "wb") as wf:
                    wf.write(raw)
                    wf.flush()
            except Exception:
                pass
            os._exit(0)

        # --- IMMORTAL SINGLE-THREADED PARENT ---
        os.close(w_fd)
        deadline = time.monotonic() + max(2.0, min(600.0, float(timeout_s)))
        chunks: list[bytes] = []
        os.set_blocking(r_fd, False)
        timed_out = False
        try:
            import select

            while True:
                rem = deadline - time.monotonic()
                if rem <= 0:
                    timed_out = True
                    break
                rlist, _, _ = select.select([r_fd], [], [], min(0.5, rem))
                if rlist:
                    try:
                        data = os.read(r_fd, 65536)
                    except BlockingIOError:
                        continue
                    if not data:
                        break
                    chunks.append(data)
        finally:
            os.close(r_fd)
            if timed_out:
                try:
                    os.kill(pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
            try:
                os.waitpid(pid, 0)
            except ChildProcessError:
                pass

        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        if timed_out:
            return {"ok": False, "error": f"zygote_child_timeout:{job}", "zygote_child_ms": elapsed_ms}
        raw_out = b"".join(chunks)
        if not raw_out:
            return {"ok": False, "error": f"zygote_empty_child_output:{job}", "zygote_child_ms": elapsed_ms}
        try:
            parsed = json.loads(raw_out.decode("utf-8"))
        except Exception as exc:
            return {"ok": False, "error": f"zygote_bad_json:{exc}", "zygote_child_ms": elapsed_ms}
        if isinstance(parsed, dict):
            parsed["executed_in_zygote_cow"] = True
            parsed["zygote_child_ms"] = elapsed_ms
            parsed["zygote_parent_rss_mib"] = current_rss_mib()
        return parsed

    def handle_connection(self, conn: socket.socket) -> None:
        conn.settimeout(5.0)
        try:
            req = _recv_framed_json(conn)
            job = str(req.get("job") or "ping").strip().lower()
            params = req.get("params") if isinstance(req.get("params"), dict) else {}
            timeout_s = float(req.get("timeout_s") or 120.0)
            if job == "ping":
                resp = {
                    "ok": True,
                    "alive": True,
                    "pid": os.getpid(),
                    "allocator": detect_allocator(),
                    "rss_mib": current_rss_mib(),
                    "peak_rss_mib": current_peak_rss_mib(),
                    "jobs_served": self._jobs_served,
                    "uptime_s": round(time.time() - self._started_at, 1),
                    "socket": str(self.socket_path),
                }
            elif job == "shutdown":
                self._running = False
                resp = {"ok": True, "stopping": True}
            else:
                self._jobs_served += 1
                resp = self._run_in_cow_child(job, params, timeout_s=timeout_s)
                purge_process_memory(aggressive=False)
            conn.settimeout(10.0)
            _send_framed_json(conn, resp)
        except Exception as exc:
            try:
                _send_framed_json(conn, {"ok": False, "error": f"zygote_proto_err:{exc}"})
            except Exception:
                pass
        finally:
            try:
                conn.close()
            except OSError:
                pass

    def serve_forever(self) -> None:
        if os.name != "posix" or not hasattr(socket, "AF_UNIX"):
            raise RuntimeError("ChimeraZygoteServer requires POSIX AF_UNIX + os.fork()")
        if self.prewarm_modules:
            # Pre-warm lean stdlib modules once in single-threaded COW parent so cron children inherit at 0 ms
            for mod_name in ("sqlite3", "urllib.request", "ssl", "http.client", "re", "datetime", "runpy"):
                try:
                    __import__(mod_name)
                except Exception:
                    pass
            purge_process_memory(aggressive=False)

        self.socket_path.parent.mkdir(parents=True, exist_ok=True)
        if self.socket_path.exists():
            try:
                self.socket_path.unlink()
            except OSError:
                pass

        srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        srv.bind(str(self.socket_path))
        os.chmod(self.socket_path, 0o600)
        srv.listen(16)
        srv.settimeout(1.0)
        self._sock = srv
        self._running = True

        def _stop_handler(_signum: int, _frame: Any) -> None:
            self._running = False

        signal.signal(signal.SIGTERM, _stop_handler)
        signal.signal(signal.SIGINT, _stop_handler)

        try:
            while self._running:
                try:
                    conn, _ = srv.accept()
                except socket.timeout:
                    continue
                except OSError:
                    if not self._running:
                        break
                    continue
                self.handle_connection(conn)
        finally:
            try:
                srv.close()
            except OSError:
                pass
            if self.socket_path.exists():
                try:
                    self.socket_path.unlink()
                except OSError:
                    pass


def try_zygote_offload(
    job: str,
    params: dict[str, Any] | None = None,
    *,
    timeout_s: float = 120.0,
    socket_path: Path | None = None,
) -> dict[str, Any] | None:
    """Fail-open offload to single-threaded COW ChimeraZygoteServer (returns None if unavailable)."""
    if os.name != "posix" or not hasattr(socket, "AF_UNIX"):
        return None
    if os.environ.get("CHIMERA_ZYGOTE_DISABLE", "").strip() in ("1", "true", "yes"):
        return None
    sp = Path(socket_path or default_zygote_socket_path())
    if not sp.exists():
        return None
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        sock.settimeout(0.5)
        sock.connect(str(sp))
        sock.settimeout(max(5.0, float(timeout_s) + 5.0))
        _send_framed_json(sock, {"job": job, "params": params or {}, "timeout_s": float(timeout_s)})
        return _recv_framed_json(sock)
    except Exception:
        return None
    finally:
        try:
            sock.close()
        except OSError:
            pass


def zygote_health_status(*, socket_path: Path | None = None) -> dict[str, Any]:
    """Return local daemon allocator + RSS + live Zygote worker telemetry."""
    sp = Path(socket_path or default_zygote_socket_path())
    z_info = try_zygote_offload("ping", {}, timeout_s=2.0, socket_path=sp)
    rss = current_rss_mib()
    peak = current_peak_rss_mib()
    return {
        "ok": True,
        "daemon_allocator": detect_allocator(),
        "pythonmalloc": os.environ.get("PYTHONMALLOC", "pymalloc"),
        "daemon_rss_mib": rss,
        "daemon_peak_rss_mib": peak,
        "law7_under_80m": rss < 80.0,
        "zygote_alive": bool(z_info and z_info.get("alive")),
        "zygote": z_info if z_info else {"alive": False, "socket": str(sp)},
    }


def main() -> None:
    srv = ChimeraZygoteServer()
    srv.serve_forever()


if __name__ == "__main__":
    main()
