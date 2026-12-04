"""Comprehensive verification suite for Law-2 Zero-Choke Kernel Governor, Adaptive IronCage Sweeper & CDP Cryo-Stasis."""

from __future__ import annotations

import base64
from contextlib import contextmanager
import hashlib
import json
import os
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from typing import Any

from chimera_tp.omega_spine.iron_cage import IronCage
from chimera_tp.platform.cdp_cryo import (
    CdpCryoGovernor,
    CdpWebSocketClient,
    build_one_brain_chromium_args,
    evaluate_tab_safety,
)
from chimera_tp.platform.kernel_exorcist import (
    KernelExorcistEngine,
    _BELOW_NORMAL_PRIORITY_CLASS,
    _IDLE_PRIORITY_CLASS,
    _IO_PRIORITY_NORMAL,
    _IO_PRIORITY_VERY_LOW,
    _MEMORY_PRIORITY_NORMAL,
    _MEMORY_PRIORITY_VERY_LOW,
    _NORMAL_PRIORITY_CLASS,
)

_WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"


class _RecordingWinApi:
    """Deterministic stub for `_WinKernelAPI` verifying exact Law-2/Law-6 OS calls."""

    def __init__(self, *, ram_pct: float = 52.0, cpu_pct: float = 25.0, queue_len: float = 1.0) -> None:
        self.available = True
        self.ram_pct = ram_pct
        self.cpu_pct = cpu_pct
        self.queue_len = queue_len
        self.calls: list[tuple[str, tuple[Any, ...]]] = []
        self.fg = {"pid": 1000, "exe": "acad.exe", "title": "AutoCAD 2027"}

    def self_handle_count(self) -> int:
        return 120

    def is_homogeneous_pcore_cpu(self) -> bool:
        return True

    def host_cpu_ram(self) -> dict[str, Any]:
        return {
            "cpu_pct": self.cpu_pct,
            "ram_free_gb": round(32.0 * (1.0 - self.ram_pct / 100.0), 2),
            "ram_total_gb": 32.0,
            "ram_pct": self.ram_pct,
            "cpu_count": 12,
        }

    def foreground_info(self) -> dict[str, Any]:
        return dict(self.fg)

    def user_idle_seconds(self) -> float:
        return 1.2

    def processor_queue_length(self) -> float:
        return self.queue_len

    def snapshot_processes(self) -> list[dict[str, Any]]:
        return []

    def process_io_cpu(self, pid: int) -> tuple[int, int] | None:
        return None

    @contextmanager
    def protect_foreground_mmcss(self, task: str = "Window Manager"):
        self.calls.append(("mmcss_register", (task,)))
        yield {"registered": True, "task": task, "reverted": True}
        self.calls.append(("mmcss_revert", (task,)))

    def set_priority(self, pid: int, prio: int) -> bool:
        self.calls.append(("set_priority", (pid, prio)))
        return True

    def set_affinity(self, pid: int, mask: int) -> bool:
        self.calls.append(("set_affinity", (pid, mask)))
        return True

    def set_eco_qos(self, pid: int, enable: bool) -> bool:
        self.calls.append(("set_eco_qos", (pid, enable)))
        return True

    def set_memory_priority(self, pid: int, level: int) -> bool:
        self.calls.append(("set_memory_priority", (pid, level)))
        return True

    def set_io_priority(self, pid: int, level: int) -> bool:
        self.calls.append(("set_io_priority", (pid, level)))
        return True

    def empty_working_set(self, pid: int) -> tuple[bool, float]:
        self.calls.append(("empty_working_set", (pid,)))
        return True, 42.5

    def create_cpu_job(self, cap_pct: int) -> int:
        self.calls.append(("create_cpu_job", (cap_pct,)))
        return 999

    def set_job_cpu_cap(self, job: int, cap_pct: int) -> bool:
        self.calls.append(("set_job_cpu_cap", (job, cap_pct)))
        return True

    def assign_to_job(self, job: int, pid: int) -> bool:
        self.calls.append(("assign_to_job", (job, pid)))
        return True

    def close_handle(self, handle: int) -> None:
        self.calls.append(("close_handle", (handle,)))


