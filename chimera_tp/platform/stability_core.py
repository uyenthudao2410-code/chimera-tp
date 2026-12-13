"""CHIMERA-STABILITY: Zero-Flap Core, Hedged Multi-Path Racing, RSS Guillotine & Island-Safe Outbox.

Organ 2 (Hemisphere Router) + Organ 4 (Entropy Annihilator) extension — pure Python stdlib at import
time (0 B boot overhead until lazily invoked), strictly obeying Laws 1-7 and exact 6 MCP eager tools.

Five Anti-Flapping & Resilience Primitives:
  1. HysteresisRouteDamper  — Schmitt-Trigger multi-path router (min consecutive wins + margin % +
                              switch cooldown + circuit breaker) eliminating PHANTOM <-> Tailscale flapping.
  2. HedgedRequestRacer     — Idempotent multi-path racing (fires secondary route if primary stalls past
                              hedge_delay_ms; strictly refuses to hedge mutating methods unless idempotent=True).
  3. RssGuillotineRunner    — Ephemeral OS-capped worker isolation (Windows Job Object / Linux RLIMIT)
                              so heavy tasks never inflate resident daemon RSS past the 80 MiB ceiling.
  4. IslandSafeOutbox       — Content-addressed SHA-256 SQLite WAL queue buffering peer jobs when svhome
                              or DaoChienThang is temporarily offline and replaying cleanly on recovery.
  5. ProcessHygieneAuditor & HardenedExoskeletonShell — Read-only duplicate-daemon / RSS offender audit,
                              svhome systemd+hardware watchdog generator, and hold-buffer Blue/Green shell.
"""

from __future__ import annotations

from contextlib import closing
from dataclasses import dataclass, field
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import threading
import time
from typing import Any, Callable


STABILITY_SCHEMA_VERSION = "chimera.stability.v1"

STABILITY_ACTIONS: tuple[str, ...] = (
    "status",
    "damper_simulate",
    "hedge_probe",
    "guillotine_run",
    "outbox_enqueue",
    "outbox_status",
    "outbox_drain",
    "process_audit",
    "watchdog_unit",
)

_IDEMPOTENT_METHODS: frozenset[str] = frozenset({"GET", "HEAD", "OPTIONS"})


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _canonical_json(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=True, default=str)


def _sha256_obj(obj: Any) -> str:
    return hashlib.sha256(_canonical_json(obj).encode("utf-8")).hexdigest()


def _resolve_chimera_home(chimera_home: Path | str | None = None) -> Path:
    if chimera_home is not None:
        return Path(chimera_home).expanduser().resolve()
    env = os.environ.get("CHIMERA_HOME", "").strip()
    if env:
        return Path(env).expanduser().resolve()
    return (Path.home() / ".chimera").resolve()


# ---------------------------------------------------------------------------
# 1. Schmitt-Trigger Hysteresis Route Damper (Anti-Flapping Router)
# ---------------------------------------------------------------------------

@dataclass
class RouteState:
    name: str
    url: str
    ewma_ms: float = 0.0
    samples: int = 0
    consecutive_failures: int = 0
    consecutive_wins: int = 0
    circuit_state: str = "CLOSED"  # CLOSED | OPEN | HALF_OPEN
    open_until_mono: float = 0.0
    open_count: int = 0
    last_rtt_ms: float = 0.0
    last_error: str = ""


