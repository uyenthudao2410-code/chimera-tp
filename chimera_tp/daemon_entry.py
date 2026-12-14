"""Service lifetime shared by the CLI and the no-options daemon entry point."""
from __future__ import annotations

import os
import signal
import sys
import time
from pathlib import Path


def _configure_utf8() -> None:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except OSError:
                pass


def run_daemon(
    *,
    ops_dir: str = "",
    bind: str = "",
    no_seed: bool = False,
    no_tray: bool = False,
    notify_ready: bool = False,
) -> int:
    from . import __version__
    from .autopilot import OpsConfig, default_ops_dir
    from .dashboard import ChimeraDaemon

    if os.name == "nt":
        from .platform.nvcuda_ptx import isolate_daemon_cuda
        isolate_daemon_cuda()

    ops_dir = Path(ops_dir) if ops_dir else default_ops_dir()
    cfg = OpsConfig.load(ops_dir)
    if bind:
        cfg.dashboard_bind = bind
    stop_requested = False

    def request_stop(_signum: int = 0, _frame: object = None) -> None:
        nonlocal stop_requested
        stop_requested = True

    signal.signal(signal.SIGINT, request_stop)
    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, request_stop)
    daemon = ChimeraDaemon(config=cfg, ops_dir=ops_dir, auto_seed_on_empty=not no_seed).start()
    tray = None
    tray_disabled = no_tray or (
        os.environ.get("CHIMERA_NO_TRAY", "").strip().lower() in ("1", "true", "yes")
    )
    if os.name == "nt" and not tray_disabled:
        try:
            from .platform.win_tray import ChimeraTrayController

            tray = ChimeraTrayController(
                daemon=daemon,
                ops_dir=ops_dir,
                on_stop_daemon=request_stop,
                bind=str(bind or ""),
                no_seed=bool(no_seed),
                notify_ready=notify_ready,
            )
            tray.start(blocking=False)
        except Exception:
            tray = None
    try:
        print(f"CHIMERA-HYPER v{__version__} Daemon listening at http://{daemon.http_addr[0]}:{daemon.http_addr[1]}",
              flush=True)
        while not stop_requested:
            time.sleep(0.5)
    finally:
        if tray is not None:
            try:
                tray.stop()
            except Exception:
                pass
        daemon.close()
    return 0