class _MockCdpServer:
    """Pure-stdlib local TCP server speaking HTTP (`/json/version`, `/json/list`) + RFC 6455 WebSocket CDP."""

    def __init__(self, targets_builder) -> None:
        self._targets_builder = targets_builder
        self._sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._sock.bind(("127.0.0.1", 0))
        self.port = int(self._sock.getsockname()[1])
        self._sock.listen(16)
        self._sock.settimeout(0.2)
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self.commands: list[tuple[str, str, dict[str, Any]]] = []
        self.dom_probe_overrides: dict[str, dict[str, Any]] = {}
        self._thread = threading.Thread(target=self._serve, daemon=True)
        self._thread.start()

    def close(self) -> None:
        self._stop.set()
        try:
            self._sock.close()
        except OSError:
            pass
        self._thread.join(timeout=2.0)

    def _serve(self) -> None:
        while not self._stop.is_set():
            try:
                conn, _ = self._sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            threading.Thread(target=self._handle_conn, args=(conn,), daemon=True).start()

    @staticmethod
    def _send_ws_frame(conn: socket.socket, opcode: int, payload: bytes) -> None:
        hdr = bytearray([0x80 | (opcode & 0x0F)])
        plen = len(payload)
        if plen < 126:
            hdr.append(plen)
        elif plen <= 0xFFFF:
            hdr.append(126)
            hdr.extend(struct.pack("!H", plen))
        else:
            hdr.append(127)
            hdr.extend(struct.pack("!Q", plen))
        conn.sendall(bytes(hdr) + payload)

    @staticmethod
    def _recv_exact(conn: socket.socket, buf: bytearray, n: int) -> bytes:
        while len(buf) < n:
            chunk = conn.recv(4096)
            if not chunk:
                raise EOFError("client_closed")
            buf.extend(chunk)
        out = bytes(buf[:n])
        del buf[:n]
        return out

    def _handle_conn(self, conn: socket.socket) -> None:
        try:
            conn.settimeout(2.0)
            buf = bytearray()
            while b"\r\n\r\n" not in buf:
                chunk = conn.recv(4096)
                if not chunk:
                    return
                buf.extend(chunk)
            end = buf.find(b"\r\n\r\n")
            raw_hdr = bytes(buf[:end]).decode("iso-8859-1", errors="replace")
            del buf[: end + 4]

            lines = raw_hdr.split("\r\n")
            req_line = lines[0].split(" ")
            path = req_line[1] if len(req_line) >= 2 else "/"
            hdrs: dict[str, str] = {}
            for ln in lines[1:]:
                if ":" in ln:
                    k, v = ln.split(":", 1)
                    hdrs[k.strip().lower()] = v.strip()

            if hdrs.get("upgrade", "").lower() == "websocket":
                ws_key = hdrs.get("sec-websocket-key", "")
                accept = base64.b64encode(hashlib.sha1((ws_key + _WS_GUID).encode("ascii")).digest()).decode("ascii")
                resp = (
                    "HTTP/1.1 101 Switching Protocols\r\n"
                    "Upgrade: websocket\r\n"
                    "Connection: Upgrade\r\n"
                    f"Sec-WebSocket-Accept: {accept}\r\n"
                    "\r\n"
                ).encode("ascii")
                conn.sendall(resp)
                target_id = path.rsplit("/", 1)[-1]
                self._serve_ws(conn, buf, target_id)
                return

            if path == "/json/version":
                body = json.dumps({
                    "Browser": "Chrome/132.0.0.0",
                    "Protocol-Version": "1.3",
                    "webSocketDebuggerUrl": f"ws://127.0.0.1:{self.port}/devtools/browser/mock",
                }).encode("utf-8")
            elif path == "/json/list":
                body = json.dumps(self._targets_builder(self.port)).encode("utf-8")
            else:
                conn.sendall(b"HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\n\r\n")
                return

            conn.sendall(
                (
                    "HTTP/1.1 200 OK\r\n"
                    "Content-Type: application/json\r\n"
                    f"Content-Length: {len(body)}\r\n"
                    "Connection: close\r\n\r\n"
                ).encode("ascii")
                + body
            )
        except Exception:
            pass
        finally:
            try:
                conn.close()
            except OSError:
                pass

    def _serve_ws(self, conn: socket.socket, buf: bytearray, target_id: str) -> None:
        sent_ping = False
        while not self._stop.is_set():
            try:
                b0, b1 = self._recv_exact(conn, buf, 2)
            except Exception:
                break
            opcode = b0 & 0x0F
            masked = bool(b1 & 0x80)
            plen = b1 & 0x7F
            if plen == 126:
                (plen,) = struct.unpack("!H", self._recv_exact(conn, buf, 2))
            elif plen == 127:
                (plen,) = struct.unpack("!Q", self._recv_exact(conn, buf, 8))
            mask = self._recv_exact(conn, buf, 4) if masked else b""
            payload = self._recv_exact(conn, buf, plen)
            if masked:
                payload = bytes(b ^ mask[i & 3] for i, b in enumerate(payload))

            if opcode == 0x8:  # CLOSE
                break
            if opcode == 0xA:  # PONG
                continue
            if opcode != 0x1:
                continue

            msg = json.loads(payload.decode("utf-8"))
            req_id = msg.get("id")
            method = str(msg.get("method") or "")
            params = msg.get("params") or {}
            with self._lock:
                self.commands.append((target_id, method, params))

            # Exercise RFC 6455 server PING + unsolicited CDP event interleaving
            if not sent_ping:
                sent_ping = True
                self._send_ws_frame(conn, 0x9, b"ping-check")
                self._send_ws_frame(
                    conn,
                    0x1,
                    json.dumps({"method": "Page.lifecycleEvent", "params": {"name": "networkIdle"}}).encode("utf-8"),
                )

            if method == "Runtime.evaluate":
                probe_val = self.dom_probe_overrides.get(
                    target_id, {"visible": False, "audible": False, "streaming": False}
                )
                reply = {"id": req_id, "result": {"result": {"type": "object", "value": probe_val}}}
            elif method == "Page.setWebLifecycleState":
                reply = {"id": req_id, "result": {}}
            else:
                reply = {"id": req_id, "error": {"code": -32601, "message": "Method not found"}}
            self._send_ws_frame(conn, 0x1, json.dumps(reply).encode("utf-8"))