class HysteresisRouteDamper:
    """Anti-flapping multi-path route selector with Schmitt-Trigger hysteresis + circuit breaker."""

    def __init__(
        self,
        routes: list[tuple[str, str]] | dict[str, str],
        *,
        min_consecutive_wins: int = 5,
        switch_margin_pct: float = 30.0,
        cooldown_s: float = 60.0,
        hard_fail_threshold: int = 2,
        open_backoff_base_s: float = 15.0,
        ewma_alpha: float = 0.35,
        clock: Callable[[], float] | None = None,
    ) -> None:
        items = list(routes.items()) if isinstance(routes, dict) else list(routes)
        if not items:
            raise ValueError("at least one route is required")
        self._lock = threading.Lock()
        self._clock = clock or time.monotonic
        self.min_consecutive_wins = max(1, int(min_consecutive_wins))
        self.switch_margin_pct = max(0.0, float(switch_margin_pct))
        self.cooldown_s = max(0.0, float(cooldown_s))
        self.hard_fail_threshold = max(1, int(hard_fail_threshold))
        self.open_backoff_base_s = max(1.0, float(open_backoff_base_s))
        self.ewma_alpha = max(0.05, min(0.95, float(ewma_alpha)))

        self._routes: dict[str, RouteState] = {
            str(name): RouteState(name=str(name), url=str(url).rstrip("/")) for name, url in items
        }
        self._order: list[str] = [str(name) for name, _ in items]
        self._active: str = self._order[0]
        self._last_switch_mono: float = -1e9
        self._stats: dict[str, int] = {
            "switches": 0,
            "hard_failovers": 0,
            "flaps_prevented": 0,
            "circuit_trips": 0,
        }

    def active_route(self) -> tuple[str, str]:
        with self._lock:
            st = self._routes[self._active]
            return st.name, st.url

    def backup_routes(self) -> list[tuple[str, str]]:
        now = self._clock()
        with self._lock:
            cands: list[tuple[float, RouteState]] = []
            for name in self._order:
                if name == self._active:
                    continue
                st = self._routes[name]
                if st.circuit_state == "OPEN" and now < st.open_until_mono:
                    continue
                score = st.ewma_ms if st.samples > 0 else 50.0
                cands.append((score, st))
            cands.sort(key=lambda item: item[0])
            return [(st.name, st.url) for _, st in cands]

    def observe(self, route_name: str, *, ok: bool, rtt_ms: float = 0.0, error: str = "") -> dict[str, Any]:
        """Record a probe/request outcome and apply Schmitt-Trigger switch or hard failover rules."""
        now = self._clock()
        with self._lock:
            if route_name not in self._routes:
                raise KeyError(f"unknown_route:{route_name}")
            st = self._routes[route_name]

            # Transition expired OPEN circuits to HALF_OPEN
            for r in self._routes.values():
                if r.circuit_state == "OPEN" and now >= r.open_until_mono:
                    r.circuit_state = "HALF_OPEN"

            switched_to = ""
            reason = "steady"

            if ok:
                rtt = max(0.01, float(rtt_ms))
                st.last_rtt_ms = rtt
                st.last_error = ""
                st.consecutive_failures = 0
                st.ewma_ms = rtt if st.samples == 0 else (self.ewma_alpha * rtt + (1.0 - self.ewma_alpha) * st.ewma_ms)
                st.samples += 1
                if st.circuit_state in ("OPEN", "HALF_OPEN"):
                    st.circuit_state = "CLOSED"
                    st.open_count = 0

                if route_name != self._active:
                    act = self._routes[self._active]
                    act_rtt = act.ewma_ms if act.samples > 0 else float("inf")
                    required_rtt = act_rtt * (1.0 - self.switch_margin_pct / 100.0)
                    if act.circuit_state == "OPEN" or (act.samples > 0 and st.ewma_ms <= required_rtt):
                        st.consecutive_wins += 1
                        cooldown_ok = (now - self._last_switch_mono) >= self.cooldown_s
                        if st.consecutive_wins >= self.min_consecutive_wins and (cooldown_ok or act.circuit_state == "OPEN"):
                            self._active = route_name
                            self._last_switch_mono = now
                            self._stats["switches"] += 1
                            st.consecutive_wins = 0
                            switched_to = route_name
                            reason = "hysteresis_promoted"
                        else:
                            self._stats["flaps_prevented"] += 1
                            reason = "cooldown_or_streak_held"
                    else:
                        if st.consecutive_wins > 0:
                            self._stats["flaps_prevented"] += 1
                        st.consecutive_wins = 0
                        reason = "margin_not_met"
                else:
                    # Active route succeeded: reset challenger streaks that no longer clear margin
                    for other_name, other in self._routes.items():
                        if other_name != self._active and other.samples > 0:
                            if other.ewma_ms > st.ewma_ms * (1.0 - self.switch_margin_pct / 100.0):
                                other.consecutive_wins = 0
            else:
                st.consecutive_failures += 1
                st.consecutive_wins = 0
                st.last_error = str(error or "probe_failed")[:120]
                if st.consecutive_failures >= self.hard_fail_threshold:
                    st.circuit_state = "OPEN"
                    st.open_count += 1
                    backoff = min(300.0, self.open_backoff_base_s * (2 ** min(4, st.open_count - 1)))
                    st.open_until_mono = now + backoff
                    self._stats["circuit_trips"] += 1

                    if route_name == self._active:
                        # Hard failover immediately bypasses cooldown!
                        best_alt: RouteState | None = None
                        for cand_name in self._order:
                            if cand_name == self._active:
                                continue
                            cand = self._routes[cand_name]
                            if cand.circuit_state == "OPEN" and now < cand.open_until_mono:
                                continue
                            if best_alt is None or (cand.ewma_ms or 9999.0) < (best_alt.ewma_ms or 9999.0):
                                best_alt = cand
                        if best_alt is not None:
                            self._active = best_alt.name
                            self._last_switch_mono = now
                            self._stats["switches"] += 1
                            self._stats["hard_failovers"] += 1
                            switched_to = best_alt.name
                            reason = "hard_failover"

            return {
                "ok": True,
                "observed_route": route_name,
                "active_route": self._active,
                "switched_to": switched_to,
                "reason": reason,
                "circuit_state": st.circuit_state,
                "ewma_ms": round(st.ewma_ms, 2),
                "consecutive_wins": st.consecutive_wins,
                "consecutive_failures": st.consecutive_failures,
            }

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return {
                "active_route": self._active,
                "active_url": self._routes[self._active].url,
                "policy": {
                    "min_consecutive_wins": self.min_consecutive_wins,
                    "switch_margin_pct": self.switch_margin_pct,
                    "cooldown_s": self.cooldown_s,
                    "hard_fail_threshold": self.hard_fail_threshold,
                },
                "stats": dict(self._stats),
                "routes": {
                    k: {
                        "url": v.url,
                        "ewma_ms": round(v.ewma_ms, 2),
                        "samples": v.samples,
                        "circuit_state": v.circuit_state,
                        "consecutive_wins": v.consecutive_wins,
                        "consecutive_failures": v.consecutive_failures,
                        "last_error": v.last_error,
                    }
                    for k, v in self._routes.items()
                },
            }


# ---------------------------------------------------------------------------
# 2. Hedged Multi-Path Request Racer (Idempotent-Only Tail-Latency Killer)
# ---------------------------------------------------------------------------

