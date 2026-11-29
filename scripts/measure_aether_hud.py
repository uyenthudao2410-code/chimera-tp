"""Measure the Aether HUD. Windows uses svhome via PHANTOM unless --browser selects a local binary."""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
from pathlib import Path, PurePosixPath
import shlex
import shutil
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts import aether_hud_probe as probe


# Import the real client modules in the guest, including the aggregate cgroup and Snap lifecycle.
GUEST_FILES = (
    "scripts/aether_hud_probe.py",
    "chimera_tp/__init__.py",
    "chimera_tp/legacy/__init__.py",
    "chimera_tp/platform/__init__.py",
    "chimera_tp/platform/browser_grid.py",
    "chimera_tp/platform/browser_scope.py",
    "chimera_tp/platform/peer_guard.py",
)


def dashboard_html() -> str:
    ui = ROOT / "chimera_tp" / "universe_ui.py"
    spec = importlib.util.spec_from_file_location("audited_ui", ui)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.UNIVERSE_DASHBOARD_HTML


def peer_python() -> str:
    # This is a path on svhome, chosen on the workstation. Machine-specific venvs stay out of the repo.
    profile = Path.home() / ".chimera" / "peers" / "svhome" / "playwright-python"
    try:
        path = profile.read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        return "python3"
    if not PurePosixPath(path).is_absolute() or any(ord(c) < 32 for c in path):
        raise ValueError(f"Expected one absolute Linux interpreter path in {profile}")
    return path


def measure_peer(html: str, seconds: int) -> tuple[int, dict]:
    from chimera_tp.platform.build_snapshot import artifact_bytes
    from chimera_tp.platform.guarded_build import submit

    # The transport's command deadline is at most 300 seconds.
    timeout = seconds + 45
    if seconds < 0 or timeout > 300:
        raise ValueError("The remote measurement window must be between 0 and 255 seconds")
    command = shlex.join([peer_python(), "-I", "-B", "scripts/aether_hud_probe.py", str(seconds)])
    with tempfile.TemporaryDirectory(prefix="chimera-aether-hud-") as folder:
        workspace = Path(folder)
        for name in GUEST_FILES:
            source = ROOT / name
            if source.resolve(strict=True) != source:
                raise ValueError(f"Linked HUD input: {name}")
            dest = workspace / name
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, dest)
        body = html.encode("utf-8")
        (workspace / "hud.html").write_bytes(body)
        job = submit(command, cwd=workspace, expected_ssh_route="phantom_ssh",
                     artifacts=[probe.REPORT], timeout_s=timeout,
                     admission_policy={"job_memory_mib": 512, "job_disk_mib": 128,
                                       "runtime_seconds": timeout + 15})

    keys = ("attempt_id", "state", "error", "ssh_route", "remote_cwd", "exit_code",
            "snapshot", "ssh_request_bytes", "elapsed_end_to_end_ms", "runtime_guard", "guard_trip")
    placement = {key: job[key] for key in keys if key in job}
    if not job.get("ok"):
        retry = job.get("state") in {"deferred", "interrupted", "queued"}
        return (75 if retry else 1), {"placement": placement, "stderr": (job.get("stderr") or "")[-2000:]}
    if job.get("ssh_route") != "phantom_ssh" or job.get("exit_code") != 0:
        raise ValueError("Unexpected route or exit status for the HUD receipt")
    envelope = json.loads(artifact_bytes(job["artifacts"][probe.REPORT], 64 * 1024))
    measurement = envelope["measurement"]
    after = envelope["grid_after"]
    if (envelope["html_sha256"] != hashlib.sha256(body).hexdigest()
            or measurement["window_s"] != seconds or after["running"] is not False
            or after["active_sessions"] != 0):
        raise ValueError("HUD input, measurement window or browser cleanup did not match")
    placement.update({k: envelope[k] for k in ("html_sha256", "python", "playwright", "grid_after")})
    return 0, {**measurement, "placement": placement}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--browser", help="Run locally with this exact Chromium executable")
    parser.add_argument("--seconds", type=int, default=5)
    args = parser.parse_args(argv)
    if args.seconds < 0:
        parser.error("--seconds must be non-negative")
    html = dashboard_html()
    if args.browser:
        code, result = 0, probe.with_executable(args.browser, html, args.seconds)
    elif sys.platform == "win32":
        code, result = measure_peer(html, args.seconds)
    else:
        result, _ = probe.with_grid(html, args.seconds)
        code = 0
    print(json.dumps(result, ensure_ascii=True))
    return code


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, KeyError, ValueError, RuntimeError) as exc:
        print(json.dumps({"error": str(exc)}), file=sys.stderr)
        sys.exit(1)
