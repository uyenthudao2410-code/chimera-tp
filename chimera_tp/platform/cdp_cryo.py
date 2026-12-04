"""CHIMERA Organ 4+5: CDP Native Cryo-Stasis & One-Brain Chromium Governor.

Pure Python stdlib (minimal RFC 6455 WebSocket client over loopback TCP):
  - Strictly lazy-loaded: 0 B boot RSS (never eagerly imported by `chimera_tp`).
  - Zero `NtSuspendProcess`, zero Win32 process freezing, zero subprocess spawns.
  - Discovers local Chrome/Edge CDP ports (`9222`/`9223`) via loopback HTTP `/json/list`.
  - Safely skips foreground/active tabs, `audible` tabs, meeting/call & loopback origins
    (`teams.microsoft.com`, `meet.google.com`, `chat.zalo.me`, `localhost`), DevTools-attached
    tabs, and active SSE/AI streaming tabs.
  - Issues native Blink/V8 `Page.setWebLifecycleState({"state": "frozen"})` to idle background
    tabs, tracks a frozen ledger for instant `thaw()` / `thaw_all()` and Law-6 rollback, and
    provides a One-Brain Chromium/Edge PWA launch argument builder (`--disk-cache-size`,
    `--enable-features=HighEfficiencyModeAvailable`, `--gpu-preference`).
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import socket
import struct
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Iterable

_WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
_MAX_WS_FRAME_BYTES = 16 * 1024 * 1024

DEFAULT_CDP_PORTS: tuple[int, ...] = (9222, 9223)

DEFAULT_PROTECTED_ORIGINS: frozenset[str] = frozenset(
    {
        "teams.microsoft.com",
        "teams.live.com",
        "meet.google.com",
        "chat.zalo.me",
        "zalo.me",
        "zoom.us",
        "discord.com",
        "localhost",
        "127.0.0.1",
        "::1",
    }
)

DEFAULT_AI_STREAM_ORIGINS: frozenset[str] = frozenset(
    {
        "chatgpt.com",
        "chat.openai.com",
        "claude.ai",
        "gemini.google.com",
        "aistudio.google.com",
        "perplexity.ai",
        "poe.com",
        "chat.deepseek.com",
        "deepseek.com",
    }
)

_INTERNAL_SCHEMES: tuple[str, ...] = (
    "chrome://",
    "edge://",
    "devtools://",
    "chrome-extension://",
    "extension://",
    "about:",
    "view-source:",
    "brave://",
)

_SSE_PATH_HINTS: tuple[str, ...] = (
    "/sse",
    "/stream",
    "/events",
    "event-stream",
    "/realtime",
)

_STREAMING_TITLE_HINTS: tuple[str, ...] = (
    "generating...",
    "streaming",
    "responding...",
    "in a meeting",
    "calling",
)

_VALID_GPU_PREFERENCES: frozenset[str] = frozenset({"high-performance", "default", "low-power"})

_DOM_SAFETY_PROBE_JS = (
    "(() => {"
    "try {"
    "  const vis = document.visibilityState === 'visible';"
    "  const media = Array.from(document.querySelectorAll('audio,video')).some(m => !m.paused && !m.ended && m.readyState > 1);"
    "  const stopBtn = !!document.querySelector('button[aria-label*=\"Stop\" i],[data-streaming=\"true\"]');"
    "  const activeStream = Boolean(window.__chimeraActiveStream || stopBtn);"
    "  return {visible: vis, audible: media, streaming: activeStream};"
    "} catch (e) { return {error: String(e)}; }"
    "})()"
)


def _is_loopback_host(host: str) -> bool:
    h = str(host or "").strip().lower().strip("[]")
    return h in ("127.0.0.1", "localhost", "::1")


def _extract_host(url: str) -> str:
    raw = str(url or "").strip()
    if not raw:
        return ""
    try:
        parsed = urllib.parse.urlsplit(raw)
        return (parsed.hostname or "").strip().lower()
    except Exception:
        return ""


def _host_matches_any(host: str, origins: Iterable[str]) -> bool:
    h = str(host or "").strip().lower().strip("[]")
    if not h:
        return False
    for raw in origins:
        pat = str(raw or "").strip().lower().strip("[]")
        if not pat:
            continue
        if "://" in pat:
            pat = _extract_host(pat)
        if not pat:
            continue
        if h == pat or h.endswith("." + pat):
            return True
    return False


# ---------------------------------------------------------------------------
# Minimal RFC 6455 WebSocket Client (Pure stdlib, Loopback-Only TCP)
# ---------------------------------------------------------------------------

class CdpWebSocketClient:
    """Minimal RFC 6455 WebSocket client over loopback TCP for Chrome DevTools Protocol."""

    def __init__(self, ws_url: str, *, timeout_s: float = 3.0) -> None:
        self.ws_url = str(ws_url or "").strip()
        self.timeout_s = max(0.2, float(timeout_s))
        self._sock: socket.socket | None = None
        self._rx_buf = bytearray()
        self._msg_id = 0
        self._closed = False

    def connect(self) -> "CdpWebSocketClient":
        parsed = urllib.parse.urlsplit(self.ws_url)
        if parsed.scheme.lower() != "ws":
            raise ValueError(f"unsupported_ws_scheme:{parsed.scheme}")
        host = parsed.hostname or ""
        if not _is_loopback_host(host):
            raise ValueError(f"cdp_loopback_only:{host}")
        port = int(parsed.port or 80)
        path = parsed.path or "/"
        if parsed.query:
            path = f"{path}?{parsed.query}"

        sock = socket.create_connection((host, port), timeout=self.timeout_s)
        sock.settimeout(self.timeout_s)
        self._sock = sock
        self._rx_buf.clear()
        self._closed = False

        ws_key = base64.b64encode(os.urandom(16)).decode("ascii")
        expected_accept = base64.b64encode(
            hashlib.sha1((ws_key + _WS_GUID).encode("ascii")).digest()
        ).decode("ascii")

        req = (
            f"GET {path} HTTP/1.1\r\n"
            f"Host: {host}:{port}\r\n"
            "Upgrade: websocket\r\n"
            "Connection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {ws_key}\r\n"
            "Sec-WebSocket-Version: 13\r\n"
            "\r\n"
        ).encode("ascii")
        try:
            sock.sendall(req)
            hdr_end = -1
            deadline = time.monotonic() + self.timeout_s
            while hdr_end < 0:
                if time.monotonic() > deadline:
                    raise TimeoutError("ws_handshake_timeout")
                chunk = sock.recv(4096)
                if not chunk:
                    raise ConnectionError("ws_handshake_eof")
                self._rx_buf.extend(chunk)
                hdr_end = self._rx_buf.find(b"\r\n\r\n")
                if len(self._rx_buf) > 65536 and hdr_end < 0:
                    raise ValueError("ws_handshake_header_too_large")

            raw_hdr = bytes(self._rx_buf[:hdr_end]).decode("iso-8859-1", errors="replace")
            del self._rx_buf[: hdr_end + 4]

            lines = raw_hdr.split("\r\n")
            status_line = lines[0] if lines else ""
            if "101" not in status_line:
                raise ConnectionError(f"ws_upgrade_rejected:{status_line}")

            headers: dict[str, str] = {}
            for ln in lines[1:]:
                if ":" in ln:
                    k, v = ln.split(":", 1)
                    headers[k.strip().lower()] = v.strip()

            accept = headers.get("sec-websocket-accept", "")
            if accept != expected_accept:
                raise ConnectionError("ws_invalid_accept_key")
            return self
        except Exception:
            self.close()
            raise

    def __enter__(self) -> "CdpWebSocketClient":
        return self.connect()

    def __exit__(self, *_exc: object) -> None:
        self.close()

    def _send_frame(self, opcode: int, payload: bytes) -> None:
        if self._sock is None or self._closed:
            raise ConnectionError("ws_not_connected")
        hdr = bytearray()
        hdr.append(0x80 | (opcode & 0x0F))
        plen = len(payload)
        if plen < 126:
            hdr.append(0x80 | plen)
        elif plen <= 0xFFFF:
            hdr.append(0x80 | 126)
            hdr.extend(struct.pack("!H", plen))
        else:
            hdr.append(0x80 | 127)
            hdr.extend(struct.pack("!Q", plen))
        mask = os.urandom(4)
        hdr.extend(mask)
        masked = bytes(b ^ mask[i & 3] for i, b in enumerate(payload))
        self._sock.sendall(bytes(hdr) + masked)

    def _recv_exact(self, n: int, *, deadline: float) -> bytes:
        if n == 0:
            return b""
        while len(self._rx_buf) < n:
            if self._sock is None or self._closed:
                raise ConnectionError("ws_closed")
            rem = deadline - time.monotonic()
            if rem <= 0:
                raise TimeoutError("ws_read_timeout")
            self._sock.settimeout(max(0.05, rem))
            chunk = self._sock.recv(max(4096, n - len(self._rx_buf)))
            if not chunk:
                raise ConnectionError("ws_eof")
            self._rx_buf.extend(chunk)
        out = bytes(self._rx_buf[:n])
        del self._rx_buf[:n]
        return out

    def _recv_frame(self, *, deadline: float) -> tuple[bool, int, bytes]:
        b0, b1 = self._recv_exact(2, deadline=deadline)
        fin = bool(b0 & 0x80)
        opcode = b0 & 0x0F
        masked = bool(b1 & 0x80)
        plen = b1 & 0x7F
        if plen == 126:
            (plen,) = struct.unpack("!H", self._recv_exact(2, deadline=deadline))
        elif plen == 127:
            (plen,) = struct.unpack("!Q", self._recv_exact(8, deadline=deadline))
        if plen > _MAX_WS_FRAME_BYTES:
            raise ValueError(f"ws_frame_too_large:{plen}")
        mask = self._recv_exact(4, deadline=deadline) if masked else b""
        payload = self._recv_exact(plen, deadline=deadline)
        if masked:
            payload = bytes(b ^ mask[i & 3] for i, b in enumerate(payload))
        return fin, opcode, payload

    def recv_text(self, *, timeout_s: float | None = None) -> str:
        deadline = time.monotonic() + max(0.1, float(timeout_s if timeout_s is not None else self.timeout_s))
        chunks: list[bytes] = []
        while True:
            fin, opcode, payload = self._recv_frame(deadline=deadline)
            if opcode == 0x9:  # PING -> PONG
                self._send_frame(0xA, payload)
                continue
            if opcode == 0xA:  # PONG
                continue
            if opcode == 0x8:  # CLOSE
                self._closed = True
                raise ConnectionError("ws_peer_closed")
            if opcode in (0x1, 0x2, 0x0):
                chunks.append(payload)
                if fin:
                    return b"".join(chunks).decode("utf-8", errors="replace")

    def send_cdp(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        *,
        timeout_s: float | None = None,
    ) -> dict[str, Any]:
        """Send a CDP JSON-RPC command and await its matching response ID."""
        self._msg_id += 1
        req_id = self._msg_id
        body = json.dumps({"id": req_id, "method": str(method), "params": params or {}}, separators=(",", ":")).encode("utf-8")
        self._send_frame(0x1, body)
        eff_timeout = max(0.1, float(timeout_s if timeout_s is not None else self.timeout_s))
        deadline = time.monotonic() + eff_timeout
        while True:
            rem = deadline - time.monotonic()
            if rem <= 0:
                raise TimeoutError(f"cdp_timeout:{method}")
            txt = self.recv_text(timeout_s=rem)
            try:
                msg = json.loads(txt)
            except json.JSONDecodeError:
                continue
            if isinstance(msg, dict) and msg.get("id") == req_id:
                return msg

    def close(self) -> None:
        if self._sock is not None:
            try:
                if not self._closed:
                    self._send_frame(0x8, b"")
            except Exception:
                pass
            try:
                self._sock.close()
            except Exception:
                pass
            self._sock = None
        self._closed = True


# ---------------------------------------------------------------------------
# One-Brain Chromium / Edge PWA Launch Argument Builder
# ---------------------------------------------------------------------------

def build_one_brain_chromium_args(
    *,
    profile_dir: str | Path | None = None,
    cache_dir: str | Path | None = None,
    disk_cache_size_bytes: int = 268_435_456,
    cdp_port: int = 9222,
    enable_cdp: bool = True,
    gpu_preference: str = "high-performance",
    memory_saver: bool = True,
    pwa_urls: Iterable[str] | None = None,
    app_url: str | None = None,
    extra_features: Iterable[str] | None = None,
) -> dict[str, Any]:
    """Build Law-1/Law-2 One-Brain Chromium/Edge launch arguments.

    Consolidates fragmented WebView2/Electron web-apps into one Chromium profile with:
      - Bounded disk cache (`--disk-cache-size`, default 256 MiB to stop NVMe write amplification)
      - Native Blink Memory Saver (`--enable-features=HighEfficiencyModeAvailable`)
      - Zero-Copy dGPU rendering (`--gpu-preference=high-performance` when displays are on dGPU)
      - Strictly loopback-only CDP port (`127.0.0.1:<cdp_port>`) for Cryo-Stasis tab freezing.
    """
    cache_bytes = max(16 * 1024 * 1024, int(disk_cache_size_bytes))
    pref = str(gpu_preference or "high-performance").strip().lower()
    if pref not in _VALID_GPU_PREFERENCES:
        raise ValueError(f"invalid_gpu_preference:{gpu_preference}")

    features: list[str] = []
    if memory_saver:
        features.append("HighEfficiencyModeAvailable")
        features.append("BatterySaverModeAvailable")
    for feat in (extra_features or ()):
        f = str(feat or "").strip()
        if f and f not in features:
            features.append(f)

    args: list[str] = [
        f"--disk-cache-size={cache_bytes}",
        f"--gpu-preference={pref}",
    ]
    if features:
        args.append(f"--enable-features={','.join(features)}")
    if enable_cdp:
        port_i = max(1024, min(65535, int(cdp_port)))
        args.append(f"--remote-debugging-port={port_i}")
        args.append("--remote-debugging-address=127.0.0.1")
    else:
        port_i = 0

    if profile_dir is not None and str(profile_dir).strip():
        args.append(f"--user-data-dir={str(profile_dir).strip()}")
    if cache_dir is not None and str(cache_dir).strip():
        args.append(f"--disk-cache-dir={str(cache_dir).strip()}")
    if app_url is not None and str(app_url).strip():
        args.append(f"--app={str(app_url).strip()}")
    else:
        for u in (pwa_urls or ()):
            us = str(u or "").strip()
            if us:
                args.append(us)

    return {
        "ok": True,
        "args": args,
        "disk_cache_size_bytes": cache_bytes,
        "features": features,
        "gpu_preference": pref,
        "zero_copy_dgpu": pref == "high-performance",
        "cdp_enabled": bool(enable_cdp),
        "cdp_port": port_i,
        "cdp_address": "127.0.0.1" if enable_cdp else "",
        "profile_dir": str(profile_dir) if profile_dir else "",
        "cache_dir": str(cache_dir) if cache_dir else "",
    }


# ---------------------------------------------------------------------------
# Tab Safety Evaluation & CDP Cryo-Stasis Governor
# ---------------------------------------------------------------------------

def evaluate_tab_safety(
    target: dict[str, Any],
    *,
    active_target_ids: set[str] | frozenset[str] = frozenset(),
    protected_origins: Iterable[str] = DEFAULT_PROTECTED_ORIGINS,
    ai_stream_origins: Iterable[str] = DEFAULT_AI_STREAM_ORIGINS,
    exempt_origins: Iterable[str] = (),
    protect_ai_origins: bool = True,
) -> dict[str, Any]:
    """Classify whether a CDP `/json/list` target is safe to freeze via `Page.setWebLifecycleState`.

    Returns `{"eligible": bool, "reason": str, "origin": str}`.
    """
    tid = str(target.get("id") or "").strip()
    ttype = str(target.get("type") or "").strip().lower()
    url = str(target.get("url") or "").strip()
    title = str(target.get("title") or "").strip()
    ws_url = str(target.get("webSocketDebuggerUrl") or "").strip()
    origin = _extract_host(url)

    if ttype != "page":
        return {"eligible": False, "reason": "non_page_target", "origin": origin}
    if not ws_url:
        return {"eligible": False, "reason": "missing_ws_url", "origin": origin}
    if not url or url.lower().startswith(_INTERNAL_SCHEMES):
        return {"eligible": False, "reason": "internal_browser_url", "origin": origin}
    if bool(target.get("attached")):
        return {"eligible": False, "reason": "devtools_attached", "origin": origin}

    # Foreground / active / visible protection
    vis_state = str(target.get("visibilityState") or target.get("visibility_state") or "").strip().lower()
    if (
        (tid and tid in active_target_ids)
        or bool(target.get("active"))
        or bool(target.get("focused"))
        or bool(target.get("visible"))
        or vis_state == "visible"
    ):
        return {"eligible": False, "reason": "foreground_or_active_tab", "origin": origin}

    # Audible / active media protection
    muted_info = target.get("mutedInfo") if isinstance(target.get("mutedInfo"), dict) else {}
    if (
        bool(target.get("audible"))
        or bool(target.get("hasActiveMedia"))
        or bool(target.get("has_active_media"))
        or bool(muted_info.get("audible"))
    ):
        return {"eligible": False, "reason": "audible_tab", "origin": origin}

    # Meeting / call / loopback protected origins
    if _host_matches_any(origin, protected_origins):
        return {"eligible": False, "reason": "protected_origin", "origin": origin}
    if _host_matches_any(origin, exempt_origins):
        return {"eligible": False, "reason": "law6_exempt_origin", "origin": origin}

    # Active SSE / AI stream protection
    if (
        bool(target.get("streaming"))
        or bool(target.get("sseActive"))
        or bool(target.get("sse_active"))
        or bool(target.get("activeStream"))
        or bool(target.get("hasActiveStream"))
    ):
        return {"eligible": False, "reason": "active_sse_stream", "origin": origin}

    url_low = url.lower()
    if any(hint in url_low for hint in _SSE_PATH_HINTS):
        return {"eligible": False, "reason": "active_sse_stream", "origin": origin}

    title_low = title.lower()
    if any(hint in title_low for hint in _STREAMING_TITLE_HINTS):
        return {"eligible": False, "reason": "active_stream_or_call_title", "origin": origin}

    if protect_ai_origins and _host_matches_any(origin, ai_stream_origins):
        return {"eligible": False, "reason": "active_ai_stream_origin", "origin": origin}

    return {"eligible": True, "reason": "eligible_background_tab", "origin": origin}


class CdpCryoGovernor:
    """Organ 4+5 CDP Native Cryo-Stasis & One-Brain Chromium Governor.

    Uses Blink's native `Page.setWebLifecycleState({"state": "frozen"})` over loopback CDP
    WebSockets (zero `NtSuspendProcess`, zero external deps, Law-6 shadow default).
    """

    def __init__(
        self,
        *,
        ports: Iterable[int] = DEFAULT_CDP_PORTS,
        host: str = "127.0.0.1",
        protected_origins: Iterable[str] | None = None,
        ai_stream_origins: Iterable[str] | None = None,
        protect_ai_origins: bool = True,
        ws_timeout_s: float = 3.0,
    ) -> None:
        if not _is_loopback_host(host):
            raise ValueError(f"cdp_loopback_only:{host}")
        self.host = str(host).strip()
        self.ports: tuple[int, ...] = tuple(int(p) for p in ports)
        self.protected_origins: set[str] = set(DEFAULT_PROTECTED_ORIGINS)
        if protected_origins is not None:
            self.protected_origins.update(str(o).strip().lower() for o in protected_origins if str(o).strip())
        self.ai_stream_origins: set[str] = set(DEFAULT_AI_STREAM_ORIGINS)
        if ai_stream_origins is not None:
            self.ai_stream_origins.update(str(o).strip().lower() for o in ai_stream_origins if str(o).strip())
        self.protect_ai_origins = bool(protect_ai_origins)
        self.ws_timeout_s = max(0.2, float(ws_timeout_s))

        self._lock = threading.Lock()
        self._tab_first_seen: dict[str, float] = {}
        self._frozen_ledger: dict[str, dict[str, Any]] = {}
        self._exempt_origins: set[str] = set()
        self._stats: dict[str, int] = {
            "sweeps_total": 0,
            "frozen_total": 0,
            "thawed_total": 0,
            "skipped_total": 0,
            "rollbacks_total": 0,
            "errors_total": 0,
        }

    def _http_get_json(self, url: str, *, timeout_s: float = 1.0) -> Any:
        parsed = urllib.parse.urlsplit(url)
        if not _is_loopback_host(parsed.hostname or ""):
            raise ValueError(f"cdp_loopback_only:{parsed.hostname}")
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        req = urllib.request.Request(url, headers={"Accept": "application/json"}, method="GET")
        with opener.open(req, timeout=max(0.1, float(timeout_s))) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            return json.loads(raw)

    def discover_endpoints(
        self,
        *,
        ports: Iterable[int] | None = None,
        timeout_s: float = 0.6,
    ) -> list[dict[str, Any]]:
        """Probe loopback Chrome/Edge CDP ports (`9222`/`9223`) without spawning subprocesses."""
        scan_ports = tuple(int(p) for p in (ports if ports is not None else self.ports))
        found: list[dict[str, Any]] = []
        for port in scan_ports:
            base = f"http://{self.host}:{port}"
            try:
                ver = self._http_get_json(f"{base}/json/version", timeout_s=timeout_s)
                if isinstance(ver, dict):
                    found.append({
                        "port": port,
                        "url": base,
                        "browser": str(ver.get("Browser") or ""),
                        "protocol_version": str(ver.get("Protocol-Version") or ""),
                        "ws_browser_url": str(ver.get("webSocketDebuggerUrl") or ""),
                    })
                    continue
            except Exception:
                pass
            # Fallback: some CDP proxies expose /json/list without /json/version
            try:
                lst = self._http_get_json(f"{base}/json/list", timeout_s=timeout_s)
                if isinstance(lst, list):
                    found.append({
                        "port": port,
                        "url": base,
                        "browser": "chromium-cdp",
                        "protocol_version": "",
                        "ws_browser_url": "",
                    })
            except Exception:
                continue
        return found

    def list_targets(
        self,
        *,
        ports: Iterable[int] | None = None,
        timeout_s: float = 1.0,
    ) -> list[dict[str, Any]]:
        """Fetch `/json/list` targets across configured loopback CDP ports."""
        scan_ports = tuple(int(p) for p in (ports if ports is not None else self.ports))
        targets: list[dict[str, Any]] = []
        for port in scan_ports:
            url = f"http://{self.host}:{port}/json/list"
            try:
                data = self._http_get_json(url, timeout_s=timeout_s)
            except Exception:
                continue
            if not isinstance(data, list):
                continue
            for item in data:
                if isinstance(item, dict):
                    rec = dict(item)
                    rec.setdefault("cdp_port", port)
                    targets.append(rec)
        return targets

    def _probe_dom_safety(self, ws: CdpWebSocketClient, *, timeout_s: float) -> str | None:
        """Optional CDP `Runtime.evaluate` check; returns skip reason or None if safe/unsupported."""
        try:
            resp = ws.send_cdp(
                "Runtime.evaluate",
                {"expression": _DOM_SAFETY_PROBE_JS, "returnByValue": True},
                timeout_s=timeout_s,
            )
        except Exception:
            return None
        if not isinstance(resp, dict) or "error" in resp:
            return None
        val = ((resp.get("result") or {}).get("result") or {}).get("value")
        if not isinstance(val, dict):
            return None
        if val.get("visible"):
            return "dom_probe_visible_tab"
        if val.get("audible"):
            return "dom_probe_audible_media"
        if val.get("streaming"):
            return "dom_probe_active_stream"
        return None

    def freeze_tab(
        self,
        target: dict[str, Any],
        *,
        dry_run: bool = False,
        probe_dom: bool = True,
        timeout_s: float | None = None,
    ) -> dict[str, Any]:
        """Freeze one eligible background tab via CDP `Page.setWebLifecycleState({"state": "frozen"})`."""
        tid = str(target.get("id") or "").strip()
        ws_url = str(target.get("webSocketDebuggerUrl") or "").strip()
        url = str(target.get("url") or "").strip()
        title = str(target.get("title") or "").strip()
        origin = _extract_host(url)
        port = int(target.get("cdp_port") or 0)
        eff_timeout = float(timeout_s if timeout_s is not None else self.ws_timeout_s)

        if not tid or not ws_url:
            return {"ok": False, "frozen": False, "error": "missing_target_id_or_ws_url", "target_id": tid}

        if dry_run:
            return {
                "ok": True,
                "dry_run": True,
                "frozen": False,
                "would_freeze": True,
                "target_id": tid,
                "url": url,
                "title": title,
                "origin": origin,
            }

        try:
            with CdpWebSocketClient(ws_url, timeout_s=eff_timeout) as ws:
                if probe_dom:
                    dom_skip = self._probe_dom_safety(ws, timeout_s=min(1.5, eff_timeout))
                    if dom_skip:
                        with self._lock:
                            self._stats["skipped_total"] += 1
                        return {
                            "ok": True,
                            "frozen": False,
                            "skipped": True,
                            "reason": dom_skip,
                            "target_id": tid,
                            "url": url,
                            "origin": origin,
                        }
                resp = ws.send_cdp("Page.setWebLifecycleState", {"state": "frozen"}, timeout_s=eff_timeout)
        except Exception as exc:
            with self._lock:
                self._stats["errors_total"] += 1
            return {"ok": False, "frozen": False, "error": str(exc), "target_id": tid, "url": url}

        if isinstance(resp, dict) and "error" in resp:
            with self._lock:
                self._stats["errors_total"] += 1
            return {"ok": False, "frozen": False, "error": resp["error"], "target_id": tid, "url": url}

        entry = {
            "target_id": tid,
            "ws_url": ws_url,
            "url": url,
            "title": title[:120],
            "origin": origin,
            "cdp_port": port,
            "state": "frozen",
            "frozen_at": round(time.time(), 3),
        }
        with self._lock:
            self._frozen_ledger[tid] = entry
            self._stats["frozen_total"] += 1

        return {"ok": True, "frozen": True, "entry": entry, "cdp_response": resp}

    def thaw(self, target_id: str, *, timeout_s: float | None = None) -> dict[str, Any]:
        """Thaw a previously frozen tab via CDP `Page.setWebLifecycleState({"state": "active"})`."""
        tid = str(target_id or "").strip()
        with self._lock:
            entry = dict(self._frozen_ledger.get(tid) or {})
        if not entry:
            return {"ok": False, "thawed": False, "error": f"target_not_in_frozen_ledger:{tid}", "target_id": tid}

        eff_timeout = float(timeout_s if timeout_s is not None else self.ws_timeout_s)
        ws_url = str(entry.get("ws_url") or "")
        try:
            with CdpWebSocketClient(ws_url, timeout_s=eff_timeout) as ws:
                resp = ws.send_cdp("Page.setWebLifecycleState", {"state": "active"}, timeout_s=eff_timeout)
        except Exception as exc:
            with self._lock:
                self._stats["errors_total"] += 1
            return {"ok": False, "thawed": False, "error": str(exc), "target_id": tid}

        if isinstance(resp, dict) and "error" in resp:
            with self._lock:
                self._stats["errors_total"] += 1
            return {"ok": False, "thawed": False, "error": resp["error"], "target_id": tid}

        with self._lock:
            self._frozen_ledger.pop(tid, None)
            self._stats["thawed_total"] += 1
        return {"ok": True, "thawed": True, "target_id": tid, "url": entry.get("url", ""), "cdp_response": resp}

    thaw_tab = thaw

    def thaw_all(self, *, reason: str = "manual_thaw", timeout_s: float | None = None) -> dict[str, Any]:
        """Thaw every tab currently recorded in the frozen ledger (Law-6 instant rollback)."""
        with self._lock:
            ids = list(self._frozen_ledger.keys())
        results: list[dict[str, Any]] = []
        thawed = 0
        failed = 0
        for tid in ids:
            r = self.thaw(tid, timeout_s=timeout_s)
            results.append(r)
            if r.get("thawed"):
                thawed += 1
            else:
                failed += 1
        return {
            "ok": failed == 0,
            "reason": str(reason or "manual_thaw"),
            "requested": len(ids),
            "thawed": thawed,
            "failed": failed,
            "results": results,
        }

    def sweep_idle_tabs(
        self,
        *,
        ports: Iterable[int] | None = None,
        targets: list[dict[str, Any]] | None = None,
        min_idle_s: float = 180.0,
        max_freeze_per_sweep: int = 8,
        auto_activated: bool = False,
        dry_run: bool | None = None,
        active_target_ids: set[str] | frozenset[str] = frozenset(),
        probe_dom: bool = True,
        now_ts: float | None = None,
    ) -> dict[str, Any]:
        """Inspect CDP tabs, skip unsafe/active/audible/meeting/SSE tabs, and freeze idle tabs.

        Law-6 compliant: defaults to `auto_activated=False` (Shadow dry-run) unless explicitly
        enabled via `auto_activated=True` or `dry_run=False`.
        """
        eff_dry_run = (not bool(auto_activated)) if dry_run is None else bool(dry_run)
        now = float(now_ts if now_ts is not None else time.time())
        raw_targets = list(targets) if targets is not None else self.list_targets(ports=ports)

        with self._lock:
            self._stats["sweeps_total"] += 1
            exempt_origins = set(self._exempt_origins)
            already_frozen = set(self._frozen_ledger.keys())

        skipped: list[dict[str, Any]] = []
        eligible: list[dict[str, Any]] = []
        seen_ids: set[str] = set()

        for t in raw_targets:
            tid = str(t.get("id") or "").strip()
            if tid:
                seen_ids.add(tid)
            if tid and tid in already_frozen:
                skipped.append({"target_id": tid, "url": t.get("url", ""), "reason": "already_frozen"})
                continue

            verdict = evaluate_tab_safety(
                t,
                active_target_ids=active_target_ids,
                protected_origins=self.protected_origins,
                ai_stream_origins=self.ai_stream_origins,
                exempt_origins=exempt_origins,
                protect_ai_origins=self.protect_ai_origins,
            )
            if not verdict["eligible"]:
                skipped.append({
                    "target_id": tid,
                    "url": t.get("url", ""),
                    "origin": verdict["origin"],
                    "reason": verdict["reason"],
                })
                continue

            # Idle duration check
            if "idle_s" in t or "idleSeconds" in t:
                idle_s = max(0.0, float(t.get("idle_s", t.get("idleSeconds", 0.0)) or 0.0))
            elif "last_active_ts" in t or "lastActiveTs" in t:
                last_ts = float(t.get("last_active_ts", t.get("lastActiveTs", now)) or now)
                idle_s = max(0.0, now - last_ts)
            else:
                with self._lock:
                    first = self._tab_first_seen.setdefault(tid, now)
                idle_s = max(0.0, now - first)

            if idle_s < float(min_idle_s):
                skipped.append({
                    "target_id": tid,
                    "url": t.get("url", ""),
                    "origin": verdict["origin"],
                    "reason": "below_min_idle_s",
                    "idle_s": round(idle_s, 2),
                })
                continue

            eligible.append(t)

        # Clean up first-seen records for closed tabs
        with self._lock:
            for stale_id in list(self._tab_first_seen.keys()):
                if stale_id not in seen_ids:
                    self._tab_first_seen.pop(stale_id, None)
            self._stats["skipped_total"] += len(skipped)

        frozen: list[dict[str, Any]] = []
        would_freeze: list[dict[str, Any]] = []
        errors: list[dict[str, Any]] = []

        for t in eligible[: max(1, int(max_freeze_per_sweep))]:
            fr = self.freeze_tab(t, dry_run=eff_dry_run, probe_dom=probe_dom)
            if eff_dry_run:
                if fr.get("would_freeze"):
                    would_freeze.append(fr)
            elif fr.get("frozen"):
                frozen.append(fr)
            elif fr.get("skipped"):
                skipped.append({
                    "target_id": fr.get("target_id", ""),
                    "url": fr.get("url", ""),
                    "origin": fr.get("origin", ""),
                    "reason": fr.get("reason", "dom_probe_skipped"),
                })
            else:
                errors.append(fr)

        return {
            "ok": len(errors) == 0,
            "law2_zero_suspend": True,
            "auto_activated": bool(auto_activated),
            "dry_run": eff_dry_run,
            "targets_inspected": len(raw_targets),
            "eligible_count": len(eligible),
            "frozen_count": len(frozen),
            "would_freeze_count": len(would_freeze),
            "skipped_count": len(skipped),
            "error_count": len(errors),
            "frozen": frozen,
            "would_freeze": would_freeze,
            "skipped": skipped,
            "errors": errors,
        }

    def verify_and_rollback_if_degraded(
        self,
        *,
        baseline_queue: float,
        current_queue: float,
        baseline_latency_ms: float = 0.0,
        current_latency_ms: float | None = None,
        max_queue_delta: float = 2.0,
        max_latency_delta_ms: float = 8.0,
        exempt_frozen_origins: bool = True,
    ) -> dict[str, Any]:
        """Law-6 rollback guard: thaw all frozen tabs and exempt their origins if host metrics degraded."""
        q_delta = float(current_queue) - float(baseline_queue)
        lat_delta = (float(current_latency_ms) - float(baseline_latency_ms)) if current_latency_ms is not None else 0.0
        degraded = (q_delta > float(max_queue_delta)) or (
            current_latency_ms is not None and lat_delta > float(max_latency_delta_ms)
        )
        if not degraded:
            return {
                "ok": True,
                "degraded": False,
                "rolled_back": False,
                "queue_delta": round(q_delta, 3),
                "latency_delta_ms": round(lat_delta, 3) if current_latency_ms is not None else None,
            }

        with self._lock:
            origins = {
                str(e.get("origin") or "").lower()
                for e in self._frozen_ledger.values()
                if e.get("origin")
            }
            if exempt_frozen_origins:
                self._exempt_origins.update(origins)
            self._stats["rollbacks_total"] += 1

        thaw_res = self.thaw_all(reason="law6_degradation_rollback")
        return {
            "ok": bool(thaw_res.get("ok")),
            "degraded": True,
            "rolled_back": True,
            "queue_delta": round(q_delta, 3),
            "latency_delta_ms": round(lat_delta, 3) if current_latency_ms is not None else None,
            "exempted_origins": sorted(origins) if exempt_frozen_origins else [],
            "thaw_result": thaw_res,
        }

    @staticmethod
    def build_one_brain_args(**kwargs: Any) -> dict[str, Any]:
        return build_one_brain_chromium_args(**kwargs)

    def frozen_ledger(self) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(v) for v in self._frozen_ledger.values()]

    def status(self) -> dict[str, Any]:
        with self._lock:
            ledger = [dict(v) for v in self._frozen_ledger.values()]
            exempt = sorted(self._exempt_origins)
            stats = dict(self._stats)
        return {
            "ok": True,
            "engine": "CHIMERA CDP Native Cryo-Stasis & One-Brain Chromium Governor",
            "host": self.host,
            "ports": list(self.ports),
            "law2_zero_suspend": True,
            "auto_activated_default": False,
            "frozen_count": len(ledger),
            "frozen_ledger": ledger,
            "protected_origins": sorted(self.protected_origins),
            "ai_stream_origins": sorted(self.ai_stream_origins),
            "exempt_origins": exempt,
            "stats": stats,
        }