class HedgedRequestRacer:
    """Executes idempotent calls on the active route and fires a hedged backup if stalled."""

    def __init__(
        self,
        damper: HysteresisRouteDamper,
        *,
        hedge_delay_ms: float = 80.0,
        timeout_s: float = 4.0,
    ) -> None:
        self.damper = damper
        self.hedge_delay_ms = max(1.0, float(hedge_delay_ms))
        self.timeout_s = max(0.1, float(timeout_s))

    def execute(
        self,
        *,
        method: str = "GET",
        idempotent: bool = False,
        caller: Callable[[str, str], tuple[bool, Any]],
    ) -> dict[str, Any]:
        """Run `caller(route_name, route_url) -> (ok, value)` with hedged backup when safe."""
        t0 = time.perf_counter()
        meth = str(method or "GET").strip().upper()
        allow_hedge = (meth in _IDEMPOTENT_METHODS) or bool(idempotent)

        primary_name, primary_url = self.damper.active_route()
        backups = self.damper.backup_routes()
        backup_pair = backups[0] if (allow_hedge and backups) else None

        done_ev = threading.Event()
        lock = threading.Lock()
        winner: dict[str, Any] = {}
        failures: list[dict[str, Any]] = []
        finished_count = {"n": 0}
        expected_workers = {"n": 1}

        def _run_arm(rname: str, rurl: str, is_hedge: bool) -> None:
            at0 = time.perf_counter()
            ok = False
            val: Any = None
            err = ""
            try:
                ok, val = caller(rname, rurl)
                if not ok:
                    err = str(val)[:120]
            except Exception as exc:
                ok = False
                err = f"{type(exc).__name__}:{exc}"
            rtt_ms = (time.perf_counter() - at0) * 1000.0
            self.damper.observe(rname, ok=ok, rtt_ms=rtt_ms, error=err)

            with lock:
                finished_count["n"] += 1
                if ok and not winner:
                    winner.update(
                        {
                            "ok": True,
                            "winner_route": rname,
                            "winner_url": rurl,
                            "won_by_hedge": is_hedge,
                            "arm_rtt_ms": round(rtt_ms, 2),
                            "value": val,
                        }
                    )
                    done_ev.set()
                else:
                    if not ok:
                        failures.append({"route": rname, "error": err, "rtt_ms": round(rtt_ms, 2)})
                    if finished_count["n"] >= expected_workers["n"]:
                        done_ev.set()

        t_primary = threading.Thread(target=_run_arm, args=(primary_name, primary_url, False), daemon=True)
        t_primary.start()

        hedged = False
        if backup_pair is not None:
            if not done_ev.wait(timeout=self.hedge_delay_ms / 1000.0):
                with lock:
                    if not winner:
                        hedged = True
                        expected_workers["n"] = 2
                        done_ev.clear()
                        t_backup = threading.Thread(
                            target=_run_arm, args=(backup_pair[0], backup_pair[1], True), daemon=True
                        )
                        t_backup.start()

        rem = max(0.05, self.timeout_s - (time.perf_counter() - t0))
        done_ev.wait(timeout=rem)

        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        with lock:
            if winner:
                return {
                    **winner,
                    "hedged": hedged,
                    "hedge_allowed": allow_hedge,
                    "primary_route": primary_name,
                    "failures": failures,
                    "elapsed_ms": elapsed_ms,
                }
            return {
                "ok": False,
                "error": "all_routes_failed_or_timed_out",
                "hedged": hedged,
                "hedge_allowed": allow_hedge,
                "primary_route": primary_name,
                "failures": failures,
                "elapsed_ms": elapsed_ms,
            }


# ---------------------------------------------------------------------------
# 3. RSS Guillotine Ephemeral Worker Isolation (Organ 4 — Law 7 < 80 MiB)
# ---------------------------------------------------------------------------

