"""CHIMERA-BROWSER-GRID: Zero-RAM Lazy Shared Chromium CDP Multiplexer with Idle Auto-Reap."""

from __future__ import annotations

import json
import math
import os
import shutil
import socket
import subprocess
import tempfile
import threading
import time
import urllib.request
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any


def find_browser_binary() -> str | None:
    """Locate an installed Chromium / Chrome / Edge binary on Windows or Linux."""
    candidates: list[str] = []
    if os.name == "nt":
        for base in (
            os.environ.get("PROGRAMFILES", r"C:\Program Files"),
            os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)"),
            os.environ.get("LOCALAPPDATA", ""),
        ):
            if not base:
                continue
            candidates.extend(
                [
                    os.path.join(base, "Google", "Chrome", "Application", "chrome.exe"),
                    os.path.join(base, "Microsoft", "Edge", "Application", "msedge.exe"),
                    os.path.join(base, "Chromium", "Application", "chrome.exe"),
                ]
            )
    else:
        # User services may omit /snap/bin from PATH even when Chromium is installed.
        candidates.append("/snap/bin/chromium")
        for name in ("chromium", "chromium-browser", "google-chrome", "google-chrome-stable"):
            found = shutil.which(name)
            if found:
                candidates.append(found)

    for candidate in candidates:
        if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
            return candidate

    # Also check Playwright's bundled headless chromium cache if present
    pw_roots = [
        Path.home() / ".cache" / "ms-playwright",
        Path(os.environ.get("LOCALAPPDATA", "")) / "ms-playwright" if os.name == "nt" else Path("/nonexistent"),
    ]
    for root in pw_roots:
        if root.is_dir():
            exe_name = "chrome.exe" if os.name == "nt" else "chrome"
            for hit in sorted(root.glob(f"chromium*/**/{exe_name}"), reverse=True):
                if hit.is_file() and os.access(hit, os.X_OK):
                    return str(hit)
    return None


@contextmanager
def isolated_context(playwright, session: dict, **options):
    """Create a private context on a trusted, managed CDP browser.

    The session belongs to the caller. This opens no personal profile and
    disconnects only this client. CDP itself is not a hostile-tenant boundary.
    """
    browser = playwright.chromium.connect_over_cdp(session["cdp_http_url"])
    try:
        context = browser.new_context(**options)
        try:
            if session.get("zero_media"):
                blocked = frozenset(session.get("block_resource_types", ()))
                context.route("**/*", lambda route: (
                    route.abort() if route.request.resource_type in blocked else route.continue_()
                ))
            yield context
        finally:
            context.close()
    finally:
        browser.close()


