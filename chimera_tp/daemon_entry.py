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


def _load_batch_policy(ops_dir: Path, release: Path) -> None:
    """Allow an operator to opt in one exact staged daemon on this host.

    Keep the service command, default client behavior and explicit environment
    overrides intact. A different release, including a rollback, must not inherit
    the opt-in. The watcher independently verifies the staged tree at promotion.
    """
    if "CHIMERA_BATCH_MODE" in os.environ:
        return
    path = ops_dir / "daemon-batch.json"
    try:
        import hashlib
        import json
        import stat

        def read_file(file: Path, limit: int) -> bytes:
            info = file.lstat()
            if (not stat.S_ISREG(info.st_mode)
                    or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
                    or not 0 < info.st_size <= limit):
                raise ValueError("invalid policy input")
            with file.open("rb") as stream:
                raw = stream.read(limit + 1)
            if len(raw) != info.st_size:
                raise ValueError("unstable policy input")
            return raw

        def distinct(pairs):
            values = dict(pairs)
            if len(values) != len(pairs):
                raise ValueError("ambiguous policy")
            return values

        config = json.loads(read_file(path, 2048), object_pairs_hook=distinct)
        if (not isinstance(config, dict)
                or config.keys() != {"epoch", "manifest_sha256", "mode"}
                or config["mode"] not in ("lab", "shadow", "legacy")
                or config["epoch"] != release.name):
            return
        raw = read_file(release / "RELEASE_MANIFEST.json", 128 * 1024)
        if hashlib.sha256(raw).hexdigest() != config["manifest_sha256"]:
            return
        manifest = json.loads(raw, object_pairs_hook=distinct)
        if isinstance(manifest, dict) and manifest.get("epoch") == release.name:
            os.environ["CHIMERA_BATCH_MODE"] = config["mode"]
    except (OSError, ValueError, TypeError, RecursionError, OverflowError):
        # A missing or invalid local override leaves the default unchanged.
        return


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

    ops_dir = Path(ops_dir) if ops_dir else default_ops_dir()
    _load_batch_policy(ops_dir, Path(__file__).resolve().parents[1])

    from .dashboard import ChimeraDaemon

    if os.name == "nt":
        from .platform.nvcuda_ptx import isolate_daemon_cuda
        isolate_daemon_cuda()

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