def run_guillotine_worker(
    *,
    target: str,
    kwargs: dict[str, Any] | None = None,
    memory_limit_mb: int = 128,
    timeout_s: float = 20.0,
    repo_root: Path | str | None = None,
    allowed_prefixes: tuple[str, ...] = ("chimera_tp.",),
) -> dict[str, Any]:
    """Run a heavy Python callable `module.path:func_name` inside a disposable OS-memory-capped child.

    Zero heap bleed into the resident daemon: when the worker exits, 100% of its RAM returns to the OS.
    """
    t0 = time.perf_counter()
    raw_target = str(target or "").strip()
    if ":" not in raw_target:
        return {"ok": False, "error": "target_must_be_module_colon_callable"}
    mod_name, fn_name = raw_target.split(":", 1)
    mod_name = mod_name.strip()
    fn_name = fn_name.strip()
    if not mod_name or not fn_name:
        return {"ok": False, "error": "invalid_target_spec"}
    if not any(mod_name.startswith(pref) for pref in allowed_prefixes):
        return {"ok": False, "error": f"module_not_allowlisted:{mod_name}"}
    if not all(part.isidentifier() for part in mod_name.split(".")) or not fn_name.isidentifier():
        return {"ok": False, "error": "invalid_identifier_in_target"}

    mem_mb = max(32, min(1024, int(memory_limit_mb)))
    mem_bytes = mem_mb * 1024 * 1024
    tout = max(1.0, min(120.0, float(timeout_s)))
    cwd = Path(repo_root or Path.cwd()).resolve()

    harness = (
        "import importlib, json, os, sys, time\n"
        "if sys.platform != 'win32':\n"
        "    try:\n"
        "        import resource\n"
        "        lim = int(os.environ['CHIMERA_GUILLOTINE_BYTES'])\n"
        "        resource.setrlimit(resource.RLIMIT_AS, (lim, lim))\n"
        "    except Exception:\n"
        "        pass\n"
        "def _peak_rss():\n"
        "    if sys.platform == 'win32':\n"
        "        import ctypes\n"
        "        from ctypes import wintypes\n"
        "        class P(ctypes.Structure):\n"
        "            _fields_ = [('cb', wintypes.DWORD), ('pf', wintypes.DWORD), ('pw', ctypes.c_size_t),"
        "                        ('w', ctypes.c_size_t), ('qpp', ctypes.c_size_t), ('qp', ctypes.c_size_t),"
        "                        ('qpn', ctypes.c_size_t), ('qn', ctypes.c_size_t), ('pfu', ctypes.c_size_t), ('ppfu', ctypes.c_size_t)]\n"
        "        p = P(); p.cb = ctypes.sizeof(P)\n"
        "        k32 = ctypes.WinDLL('kernel32', use_last_error=True)\n"
        "        k32.GetCurrentProcess.restype = wintypes.HANDLE\n"
        "        k32.K32GetProcessMemoryInfo.argtypes = [wintypes.HANDLE, ctypes.POINTER(P), wintypes.DWORD]\n"
        "        k32.K32GetProcessMemoryInfo.restype = wintypes.BOOL\n"
        "        if k32.K32GetProcessMemoryInfo(k32.GetCurrentProcess(), ctypes.byref(p), p.cb):\n"
        "            return int(p.pw)\n"
        "        return 0\n"
        "    import resource\n"
        "    r = int(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)\n"
        "    return r if sys.platform == 'darwin' else r * 1024\n"
        "mod = importlib.import_module(sys.argv[1])\n"
        "fn = getattr(mod, sys.argv[2])\n"
        "kw = json.loads(sys.argv[3])\n"
        "res = fn(**kw)\n"
        "print(json.dumps({'ok': True, 'peak_rss_bytes': _peak_rss(), 'result': res}, default=str))\n"
    )
    payload_json = json.dumps(dict(kwargs or {}), default=str)
    env = {**os.environ, "CHIMERA_GUILLOTINE_BYTES": str(mem_bytes)}
    argv = [sys.executable, "-c", harness, mod_name, fn_name, payload_json]

    if sys.platform == "win32":
        import ctypes as _ct
        from . import windows_build_job as _wbj

        peak_job = 0
        timed_out = False
        try:
            with _wbj._Job() as job:
                limits = _wbj._ExtendedLimits()
                # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE (0x2000) | JOB_OBJECT_LIMIT_JOB_MEMORY (0x0200)
                limits.basic.flags = 0x2000 | 0x0200
                limits.job_memory = mem_bytes
                _wbj._checked(job.api.SetInformationJobObject(job.handle, 9, _ct.byref(limits), _ct.sizeof(limits)))

                proc = subprocess.Popen(
                    argv,
                    cwd=cwd,
                    env=env,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000),
                )
                attached = False
                try:
                    try:
                        job.attach(proc.pid)
                        attached = True
                    except OSError as exc:
                        # Process may have already exited fast; continue collecting output
                        _ = exc
                    try:
                        stdout, stderr = proc.communicate(timeout=tout)
                        rc = int(proc.returncode or 0)
                    except subprocess.TimeoutExpired:
                        timed_out = True
                        if attached:
                            job.stop_and_drain()
                        else:
                            proc.kill()
                        stdout, stderr = proc.communicate(timeout=5)
                        rc = -1
                    q_lim = _wbj._ExtendedLimits()
                    if job.api.QueryInformationJobObject(job.handle, 9, _ct.byref(q_lim), _ct.sizeof(q_lim), None):
                        peak_job = int(max(q_lim.peak_job_memory, q_lim.peak_process_memory))
                finally:
                    if attached and proc.poll() is None:
                        job.stop_and_drain()
        except Exception as exc:
            return {
                "ok": False,
                "error": f"windows_job_failed:{type(exc).__name__}:{exc}",
                "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            }
    else:
        peak_job = 0
        timed_out = False
        try:
            proc = subprocess.run(argv, cwd=cwd, env=env, capture_output=True, text=True, timeout=tout, check=False)
            rc, stdout, stderr = proc.returncode, proc.stdout, proc.stderr
        except subprocess.TimeoutExpired as exc:
            rc, stdout, stderr, timed_out = -1, str(exc.stdout or ""), str(exc.stderr or ""), True

    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    oom_killed = (rc != 0) and (
        "MemoryError" in stderr or rc in (-9, 137, 3221225725) or (peak_job > 0 and peak_job >= mem_bytes * 0.92)
    )
    if rc == 0 and stdout.strip():
        try:
            parsed = json.loads(stdout.strip().splitlines()[-1])
            peak_b = max(peak_job, int(parsed.get("peak_rss_bytes") or 0))
            return {
                "ok": True,
                "target": raw_target,
                "isolated_worker": True,
                "memory_limit_mb": mem_mb,
                "worker_peak_rss_mb": round(peak_b / (1024.0 * 1024.0), 2),
                "oom_killed": False,
                "timed_out": False,
                "result": parsed.get("result"),
                "elapsed_ms": elapsed_ms,
            }
        except json.JSONDecodeError as exc:
            return {
                "ok": False,
                "target": raw_target,
                "error": f"invalid_worker_json:{exc}",
                "stdout_tail": stdout[-200:],
                "elapsed_ms": elapsed_ms,
            }

    return {
        "ok": False,
        "target": raw_target,
        "isolated_worker": True,
        "returncode": rc,
        "memory_limit_mb": mem_mb,
        "worker_peak_rss_mb": round(peak_job / (1024.0 * 1024.0), 2),
        "oom_killed": oom_killed,
        "timed_out": timed_out,
        "error": "oom_guillotine_triggered" if oom_killed else ("worker_timeout" if timed_out else "worker_failed"),
        "stderr_tail": stderr[-300:],
        "elapsed_ms": elapsed_ms,
    }


# ---------------------------------------------------------------------------
# 4. Island-Safe Content-Addressed Outbox (Law 4 — Zero Loss on Peer Outage)
# ---------------------------------------------------------------------------

class IslandSafeOutbox:
    """Content-addressed SQLite WAL outbox queuing peer operations during transient outages."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=5.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        return conn

    def _init_schema(self) -> None:
        with closing(self._connect()) as db, db:
            db.execute(
                """
                CREATE TABLE IF NOT EXISTS island_outbox (
                    item_key TEXT PRIMARY KEY,
                    target_peer TEXT NOT NULL,
                    method TEXT NOT NULL,
                    path TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    state TEXT NOT NULL DEFAULT 'PENDING',
                    attempts INTEGER NOT NULL DEFAULT 0,
                    max_attempts INTEGER NOT NULL DEFAULT 5,
                    last_error TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """
            )
            db.execute(
                "CREATE INDEX IF NOT EXISTS idx_outbox_state ON island_outbox(state, target_peer, created_at)"
            )

    def enqueue(
        self,
        *,
        target_peer: str,
        path: str,
        payload: dict[str, Any] | None = None,
        method: str = "POST",
        max_attempts: int = 5,
    ) -> dict[str, Any]:
        peer = str(target_peer or "").strip()
        p = str(path or "").strip()
        meth = str(method or "POST").strip().upper()
        if not peer or not p.startswith("/"):
            return {"ok": False, "error": "target_peer_and_leading_slash_path_required"}
        p_dict = dict(payload or {})
        item_key = _sha256_obj({"peer": peer.lower(), "method": meth, "path": p, "payload": p_dict})
        now = _utc_now_iso()
        deduplicated = False
        with closing(self._connect()) as db, db:
            existing = db.execute("SELECT state, attempts FROM island_outbox WHERE item_key = ?", (item_key,)).fetchone()
            if existing is not None and existing["state"] in ("PENDING", "DELIVERED"):
                deduplicated = True
                state = str(existing["state"])
            else:
                state = "PENDING"
                db.execute(
                    """
                    INSERT OR REPLACE INTO island_outbox (
                        item_key, target_peer, method, path, payload_json,
                        state, attempts, max_attempts, last_error, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, 'PENDING', 0, ?, '', ?, ?)
                    """,
                    (item_key, peer, meth, p, _canonical_json(p_dict), max(1, int(max_attempts)), now, now),
                )
        return {
            "ok": True,
            "item_key": item_key,
            "target_peer": peer,
            "state": state,
            "deduplicated": deduplicated,
        }

    def drain(
        self,
        *,
        target_peer: str | None = None,
        deliver_fn: Callable[[dict[str, Any]], tuple[bool, str]],
        limit: int = 20,
    ) -> dict[str, Any]:
        lim = max(1, min(200, int(limit)))
        delivered = 0
        retried = 0
        dead_lettered = 0
        with closing(self._connect()) as db:
            if target_peer:
                rows = db.execute(
                    "SELECT * FROM island_outbox WHERE state = 'PENDING' AND lower(target_peer) = lower(?) ORDER BY created_at ASC LIMIT ?",
                    (target_peer, lim),
                ).fetchall()
            else:
                rows = db.execute(
                    "SELECT * FROM island_outbox WHERE state = 'PENDING' ORDER BY created_at ASC LIMIT ?",
                    (lim,),
                ).fetchall()

        for row in rows:
            item = {
                "item_key": row["item_key"],
                "target_peer": row["target_peer"],
                "method": row["method"],
                "path": row["path"],
                "payload": json.loads(row["payload_json"]),
                "attempts": int(row["attempts"]),
            }
            ok = False
            err = ""
            try:
                ok, err = deliver_fn(item)
            except Exception as exc:
                ok, err = False, f"{type(exc).__name__}:{exc}"

            now = _utc_now_iso()
            attempts_next = int(row["attempts"]) + 1
            if ok:
                new_state = "DELIVERED"
                delivered += 1
            elif attempts_next >= int(row["max_attempts"]):
                new_state = "DEAD_LETTER"
                dead_lettered += 1
            else:
                new_state = "PENDING"
                retried += 1

            with closing(self._connect()) as db, db:
                db.execute(
                    "UPDATE island_outbox SET state = ?, attempts = ?, last_error = ?, updated_at = ? WHERE item_key = ?",
                    (new_state, attempts_next, str(err or "")[:160], now, row["item_key"]),
                )

        return {
            "ok": True,
            "processed": len(rows),
            "delivered": delivered,
            "retried": retried,
            "dead_lettered": dead_lettered,
        }

    def status(self) -> dict[str, Any]:
        with closing(self._connect()) as db:
            rows = db.execute("SELECT state, COUNT(*) AS n FROM island_outbox GROUP BY state").fetchall()
            counts = {str(r["state"]): int(r["n"]) for r in rows}
            recent = db.execute(
                "SELECT item_key, target_peer, method, path, state, attempts, last_error, updated_at FROM island_outbox ORDER BY updated_at DESC LIMIT 10"
            ).fetchall()
        return {
            "ok": True,
            "db_path": str(self.db_path),
            "counts": {
                "PENDING": counts.get("PENDING", 0),
                "DELIVERED": counts.get("DELIVERED", 0),
                "DEAD_LETTER": counts.get("DEAD_LETTER", 0),
            },
            "recent": [dict(r) for r in recent],
        }


# ---------------------------------------------------------------------------
# 5. Process Hygiene Auditor + svhome Hardware Watchdog Drop-In + Hardened Shell
# ---------------------------------------------------------------------------

def audit_process_hygiene(
    repo_root: Path | str | None = None,
    *,
    chimera_home: Path | str | None = None,
    rss_offender_mb: float = 80.0,
) -> dict[str, Any]:
    """Read-only scan for duplicate Python daemons, RSS offenders (>80 MiB), and release drift."""
    t0 = time.perf_counter()
    ch = _resolve_chimera_home(chimera_home)
    root = Path(repo_root or Path.cwd()).resolve()
    procs: list[dict[str, Any]] = []

    if sys.platform == "win32":
        ps_cmd = (
            "Get-CimInstance Win32_Process -Filter \"Name LIKE 'python%' OR Name LIKE 'chimera%'\" "
            "| Select-Object ProcessId, Name, WorkingSetSize, CommandLine | ConvertTo-Json -Compress"
        )
        try:
            res = subprocess.run(
                ["powershell", "-NoProfile", "-Command", ps_cmd],
                capture_output=True,
                text=True,
                timeout=8,
                check=False,
            )
            if res.returncode == 0 and res.stdout.strip():
                raw = json.loads(res.stdout.strip())
                items = raw if isinstance(raw, list) else [raw]
                for it in items:
                    ws = int(it.get("WorkingSetSize") or 0)
                    procs.append(
                        {
                            "pid": int(it.get("ProcessId") or 0),
                            "name": str(it.get("Name") or ""),
                            "rss_mb": round(ws / (1024.0 * 1024.0), 2),
                            "cmdline": str(it.get("CommandLine") or "")[:180],
                        }
                    )
        except Exception as exc:
            return {"ok": False, "error": f"process_scan_failed:{type(exc).__name__}:{exc}"}
    else:
        proc_dir = Path("/proc")
        if proc_dir.is_dir():
            for entry in proc_dir.iterdir():
                if not entry.name.isdigit():
                    continue
                try:
                    comm = (entry / "comm").read_text(encoding="utf-8", errors="ignore").strip()
                    if not (comm.startswith("python") or "chimera" in comm):
                        continue
                    cmdline = (entry / "cmdline").read_bytes().replace(b"\x00", b" ").decode("utf-8", errors="ignore").strip()
                    statm = (entry / "statm").read_text(encoding="ascii").split()
                    rss_b = int(statm[1]) * os.sysconf("SC_PAGE_SIZE") if len(statm) > 1 else 0
                    procs.append(
                        {
                            "pid": int(entry.name),
                            "name": comm,
                            "rss_mb": round(rss_b / (1024.0 * 1024.0), 2),
                            "cmdline": cmdline[:180],
                        }
                    )
                except OSError as exc:
                    _ = exc

    daemons = [p for p in procs if "daemon" in p["cmdline"].lower() and "chimera" in p["cmdline"].lower()]
    offenders = [p for p in procs if p["rss_mb"] >= float(rss_offender_mb)]
    total_rss_mb = round(sum(p["rss_mb"] for p in procs), 2)

    runtime_drift: dict[str, Any] = {"drifted": False}
    rt_path = ch / "runtime.json"
    if rt_path.is_file():
        try:
            rt = json.loads(rt_path.read_text(encoding="utf-8", errors="replace"))
            rt_src = str(rt.get("runtime_source_dir") or "").strip()
            if rt_src:
                drifted = Path(rt_src).resolve().as_posix().lower() != root.resolve().as_posix().lower()
                runtime_drift = {
                    "drifted": drifted,
                    "runtime_source_dir": rt_src,
                    "workspace_dir": str(root),
                    "daemon_pid": rt.get("pid"),
                }
        except Exception as exc:
            runtime_drift = {"drifted": False, "error": f"{type(exc).__name__}:{exc}"}

    recommendations: list[str] = []
    if len(daemons) > 1:
        recommendations.append(f"duplicate_chimera_daemons_detected:{len(daemons)} — enforce single PID lock.")
    if offenders:
        recommendations.append(f"{len(offenders)} process(es) >= {rss_offender_mb} MiB — isolate heavy jobs via RssGuillotineRunner.")
    if runtime_drift.get("drifted"):
        recommendations.append("daemon running from release snapshot != dev workspace; build signed spore before swapping.")

    return {
        "ok": True,
        "schema": STABILITY_SCHEMA_VERSION,
        "process_count": len(procs),
        "total_python_chimera_rss_mb": total_rss_mb,
        "chimera_daemon_count": len(daemons),
        "duplicate_daemons": len(daemons) > 1,
        "rss_offender_threshold_mb": float(rss_offender_mb),
        "rss_offenders": sorted(offenders, key=lambda p: -p["rss_mb"])[:15],
        "runtime_drift": runtime_drift,
        "recommendations": recommendations,
        "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
    }


def render_svhome_watchdog_dropin(
    *,
    service_name: str = "chimera-hyper-daemon.service",
    watchdog_sec: int = 15,
    memory_max_mb: int = 180,
    memory_high_mb: int = 120,
    cpu_quota_pct: int = 80,
    hw_watchdog_sec: int = 60,
) -> dict[str, Any]:
    """Generate a drop-in systemd resilience & Linux hardware-watchdog configuration for svhome."""
    service_dropin = "\n".join(
        [
            f"# Drop-in for /etc/systemd/system/{service_name}.d/10-chimera-stability.conf",
            "[Service]",
            "Restart=always",
            "RestartSec=2s",
            f"WatchdogSec={max(5, int(watchdog_sec))}s",
            f"MemoryHigh={max(64, int(memory_high_mb))}M",
            f"MemoryMax={max(96, int(memory_max_mb))}M",
            "MemorySwapMax=0",
            f"CPUQuota={max(25, min(200, int(cpu_quota_pct)))}%",
            "OOMPolicy=kill",
            "StartLimitIntervalSec=120",
            "StartLimitBurst=8",
            "",
        ]
    )
    hw_dropin = "\n".join(
        [
            "# Drop-in for /etc/systemd/system.conf.d/10-chimera-hw-watchdog.conf",
            "[Manager]",
            f"RuntimeWatchdogSec={max(30, int(hw_watchdog_sec))}s",
            "RebootWatchdogSec=2min",
            "ShutdownWatchdogSec=2min",
            "",
        ]
    )
    return {
        "ok": True,
        "service_name": service_name,
        "service_dropin_path": f"/etc/systemd/system/{service_name}.d/10-chimera-stability.conf",
        "service_dropin": service_dropin,
        "hw_watchdog_dropin_path": "/etc/systemd/system.conf.d/10-chimera-hw-watchdog.conf",
        "hw_watchdog_dropin": hw_dropin,
        "apply_hint": "sudo systemctl daemon-reload ; sudo systemctl restart " + service_name,
    }


class HardenedExoskeletonShell:
    """Wraps ExoskeletonProxy with extended Hold-Buffer and automatic backend recovery hook."""

    def __init__(
        self,
        listen_host: str,
        listen_port: int,
        backend_addr: tuple[str, int],
        *,
        hold_buffer_s: float = 4.0,
        on_backend_down: Callable[[tuple[str, int]], tuple[str, int] | None] | None = None,
    ) -> None:
        from .infra_shield import ExoskeletonProxy

        self.hold_buffer_s = max(0.5, min(15.0, float(hold_buffer_s)))
        self._on_backend_down = on_backend_down
        self._recover_lock = threading.Lock()
        self._recoveries = 0

        shell = self

        class _BufferedProxy(ExoskeletonProxy):
            def _connect_backend_with_buffer(self, buffer_s: float = 1.5):
                import socket as _sock

                deadline = time.monotonic() + shell.hold_buffer_s
                recovery_attempted = False
                while not self._stop.is_set():
                    addr = self._current_backend()
                    try:
                        return _sock.create_connection(addr, timeout=1.0)
                    except OSError:
                        if not recovery_attempted and shell._on_backend_down is not None:
                            recovery_attempted = True
                            with shell._recover_lock:
                                new_addr = shell._on_backend_down(addr)
                                if new_addr is not None:
                                    self.switch_backend(new_addr)
                                    shell._recoveries += 1
                                    continue
                        if time.monotonic() >= deadline:
                            return None
                        self.stats["swap_retries"] += 1
                        time.sleep(0.03)
                return None

        self._proxy = _BufferedProxy(listen_host, listen_port, backend_addr)

    @property
    def bound_port(self) -> int:
        return self._proxy.bound_port

    def start(self) -> "HardenedExoskeletonShell":
        self._proxy.start()
        return self

    def switch_backend(self, new_addr: tuple[str, int]) -> None:
        self._proxy.switch_backend(new_addr)

    def stats(self) -> dict[str, Any]:
        return {
            **dict(self._proxy.stats),
            "hold_buffer_s": self.hold_buffer_s,
            "recoveries": self._recoveries,
            "backend": self._proxy._current_backend(),
            "bound_port": self._proxy.bound_port,
        }

    def close(self) -> None:
        self._proxy.close()


# ---------------------------------------------------------------------------
# Unified Facade (Organ 2 + Organ 4)
# ---------------------------------------------------------------------------

class ChimeraStabilityCore:
    """Single lazy-loaded facade for all Package B Zero-Flap Stability primitives."""

    def __init__(
        self,
        repo_root: Path | str | None = None,
        *,
        chimera_home: Path | str | None = None,
    ) -> None:
        self.repo_root = Path(repo_root or Path.cwd()).resolve()
        self.chimera_home = _resolve_chimera_home(chimera_home)
        self.outbox_db = self.chimera_home / "stability" / "island_outbox.sqlite"

    def status(self) -> dict[str, Any]:
        outbox_info = (
            IslandSafeOutbox(self.outbox_db).status()
            if self.outbox_db.is_file()
            else {"ok": True, "db_path": str(self.outbox_db), "counts": {"PENDING": 0, "DELIVERED": 0, "DEAD_LETTER": 0}}
        )
        return {
            "ok": True,
            "schema": STABILITY_SCHEMA_VERSION,
            "organs": ["Organ 2: Hemisphere Router", "Organ 4: Entropy Annihilator"],
            "actions": list(STABILITY_ACTIONS),
            "repo_root": str(self.repo_root),
            "outbox": outbox_info["counts"],
        }

    def dispatch(self, action: str, **params: Any) -> dict[str, Any]:
        act = str(action or "status").strip().lower()
        if act == "status":
            return self.status()

        if act == "damper_simulate":
            routes = params.get("routes") or [
                ("phantom_5ms", "http://127.0.0.1:9789"),
                ("tailscale", "http://100.116.112.22:9780"),
            ]
            events = params.get("events") or [
                {"route": "phantom_5ms", "ok": True, "rtt_ms": 6.0},
                {"route": "tailscale", "ok": True, "rtt_ms": 22.0},
                {"route": "phantom_5ms", "ok": True, "rtt_ms": 40.0},
                {"route": "tailscale", "ok": True, "rtt_ms": 18.0},
                {"route": "phantom_5ms", "ok": True, "rtt_ms": 7.0},
            ]
            sim_t = [0.0]
            damper = HysteresisRouteDamper(
                routes,
                min_consecutive_wins=int(params.get("min_consecutive_wins", 5)),
                switch_margin_pct=float(params.get("switch_margin_pct", 30.0)),
                cooldown_s=float(params.get("cooldown_s", 60.0)),
                hard_fail_threshold=int(params.get("hard_fail_threshold", 2)),
                clock=lambda: sim_t[0],
            )
            trace: list[dict[str, Any]] = []
            for ev in events:
                sim_t[0] += float(ev.get("dt_s", 1.0))
                trace.append(
                    damper.observe(
                        str(ev["route"]),
                        ok=bool(ev.get("ok", True)),
                        rtt_ms=float(ev.get("rtt_ms", 10.0)),
                        error=str(ev.get("error", "")),
                    )
                )
            return {"ok": True, "trace": trace, "snapshot": damper.snapshot()}

        if act == "hedge_probe":
            routes = params.get("routes") or [
                ("primary", "http://127.0.0.1:9789"),
                ("backup", "http://100.116.112.22:9780"),
            ]
            delay_ms = float(params.get("hedge_delay_ms", 80.0))
            primary_ms = float(params.get("primary_sim_ms", 140.0))
            backup_ms = float(params.get("backup_sim_ms", 15.0))
            damper = HysteresisRouteDamper(routes)
            racer = HedgedRequestRacer(damper, hedge_delay_ms=delay_ms, timeout_s=3.0)

            def _sim_caller(rname: str, _url: str) -> tuple[bool, Any]:
                wait_ms = primary_ms if rname == routes[0][0] else backup_ms
                time.sleep(max(0.0, wait_ms) / 1000.0)
                return True, {"route": rname, "simulated_ms": wait_ms}

            res = racer.execute(method=str(params.get("method", "GET")), idempotent=bool(params.get("idempotent", False)), caller=_sim_caller)
            return {"ok": bool(res.get("ok")), **res, "damper": damper.snapshot()}

        if act == "guillotine_run":
            return run_guillotine_worker(
                target=str(params.get("target") or "chimera_tp.platform.scientist_engine:run_godel_hybrid"),
                kwargs=params.get("kwargs") if isinstance(params.get("kwargs"), dict) else {"rounds": 2, "trials": 32},
                memory_limit_mb=int(params.get("memory_limit_mb", 128)),
                timeout_s=float(params.get("timeout_s", 20.0)),
                repo_root=self.repo_root,
            )

        if act == "outbox_enqueue":
            return IslandSafeOutbox(self.outbox_db).enqueue(
                target_peer=str(params.get("target_peer") or ""),
                path=str(params.get("path") or ""),
                payload=params.get("payload") if isinstance(params.get("payload"), dict) else {},
                method=str(params.get("method") or "POST"),
                max_attempts=int(params.get("max_attempts", 5)),
            )

        if act == "outbox_status":
            if not self.outbox_db.is_file():
                return {"ok": True, "db_path": str(self.outbox_db), "counts": {"PENDING": 0, "DELIVERED": 0, "DEAD_LETTER": 0}, "recent": []}
            return IslandSafeOutbox(self.outbox_db).status()

        if act == "outbox_drain":
            if not self.outbox_db.is_file():
                return {"ok": True, "processed": 0, "delivered": 0, "retried": 0, "dead_lettered": 0}
            dry_ok = bool(params.get("dry_run_ack", False))
            if dry_ok:
                return IslandSafeOutbox(self.outbox_db).drain(
                    target_peer=params.get("target_peer"),
                    deliver_fn=lambda _it: (True, "dry_run_ack"),
                    limit=int(params.get("limit", 20)),
                )
            from .mycelium_mesh import get_mycelium_mesh

            mesh = get_mycelium_mesh(chimera_dir=self.chimera_home)

            def _relay_deliver(item: dict[str, Any]) -> tuple[bool, str]:
                r = mesh.relay_to_peer(
                    target_peer=item["target_peer"],
                    method=item["method"],
                    path=item["path"],
                    payload=item["payload"],
                    timeout_s=3.5,
                )
                return bool(r.get("ok")), str(r.get("error") or "")

            return IslandSafeOutbox(self.outbox_db).drain(
                target_peer=params.get("target_peer"),
                deliver_fn=_relay_deliver,
                limit=int(params.get("limit", 20)),
            )

        if act == "process_audit":
            return audit_process_hygiene(
                self.repo_root,
                chimera_home=self.chimera_home,
                rss_offender_mb=float(params.get("rss_offender_mb", 80.0)),
            )

        if act == "watchdog_unit":
            return render_svhome_watchdog_dropin(
                service_name=str(params.get("service_name") or "chimera-hyper-daemon.service"),
                watchdog_sec=int(params.get("watchdog_sec", 15)),
                memory_max_mb=int(params.get("memory_max_mb", 180)),
                memory_high_mb=int(params.get("memory_high_mb", 120)),
                cpu_quota_pct=int(params.get("cpu_quota_pct", 80)),
                hw_watchdog_sec=int(params.get("hw_watchdog_sec", 60)),
            )

        return {"ok": False, "error": f"unknown_stability_action:{act}", "allowed": list(STABILITY_ACTIONS)}