class SharedBrowserGrid:
    """Maintains ONE lazy headless Chromium process (0 MB RAM when idle) shared across all apps via CDP."""

    ZERO_MEDIA_BLOCK_TYPES = ["image", "media", "font"]
    ZERO_MEDIA_BLOCK_URLS = ["*google-analytics*", "*doubleclick*", "*facebook.net*", "*.woff2", "*.mp4"]

    def __init__(self, cdp_port: int = 9785, idle_shutdown_s: float = 120.0, *, scheduler=None) -> None:
        self._scheduler = scheduler
        self._permits: set[str] = set()
        self.requested_port = int(cdp_port)
        self.cdp_port = int(cdp_port)
        self.idle_shutdown_s = float(idle_shutdown_s)
        self._lock = threading.Lock()
        self._proc: subprocess.Popen[bytes] | None = None
        self._profile_dir: str | None = None
        self._scope = None
        self._sessions: dict[str, dict[str, Any]] = {}
        self._reaper: threading.Timer | None = None
        self._reap_at = 0.0
        self._last_activity = 0.0
        self._launches = 0
        self._binary = find_browser_binary()

    @property
    def binary_found(self) -> bool:
        """Discovery must keep serving while Chromium starts or stops."""
        return bool(self._binary)

    def _pick_free_port(self) -> int:
        for p in (self.requested_port, self.requested_port + 10, 0):
            s = socket.socket()
            try:
                s.bind(("127.0.0.1", p))
                chosen = int(s.getsockname()[1])
                s.close()
                return chosen
            except OSError:
                s.close()
        return 9785

    def _is_running_locked(self) -> bool:
        return self._proc is not None and self._proc.poll() is None

    def _ensure_browser_locked(self) -> dict[str, Any]:
        if self._is_running_locked():
            ver = self._probe_cdp_version(self.cdp_port)
            if ver:
                return ver
            if self._sessions:
                raise RuntimeError("Shared Chromium is temporarily unavailable")
        if self._proc is not None or self._profile_dir is not None:
            self._stop_browser_locked()
            self._clear_sessions_locked()
        self._binary = find_browser_binary()
        if not self._binary:
            raise RuntimeError("No Chromium/Chrome/Edge binary found on host")

        self.cdp_port = self._pick_free_port()
        profile_root = None
        if self._binary == "/snap/bin/chromium":
            from .browser_scope import SnapScope

            # Snap has a private /tmp. A guarded job also needs the profile
            # to be removed by systemd if the worker is killed.
            self._scope = SnapScope.for_caller()
            if self._scope:
                profile_root = self._scope.profile_parent()
            else:
                profile_root = Path.home() / "snap" / "chromium" / "common"
                profile_root.mkdir(mode=0o700, parents=True, exist_ok=True)
        self._profile_dir = tempfile.mkdtemp(prefix="chimera_cdp_", dir=profile_root)
        cmd = [
            self._binary,
            "--headless=new",
            "--disable-gpu",
            "--remote-debugging-address=127.0.0.1",
            "--disable-dev-shm-usage",
            "--disable-extensions",
            "--disable-background-networking",
            f"--remote-debugging-port={self.cdp_port}",
            f"--user-data-dir={self._profile_dir}",
            "about:blank",
        ]
        try:
            if self._scope:
                # Leave room for the Playwright driver and its renderer in
                # the receiver's thread budget. Keep Chromium site isolation.
                cmd[1:1] = ["--disable-component-extensions-with-background-pages",
                            "--renderer-process-limit=2", "--num-raster-threads=1",
                            "--disable-features=SpareRendererForSitePerProcess",
                            "--no-first-run", "--disable-sync"]
                # Playwright opens its own isolated context.
                cmd[-1] = "--no-startup-window"
                cmd = self._scope.command(cmd)
            self._proc = subprocess.Popen(
                cmd,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0,
            )
            self._launches += 1
            self._last_activity = time.monotonic()
            deadline = time.monotonic() + 15.0
            while time.monotonic() < deadline:
                if self._proc.poll() is not None:
                    raise RuntimeError(f"Browser exited early with code {self._proc.returncode}")
                ver = self._probe_cdp_version(self.cdp_port)
                if ver:
                    if self._scope:
                        self._scope.check_process(self._proc.pid)
                    return ver
                time.sleep(0.15)
            raise RuntimeError("Timed out waiting for shared Chromium CDP port")
        except BaseException:
            self._stop_browser_locked()
            raise

    @staticmethod
    def _probe_cdp_version(port: int) -> dict[str, Any] | None:
        try:
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            with opener.open(f"http://127.0.0.1:{port}/json/version", timeout=0.6) as r:
                if r.status == 200:
                    return json.loads(r.read().decode("utf-8"))
        except Exception:
            return None
        return None

    def acquire_session(self, app: str = "external", zero_media: bool = True, ttl_s: float = 120.0) -> dict[str, Any]:
        ttl = float(ttl_s)
        if not math.isfinite(ttl):
            raise ValueError("Browser session lifetime must be finite")
        t0 = time.perf_counter()
        with self._lock:
            if self._scheduler is None:
                from .batch_policy import configured_mode
                if configured_mode() == "lab":
                    from .batch_scheduler import shared_scheduler
                    self._scheduler = shared_scheduler()
            if self._scheduler is not None:
                self._reap_locked(time.monotonic())
                if self._proc is not None and not self._is_running_locked():
                    self._clear_sessions_locked()
                if not self._scheduler.reserve_aux("browser"):
                    raise RuntimeError("browser_grid_busy")
            try:
                ver = self._ensure_browser_locked()
            except BaseException:
                if self._scheduler is not None:
                    self._scheduler.release_aux("browser")
                raise
            sid = f"cdp-{uuid.uuid4().hex[:10]}"
            now = time.monotonic()
            self._last_activity = now
            sess = {
                "session_id": sid,
                "app": str(app),
                "cdp_http_url": f"http://127.0.0.1:{self.cdp_port}",
                "ws_debugger_url": ver.get("webSocketDebuggerUrl", ""),
                "browser": ver.get("Browser", "chromium"),
                "zero_media": bool(zero_media),
                "block_resource_types": self.ZERO_MEDIA_BLOCK_TYPES if zero_media else [],
                "block_url_patterns": self.ZERO_MEDIA_BLOCK_URLS if zero_media else [],
                "expires_at": now + max(10.0, ttl),
                "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            }
            self._sessions[sid] = sess
            if self._scheduler is not None:
                self._permits.add(sid)
            try:
                self._schedule_reaper_locked(now)
            except BaseException:
                self._remove_session_locked(sid)
                if not self._sessions:
                    self._stop_browser_locked()
                raise
            return {"ok": True, **sess}

    def _remove_session_locked(self, sid: str) -> bool:
        if sid in self._permits:
            self._permits.remove(sid)
            self._scheduler.release_aux("browser")
        return self._sessions.pop(sid, None) is not None

    def _clear_sessions_locked(self) -> None:
        for sid in tuple(self._sessions):
            self._remove_session_locked(sid)

    @contextmanager
    def context(self, playwright, *, app="external", zero_media=True, ttl_s=120.0, **options):
        session = self.acquire_session(app, zero_media, ttl_s)
        try:
            with isolated_context(playwright, session, **options) as context:
                yield context
        finally:
            self.release_session(session["session_id"])

    def release_session(self, session_id: str, shutdown_if_empty: bool = False) -> dict[str, Any]:
        with self._lock:
            existed = self._remove_session_locked(str(session_id))
            rem = len(self._sessions)
            if shutdown_if_empty and rem == 0:
                self._stop_browser_locked()
            elif existed and rem == 0:
                self._last_activity = time.monotonic()
                self._schedule_reaper_locked(self._last_activity)
            return {"ok": True, "released": existed, "active_sessions": rem, "browser_running": self._is_running_locked()}

    def _schedule_reaper_locked(self, now: float) -> None:
        deadline = min((s["expires_at"] for s in self._sessions.values()),
                       default=self._last_activity + self.idle_shutdown_s)
        if self._reaper is not None:
            if self._reap_at <= deadline:
                return
            self._reaper.cancel()
        self._reap_at = deadline
        timer = threading.Timer(min(threading.TIMEOUT_MAX / 2, max(0.0, deadline - now)), self._timer_expired)
        timer.daemon = True
        self._reaper = timer
        timer.start()

    def _timer_expired(self) -> None:
        with self._lock:
            if self._reaper is not threading.current_thread():
                return
            self._reaper = None
            self._reap_locked(time.monotonic())

    def _reap_locked(self, now: float) -> int:
        expired = [sid for sid, session in self._sessions.items() if now >= session["expires_at"]]
        for sid in expired:
            self._remove_session_locked(sid)
        if self._proc is not None:
            if not self._sessions and now >= self._last_activity + self.idle_shutdown_s:
                self._stop_browser_locked()
            else:
                self._schedule_reaper_locked(now)
        return len(expired)

    def reap_idle(self) -> int:
        with self._lock:
            return self._reap_locked(time.monotonic())

    def _stop_browser_locked(self) -> None:
        if self._reaper is not None:
            self._reaper.cancel()
            self._reaper = None
        if self._scope is not None:
            self._scope.stop()
            self._scope = None
        if self._proc is not None:
            try:
                self._proc.terminate()
                self._proc.wait(timeout=2.0)
            except Exception:
                try:
                    self._proc.kill()
                    self._proc.wait(timeout=2.0)
                except Exception:
                    pass
            self._proc = None
        if self._profile_dir:
            shutil.rmtree(self._profile_dir, ignore_errors=True)
            self._profile_dir = None

    def status(self) -> dict[str, Any]:
        self.reap_idle()
        with self._lock:
            running = self._is_running_locked()
            return {
                "ok": True,
                "binary_found": bool(self._binary),
                "binary": self._binary or "",
                "running": running,
                "cdp_http_url": f"http://127.0.0.1:{self.cdp_port}" if running else "",
                "active_sessions": len(self._sessions),
                "launches": self._launches,
                "idle_ram_mb": 0.0 if not running else None,
            }

    def close(self) -> None:
        with self._lock:
            self._clear_sessions_locked()
            self._stop_browser_locked()