class TestLaw2GovernorAndCdpCryo(unittest.TestCase):
    def test_01_law2_defaults_never_pin_affinity_ecoqos_or_trim_ws_below_78pct(self) -> None:
        with tempfile.TemporaryDirectory(prefix="chimera_law2_") as td:
            eng = KernelExorcistEngine(Path(td) / "state")
            api = _RecordingWinApi(ram_pct=52.0, cpu_pct=72.0)
            eng._api = api  # type: ignore[assignment]
            try:
                sample_procs = [
                    {"pid": 1000, "ppid": 4, "exe": "acad.exe", "threads": 20, "handles": 500, "ws_mb": 900.0, "cmd": ""},
                    {"pid": 1001, "ppid": 1000, "exe": "accoreconsole.exe", "threads": 4, "handles": 120, "ws_mb": 120.0, "cmd": ""},
                    {"pid": 2000, "ppid": 4, "exe": "dwm.exe", "threads": 16, "handles": 800, "ws_mb": 140.0, "cmd": ""},
                    {"pid": 3001, "ppid": 4, "exe": "onedrive.exe", "threads": 18, "handles": 900, "ws_mb": 260.0, "cmd": ""},
                    {"pid": 3002, "ppid": 4, "exe": "msbuild.exe", "threads": 12, "handles": 420, "ws_mb": 180.0, "cmd": ""},
                    {"pid": 3003, "ppid": 4, "exe": "msedgewebview2.exe", "threads": 10, "handles": 350, "ws_mb": 210.0, "cmd": ""},
                ]

                # 1) enforce_silicon_apartheid default -> Law-2 cooperative hints ONLY
                res = eng.enforce_silicon_apartheid(procs=sample_procs, cpu_pct=72.0, dry_run=False)
                self.assertTrue(res["ok"])
                self.assertTrue(res["law2_cooperative"])
                self.assertEqual(res["law2_mode"], "cooperative_os_hints")
                self.assertFalse(res["allow_hard_affinity"])
                self.assertFalse(res["allow_eco_qos"])
                self.assertFalse(res["suspend_called"])
                self.assertTrue(res["mmcss_protected"])
                self.assertEqual(res["gulag_caged_count"], 2)
                self.assertEqual(res["job_hard_caged"], 0)

                # Assert ZERO hard affinity, ZERO EcoQoS enable, ZERO job assign, ZERO EmptyWorkingSet!
                self.assertEqual([c for c in api.calls if c[0] == "set_affinity"], [])
                self.assertEqual([c for c in api.calls if c[0] == "set_eco_qos" and c[1][1] is True], [])
                self.assertEqual([c for c in api.calls if c[0] == "assign_to_job"], [])
                self.assertEqual([c for c in api.calls if c[0] == "empty_working_set"], [])

                # Assert cooperative OS hints WERE applied to background targets (3001, 3002)
                self.assertIn(("set_io_priority", (3001, _IO_PRIORITY_VERY_LOW)), api.calls)
                self.assertIn(("set_memory_priority", (3001, _MEMORY_PRIORITY_VERY_LOW)), api.calls)
                self.assertIn(("set_priority", (3001, _IDLE_PRIORITY_CLASS)), api.calls)
                self.assertIn(("set_io_priority", (3002, _IO_PRIORITY_VERY_LOW)), api.calls)
                self.assertIn(("set_priority", (3002, _BELOW_NORMAL_PRIORITY_CLASS)), api.calls)
                self.assertIn(("mmcss_register", ("Window Manager",)), api.calls)
                self.assertIn(("mmcss_revert", ("Window Manager",)), api.calls)

                # 2) engage_onedrive_dam default -> NO affinity, NO EcoQoS, NO EmptyWorkingSet
                api.calls.clear()
                dam_def = eng.engage_onedrive_dam(procs=sample_procs, dry_run=False)
                self.assertTrue(dam_def["ok"])
                self.assertTrue(dam_def["law2_cooperative"])
                self.assertFalse(dam_def["allow_hard_affinity"])
                self.assertFalse(dam_def["allow_eco_qos"])
                self.assertFalse(dam_def["ws_trim_allowed"])
                self.assertEqual(dam_def["throttled"], 1)
                self.assertEqual([c for c in api.calls if c[0] in ("set_affinity", "set_eco_qos", "empty_working_set")], [])
                self.assertIn(("set_io_priority", (3001, _IO_PRIORITY_VERY_LOW)), api.calls)
                self.assertIn(("set_memory_priority", (3001, _MEMORY_PRIORITY_VERY_LOW)), api.calls)

                # 3) Even when trim_ws=True, RAM < 78% MUST block EmptyWorkingSet!
                api.calls.clear()
                dam_low_ram = eng.engage_onedrive_dam(procs=sample_procs, trim_ws=True, ram_pct=60.0, dry_run=False)
                self.assertTrue(dam_low_ram["ws_trim_skipped_low_ram"])
                self.assertFalse(dam_low_ram["ws_trim_allowed"])
                self.assertEqual([c for c in api.calls if c[0] == "empty_working_set"], [])

                # 4) When RAM >= 78% and trim_ws=True, EmptyWorkingSet IS allowed
                api.calls.clear()
                dam_high_ram = eng.engage_onedrive_dam(procs=sample_procs, trim_ws=True, ram_pct=84.0, dry_run=False)
                self.assertTrue(dam_high_ram["ws_trim_allowed"])
                self.assertEqual([c for c in api.calls if c[0] == "empty_working_set"], [("empty_working_set", (3001,))])

                # 5) hydra_cryo_sweep at RAM < 78% skips EmptyWorkingSet & EcoQoS by default
                api.calls.clear()
                cryo = eng.hydra_cryo_sweep(procs=sample_procs, ram_pct=55.0, dry_run=False)
                self.assertTrue(cryo["ok"] and cryo["law2_cooperative"] and not cryo["ws_trim_allowed"])
                self.assertEqual([c for c in api.calls if c[0] in ("set_eco_qos", "empty_working_set")], [])
                self.assertIn(("set_memory_priority", (3003, _MEMORY_PRIORITY_VERY_LOW)), api.calls)

                # 6) Explicit opt-in legacy_apartheid=True preserves backward-compatible behavior
                api.calls.clear()
                leg = eng.enforce_silicon_apartheid(procs=sample_procs, cpu_pct=30.0, legacy_apartheid=True, dry_run=False)
                self.assertTrue(leg["legacy_apartheid"])
                self.assertFalse(leg["law2_cooperative"])
                self.assertGreaterEqual(len([c for c in api.calls if c[0] == "set_affinity"]), 1)
                self.assertGreaterEqual(len([c for c in api.calls if c[0] == "set_eco_qos" and c[1][1] is True]), 1)
            finally:
                eng.close()

    def test_02_friston_law6_predictive_io_reflex_and_processor_queue_auto_rollback(self) -> None:
        with tempfile.TemporaryDirectory(prefix="chimera_law6_") as td:
            eng = KernelExorcistEngine(Path(td) / "state")
            api = _RecordingWinApi(ram_pct=50.0, cpu_pct=30.0, queue_len=2.0)
            eng._api = api  # type: ignore[assignment]
            try:
                # Two-step delta sampling (t=100 -> t=102) creates 1500 IOPS/s spike on background indexer,
                # while IPC/foreground processes (acad.exe, language_server.exe) also have high I/O and MUST be ignored.
                snap_t0 = [
                    {"pid": 1000, "ppid": 4, "exe": "acad.exe", "io_ops": 100, "cpu_pct": 55.0},
                    {"pid": 2010, "ppid": 4, "exe": "language_server.exe", "io_ops": 100, "cpu_pct": 40.0},
                    {"pid": 4050, "ppid": 4, "exe": "backup_worker.exe", "io_ops": 1000, "cpu_pct": 12.0},
                ]
                snap_t1 = [
                    {"pid": 1000, "ppid": 4, "exe": "acad.exe", "io_ops": 5000, "cpu_pct": 60.0},
                    {"pid": 2010, "ppid": 4, "exe": "language_server.exe", "io_ops": 5000, "cpu_pct": 45.0},
                    {"pid": 4050, "ppid": 4, "exe": "backup_worker.exe", "io_ops": 4000, "cpu_pct": 18.0},
                ]

                # Prime baseline at t=100 (shadow default: auto_activated=False)
                r0 = eng.evaluate_predictive_io_reflex(procs=snap_t0, user_interactive=True, now_ts=100.0)
                self.assertTrue(r0["ok"] and r0["law6_shadow_only"] and not r0["auto_activated"])
                self.assertEqual(r0["applied_count"], 0)
                self.assertEqual(api.calls, [])

                # At t=102, dIOPS/dt = (4000-1000)/2 = 1500 IOPS/s >= 500 -> shadow candidate ONLY (0 OS calls)
                r1 = eng.evaluate_predictive_io_reflex(procs=snap_t1, user_interactive=True, now_ts=102.0)
                self.assertTrue(r1["law6_shadow_only"])
                self.assertEqual(r1["candidates_count"], 1)
                self.assertEqual(r1["candidates"][0]["pid"], 4050)
                self.assertGreaterEqual(r1["candidates"][0]["d_iops_per_s"], 1499.0)
                self.assertEqual(r1["applied_count"], 0)
                self.assertEqual(api.calls, [])

                # Now explicitly activate (auto_activated=True) with baseline Processor Queue = 2.0
                snap_t2 = [
                    {"pid": 1000, "ppid": 4, "exe": "acad.exe", "io_ops": 9000, "cpu_pct": 60.0},
                    {"pid": 2010, "ppid": 4, "exe": "language_server.exe", "io_ops": 9000, "cpu_pct": 45.0},
                    {"pid": 4050, "ppid": 4, "exe": "backup_worker.exe", "io_ops": 7000, "cpu_pct": 38.0},
                ]
                r2 = eng.evaluate_predictive_io_reflex(
                    procs=snap_t2,
                    user_interactive=True,
                    auto_activated=True,
                    now_ts=104.0,
                    processor_queue_length=2.0,
                    latency_ms=1.5,
                )
                self.assertTrue(r2["ok"] and r2["auto_activated"] and not r2["law6_shadow_only"])
                self.assertEqual(r2["applied_count"], 1)
                self.assertEqual(r2["applied"][0]["pid"], 4050)
                self.assertFalse(r2["applied"][0]["hard_affinity_used"])
                self.assertFalse(r2["applied"][0]["eco_qos_used"])
                self.assertFalse(r2["applied"][0]["suspend_used"])
                self.assertIn(("set_io_priority", (4050, _IO_PRIORITY_VERY_LOW)), api.calls)
                self.assertIn(("set_memory_priority", (4050, _MEMORY_PRIORITY_VERY_LOW)), api.calls)
                self.assertIn(("set_priority", (4050, _BELOW_NORMAL_PRIORITY_CLASS)), api.calls)
                self.assertEqual([c for c in api.calls if c[0] in ("set_affinity", "set_eco_qos")], [])

                # Healthy check -> keeps active
                v_ok = eng.verify_and_rollback_if_degraded(current_processor_queue=2.5, current_latency_ms=2.0)
                self.assertFalse(v_ok["degraded"])
                self.assertEqual(v_ok["rolled_back_count"], 0)
                self.assertEqual(v_ok["kept_active_count"], 1)

                # Simulate Processor Queue regression (2.0 -> 15.0) -> Law-6 Auto-Rollback + Exemption!
                api.calls.clear()
                v_bad = eng.verify_and_rollback_if_degraded(current_processor_queue=15.0, current_latency_ms=2.0)
                self.assertTrue(v_bad["degraded"])
                self.assertEqual(v_bad["rolled_back_count"], 1)
                self.assertIn(4050, v_bad["exempt_pids"])
                self.assertIn("backup_worker.exe", v_bad["exempt_exes"])
                self.assertIn(("set_io_priority", (4050, _IO_PRIORITY_NORMAL)), api.calls)
                self.assertIn(("set_memory_priority", (4050, _MEMORY_PRIORITY_NORMAL)), api.calls)
                self.assertIn(("set_priority", (4050, _NORMAL_PRIORITY_CLASS)), api.calls)
                self.assertIn(("set_eco_qos", (4050, False)), api.calls)

                # Subsequent spike from exempted process MUST NOT be re-throttled!
                api.calls.clear()
                snap_t3 = [{"pid": 4050, "ppid": 4, "exe": "backup_worker.exe", "iops_per_s": 2500.0, "cpu_pct": 55.0}]
                r3 = eng.evaluate_predictive_io_reflex(
                    procs=snap_t3,
                    user_interactive=True,
                    auto_activated=True,
                    now_ts=106.0,
                )
                self.assertEqual(r3["candidates_count"], 0)
                self.assertEqual(r3["applied_count"], 0)
                self.assertEqual(api.calls, [])
            finally:
                eng.close()

    def test_03_iron_cage_adaptive_backoff_sweeper_and_activity_snap_reset(self) -> None:
        cage = IronCage()
        try:
            # 1) Deterministic state-machine check: default 4.0s -> 24.0s cap under calm sweeps
            st0 = cage.status()
            self.assertTrue(st0["sweeper_adaptive"])
            self.assertEqual(st0["sweeper_min_interval_s"], 4.0)
            self.assertEqual(st0["sweeper_max_interval_s"], 24.0)

            intervals = [
                cage._update_sweeper_backoff(caged_now_count=0, cpu_pct=10.0, ram_pct=45.0)
                for _ in range(8)
            ]
            self.assertEqual(intervals[0], 6.0)
            self.assertEqual(intervals[1], 9.0)
            self.assertEqual(intervals[2], 13.5)
            self.assertEqual(intervals[3], 20.25)
            self.assertEqual(intervals[4], 24.0)
            self.assertEqual(intervals[-1], 24.0)

            st_calm = cage.status()
            self.assertEqual(st_calm["sweeper_current_interval_s"], 24.0)
            self.assertEqual(st_calm["sweeper_calm_streak"], 8)
            self.assertGreaterEqual(st_calm["sweeper_backoff_steps"], 5)
            self.assertEqual(st_calm["sweeper_last_reason"], "calm_max_backoff")
            self.assertEqual(st_calm["sweeper_backoff"]["current_interval_s"], 24.0)

            # Activity immediately snaps back to min_interval_s (4.0s)
            snapped = cage._update_sweeper_backoff(caged_now_count=1, cpu_pct=15.0, ram_pct=48.0)
            self.assertEqual(snapped, 4.0)
            st_act = cage.status()
            self.assertEqual(st_act["sweeper_calm_streak"], 0)
            self.assertEqual(st_act["sweeper_snap_resets"], 1)
            self.assertEqual(st_act["sweeper_last_reason"], "new_worker_caged")

            # CPU burst also snaps back from backed-off state
            cage._update_sweeper_backoff(caged_now_count=0, cpu_pct=10.0, ram_pct=40.0)
            self.assertEqual(cage.status()["sweeper_current_interval_s"], 6.0)
            self.assertEqual(cage._update_sweeper_backoff(caged_now_count=0, cpu_pct=70.0, ram_pct=40.0), 4.0)
            self.assertEqual(cage.status()["sweeper_last_reason"], "cpu_busy")

            # 2) Live background sweeper thread backs off automatically under calm host metrics and snaps on activity
            started = cage.start_sweeper(
                min_interval_s=0.04,
                max_interval_s=0.20,
                backoff_factor=2.0,
                host_metrics_fn=lambda: (8.0, 42.0),
            )
            self.assertTrue(started)
            deadline = time.monotonic() + 1.5
            while time.monotonic() < deadline:
                st_live = cage.status()
                if st_live["sweeper_backoff_steps"] >= 2 and st_live["sweeper_current_interval_s"] >= 0.16:
                    break
                time.sleep(0.03)
            st_live = cage.status()
            self.assertTrue(st_live["sweeper_active"])
            self.assertGreaterEqual(st_live["sweep_count"], 2)
            self.assertGreater(st_live["sweeper_current_interval_s"], 0.04)
            self.assertGreaterEqual(st_live["sweeper_backoff_steps"], 1)

            cage.notify_sweeper_activity("unit_test_burst")
            st_snapped = cage.status()
            self.assertGreaterEqual(st_snapped["sweeper_snap_resets"], 1)

            cage.stop_sweeper()
            self.assertFalse(cage.status()["sweeper_active"])
        finally:
            cage.close()

    def test_04_cdp_cryo_mock_http_ws_freeze_thaw_protections_and_one_brain_args(self) -> None:
        def _build_targets(port: int) -> list[dict[str, Any]]:
            def _ws(tid: str) -> str:
                return f"ws://127.0.0.1:{port}/devtools/page/{tid}"

            return [
                {
                    "id": "tab-idle-bg",
                    "type": "page",
                    "title": "Python Docs",
                    "url": "https://docs.python.org/3/",
                    "webSocketDebuggerUrl": _ws("tab-idle-bg"),
                    "idle_s": 320.0,
                    "active": False,
                    "audible": False,
                },
                {
                    "id": "tab-dom-visible",
                    "type": "page",
                    "title": "Visible Tab Caught By DOM Probe",
                    "url": "https://news.ycombinator.com/",
                    "webSocketDebuggerUrl": _ws("tab-dom-visible"),
                    "idle_s": 360.0,
                },
                {
                    "id": "tab-active-fg",
                    "type": "page",
                    "title": "Foreground Repo",
                    "url": "https://github.com/chimera/repo",
                    "webSocketDebuggerUrl": _ws("tab-active-fg"),
                    "active": True,
                    "idle_s": 500.0,
                },
                {
                    "id": "tab-audible",
                    "type": "page",
                    "title": "Music Stream",
                    "url": "https://www.youtube.com/watch?v=123",
                    "webSocketDebuggerUrl": _ws("tab-audible"),
                    "audible": True,
                    "idle_s": 500.0,
                },
                {
                    "id": "tab-teams",
                    "type": "page",
                    "title": "Microsoft Teams",
                    "url": "https://teams.microsoft.com/v2/",
                    "webSocketDebuggerUrl": _ws("tab-teams"),
                    "idle_s": 500.0,
                },
                {
                    "id": "tab-meet",
                    "type": "page",
                    "title": "Google Meet",
                    "url": "https://meet.google.com/abc-defg-hij",
                    "webSocketDebuggerUrl": _ws("tab-meet"),
                    "idle_s": 500.0,
                },
                {
                    "id": "tab-zalo",
                    "type": "page",
                    "title": "Zalo Web",
                    "url": "https://chat.zalo.me/",
                    "webSocketDebuggerUrl": _ws("tab-zalo"),
                    "idle_s": 500.0,
                },
                {
                    "id": "tab-localhost",
                    "type": "page",
                    "title": "Chimera Local Dashboard",
                    "url": "http://localhost:9780/",
                    "webSocketDebuggerUrl": _ws("tab-localhost"),
                    "idle_s": 500.0,
                },
                {
                    "id": "tab-ai-stream",
                    "type": "page",
                    "title": "ChatGPT",
                    "url": "https://chatgpt.com/c/abc",
                    "webSocketDebuggerUrl": _ws("tab-ai-stream"),
                    "idle_s": 500.0,
                },
                {
                    "id": "tab-sse-flag",
                    "type": "page",
                    "title": "Live Telemetry",
                    "url": "https://example.org/dashboard",
                    "webSocketDebuggerUrl": _ws("tab-sse-flag"),
                    "streaming": True,
                    "idle_s": 500.0,
                },
                {
                    "id": "tab-fresh",
                    "type": "page",
                    "title": "Recently Used",
                    "url": "https://en.wikipedia.org/wiki/Python",
                    "webSocketDebuggerUrl": _ws("tab-fresh"),
                    "idle_s": 20.0,
                },
                {
                    "id": "sw-1",
                    "type": "service_worker",
                    "title": "Worker",
                    "url": "https://docs.python.org/sw.js",
                    "webSocketDebuggerUrl": _ws("sw-1"),
                    "idle_s": 500.0,
                },
            ]

        srv = _MockCdpServer(_build_targets)
        srv.dom_probe_overrides["tab-dom-visible"] = {"visible": True, "audible": False, "streaming": False}
        try:
            gov = CdpCryoGovernor(ports=(srv.port,))

            # 1) Discovery over loopback HTTP
            eps = gov.discover_endpoints()
            self.assertEqual(len(eps), 1)
            self.assertEqual(eps[0]["port"], srv.port)
            self.assertIn("Chrome/", eps[0]["browser"])

            # 2) Law-6 Shadow default (auto_activated=False) -> 0 WS commands sent!
            shadow = gov.sweep_idle_tabs(min_idle_s=180.0)
            self.assertTrue(shadow["ok"] and shadow["dry_run"] and not shadow["auto_activated"])
            self.assertEqual(shadow["frozen_count"], 0)
            self.assertEqual(shadow["would_freeze_count"], 2)
            self.assertEqual(srv.commands, [])

            # 3) Active sweep freezes ONLY `tab-idle-bg` and safely skips every protected/active/audible/SSE/DOM-visible tab!
            active = gov.sweep_idle_tabs(min_idle_s=180.0, auto_activated=True)
            self.assertTrue(active["ok"] and active["law2_zero_suspend"])
            self.assertEqual(active["frozen_count"], 1)
            self.assertEqual(active["frozen"][0]["entry"]["target_id"], "tab-idle-bg")

            skip_reasons = {s["target_id"]: s["reason"] for s in active["skipped"]}
            self.assertEqual(skip_reasons["tab-active-fg"], "foreground_or_active_tab")
            self.assertEqual(skip_reasons["tab-audible"], "audible_tab")
            self.assertEqual(skip_reasons["tab-teams"], "protected_origin")
            self.assertEqual(skip_reasons["tab-meet"], "protected_origin")
            self.assertEqual(skip_reasons["tab-zalo"], "protected_origin")
            self.assertEqual(skip_reasons["tab-localhost"], "protected_origin")
            self.assertEqual(skip_reasons["tab-ai-stream"], "active_ai_stream_origin")
            self.assertEqual(skip_reasons["tab-sse-flag"], "active_sse_stream")
            self.assertEqual(skip_reasons["tab-fresh"], "below_min_idle_s")
            self.assertEqual(skip_reasons["sw-1"], "non_page_target")
            self.assertEqual(skip_reasons["tab-dom-visible"], "dom_probe_visible_tab")

            freeze_cmds = [c for c in srv.commands if c[1] == "Page.setWebLifecycleState"]
            self.assertEqual(freeze_cmds, [("tab-idle-bg", "Page.setWebLifecycleState", {"state": "frozen"})])
            self.assertEqual(len(gov.frozen_ledger()), 1)

            # 4) Explicit thaw sends `Page.setWebLifecycleState({"state": "active"})` and clears ledger
            th = gov.thaw("tab-idle-bg")
            self.assertTrue(th["ok"] and th["thawed"])
            self.assertEqual(len(gov.frozen_ledger()), 0)
            self.assertEqual(
                srv.commands[-1],
                ("tab-idle-bg", "Page.setWebLifecycleState", {"state": "active"}),
            )

            # 5) Re-freeze then trigger Law-6 degradation rollback -> thaws & exempts origin permanently
            gov.sweep_idle_tabs(min_idle_s=180.0, auto_activated=True)
            self.assertEqual(len(gov.frozen_ledger()), 1)
            rb = gov.verify_and_rollback_if_degraded(baseline_queue=1.0, current_queue=8.5)
            self.assertTrue(rb["degraded"] and rb["rolled_back"] and rb["ok"])
            self.assertIn("docs.python.org", rb["exempted_origins"])
            self.assertEqual(len(gov.frozen_ledger()), 0)

            # Next sweep MUST skip exempted origin `docs.python.org`
            after_rb = gov.sweep_idle_tabs(min_idle_s=180.0, auto_activated=True)
            self.assertEqual(after_rb["frozen_count"], 0)
            after_reasons = {s["target_id"]: s["reason"] for s in after_rb["skipped"]}
            self.assertEqual(after_reasons["tab-idle-bg"], "law6_exempt_origin")

            # 6) Loopback-only SSRF guard rejects remote hosts
            with self.assertRaises(ValueError):
                CdpCryoGovernor(host="8.8.8.8")
            with self.assertRaises(ValueError):
                CdpWebSocketClient("ws://192.168.1.10:9222/devtools/page/1").connect()

            # 7) One-Brain Chromium PWA Launch Argument Builder
            ob = build_one_brain_chromium_args(
                profile_dir="V:/chimera_chrome_one_brain",
                cache_dir="R:/chrome_cache",
                disk_cache_size_bytes=268_435_456,
                cdp_port=9222,
                gpu_preference="high-performance",
                pwa_urls=["https://teams.microsoft.com/v2/"],
            )
            self.assertTrue(ob["ok"] and ob["zero_copy_dgpu"])
            args = ob["args"]
            self.assertIn("--disk-cache-size=268435456", args)
            self.assertTrue(any(a.startswith("--enable-features=") and "HighEfficiencyModeAvailable" in a for a in args))
            self.assertIn("--gpu-preference=high-performance", args)
            self.assertIn("--remote-debugging-port=9222", args)
            self.assertIn("--remote-debugging-address=127.0.0.1", args)
            self.assertIn("--user-data-dir=V:/chimera_chrome_one_brain", args)
            self.assertIn("--disk-cache-dir=R:/chrome_cache", args)
            self.assertIn("https://teams.microsoft.com/v2/", args)
        finally:
            srv.close()

    def test_05_zero_boot_rss_lazy_import_and_zero_ntsuspend_invariant(self) -> None:
        # 1) Law 7: Importing `chimera_tp` in a cold process MUST NOT eagerly import cdp_cryo, kernel_exorcist, or iron_cage (0 B boot RSS)
        repo_root = Path(__file__).resolve().parents[1]
        env = dict(os.environ, PYTHONPATH=str(repo_root))
        probe_code = (
            "import json, sys; import chimera_tp; "
            "mods = ['chimera_tp.platform.cdp_cryo', 'chimera_tp.platform.kernel_exorcist', 'chimera_tp.omega_spine.iron_cage']; "
            "print(json.dumps({m: (m in sys.modules) for m in mods}))"
        )
        cp = subprocess.run(
            [sys.executable, "-c", probe_code],
            capture_output=True,
            text=True,
            env=env,
            timeout=15,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0,
        )
        self.assertEqual(cp.returncode, 0, cp.stderr)
        loaded = json.loads(cp.stdout.strip())
        self.assertEqual(
            loaded,
            {
                "chimera_tp.platform.cdp_cryo": False,
                "chimera_tp.platform.kernel_exorcist": False,
                "chimera_tp.omega_spine.iron_cage": False,
            },
        )

        # 2) Law 2: Verify zero NtSuspendProcess invocation anywhere in cdp_cryo.py or kernel_exorcist.py
        for rel in ("chimera_tp/platform/cdp_cryo.py", "chimera_tp/platform/kernel_exorcist.py"):
            src = (repo_root / rel).read_text(encoding="utf-8")
            self.assertNotIn("NtSuspendProcess(", src)


if __name__ == "__main__":
    unittest.main()
